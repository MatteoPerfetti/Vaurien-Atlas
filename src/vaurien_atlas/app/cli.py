"""Command-line entry point for every Vaurien Atlas command (`--help` groups them by purpose).

Paid model calls happen only in update / watch (new papers, suggestion
refreshes), process-pdf, analyze-pdf and map-topics on a cache miss, suggest,
profile-build and extract-titles. Everything else reads or updates local
SQLite, the paper folders or the vault, and init / autostart / status set the
application up. Errors are reported with controlled messages only.
"""

import argparse
import json
import os
import sqlite3
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path
from uuid import UUID

from vaurien_atlas.ingest.extraction import ExtractionError, extract_pdf
from vaurien_atlas.ingest.ingestion import import_pdf
from vaurien_atlas.core.paper import ReadingStatus
from vaurien_atlas.integrations.claude_provider import DEFAULT_MODEL as CLAUDE_DEFAULT_MODEL
from vaurien_atlas.core.storage import initialize_database, open_database



def _resolve_model(args) -> str:
    """Use the explicit --model, or the default Claude model."""
    return args.model or CLAUDE_DEFAULT_MODEL


def _describe_failure(exc: Exception) -> str:
    """Show messages only from our controlled error classes, never raw provider errors."""
    from vaurien_atlas.agents.analyst.analyst import AnalysisValidationError
    from vaurien_atlas.integrations.claude_provider import ClaudeResponseError
    if isinstance(exc, (AnalysisValidationError, ClaudeResponseError)):
        return f"{type(exc).__name__}: {exc}"
    return type(exc).__name__


LOG_MAX_BYTES = 1_000_000


def redirect_output_to_log(path: Path) -> None:
    """Append stdout and stderr to `path`, keeping one previous file once it passes ~1 MB.

    The watcher started at log-in runs under pythonw, which has no console, so
    without this its progress and errors would be lost.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size > LOG_MAX_BYTES:
        path.replace(path.with_suffix(path.suffix + ".old"))
    stream = open(path, "a", encoding="utf-8", buffering=1)  # line-buffered: readable while running
    sys.stdout = sys.stderr = stream


def _export_after_suggest(connection, args) -> None:
    """Refresh the vault (and the Notion page, if configured) after the library or suggestions change."""
    vault = args.settings.get("export_vault")
    if vault:
        from vaurien_atlas.outputs.obsidian_export import export_vault
        export_vault(connection, vault, include_proposed=True, goals=args.settings.get("goals"))
    _sync_notion(connection, args)


def _sync_notion(connection, args, force: bool = False) -> str:
    """Rewrite the Notion page when the digest changed; never fails the calling command."""
    if not args.settings.get("notion_page"):
        return "no Notion page configured"
    from vaurien_atlas.outputs.notion_digest import sync
    try:
        result = sync(connection, args.db, args.settings["notion_page"], goals=args.settings.get("goals"),
                      cli=args.settings.get("claude_cli"), force=force)
    except Exception as exc:  # noqa: BLE001 - Notion is a copy; the database and vault are already up to date
        result = f"not updated ({_describe_failure(exc)})"
    print(f"  Notion page: {result}")
    return result


def _run_scout(connection, args, max_cost: float | None = None) -> dict:
    """One paid refresh, within the monthly ceiling shared with the analyst."""
    from vaurien_atlas.integrations.claude_provider import create_anthropic
    from vaurien_atlas.agents.scout.scout_agent import DEFAULT_MAX_COST_USD, run_scout
    from vaurien_atlas.app.updater import DEFAULT_MONTHLY_MAX_USD, monthly_spend
    budget = max_cost or DEFAULT_MAX_COST_USD
    if monthly_spend(connection) + budget > DEFAULT_MONTHLY_MAX_USD:
        raise ValueError("monthly ceiling reached: no refresh until next month")
    from functools import partial
    from vaurien_atlas.integrations.undermind import search as undermind_search
    return run_scout(connection, create_anthropic(), model=getattr(args, "model", None) or CLAUDE_DEFAULT_MODEL,
                     goals=args.settings.get("goals"), max_cost_usd=budget, log=print,
                     undermind=partial(undermind_search, cli=args.settings.get("claude_cli")))


def _plan(connection, args, force: bool = False) -> dict:
    """Compute the reading order (free when nothing changed), within the monthly ceiling."""
    from vaurien_atlas.integrations.claude_provider import create_client
    from vaurien_atlas.agents.reading_planner import plan_reading
    from vaurien_atlas.app.updater import DEFAULT_MONTHLY_MAX_USD, PLAN_MAX_USD, monthly_spend
    if monthly_spend(connection) + PLAN_MAX_USD > DEFAULT_MONTHLY_MAX_USD:
        raise ValueError("monthly ceiling reached: no new reading plan until next month")
    return plan_reading(connection, create_client, model=getattr(args, "model", None) or CLAUDE_DEFAULT_MODEL,
                        goals=args.settings.get("goals"), force=force)


def _report_scout(report: dict) -> None:
    print(f"{report['suggestions']} suggestions from {report.get('candidates', 0)} checked candidates; "
          f"sources used: {', '.join(report.get('sources_used', [])) or 'none'}; "
          f"scout searches {report.get('searches', 0)}, turns {report.get('turns', 0)}, "
          f"rejected submissions {report.get('rejected_submissions', 0)}, cost ${report.get('cost_usd') or 0:.4f}.")


def _suggest(connection, args) -> int:
    if args.candidates_only:
        from vaurien_atlas.ingest.paper_metadata import get_metadata
        from vaurien_atlas.agents.scout.suggestions import find_candidates
        found = find_candidates(connection)
        print(f"{found['considered']} works around the library; {found['passed']} pass the checks; "
              f"dropped: {found['dropped']}")
        for c in found["candidates"]:
            ties = [(get_metadata(connection, p) or {}).get("first_author") or p[:8]
                    for p in c["cited_by_library"] + c["cites_library"]]
            print(f"  {c['score']:.2f}  {c['first_author'] or '?'} {c['year']} - {c['title'][:80]}  "
                  f"[{', '.join(ties)}]")
        return 0
    from vaurien_atlas.agents.scout.suggestions import record_answer
    report = _run_scout(connection, args, args.max_cost)
    record_answer(connection, "refresh")
    _export_after_suggest(connection, args)
    _report_scout(report)
    return 0


def _profile_build(connection, args) -> int:
    from vaurien_atlas.agents.profile import build_profile, read_cv, redact
    cv = args.settings.get("cv")
    if not cv:
        raise ValueError("set cv under [profile] in settings.local.toml")
    if args.dry_run:
        text, _ = read_cv(cv)
        redacted, count = redact(text, args.settings.get("redact_names", []))
        print(redacted)
        print(f"\n--- {count} pieces of personal data removed; nothing was sent.")
        return 0
    from vaurien_atlas.integrations.claude_provider import create_client
    result = build_profile(connection, create_client, cv_path=cv, names=args.settings.get("redact_names", []),
                           model=args.model or CLAUDE_DEFAULT_MODEL, force=args.force)
    profile = result["profile"]
    print(f"Profile {result['status']}: {len(profile['background'])} background, {len(profile['skills'])} skills, "
          f"{len(profile['experience'])} experience items; {result['dropped_items']} unsupported items dropped; "
          f"{result['redactions']} pieces of personal data removed"
          + (f"; cost ${result['cost_usd']:.4f}" if result.get("cost_usd") else "") + ".")
    _export_after_suggest(connection, args)
    return 0


class RefreshPrompter:
    """Refresh the suggestions when asked to, without blocking the watcher.

    Two triggers:
    - a new or changed prompt (goal or note) in the prompts window: refreshed
      automatically once prompts have been quiet for a couple of minutes,
      because writing the prompt was the request;
    - every REFRESH_DAYS: a dialog asks first. It runs in its own thread; the
      watcher's next tick reads the answer and acts on it (the database
      connection is only used from the watcher's thread).
    """

    def __init__(self, connection, args, update_vault):
        self.connection, self.args, self.update_vault = connection, args, update_vault
        self.thread = None
        self.answer = None

    def tick(self) -> None:
        import threading
        from vaurien_atlas.core.settings import load_settings
        from vaurien_atlas.agents.scout.suggestions import ask_refresh, prompt_message, record_answer, refresh_due
        # Re-read settings each round (a small file), so new goals apply without restarting the watcher.
        try:
            self.args.settings = load_settings()
        except (OSError, ValueError):
            pass  # keep the last good settings
        if self.thread is not None:
            if self.thread.is_alive():
                return
            answer, self.thread = self.answer, None
            record_answer(self.connection, answer)
            print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] suggestion refresh answer: {answer}")
            if answer == "refresh":
                self.refresh()
            self.update_vault()
            return
        from vaurien_atlas.reader.prompts import current_goal, prompt_refresh_due
        if prompt_refresh_due(self.connection):
            print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] new prompt: refreshing suggestions")
            record_answer(self.connection, "prompt")
            self.refresh()
            self.update_vault()
            return
        # The goal steers every suggestion, so nothing is asked before it is written.
        if current_goal(self.connection, self.args.settings.get("goals")) and refresh_due(self.connection):
            message = prompt_message(self.connection)

            def ask():
                self.answer = ask_refresh(message)
            self.thread = threading.Thread(target=ask, daemon=True)
            self.thread.start()

    def refresh(self) -> None:
        try:
            _report_scout(_run_scout(self.connection, self.args))
        except Exception as exc:  # noqa: BLE001 - logged; the next trigger tries again
            self.connection.rollback()
            print(f"  refresh failed: {_describe_failure(exc)}")
        try:
            # A new goal or note can change which to-read paper should come first.
            print(f"  reading plan: {_plan(self.connection, self.args)['status']}")
        except Exception as exc:  # noqa: BLE001 - logged; the next update tries again
            self.connection.rollback()
            print(f"  reading plan failed: {_describe_failure(exc)}")


def _ask(prompt: str, given: str | None) -> str:
    """Use the option if given, otherwise ask on the terminal."""
    while not given:
        given = input(f"{prompt}: ").strip().strip('"')
    return given


def _setup_command(args) -> int:
    """init, autostart and status work before (or without) a configured database."""
    from vaurien_atlas.app import onboarding
    try:
        if args.command == "init":
            print("Vaurien Atlas setup. Paper folders are created if missing; the vault must exist.")
            done = onboarding.init(read=_ask("Folder of papers you have read", args.read),
                                   queued=_ask("Folder of papers to read", args.queued),
                                   vault=_ask("Your Obsidian vault folder", args.vault),
                                   database=args.db, goals=args.goal, force=args.force)
            for line in done:
                print(f"  {line}")
            print("Next: set ANTHROPIC_API_KEY, run `update` once, then `autostart --install` (Windows).")
            return 0
        if args.command == "mcp-install":
            for line in onboarding.mcp_install():
                print(f"  {line}")
            print("Then ask Claude, e.g. 'Using vaurien-atlas, which paper should I read next and why?'")
            return 0
        if args.command == "autostart":
            onboarding.autostart(install=args.install)
            print(f"Watcher task '{onboarding.TASK_NAME}' and the desktop shortcut "
                  + ("installed and started." if args.install else "removed."))
            return 0
        from vaurien_atlas.core.settings import load_settings
        checks = onboarding.status(load_settings())
        for ok, message in checks:
            print(f"  {'ok ' if ok else '-- '} {message}")
        return 0 if all(ok for ok, _ in checks[:6]) else 1
    except (OSError, ValueError) as exc:
        print(f"{args.command} failed: {exc}", file=sys.stderr)
        return 2


def main(argv: list[str] | None = None) -> int:
    """Parse a manual import or analysis command and report its result."""
    # Define arguments for each operation; neither command watches folders.
    parser = argparse.ArgumentParser(
        prog="vaurien-atlas", formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Turn your paper folders into an Obsidian knowledge map, with reading suggestions.",
        epilog="""Commands by purpose (details: docs/commands.md):
  setup        init, status, autostart, mcp-install
  every day    update, watch, prompts, suggest, plan-reading, export-obsidian, export-notion
  your profile profile-build
  library      sync-library, set-status, set-title, relink-pdf, rename-pdfs, link-openalex, link-citations,
               extract-titles
  one paper    import-pdf, process-pdf, analyze-pdf
  inspect      agent-trace, analysis-stats, analysis-show, page-show
  review       review-list, review-decide, evidence-list, evidence-decide, evidence-revise, map-topics""")
    sub = parser.add_subparsers(dest="command", required=True)
    command = sub.add_parser("import-pdf", help="register and extract one PDF")
    command.add_argument("pdf", help="path to the original PDF")
    command.add_argument("--db", help="SQLite database path; parent must exist")
    command.add_argument("--status", required=True, choices=[s.value for s in ReadingStatus])
    analyze = sub.add_parser("analyze-pdf", help="analyze an imported PDF with the analyst agent")
    analyze.add_argument("pdf", help="path previously registered with import-pdf")
    analyze.add_argument("--db", help="existing SQLite database path")
    analyze.add_argument("--model", help=f"Claude model (default: {CLAUDE_DEFAULT_MODEL})")
    analyze.add_argument("--retry-partial", action="store_true", help="rerun a cached partial analysis")
    analyze.add_argument("--agent", action="store_true", help=argparse.SUPPRESS)  # accepted: the agent is the only mode
    analyze.add_argument("--max-cost", type=float, help="cost ceiling in USD for this run (default 0.10)")
    analyze.add_argument("--fresh", action="store_true",
                         help="ignore the cache and make a new paid run (e.g. to measure run-to-run variability)")
    pending = sub.add_parser("review-list", help="show pending topic and relationship proposals")
    pending.add_argument("--db")
    pending.add_argument("--json", action="store_true", help="print the raw records instead of a readable list")
    review = sub.add_parser("review-decide", help="accept or reject pending proposals")
    review.add_argument("--db")
    review.add_argument("--accept", default="", help="comma-separated IDs (the short IDs shown by review-list)")
    review.add_argument("--reject", default="", help="comma-separated IDs")
    review.add_argument("--with-links", action="store_true", help="apply a topic's decision to its proposed links too")
    review.add_argument("--reject-all-proposed", action="store_true",
                        help="archive every pending topic and link (kept in the database as rejected)")
    review.add_argument("--kind", choices=("topic", "relationship"), help="single decision: item kind")
    review.add_argument("--id", help="single decision: full UUID")
    review.add_argument("--decision", choices=("accepted", "rejected"), help="single decision: outcome")
    evidence_list = sub.add_parser("evidence-list", help="inspect citations needing review in an analyst run")
    evidence_list.add_argument("--db")
    evidence_list.add_argument("--run", required=True)
    evidence_list.add_argument("--extractor-version", required=True)
    evidence_decide = sub.add_parser("evidence-decide", help="replace or reject one unverified citation")
    evidence_decide.add_argument("--db")
    evidence_decide.add_argument("--run", required=True)
    evidence_decide.add_argument("--extractor-version", required=True)
    evidence_decide.add_argument("--section", required=True)
    evidence_decide.add_argument("--claim", required=True, type=int)
    evidence_decide.add_argument("--evidence", required=True, type=int)
    evidence_decide.add_argument("--action", required=True, choices=("replace", "reject"))
    evidence_decide.add_argument("--page", type=int)
    evidence_decide.add_argument("--quote")
    show = sub.add_parser("analysis-show", help="show a saved analysis and review state")
    show.add_argument("--db")
    show.add_argument("--run", required=True)
    show.add_argument("--extractor-version", required=True)
    page_show = sub.add_parser("page-show", help="show one page of extracted source text")
    page_show.add_argument("--db")
    page_show.add_argument("--run", required=True)
    page_show.add_argument("--extractor-version", required=True)
    page_show.add_argument("--page", required=True, type=int)
    revise = sub.add_parser("evidence-revise", help="replace or reject a source-matched citation")
    revise.add_argument("--db")
    revise.add_argument("--run", required=True)
    revise.add_argument("--extractor-version", required=True)
    revise.add_argument("--section", required=True)
    revise.add_argument("--claim", required=True, type=int, help="1-based index in the current analysis section")
    revise.add_argument("--evidence", required=True, type=int, help="1-based index in the claim's current evidence")
    revise.add_argument("--action", required=True, choices=("replace", "reject"))
    revise.add_argument("--page", type=int)
    revise.add_argument("--quote")
    mapping = sub.add_parser("map-topics", help="let the mapper agent propose topic links from a completed analysis")
    mapping.add_argument("--db")
    mapping.add_argument("--run", required=True, help="completed analysis run UUID")
    mapping.add_argument("--extractor-version", required=True, help="version used for the analysis source")
    mapping.add_argument("--model", help=f"Claude model (default: {CLAUDE_DEFAULT_MODEL})")
    mapping.add_argument("--allow-partial", action="store_true", help="explicitly map only source-matched claims from a partial analysis")
    mapping.add_argument("--agent", action="store_true", help=argparse.SUPPRESS)  # accepted: the agent is the only mode
    mapping.add_argument("--max-cost", type=float, help="agent cost ceiling in USD for this run (default 0.05)")
    stats = sub.add_parser("analysis-stats", help="compare recorded analysis runs (local only, no model call)")
    stats.add_argument("--db")
    process = sub.add_parser("process-pdf", help="import, analyze (agent) and map (agent) one PDF, then stop for review")
    process.add_argument("pdf", help="path to the original PDF")
    process.add_argument("--db")
    process.add_argument("--status", required=True, choices=[s.value for s in ReadingStatus])
    process.add_argument("--model", help=f"Claude model (default: {CLAUDE_DEFAULT_MODEL})")
    process.add_argument("--max-cost", type=float, help="cost ceiling in USD for both agents together (default 0.20)")
    process.add_argument("--allow-partial", action="store_true", help="map a partial analysis's source-matched claims")
    process.add_argument("--with-mapper", action="store_true",
                         help="also run the topic mapper agent (topics normally come from OpenAlex)")
    titles = sub.add_parser("extract-titles", help="read title, first author and year from page 1 (one small model call per paper)")
    titles.add_argument("--db")
    titles.add_argument("--model", help=f"Claude model (default: {CLAUDE_DEFAULT_MODEL})")
    titles.add_argument("--force", action="store_true", help="re-extract papers that already have model metadata")
    for name, text in (("update", "process new papers in the read / to-read folders, then refresh OpenAlex and the vault"),
                       ("watch", "watch the read / to-read folders and run update after every change (Ctrl+C to stop)")):
        command_parser = sub.add_parser(name, help=text)
        command_parser.add_argument("--db")
        command_parser.add_argument("--model", help=f"Claude model (default: {CLAUDE_DEFAULT_MODEL})")
        command_parser.add_argument("--no-analysis", action="store_true", help="free steps only, no analyst agent")
        command_parser.add_argument("--max-cost", type=float, help="ceiling in USD for one update (default 1.00)")
        command_parser.add_argument("--monthly-max", type=float, help="ceiling in USD per calendar month (default 3.00)")
        if name == "update":
            command_parser.add_argument("--dry-run", action="store_true", help="list what would be processed")
        else:
            command_parser.add_argument("--interval", type=float, default=30.0, help="seconds between checks")
            command_parser.add_argument("--log", help="append output to this file (for running hidden at log-in)")
    cite = sub.add_parser("link-citations", help="find which library papers cite each other (OpenAlex, free)")
    cite.add_argument("--db")
    link = sub.add_parser("link-openalex", help="match papers on OpenAlex and import their topics and keywords")
    link.add_argument("--db")
    link.add_argument("--force", action="store_true", help="look up papers already linked again")
    set_title = sub.add_parser("set-title", help="set a paper's title, first author and year by hand (local only)")
    set_title.add_argument("--db")
    set_title.add_argument("--paper", required=True, help="paper UUID")
    set_title.add_argument("--title", required=True)
    set_title.add_argument("--author", help="first author's surname")
    set_title.add_argument("--year", type=int)
    sync = sub.add_parser("sync-library", help="set reading status from the read / to-read folders (local only)")
    sync.add_argument("--db")
    sync.add_argument("--read", help="folder of papers already read (default: read_papers in settings)")
    sync.add_argument("--queued", help="folder of papers to read (default: queued_papers in settings)")
    sync.add_argument("--dry-run", action="store_true", help="report changes without saving them")
    status = sub.add_parser("set-status", help="set a paper's reading status by hand (local only)")
    status.add_argument("--db")
    status.add_argument("--paper", required=True, help="paper UUID or its first 6+ characters")
    status.add_argument("--status", required=True, choices=[s.value for s in ReadingStatus])
    relink = sub.add_parser("relink-pdf", help="attach an edited (e.g. annotated) PDF to its existing paper")
    relink.add_argument("pdf")
    relink.add_argument("--db")
    relink.add_argument("--paper", required=True, help="paper UUID or its first 6+ characters")
    rename = sub.add_parser("rename-pdfs", help="rename registered PDFs to 'Author Year - Title.pdf' (dry run unless --apply)")
    rename.add_argument("--db")
    rename.add_argument("--folder", required=True, help="only files inside this folder are renamed")
    rename.add_argument("--apply", action="store_true", help="actually rename; without it, only show the plan")
    rename.add_argument("--undo", action="store_true", help="restore the original names of earlier renames")
    export = sub.add_parser("export-obsidian", help="write papers and topics as notes into an Obsidian vault")
    export.add_argument("--db")
    export.add_argument("--vault", help="vault folder; notes go only into its 'Vaurien Atlas' subfolder")
    export.add_argument("--include-proposed", action="store_true",
                        help="also export unreviewed proposals, clearly marked")
    export.add_argument("--dry-run", action="store_true", help="report what would change without writing")
    export.add_argument("--graph-colors", action="store_true",
                        help="also colour the graph (read, to read, topics, suggested) in .obsidian/graph.json "
                             "and graph bookmarks; close Obsidian first")
    suggest = sub.add_parser("suggest", help="find papers to read next (OpenAlex, then the scout agent)")
    suggest.add_argument("--db")
    suggest.add_argument("--model", help=f"Claude model (default: {CLAUDE_DEFAULT_MODEL})")
    suggest.add_argument("--candidates-only", action="store_true",
                         help="only list the checked candidates from OpenAlex (free, nothing stored)")
    suggest.add_argument("--max-cost", type=float, help="ceiling in USD for the scout (default 0.08)")
    notion = sub.add_parser("export-notion", help="rewrite your Notion page with the library digest")
    notion.add_argument("--db")
    notion.add_argument("--force", action="store_true", help="push even if nothing changed")
    notion.add_argument("--print", action="store_true", help="only print the digest; send nothing")
    planner = sub.add_parser("plan-reading", help="order the to-read papers: which to read first, and why")
    planner.add_argument("--db")
    planner.add_argument("--model", help=f"Claude model (default: {CLAUDE_DEFAULT_MODEL})")
    planner.add_argument("--force", action="store_true", help="recompute even if nothing changed")
    window = sub.add_parser("prompts", help="open the window for your goal and notes (what the scout should know)")
    window.add_argument("--db")
    profile = sub.add_parser("profile-build", help="build your reader profile from the CV set in settings")
    profile.add_argument("--db")
    profile.add_argument("--model", help=f"Claude model (default: {CLAUDE_DEFAULT_MODEL})")
    profile.add_argument("--dry-run", action="store_true",
                         help="print the redacted CV text that would be sent, and send nothing")
    profile.add_argument("--force", action="store_true", help="rebuild even if the CV has not changed")
    trace = sub.add_parser("agent-trace", help="show what an agent did, turn by turn (local only)")
    trace.add_argument("--db")
    trace.add_argument("--run", required=True, help="agent run UUID, or the analysis run it produced or mapped")
    setup = sub.add_parser("init", help="first-time setup: folders, vault, settings file and database")
    setup.add_argument("--read", help="folder of papers you have read")
    setup.add_argument("--queued", help="folder of papers to read")
    setup.add_argument("--vault", help="your Obsidian vault folder")
    setup.add_argument("--db", default="data/atlas.sqlite3", help="database path (default data/atlas.sqlite3)")
    setup.add_argument("--goal", help="optional: what you want to do, for the reading scout")
    setup.add_argument("--force", action="store_true", help="replace an existing settings.local.toml")
    auto = sub.add_parser("autostart", help="Windows: start the watcher at log-in and add the prompts shortcut")
    choice = auto.add_mutually_exclusive_group(required=True)
    choice.add_argument("--install", action="store_true")
    choice.add_argument("--remove", action="store_true")
    sub.add_parser("status", help="check settings, API key, database, watcher and optional parts")
    sub.add_parser("mcp-install", help="let your own Claude (Code or Desktop) answer questions about the library")
    args = parser.parse_args(argv)
    if args.command in ("init", "autostart", "status", "mcp-install"):
        return _setup_command(args)
    # Paths not given on the command line come from settings.local.toml, if present.
    try:
        from vaurien_atlas.core.settings import load_settings
        settings = load_settings()
    except (OSError, ValueError) as exc:
        print(f"Settings error: {exc}", file=sys.stderr)
        return 2
    args.db = args.db or settings.get("database")
    if hasattr(args, "vault"):
        args.vault = args.vault or settings.get("export_vault")
        if not args.vault:
            print("No vault: pass --vault or set export_vault in settings.local.toml", file=sys.stderr)
            return 2
    if not args.db:
        print("No database: pass --db or set database in settings.local.toml", file=sys.stderr)
        return 2
    args.settings = settings
    try:
        with closing(open_database(args.db)) as connection:
            initialize_database(connection)
            if args.command == "process-pdf":
                from vaurien_atlas.integrations.claude_provider import create_anthropic
                from vaurien_atlas.app.pipeline import DEFAULT_MAX_COST_PER_PAPER_USD, process_pdf
                report = process_pdf(connection, args.pdf, status=ReadingStatus(args.status),
                                     model=args.model or CLAUDE_DEFAULT_MODEL, client_factory=create_anthropic,
                                     max_cost_usd=args.max_cost or DEFAULT_MAX_COST_PER_PAPER_USD,
                                     allow_partial=args.allow_partial, with_mapper=args.with_mapper)
                print(f"Paper: {report.paper_id}")
                for step in report.steps:
                    details = ", ".join(f"{k}={v}" for k, v in step.items() if k not in ("step", "status"))
                    print(f"  {step['step']}: {step['status']}" + (f" ({details})" if details else ""))
                print(f"Cost of this run: ${report.cost_usd:.6f}")
                print(f"Stopped at {report.stopped_at}: {report.reason}")
                if report.analysis_run_id:
                    print(f"Trace: agent-trace --db {args.db} --run {report.analysis_run_id}")
                if report.stopped_at == "review":
                    print(f"Next: review-list --db {args.db}, then review-decide for each proposal.")
                    return 0
                return 0 if report.stopped_at == "done" else 2
            if args.command == "extract-titles":
                from vaurien_atlas.integrations.claude_provider import create_client
                from vaurien_atlas.ingest.paper_metadata import extract_missing
                report = extract_missing(connection, create_client, model=args.model or CLAUDE_DEFAULT_MODEL,
                                         force=args.force)
                for entry in report:
                    detail = entry.get("name") or entry.get("reason")
                    cost = f" (${entry['cost_usd']:.6f})" if entry.get("cost_usd") is not None else ""
                    print(f"{entry['paper']}: {entry['status']}: {detail}{cost}")
                if not report:
                    print("Every paper with extracted text already has a title.")
                return 0
            if args.command in ("update", "watch"):
                from vaurien_atlas.app.updater import (DEFAULT_MONTHLY_MAX_USD, DEFAULT_UPDATE_MAX_USD, monthly_spend,
                                                   plan_update, run_update, watch)
                read, queued = args.settings.get("read_papers"), args.settings.get("queued_papers")
                if not read or not queued:
                    raise ValueError("set read_papers and queued_papers in settings.local.toml")
                if args.command == "update" and args.dry_run:
                    items = plan_update(connection, {"read": Path(read), "queued": Path(queued)})
                    for item in items:
                        if item["state"] != "done":
                            print(f"{item['state']}: {Path(item['path']).name}")
                    todo = sum(1 for i in items if i["state"] in ("new", "not_analyzed"))
                    print(f"{todo} to process, {sum(1 for i in items if i['state'] == 'done')} already done. "
                          f"Spent this month: ${monthly_spend(connection):.4f}.")
                    return 0
                from vaurien_atlas.integrations.claude_provider import create_anthropic

                def update_once():
                    report = run_update(connection, read_folder=read, queued_folder=queued,
                                        model=args.model or CLAUDE_DEFAULT_MODEL, client_factory=create_anthropic,
                                        analyze=not args.no_analysis,
                                        max_update_usd=args.max_cost or DEFAULT_UPDATE_MAX_USD,
                                        max_monthly_usd=args.monthly_max or DEFAULT_MONTHLY_MAX_USD,
                                        vault=args.settings.get("export_vault"),
                                        goals=args.settings.get("goals"))
                    for entry in report["processed"]:
                        outcome = (entry["reason"] if entry["stopped_at"] != "done"
                                   else "no analysis (paused or disabled)" if entry["reason"] == "analysis skipped on request"
                                   else "ok")
                        print(f"  {Path(entry['path']).name}: {outcome} (${entry['cost_usd']:.4f})"
                              + (f" — {entry['topics']}" if entry["topics"] else ""))
                    for entry in report["skipped"]:
                        print(f"  skipped {Path(entry['path']).name}: {entry['reason']}")
                    print(f"Update done: {len(report['processed'])} processed, cost ${report['cost_usd']:.4f}"
                          + (f"; vault {report['vault']}" if "vault" in report else ""))
                    _sync_notion(connection, args)
                    return report

                if args.command == "update":
                    update_once()
                    return 0
                if args.log:
                    # Started hidden (pythonw) there is no console: send all output to a log file.
                    redirect_output_to_log(Path(args.log))

                def timed_update():
                    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] update")
                    try:
                        return update_once()
                    except Exception as exc:  # noqa: BLE001 - keep watching; the next change retries
                        # Discard any half-written change, so the next update starts clean.
                        connection.rollback()
                        print(f"Update failed: {_describe_failure(exc)}")
                print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] watching {read} and {queued} "
                      f"every {args.interval:g}s. Press Ctrl+C to stop.")
                prompter = RefreshPrompter(connection, args, update_vault=lambda: _export_after_suggest(
                    connection, args))
                try:
                    watch(timed_update, [Path(read), Path(queued)], interval=args.interval, tick=prompter.tick)
                except KeyboardInterrupt:
                    print("Stopped watching.")
                return 0
            if args.command == "link-citations":
                from vaurien_atlas.integrations.citations import update_citations
                from vaurien_atlas.ingest.paper_metadata import display_name, get_metadata
                report = update_citations(connection)
                name = lambda p: display_name(get_metadata(connection, p)) or p[:8]
                for citing, cited in connection.execute("SELECT citing_paper_id, cited_paper_id FROM paper_citations"):
                    print(f"  {name(citing)}  ->  {name(cited)}")
                print(f"{report['citations']} citations between library papers "
                      f"({report['fetched']} reference lists fetched, {report['failed']} failed).")
                return 0
            if args.command == "link-openalex":
                from vaurien_atlas.integrations.openalex import link_all
                from vaurien_atlas.ingest.paper_metadata import display_name, get_metadata
                report = link_all(connection, force=args.force)
                for entry in report:
                    name = display_name(get_metadata(connection, entry["paper"])) or entry["paper"]
                    if entry["status"] == "linked":
                        print(f"linked ({entry['matched_by']}): {name} -> {entry['work']}\n"
                              f"    topics: {'; '.join(entry['topics'])}")
                    else:
                        print(f"{entry['status']}: {name} ({entry['reason']})")
                if not report:
                    print("Every paper is already linked to OpenAlex.")
                return 0
            if args.command == "set-title":
                from vaurien_atlas.ingest.library import resolve_id
                from vaurien_atlas.ingest.paper_metadata import save_metadata
                paper_id = resolve_id(connection, "papers", args.paper)
                save_metadata(connection, paper_id, title=args.title, first_author=args.author, year=args.year,
                              source="manual")
                print(f"{paper_id}: title saved (manual; extraction will not overwrite it).")
                return 0
            if args.command == "sync-library":
                from vaurien_atlas.ingest.library import sync_library
                read = args.read or args.settings.get("read_papers")
                queued = args.queued or args.settings.get("queued_papers")
                if not read or not queued:
                    raise ValueError("give --read and --queued, or set read_papers and queued_papers in settings")
                entries = sync_library(connection, read_folder=read, queued_folder=queued, dry_run=args.dry_run)
                from vaurien_atlas.ingest.paper_metadata import display_name, get_metadata
                for entry in entries:
                    label = Path(entry.path).name if entry.status != "updated" else (
                        display_name(get_metadata(connection, entry.paper_id)) or entry.paper_id)
                    print(f"{entry.status}: {label}" + (f" ({entry.detail})" if entry.detail else ""))
                if not entries:
                    print("Library already in sync.")
                if args.dry_run:
                    print("Dry run: nothing was saved.")
                return 0
            if args.command == "set-status":
                from vaurien_atlas.ingest.library import resolve_id, set_status
                paper_id = resolve_id(connection, "papers", args.paper)
                previous = set_status(connection, paper_id, ReadingStatus(args.status))
                print(f"{paper_id}: {previous} -> {args.status}")
                return 0
            if args.command == "relink-pdf":
                from vaurien_atlas.ingest.library import relink_pdf, resolve_id
                paper_id = resolve_id(connection, "papers", args.paper)
                relink_pdf(connection, args.pdf, paper_id)
                print(f"{Path(args.pdf).name} is now registered to paper {paper_id}.")
                return 0
            if args.command == "rename-pdfs":
                from vaurien_atlas.ingest.pdf_files import apply_renames, plan_renames, undo_renames
                if args.undo:
                    plans = undo_renames(connection, apply=args.apply)
                else:
                    plans = plan_renames(connection, args.folder)
                    if args.apply:
                        apply_renames(connection, plans)
                verb = "Renamed" if args.apply else "Would rename"
                for plan in plans:
                    if plan.action == "rename":
                        print(f"{verb}: {Path(plan.old_path).name}\n    -> {Path(plan.new_path).name}")
                    else:
                        print(f"Skipped: {Path(plan.old_path).name} ({plan.reason})")
                if not plans:
                    print("Nothing to rename.")
                elif not args.apply:
                    print("Dry run: no file was changed. Add --apply to rename.")
                return 0
            if args.command == "export-obsidian":
                from vaurien_atlas.outputs.obsidian_export import export_vault
                report = export_vault(connection, args.vault, include_proposed=args.include_proposed,
                                      dry_run=args.dry_run, goals=args.settings.get("goals"))
                prefix = "Would" if report.dry_run else "Did"
                print(f"{prefix} create {len(report.created)}, update {len(report.updated)}, remove "
                      f"{len(report.removed)}; unchanged {len(report.unchanged)}.")
                for label, items in (("Created", report.created), ("Updated", report.updated),
                                     ("Removed", report.removed),
                                     ("Kept (edited since last export, no longer generated)", report.kept_orphans),
                                     ("Kept (rearranged by you; delete it to regenerate)", report.kept_edited),
                                     ("Skipped (not created by Vaurien Atlas, or markers removed)", report.conflicts)):
                    for item in items:
                        print(f"  {label}: {item}")
                if args.graph_colors and not args.dry_run:
                    from vaurien_atlas.outputs.obsidian_export import apply_graph_colors
                    changed = apply_graph_colors(args.vault)
                    print("Graph colours " + ("added (backup: .obsidian/graph.json.vaurien-backup)."
                                              if changed else "already set."))
                return 0
            if args.command == "suggest":
                return _suggest(connection, args)
            if args.command == "export-notion":
                if args.print:
                    from vaurien_atlas.outputs.notion_digest import build_digest
                    sys.stdout.reconfigure(encoding="utf-8")
                    print(build_digest(connection, args.settings.get("goals")))
                    return 0
                result = _sync_notion(connection, args, force=args.force)
                return 0 if result in ("updated", "unchanged") else 2
            if args.command == "plan-reading":
                from vaurien_atlas.ingest.paper_metadata import display_name, get_metadata
                plan = _plan(connection, args, force=args.force)
                for step in plan.get("plan", []):
                    name = display_name(get_metadata(connection, step["paper_id"])) or step["paper_id"][:8]
                    print(f"{step['position']}. {name}")
                    if step["reason"]:
                        print(f"   {step['reason']}")
                    for fact in step["facts"]:
                        print(f"   - {fact}")
                cost = plan.get("cost_usd")
                print(f"Plan {plan['status']}" + (f"; cost ${cost:.4f}" if cost and plan["status"] == "planned" else "") + ".")
                _export_after_suggest(connection, args)
                return 0
            if args.command == "prompts":
                from vaurien_atlas.reader.prompts_window import open_window
                open_window(connection, fallback_goal=args.settings.get("goals"))
                return 0
            if args.command == "profile-build":
                return _profile_build(connection, args)
            if args.command == "agent-trace":
                from vaurien_atlas.agents.tracing import format_trace, load_trace
                found = load_trace(connection, args.run)
                if found is None:
                    raise ValueError("no agent run found for that ID")
                print(format_trace(found))
                return 0
            if args.command == "analysis-stats":
                from vaurien_atlas.agents.metrics import summarize_runs
                print(json.dumps(summarize_runs(connection), ensure_ascii=False, indent=2))
                return 0
            if args.command == "evidence-list":
                from vaurien_atlas.review.evidence_review import list_evidence
                print(json.dumps(list_evidence(connection, UUID(args.run), args.extractor_version),
                                 ensure_ascii=False, indent=2))
                return 0
            if args.command == "analysis-show":
                from vaurien_atlas.review.evidence_review import show_analysis
                print(json.dumps(show_analysis(connection, UUID(args.run), args.extractor_version),
                                 ensure_ascii=False, indent=2))
                return 0
            if args.command == "page-show":
                from vaurien_atlas.review.evidence_review import show_page
                print(show_page(connection, UUID(args.run), args.extractor_version, args.page))
                return 0
            if args.command == "evidence-revise":
                from vaurien_atlas.review.evidence_review import revise_matched_evidence
                revise_matched_evidence(connection, UUID(args.run), args.extractor_version, section=args.section,
                                        claim_index=args.claim, evidence_index=args.evidence, action=args.action,
                                        page=args.page, quote=args.quote)
                print("Source-matched evidence review saved locally.")
                return 0
            if args.command == "evidence-decide":
                from vaurien_atlas.review.evidence_review import decide_evidence
                decide_evidence(connection, UUID(args.run), args.extractor_version, section=args.section,
                                claim_index=args.claim, evidence_index=args.evidence, action=args.action,
                                page=args.page, quote=args.quote)
                print("Evidence review saved locally.")
                return 0
            if args.command == "review-list":
                from dataclasses import asdict
                from vaurien_atlas.review.review import format_proposals, list_proposals
                if not args.json:
                    print(format_proposals(connection))
                    return 0
                proposals = list_proposals(connection)
                print(json.dumps({name: [asdict(item) for item in items] for name, items in proposals.items()},
                                 ensure_ascii=False, indent=2, default=str))
                return 0
            if args.command == "review-decide":
                from vaurien_atlas.core.knowledge import ReviewStatus
                from vaurien_atlas.review.review import decide, decide_many, reject_all_proposed
                if args.reject_all_proposed:
                    if args.kind or args.id or args.decision or args.accept or args.reject:
                        raise ValueError("--reject-all-proposed cannot be combined with other decisions")
                    topics, links = reject_all_proposed(connection)
                    print(f"Archived {topics} proposed topics and {links} proposed links as rejected.")
                    return 0
                if args.kind or args.id or args.decision:
                    if not (args.kind and args.id and args.decision) or args.accept or args.reject:
                        raise ValueError("a single decision needs --kind, --id and --decision, and nothing else")
                    decide(connection, args.kind, UUID(args.id), ReviewStatus(args.decision))
                    print(f"{args.kind} {args.id}: {args.decision}")
                    return 0
                split = lambda text: [part.strip() for part in text.split(",") if part.strip()]
                if not args.accept and not args.reject:
                    raise ValueError("give --accept and/or --reject with IDs from review-list")
                for line in decide_many(connection, accept=split(args.accept), reject=split(args.reject),
                                        with_links=args.with_links):
                    print(line)
                return 0
            if args.command == "map-topics":
                from vaurien_atlas.integrations.claude_provider import create_anthropic
                from vaurien_atlas.agents.mapper.mapper_agent import DEFAULT_MAX_COST_USD, run_mapper_agent
                run_id = UUID(args.run)
                if args.max_cost is not None and args.max_cost <= 0:
                    raise ValueError("--max-cost must be positive")
                try:
                    summary, _ = run_mapper_agent(create_anthropic(), connection, analysis_run_id=run_id,
                        extractor_version=args.extractor_version, model=_resolve_model(args),
                        allow_partial=args.allow_partial, max_cost_usd=args.max_cost or DEFAULT_MAX_COST_USD)
                except Exception as exc:
                    print(f"Mapper agent failed ({_describe_failure(exc)}); no proposals were staged. "
                          f"See agent-trace --run {run_id}.", file=sys.stderr)
                    return 2
                cost = summary["cost_usd"]
                print(f"Staged {summary['new_topics']} new topics and {summary['links']} links for review "
                      f"({summary['reused_topics']} reuse existing topics); {summary['turns']} turns, "
                      f"estimated cost {'unknown' if cost is None else f'${cost:.6f}'}. "
                      f"Trace: agent-trace --run {summary['agent_run']}")
                return 0
            if args.command == "analyze-pdf":
                # Only analyze a path that was already registered in this database.
                from vaurien_atlas.agents.analyst.analysis_workflow import run_analysis
                path = os.path.normcase(str(Path(args.pdf).resolve(strict=True)))
                row = connection.execute("""SELECT i.sha256, f.paper_id FROM imported_paths i
                    JOIN file_fingerprints f ON f.sha256=i.sha256 WHERE i.path=?""", (path,)).fetchone()
                if row is None:
                    raise ValueError("PDF has not been imported; run import-pdf first")
                try:
                    extraction = extract_pdf(connection, path, row[0])
                except ExtractionError as exc:
                    print(f"Extraction failed: {exc}", file=sys.stderr)
                    return 2
                # The model must be told what text-only extraction can miss.
                from vaurien_atlas.app.pipeline import extraction_limitations
                limitations = extraction_limitations(extraction)
                model = _resolve_model(args)
                if args.max_cost is not None and args.max_cost <= 0:
                    raise ValueError("--max-cost must be positive")
                from vaurien_atlas.integrations.claude_provider import create_anthropic as factory
                try:
                    # The client factory runs only on a cache miss, so a cache hit needs no credentials.
                    run_id, result, cached = run_analysis(connection, factory,
                        paper_id=UUID(row[1]), fingerprint=row[0], pages=extraction.pages,
                        extractor_version=extraction.extractor_version, model=model, scope="full_text",
                        extraction_limitations=limitations, retry_partial=args.retry_partial,
                        max_cost_usd=args.max_cost, fresh=args.fresh)
                except Exception as exc:
                    print(f"Analysis failed ({_describe_failure(exc)}); see analysis-stats for the run status.", file=sys.stderr)
                    return 2
                from vaurien_atlas.integrations.pricing import estimate_cost
                print(f"Run: {run_id} ({'cached' if cached else 'new'})")
                print(f"Extractor version: {extraction.extractor_version}")
                usage = result.get("usage") or {}
                cost = estimate_cost(result.get("served_model") or model, usage)
                print(f"Tokens: input {usage.get('input_tokens')}, output {usage.get('output_tokens')}; "
                      f"estimated cost: {'unknown' if cost is None else f'${cost:.6f}'}")
                if "agent" in result:
                    agent = result["agent"]
                    print(f"Agent: {agent['status']} after {agent['turns']} turns; tool calls {agent['tool_calls']}; "
                          f"submissions {agent['submissions']} ({agent['rejected_submissions']} rejected). "
                          f"Trace: agent-trace --run {run_id}")
                if result.get("analysis_status") == "partial":
                    print("Partial analysis: some claims have unverified quotations; review unverified_claims.")
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0
            # Import first; if extraction fails, the paper registration remains.
            result = import_pdf(connection, args.pdf, ReadingStatus(args.status))
            print(f"Paper: {result.paper_id} ({'duplicate' if result.is_duplicate else 'new'})")
            print(f"SHA-256: {result.sha256}")
            try:
                extraction = extract_pdf(connection, result.path, result.sha256)
            except ExtractionError as exc:
                print(f"Extraction failed; paper registration retained: {exc}", file=sys.stderr)
                return 2
            print(f"Pages: {len(extraction.pages)} ({'cached' if extraction.cached else 'extracted'})")
            if extraction.empty_pages:
                print("Warning: no text extracted on pages " + ", ".join(map(str, extraction.empty_pages)))
            sparse = [str(i) for i, text in enumerate(extraction.pages, 1) if 0 < len(text.strip()) < 50]
            if sparse:
                print("Warning: little text extracted on pages " + ", ".join(sparse) + "; inspect manually")
            return 0
    except (OSError, ValueError, sqlite3.Error) as exc:
        # Shared by every command, so the message does not assume an import.
        print(f"{args.command} failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    # Convert the returned status to a shell exit code when run as a module.
    raise SystemExit(main())
