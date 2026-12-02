"""Keep everything up to date when papers are added: one command, or a folder watcher.

`run_update` does, in order:
1. `sync_library`: reading status from the read / to-read folders, moved files;
2. for every PDF in those folders that is new or not analysed yet, one at a
   time: import, extract, title, OpenAlex topics and (unless disabled) the
   analyst agent (`pipeline.process_pdf`);
3. OpenAlex for any paper still unlinked;
4. the Obsidian export, if a vault is configured.

Papers already analysed are never analysed again: the analysis cache makes
them free, and they are not even attempted. Paid work is bounded three ways:
- a ceiling per paper (the pipeline's cost limit for the agent);
- a ceiling per update: no new paper starts if it could exceed it;
- a monthly ceiling, from the costs recorded in `agent_runs`: when reached,
  free steps continue but no analysis starts until next month.
Three model failures in a row stop the paid part, in case the API is down.
A paper whose analysis has already failed MAX_FAILED_ATTEMPTS times is not
tried again automatically (state `gave_up`): with the watcher starting at
every log-in, a paper that always breaks the agent would otherwise be paid
for again every day. `analyze-pdf --agent` can still retry it by hand.

`watch` polls the folders and runs an update once a change has settled (a PDF
being copied grows for a while; it is processed only when its size and time
stop changing). Polling, rather than file-system events, needs no extra
dependency and behaves the same on every drive type.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from vaurien_atlas.agents.analyst.analyst import drop_reference_list
from vaurien_atlas.ingest.library import sync_library
from vaurien_atlas.core.paper import ReadingStatus

PER_PAPER_MAX_USD = 0.15
DEFAULT_UPDATE_MAX_USD = 1.0
DEFAULT_MONTHLY_MAX_USD = 3.0
MAX_CONSECUTIVE_FAILURES = 3
MAX_FAILED_ATTEMPTS = 3
PLAN_MAX_USD = 0.01  # a reading plan is one small call; this is only the ceiling check
# Same bound as run_analysis: about 50-70K tokens, below Haiku's higher-priced long-prompt tier.
MAX_INPUT_CHARS = 200_000


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        for block in iter(lambda: file.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def monthly_spend(connection: sqlite3.Connection, now: datetime | None = None) -> float:
    """Estimated model spend recorded this calendar month (agent runs, including the scout, and profiles)."""
    month = (now or datetime.now(timezone.utc)).strftime("%Y-%m")
    agents = connection.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM agent_runs WHERE started_at LIKE ?",
                                (f"{month}%",)).fetchone()[0]
    profiles = connection.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM profiles WHERE created_at LIKE ?",
                                  (f"{month}%",)).fetchone()[0]
    plans = connection.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM reading_plans WHERE created_at LIKE ?",
                               (f"{month}%",)).fetchone()[0]
    return agents + profiles + plans


def plan_update(connection: sqlite3.Connection, folders: dict[str, Path]) -> list[dict[str, Any]]:
    """Classify every PDF: new, not_analyzed, done, unreadable, too_long, gave_up or changed (no writes)."""
    items = []
    for label, folder in folders.items():
        for pdf in sorted(Path(folder).rglob("*.pdf")):
            owner = connection.execute("SELECT paper_id FROM file_fingerprints WHERE sha256=?",
                                       (_sha256(pdf),)).fetchone()
            if owner is None:
                registered = connection.execute("SELECT 1 FROM imported_paths WHERE path=?",
                                                 (os.path.normcase(str(pdf.resolve())),)).fetchone()
                state = "changed" if registered else "new"
            else:
                analysed = connection.execute("""SELECT 1 FROM analysis_runs WHERE paper_id=?
                    AND status='completed'""", (owner[0],)).fetchone()
                extracted = connection.execute("""SELECT e.pages_json FROM extractions e JOIN file_fingerprints f
                    ON f.sha256=e.sha256 WHERE f.paper_id=?""", (owner[0],)).fetchone()
                linked = connection.execute("SELECT 1 FROM external_works WHERE paper_id=?", (owner[0],)).fetchone()
                if analysed:
                    state = "done"
                elif not extracted and linked:
                    # Text extraction failed before and OpenAlex already supplied what it could:
                    # retrying on every update would only repeat the same failure.
                    state = "unreadable"
                elif extracted and sum(map(len, drop_reference_list(tuple(json.loads(extracted[0])),
                                                                   MAX_INPUT_CHARS)[0])) > MAX_INPUT_CHARS:
                    # Too long even without its reference list: the analyst refuses rather than truncating.
                    state = "too_long"
                elif connection.execute("""SELECT COUNT(*) FROM agent_runs WHERE paper_id=? AND kind='analyst'
                        AND status<>'finished'""", (owner[0],)).fetchone()[0] >= MAX_FAILED_ATTEMPTS:
                    # Any unfinished run counts: errors, runs that never submitted, and runs
                    # left 'running' because the computer shut down mid-analysis.
                    state = "gave_up"
                else:
                    state = "not_analyzed"
            items.append({"path": str(pdf), "folder": label, "state": state})
    return items


def run_update(connection: sqlite3.Connection, *, read_folder: str, queued_folder: str, model: str,
               client_factory: Callable[[], Any], analyze: bool = True,
               max_update_usd: float = DEFAULT_UPDATE_MAX_USD, max_monthly_usd: float = DEFAULT_MONTHLY_MAX_USD,
               vault: str | None = None, goals: str | None = None, openalex_get=None,
               log: Callable[[str], None] = print) -> dict[str, Any]:
    """Process new papers one at a time, then refresh statuses, OpenAlex links and the vault."""
    from vaurien_atlas.integrations.openalex import OpenAlexError, http_get, link_all
    from vaurien_atlas.app.pipeline import process_pdf

    folders = {"read": Path(read_folder), "queued": Path(queued_folder)}
    sync_library(connection, read_folder=read_folder, queued_folder=queued_folder)
    todo = [item for item in plan_update(connection, folders) if item["state"] in ("new", "not_analyzed")]
    report: dict[str, Any] = {"processed": [], "skipped": [], "cost_usd": 0.0, "stopped": None}
    failures = 0
    paid = analyze
    client = None

    def shared_client():
        # One client for the whole update, created only if a model call is needed.
        nonlocal client
        if client is None:
            client = client_factory()
        return client

    for item in todo:
        if paid and monthly_spend(connection) + PER_PAPER_MAX_USD > max_monthly_usd:
            paid = False
            report["stopped"] = "monthly ceiling reached: analysis paused, free steps continue"
            log(report["stopped"])
        if paid and report["cost_usd"] + PER_PAPER_MAX_USD > max_update_usd:
            paid = False
            report["stopped"] = "ceiling for this update reached: remaining papers analysed next time"
            log(report["stopped"])
        status = ReadingStatus.READ if item["folder"] == "read" else ReadingStatus.QUEUED
        log(f"Processing {Path(item['path']).name} ({'with' if paid else 'without'} analysis)")
        try:
            result = process_pdf(connection, item["path"], status=status, model=model, client_factory=shared_client,
                                 max_cost_usd=PER_PAPER_MAX_USD, analyze=paid, openalex_get=openalex_get)
        except ValueError as exc:
            # e.g. a registered path whose file was edited: needs relink-pdf, never a guess.
            report["skipped"].append({"path": item["path"], "reason": str(exc)})
            continue
        report["cost_usd"] = round(report["cost_usd"] + result.cost_usd, 6)
        steps = {step["step"]: step for step in result.steps}
        report["processed"].append({"path": item["path"], "stopped_at": result.stopped_at,
                                    "reason": result.reason,
                                    "cost_usd": result.cost_usd,
                                    "topics": steps.get("openalex", {}).get("topics")})
        # Only API or network failures count: a paper that is too long or unreadable says
        # nothing about whether the service is working.
        failures = failures + 1 if steps.get("analyst", {}).get("model_failure") else 0
        if paid and failures >= MAX_CONSECUTIVE_FAILURES:
            paid = False
            report["stopped"] = "three analyses failed in a row: analysis paused for this update"
            log(report["stopped"])
    try:
        link_all(connection, openalex_get or http_get)
        # Reference lists are fetched once per new paper; citations between papers are rebuilt.
        from vaurien_atlas.integrations.citations import update_citations
        report["citations"] = update_citations(connection, openalex_get or http_get)["citations"]
    except OpenAlexError as exc:
        log(f"OpenAlex unavailable: {exc}")
    sync_library(connection, read_folder=read_folder, queued_folder=queued_folder)
    # Reading order of the to-read papers: recomputed only when its inputs changed (else free).
    if analyze and monthly_spend(connection) + PLAN_MAX_USD <= max_monthly_usd:
        from vaurien_atlas.integrations.claude_provider import ClaudeClient
        from vaurien_atlas.agents.reading_planner import plan_reading
        try:
            plan = plan_reading(connection, lambda: ClaudeClient(shared_client()), model=model, goals=goals)
            report["reading_plan"] = plan["status"]
        except Exception as exc:  # noqa: BLE001 - a plan is a convenience; it never blocks the update
            connection.rollback()
            log(f"Reading plan not updated: {type(exc).__name__}")
    if vault:
        from vaurien_atlas.outputs.obsidian_export import export_vault
        exported = export_vault(connection, vault, include_proposed=True, goals=goals)
        report["vault"] = {"created": len(exported.created), "updated": len(exported.updated),
                           "removed": len(exported.removed)}
    return report


def snapshot(folders: list[Path]) -> dict[str, tuple[int, int]]:
    """Size and modification time of every PDF, to notice additions, moves and copies in progress."""
    state = {}
    for folder in folders:
        for pdf in Path(folder).rglob("*.pdf"):
            try:
                stat = pdf.stat()
            except OSError:
                continue  # removed while scanning
            state[str(pdf)] = (stat.st_size, stat.st_mtime_ns)
    return state


def watch(update: Callable[[], Any], folders: list[Path], *, interval: float = 30.0,
          sleep: Callable[[float], None] = time.sleep, rounds: int | None = None,
          log: Callable[[str], None] = print, tick: Callable[[], Any] | None = None) -> None:
    """Run `update` at start and after each change, once the folders have been quiet for one interval.

    Between changes the only work is listing two folders and reading file sizes
    and times, which costs next to nothing; the update itself (hashing, OpenAlex,
    the model, the export) runs only when a PDF was added, moved or removed.
    A failed update is logged and the watcher keeps going: it runs unattended,
    so one bad file or a network outage must not stop it until the next log-in.
    `tick`, if given, runs after every check (the suggestion refresh question);
    its failures are logged the same way.
    `rounds` limits the loop (for tests); by default it runs until interrupted.
    """
    def safe(step: Callable[[], Any]) -> None:
        try:
            step()
        except Exception as exc:  # noqa: BLE001 - logged, and the next round retries
            log(f"Watcher step failed: {type(exc).__name__}")

    def safe_update():
        try:
            update()
        except Exception as exc:  # noqa: BLE001 - logged, and the next change retries
            # Class name only: an exception's text could quote a provider response.
            log(f"Update failed: {type(exc).__name__}")

    safe_update()
    last = snapshot(folders)
    dirty = False
    count = 0
    while rounds is None or count < rounds:
        count += 1
        sleep(interval)
        current = snapshot(folders)
        if current != last:
            last, dirty = current, True  # still changing: wait for it to settle
        elif dirty:
            dirty = False
            safe_update()
            last = snapshot(folders)
        if tick:
            safe(tick)
