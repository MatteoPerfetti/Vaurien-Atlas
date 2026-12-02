"""The reading scout: an agent that chooses what to read next, from every source, with checked reasons.

Inputs to one refresh:
- the reader: the goal and notes from the prompts window (`prompts.py`), and
  the CV profile (`profile.py`);
- the library: each paper's name, reading status, topics and research question;
- candidates from three searches (see `suggestions.py`): works tied to the
  library by citations (OpenAlex), works Undermind finds for the reader's
  themes (`undermind.py`), and works the scout finds itself with the
  `search_works` tool while it works;
- what was suggested before.

The scout can only finish through `submit_suggestions`, which checks every
claim it makes:
- `from_papers` must name library papers really tied to the work by citations;
- a work without such a tie (found by theme) needs `profile_basis`: a passage
  copied from the goal, a note or the CV profile;
- `abstract_quote` must be copied from the work's abstract;
- the kind must fit: "deepen" starts from a paper already read, "prepare" from
  one still to read, "fill_gap" needs a profile basis, "explore" needs a goal
  or note basis.
A rejected list comes back with every problem, so the agent can fix it within
its turn and cost limits. Each stored suggestion records which searches found
it and what motivated it, so the vault can show "found by OpenAlex citations
and Undermind, for your note of 3 December". Uses the Anthropic API via
`agent_loop.run_agent`; Undermind runs through Claude Code (see undermind.py).
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from importlib.resources import files
from typing import Any, Callable
from uuid import uuid4

from vaurien_atlas.agents.agent_loop import run_agent
from vaurien_atlas.agents.analyst.agent_tools import ToolResult, _error
from vaurien_atlas.agents.analyst.analyst import _find_on_page
from vaurien_atlas.agents.analyst.analyst_agent import AgentRunError
from vaurien_atlas.integrations.openalex import Getter, http_get
from vaurien_atlas.ingest.paper_metadata import display_name, get_metadata
from vaurien_atlas.agents.profile import latest_profile, profile_lines
from vaurien_atlas.reader.prompts import interest_lines, search_themes
from vaurien_atlas.agents.scout.suggestions import confirm_on_openalex, find_candidates, ratings, search_works, themed_candidates

# v3 adds the reader's ratings; v2 stays in instructions/ so old refreshes can be replayed with it.
SCOUT_VERSION = "scout_agent_v3"
KINDS = ("deepen", "prepare", "fill_gap", "explore")
MAX_SUGGESTIONS = 10
MIN_SUGGESTIONS = 5
ACTIVE_DAYS = 30
LIBRARY_CANDIDATES = 30
MAX_SEARCHES = 4
DEFAULT_MAX_TURNS = 10
DEFAULT_MAX_COST_USD = 0.10
SHORT_ID = 8
SOURCE_LABELS = {"library": "OpenAlex citations around your library", "search": "the scout's OpenAlex search",
                 "undermind": "Undermind"}


def _schema(properties: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": properties, "required": required or list(properties),
            "additionalProperties": False}


def _brief(candidate: dict) -> dict:
    """What the scout sees of a candidate (also what search_works returns)."""
    keys = ("work_id", "title", "first_author", "year", "type", "venue", "cited_by_count", "percentile",
            "topics", "cited_by_library", "cites_library", "found_by", "abstract")
    return {k: candidate.get(k) for k in keys}


class ScoutTools:
    """search_works to look further, submit_suggestions to finish; results written for the model."""

    reminder = ("You have not submitted accepted suggestions yet. Call submit_suggestions; it is the only "
                "way to finish.")

    def __init__(self, candidates: list[dict], library: dict[str, dict], profile_text: list[str], *,
                 search: Callable[[str], list[dict]] | None = None):
        self.candidates = {c["work_id"]: c for c in candidates}
        self.library = library          # short id -> {"status": "read"|"to read", ...}
        self.lines = profile_text
        self.profile_text = "\n".join(profile_text)
        self.search = search
        self.searches = 0
        self.search_log: dict[str, list[dict]] = {}  # query -> results, frozen for replays
        self.accepted: list[dict] | None = None
        self.rejected = 0

    @property
    def finished(self) -> bool:
        return self.accepted is not None

    def definitions(self) -> list[dict[str, Any]]:
        item = _schema({
            "work_id": {"type": "string", "description": "candidate ID, e.g. W2120034667"},
            "kind": {"type": "string", "enum": list(KINDS)},
            "from_papers": {"type": "array", "items": {"type": "string"},
                            "description": "library paper IDs tied to this work (8 characters); [] if none"},
            "reason": {"type": "string", "description": "why read it next, 1-2 sentences, specific"},
            "abstract_quote": {"type": "string", "description": "passage copied exactly from the abstract"},
            "profile_basis": {"type": "string",
                              "description": "passage copied from a goal, note or profile line, or empty string"}})
        tools = [{"name": "submit_suggestions",
                  "description": ("Submit the final reading suggestions. Every check must pass; if one fails, the "
                                  "whole list is returned with each problem so you can fix it and resubmit."),
                  "input_schema": _schema({"suggestions": {"type": "array", "items": item}}),
                  "strict": True}]
        if self.search:
            tools.insert(0, {
                "name": "search_works",
                "description": (f"Search OpenAlex for papers on a theme from the reader's goal or notes that the "
                                f"candidates do not cover yet. Returns quality-checked works, which become "
                                f"candidates. Use short topical queries (3-8 words); at most {MAX_SEARCHES} searches."),
                "input_schema": _schema({"query": {"type": "string"}}), "strict": True})
        return tools

    def run(self, name: str, tool_input: Any) -> ToolResult:
        if not isinstance(tool_input, dict):
            return _error("tool input must be a JSON object")
        if name == "search_works" and self.search:
            return self._search(tool_input)
        if name != "submit_suggestions":
            return _error(f"unknown tool {str(name)[:40]!r}")
        if not isinstance(tool_input.get("suggestions"), list):
            return _error("expected {\"suggestions\": [...]}")
        items = tool_input["suggestions"]
        problems = self.check(items)
        if problems:
            self.rejected += 1
            return ToolResult({"status": "rejected", "problems": problems[:20]})
        self.accepted = [self._clean(item) for item in items]
        return ToolResult({"status": "accepted", "count": len(items)})

    def _search(self, tool_input: dict) -> ToolResult:
        query = " ".join(str(tool_input.get("query") or "").split())
        if not 3 <= len(query) <= 200:
            return _error("query must be 3-200 characters")
        if self.searches >= MAX_SEARCHES:
            return _error(f"search limit reached ({MAX_SEARCHES}); choose among the candidates you have")
        self.searches += 1
        found = []
        results = self.search(query)
        self.search_log[query] = results
        for candidate in results:
            known = self.candidates.get(candidate["work_id"])
            if known:
                known["found_by"] = sorted(set(known["found_by"]) | {"search"})
            else:
                self.candidates[candidate["work_id"]] = candidate
            found.append(_brief(self.candidates[candidate["work_id"]]))
        return ToolResult({"status": "ok", "query": query, "results": found[:10]})

    def basis_kind(self, basis: str) -> str | None:
        """Which kind of line a quoted basis comes from: goal, note or CV profile."""
        for line in self.lines:
            if _find_on_page(basis, line):
                return "goal" if line.startswith("Goal:") else "note" if line.startswith("Note") else "profile"
        return None

    def check(self, items: list) -> list[str]:
        """Every problem with a submission, phrased so the model can fix it."""
        problems = []
        wanted = min(MIN_SUGGESTIONS, len(self.candidates))
        if not wanted <= len(items) <= MAX_SUGGESTIONS:
            problems.append(f"submit between {wanted} and {MAX_SUGGESTIONS} suggestions (got {len(items)})")
        seen = set()
        for index, item in enumerate(items):
            where = f"suggestion {index + 1}"
            if not isinstance(item, dict):
                problems.append(f"{where}: must be an object")
                continue
            candidate = self.candidates.get(item.get("work_id"))
            if candidate is None:
                problems.append(f"{where}: work_id {str(item.get('work_id'))[:20]!r} is not a candidate")
                continue
            where = f"{where} ({candidate['work_id']})"
            if candidate["work_id"] in seen:
                problems.append(f"{where}: suggested twice")
            seen.add(candidate["work_id"])
            ties = {p[:SHORT_ID] for p in candidate["cited_by_library"] + candidate["cites_library"]}
            from_papers = item.get("from_papers") or []
            unknown = [p for p in from_papers if p not in self.library]
            basis = (item.get("profile_basis") or "").strip()
            kind_of_basis = self.basis_kind(basis) if basis else None
            if unknown:
                problems.append(f"{where}: unknown library IDs in from_papers: {unknown[:3]}")
            elif from_papers and not ties & set(from_papers):
                problems.append(f"{where}: none of from_papers is tied to this work by citations"
                                + (f"; its tied papers are {sorted(ties)}" if ties else
                                   "; it has no tie, so leave from_papers empty and give a profile_basis"))
            if not from_papers and not basis:
                problems.append(f"{where}: give tied from_papers, or a profile_basis quoting the goal, a note "
                                "or the profile")
            if basis and kind_of_basis is None:
                problems.append(f"{where}: profile_basis must be copied exactly from one goal, note or profile line")
            kind = item.get("kind")
            statuses = {self.library[p]["status"] for p in from_papers if p in self.library}
            if kind == "deepen" and "read" not in statuses:
                problems.append(f"{where}: 'deepen' needs a from_paper the reader has read")
            if kind == "prepare" and "to read" not in statuses:
                problems.append(f"{where}: 'prepare' needs a from_paper still to read")
            if kind == "fill_gap" and not basis:
                problems.append(f"{where}: 'fill_gap' needs a profile_basis")
            if kind == "explore" and kind_of_basis not in ("goal", "note"):
                problems.append(f"{where}: 'explore' needs a profile_basis quoting the goal or a note")
            quote = item.get("abstract_quote") or ""
            if not 20 <= len(quote) <= 300 or not _find_on_page(quote, candidate["abstract"]):
                problems.append(f"{where}: abstract_quote must be 20-300 characters copied exactly from its abstract")
            reason = item.get("reason") or ""
            if not 30 <= len(reason) <= 500:
                problems.append(f"{where}: reason must be 30-500 characters")
        return problems

    def _clean(self, item: dict) -> dict:
        candidate = self.candidates[item["work_id"]]
        basis = (item.get("profile_basis") or "").strip() or None
        return {"work_id": item["work_id"], "kind": item["kind"], "from_papers": item["from_papers"],
                "reason": " ".join(item["reason"].split()),
                "abstract_quote": _find_on_page(item["abstract_quote"], candidate["abstract"]),
                "profile_basis": basis, "basis_kind": self.basis_kind(basis) if basis else None}


def library_overview(connection: sqlite3.Connection) -> dict[str, dict]:
    """Short ID -> name, reading status, topics and research question of each library paper."""
    from vaurien_atlas.core.paper import reading_group
    from vaurien_atlas.review.library_view import first_claim, latest_analysis
    overview = {}
    for paper_id, status in connection.execute("""SELECT id, reading_status FROM papers p
            WHERE EXISTS (SELECT 1 FROM paper_sources s WHERE s.paper_id = p.id) ORDER BY id"""):
        topics = [row[0] for row in connection.execute("""SELECT t.name FROM relationships r JOIN topics t
            ON t.id = r.target WHERE r.paper_source = ? AND r.review_status = 'accepted' ORDER BY t.name""",
            (paper_id,))]
        analysis = latest_analysis(connection, paper_id)
        overview[paper_id[:SHORT_ID]] = {
            "paper_id": paper_id, "name": display_name(get_metadata(connection, paper_id)) or paper_id[:SHORT_ID],
            "status": "read" if reading_group(status) == "read" else "to read", "topics": topics,
            "question": first_claim(analysis, "research_question")}
    return overview


def previous_suggestions(connection: sqlite3.Connection) -> list[dict]:
    """Earlier suggestions with the reader's rating, if any (useful, not_useful, known)."""
    verdicts = ratings(connection)
    return [{"work_id": w, "title": t, "times": n, "last": last, **({"rating": verdicts[w]} if w in verdicts else {})}
            for w, t, n, last in connection.execute(
                """SELECT work_id, MAX(title), COUNT(*), MAX(suggested_at) FROM suggestions GROUP BY work_id
                   ORDER BY MAX(suggested_at) DESC LIMIT 60""")]


def excluded_works(connection: sqlite3.Connection) -> set[str]:
    """Works the reader already knows or does not want: never offered again."""
    return {work for work, verdict in ratings(connection).items() if verdict in ("known", "not_useful")}


def instructions() -> str:
    return files("vaurien_atlas").joinpath(f"instructions/{SCOUT_VERSION}.txt").read_text(encoding="utf-8")


def gather_undermind(connection: sqlite3.Connection, themes: list[str], get: Getter, now: datetime,
                     undermind: Callable[[list[str]], dict]) -> tuple[list[dict], str]:
    """Undermind's works for the reader's themes, confirmed on OpenAlex; returns (candidates, status)."""
    from vaurien_atlas.integrations.undermind import UndermindError
    if not themes:
        return [], "no themes"
    try:
        answer = undermind(themes)
    except UndermindError as exc:
        return [], f"skipped: {exc}"
    confirmed = confirm_on_openalex(answer["results"], get)
    candidates = themed_candidates(connection, [work for _, work in confirmed], "undermind", now)
    themes_by_work = {work["id"].rsplit("/", 1)[-1]: result.get("theme") for result, work in confirmed}
    for candidate in candidates:
        number = themes_by_work.get(candidate["work_id"])
        candidate["theme"] = themes[number - 1] if number else None
    return candidates, (f"{len(answer['results'])} found, {len(confirmed)} confirmed on OpenAlex, "
                        f"{len(candidates)} passed the checks")


def merge(*groups: list[dict]) -> list[dict]:
    """One entry per work; a work found by several searches keeps all their names."""
    merged: dict[str, dict] = {}
    for group in groups:
        for candidate in group:
            known = merged.get(candidate["work_id"])
            if known:
                known["found_by"] = sorted(set(known["found_by"]) | set(candidate["found_by"]))
                known.setdefault("theme", candidate.get("theme"))
            else:
                merged[candidate["work_id"]] = dict(candidate)
    return list(merged.values())


def run_scout(connection: sqlite3.Connection, client: Any, *, model: str, goals: str | None = None,
              get: Getter = http_get, now: datetime | None = None, max_turns: int = DEFAULT_MAX_TURNS,
              max_cost_usd: float = DEFAULT_MAX_COST_USD,
              undermind: Callable[[list[str]], dict] | None = None, log: Callable[[str], None] = lambda m: None,
              ) -> dict[str, Any]:
    """One refresh: gather candidates from every source, let the scout choose, store the accepted ones.

    `goals` is the goal from settings, used only until one is saved in the prompts window.
    `undermind` runs the Undermind search (undermind.search by default; tests pass a fake).
    """
    from vaurien_atlas.agents.tracing import AgentTracer
    from vaurien_atlas.integrations.undermind import search as undermind_search
    now = now or datetime.now(timezone.utc)
    found = find_candidates(connection, get, now=now, limit=LIBRARY_CANDIDATES)
    lines = interest_lines(connection, goals)
    profile = latest_profile(connection)
    lines += profile_lines(profile["profile"] if profile else None, None)
    from_undermind, undermind_status = gather_undermind(connection, search_themes(connection, goals), get, now,
                                                        undermind or undermind_search)
    log(f"Undermind: {undermind_status}")
    excluded = excluded_works(connection)
    candidates = [c for c in merge(found["candidates"], from_undermind) if c["work_id"] not in excluded]
    candidates = [{**c, "cited_by_library": [p[:SHORT_ID] for p in c["cited_by_library"]],
                   "cites_library": [p[:SHORT_ID] for p in c["cites_library"]]} for c in candidates]
    run_id = str(uuid4())
    with connection:
        connection.execute("""INSERT INTO suggestion_runs (id, source, started_at, status, considered, candidates)
            VALUES (?, 'openalex', ?, 'running', ?, ?)""", (run_id, now.isoformat(), found["considered"],
                                                            len(candidates)))
    library = library_overview(connection)

    def searcher(query: str) -> list[dict]:
        works = search_works(query, get, now)
        return [{**c, "cited_by_library": [], "cites_library": []}
                for c in themed_candidates(connection, works, "search", now) if c["work_id"] not in excluded]
    tools = ScoutTools(candidates, library, lines, search=searcher if lines else None)
    if not candidates and not lines:
        _finish_run(connection, run_id, "completed", None, None)
        return {"run": run_id, "suggestions": 0, "candidates": 0, "cost_usd": 0.0, "undermind": undermind_status}
    payload = {"today": now.date().isoformat(), "reader": lines or None,
               "library": [{"id": short, **{k: v for k, v in info.items() if k != "paper_id"}}
                           for short, info in library.items()],
               "previous_suggestions": previous_suggestions(connection),
               "candidates": [{**_brief(c), **({"theme": c["theme"]} if c.get("theme") else {})}
                              for c in candidates]}
    tracer = AgentTracer(connection, kind="scout", model=model, instruction_version=SCOUT_VERSION)
    try:
        outcome = run_agent(client, model=model, system=instructions(),
                            user_content=json.dumps(payload, ensure_ascii=False, sort_keys=True), tools=tools,
                            max_turns=max_turns, max_cost_usd=max_cost_usd, max_tokens=16_000,
                            on_step=tracer.on_step)
    except Exception as exc:
        tracer.fail(exc)
        _snapshot(connection, run_id, payload, tools)
        _finish_run(connection, run_id, "failed", tracer.run_id, type(exc).__name__)
        raise
    _snapshot(connection, run_id, payload, tools)
    tracer.finish(outcome)
    if not tools.finished:
        _finish_run(connection, run_id, "failed", tracer.run_id, f"no accepted submission ({outcome.status})")
        raise AgentRunError(f"scout ended without accepted suggestions (status={outcome.status})", outcome)
    store(connection, run_id, tools.accepted, tools.candidates, library, now)
    _finish_run(connection, run_id, "completed", tracer.run_id, None)
    sources = sorted({s for item in tools.accepted for s in tools.candidates[item["work_id"]]["found_by"]})
    return {"run": run_id, "suggestions": len(tools.accepted), "candidates": len(tools.candidates),
            "considered": found["considered"], "searches": tools.searches, "undermind": undermind_status,
            "sources_used": sources, "rejected_submissions": tools.rejected,
            "turns": outcome.turns, "cost_usd": outcome.cost_usd}


def store(connection: sqlite3.Connection, run_id: str, accepted: list[dict], candidates: dict[str, dict],
          library: dict[str, dict], now: datetime) -> None:
    """Save accepted suggestions with their sources and motivation; they stay on the map for ACTIVE_DAYS."""
    expires = (now + timedelta(days=ACTIVE_DAYS)).isoformat()
    with connection:
        for item in accepted:
            c = candidates[item["work_id"]]
            from_papers = [library[p]["paper_id"] for p in item["from_papers"]]
            ties = {"cited_by_library": [library[p]["paper_id"] for p in c["cited_by_library"] if p in library],
                    "cites_library": [library[p]["paper_id"] for p in c["cites_library"] if p in library]}
            connection.execute("""INSERT INTO suggestions (run_id, work_id, title, first_author, year, doi, oa_url,
                venue, kind, reason, abstract_quote, profile_basis, from_papers_json, ties_json, score,
                suggested_at, expires_at, sources_json, basis_kind)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (run_id, c["work_id"], c["title"], c["first_author"], c["year"], c["doi"], c["oa_url"], c["venue"],
                 item["kind"], item["reason"], item["abstract_quote"], item["profile_basis"],
                 json.dumps(from_papers), json.dumps(ties), c["score"], now.isoformat(), expires,
                 json.dumps(sorted(c["found_by"])), item["basis_kind"]))


def _snapshot(connection: sqlite3.Connection, run_id: str, payload: dict, tools: ScoutTools) -> None:
    """Freeze what the scout received, and what its searches returned, so this refresh can be replayed."""
    frozen = {"version": SCOUT_VERSION, "payload": payload, "reader_lines": tools.lines,
              "candidates": list(tools.candidates.values()), "searches": tools.search_log,
              "library": tools.library}
    with connection:
        connection.execute("UPDATE suggestion_runs SET input_json=? WHERE id=?",
                           (json.dumps(frozen, ensure_ascii=False, sort_keys=True), run_id))


def _finish_run(connection: sqlite3.Connection, run_id: str, status: str, agent_run: str | None,
                error: str | None) -> None:
    with connection:
        connection.execute("""UPDATE suggestion_runs SET status=?, finished_at=?, agent_run_id=?, error=?
            WHERE id=?""", (status, datetime.now(timezone.utc).isoformat(), agent_run, error, run_id))
