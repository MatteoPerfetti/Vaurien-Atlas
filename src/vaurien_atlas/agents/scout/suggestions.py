"""Find papers worth reading next (free, deterministic): the candidates the scout chooses from.

Candidates come from three searches, and all pass the same quality checks:
1. **Library citations** (this module, below): works tied to the library on
   OpenAlex. They carry their ties, which the scout may cite.
2. **Theme searches on OpenAlex** (`search_works`): run by the scout agent
   itself with queries it writes from the reader's goal and notes.
3. **Undermind** (`undermind.py`): semantic search on the same themes; its
   titles are confirmed on OpenAlex here (`confirm_on_openalex`) before use.
Works found by 2 and 3 have no tie to the library, so the scout must justify
them with a quote from the reader's prompts instead. Nothing here calls a
language model.

Where candidates come from, for every library paper linked to OpenAlex:
- backward: the works it cites (`referenced_works`);
- forward: the works that cite it, the most cited overall and the most cited
  of the last few years (so recent work is not drowned by classics).
OpenAlex's own "related works" are not used: they are computed generically
and were judged too loose ("unknown papers of useless related work").

Which candidates survive, in order:
1. **Tie to the library.** A candidate must be cited by, or cite, at least
   MIN_LINKS library papers. A single tie is enough only for works in the top
   1% of their field and year, which are usually the foundations of a topic.
2. **Quality** (OpenAlex data): an article, preprint, review, book or chapter;
   not retracted, not paratext (covers, indexes, errata); with an abstract
   (the scout must quote it); and above the median of citations for its field
   and publication year (`citation_normalized_percentile`). Very recent works,
   which have no percentile yet, pass on their ties alone.
3. **Not already yours:** works matched to a library paper are dropped.

The score orders the survivors: the number of tied library papers dominates,
then the citation percentile, plus a small bonus for recent work. The top
MAX_CANDIDATES go to the scout.

Privacy: requests carry only OpenAlex IDs of the user's papers.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from vaurien_atlas.integrations.openalex import BASE, Getter, _short, http_get
from vaurien_atlas.ingest.paper_metadata import _squash

MIN_LINKS = 2
MIN_PERCENTILE = 0.5
FOUNDATION_PERCENTILE = 0.99
RECENT_YEARS = 3
FORWARD_PER_PAPER = 40
RECENT_PER_PAPER = 20
MAX_CANDIDATES = 40
ALLOWED_TYPES = {"article", "preprint", "review", "book", "book-chapter"}
# Two passes keep responses small: light fields for every candidate (filters and
# score), full records with abstracts only for the best ones.
LIGHT_FIELDS = ("id,display_name,publication_year,type,is_retracted,is_paratext,language,"
                "cited_by_count,citation_normalized_percentile")
FULL_FIELDS = LIGHT_FIELDS + ",doi,abstract_inverted_index,open_access,authorships,topics,primary_location"


@dataclass
class Candidate:
    """A work outside the library, with the library papers it is tied to."""
    work_id: str
    cited_by: set[str] = field(default_factory=set)  # library papers that cite it
    cites: set[str] = field(default_factory=set)     # library papers it cites
    work: dict | None = None

    @property
    def ties(self) -> set[str]:
        return self.cited_by | self.cites


def abstract_text(work: dict) -> str:
    """Rebuild an abstract from OpenAlex's inverted index (word -> positions)."""
    index = work.get("abstract_inverted_index") or {}
    words = sorted((position, word) for word, positions in index.items() for position in positions)
    return " ".join(word for _, word in words)


def first_author(work: dict) -> str | None:
    authors = work.get("authorships") or []
    if not authors:
        return None
    name = (authors[0].get("author") or {}).get("display_name") or ""
    return name.split()[-1] if name.split() else None


def percentile(work: dict) -> float | None:
    value = (work.get("citation_normalized_percentile") or {}).get("value")
    return float(value) if value is not None else None


def library_works(connection: sqlite3.Connection) -> dict[str, str]:
    """OpenAlex work ID -> library paper ID, for papers that still have a file."""
    return {work_id: paper_id for work_id, paper_id in connection.execute(
        """SELECT e.external_id, e.paper_id FROM external_works e
           WHERE EXISTS (SELECT 1 FROM paper_sources s WHERE s.paper_id = e.paper_id)""")}


def _batch(get: Getter, ids: list[str], fields: str, size: int = 50) -> list[dict]:
    """Fetch records for many works, `size` per request."""
    works = []
    for start in range(0, len(ids), size):
        chunk = "|".join(ids[start:start + size])
        found = get(f"{BASE}/works?filter=openalex:{chunk}&per_page={size}&select={fields}") or {}
        works += found.get("results", [])
    return works


def gather(connection: sqlite3.Connection, get: Getter = http_get,
           now: datetime | None = None) -> dict[str, Candidate]:
    """Collect every work cited by or citing a library paper, with its ties (2-3 requests per paper)."""
    year = (now or datetime.now(timezone.utc)).year
    mine = library_works(connection)
    candidates: dict[str, Candidate] = {}

    def candidate(work_id: str) -> Candidate:
        return candidates.setdefault(work_id, Candidate(work_id))

    stored = {work: refs for work, refs in connection.execute(
        "SELECT external_id, references_json FROM external_works WHERE references_json IS NOT NULL")}
    for work_id, paper_id in sorted(mine.items()):
        # Reference lists saved by citations.fetch_references are reused; only missing ones are asked for.
        if work_id in stored:
            references = json.loads(stored[work_id])
        else:
            record = get(f"{BASE}/works/{work_id}?select=referenced_works") or {}
            references = [_short(ref) for ref in record.get("referenced_works") or []]
        for ref in references:
            candidate(ref).cited_by.add(paper_id)
        for extra, size in (("", FORWARD_PER_PAPER),
                            (f",from_publication_date:{year - RECENT_YEARS}-01-01", RECENT_PER_PAPER)):
            url = (f"{BASE}/works?filter=cites:{work_id}{extra}&sort=cited_by_count:desc"
                   f"&per_page={size}&select={LIGHT_FIELDS}")
            for work in (get(url) or {}).get("results", []):
                entry = candidate(_short(work["id"]))
                entry.cites.add(paper_id)
                entry.work = work
    for work_id in mine:
        candidates.pop(work_id, None)  # already in the library
    return candidates


def rejection(entry: Candidate, library_titles: set[str], now_year: int, *, full: bool = False,
              require_ties: bool = True) -> str | None:
    """Why a candidate is dropped, or None if it passes. The abstract is checked only on full records.

    Works found by theme (scout searches, Undermind) skip the tie rule: their
    justification is the reader's prompt, checked by the scout's tool instead.
    """
    work = entry.work or {}
    share = percentile(work)
    if require_ties and len(entry.ties) < MIN_LINKS and (share is None or share < FOUNDATION_PERCENTILE):
        return "weak_tie"
    if work.get("type") not in ALLOWED_TYPES:
        return "type"
    if work.get("is_retracted") or work.get("is_paratext"):
        return "retracted_or_paratext"
    if work.get("language") not in (None, "en"):
        return "language"
    recent = (work.get("publication_year") or 0) >= now_year - 1
    if (share is None and not recent) or (share is not None and share < MIN_PERCENTILE):
        return "low_impact"
    if _squash(work.get("display_name") or "") in library_titles:
        return "already_in_library"
    if full and not abstract_text(work):
        return "no_abstract"
    return None


def score(entry: Candidate, now_year: int) -> float:
    """Ties dominate; the citation percentile and recency break ties."""
    work = entry.work or {}
    recent = (work.get("publication_year") or 0) >= now_year - RECENT_YEARS
    return round(len(entry.ties) + (percentile(work) or 0.5) + (0.5 if recent else 0.0), 4)


def find_candidates(connection: sqlite3.Connection, get: Getter = http_get, *,
                    now: datetime | None = None, limit: int = MAX_CANDIDATES) -> dict[str, Any]:
    """Gather, filter and rank candidates; returns the best `limit` and counts of what was dropped."""
    now_year = (now or datetime.now(timezone.utc)).year
    gathered = gather(connection, get, now)
    # Backward references arrive as bare IDs: fetch light records for those that could pass
    # the tie rule (every multi-tie work, and single ties that might be top-1% foundations).
    for work in _batch(get, [c.work_id for c in gathered.values() if c.work is None], LIGHT_FIELDS):
        entry = gathered.get(_short(work["id"]))
        if entry:
            entry.work = work
    titles = library_titles(connection)
    dropped: dict[str, int] = {}

    def keep(entries, full=False):
        kept = []
        for entry in entries:
            reason = "not_found" if entry.work is None else rejection(entry, titles, now_year, full=full)
            if reason:
                dropped[reason] = dropped.get(reason, 0) + 1
            else:
                kept.append(entry)
        return sorted(kept, key=lambda c: (-score(c, now_year), c.work_id))

    passed = keep(gathered.values())
    # Second pass: full records (abstract, authors, open-access link) for the best ones only.
    best = passed[:2 * limit]
    full = {_short(w["id"]): w for w in _batch(get, [c.work_id for c in best], FULL_FIELDS, size=25)}
    for entry in best:
        entry.work = full.get(entry.work_id, entry.work)
    final = keep(best, full=True)
    return {"candidates": [{**describe(c, now_year), "found_by": ["library"]} for c in final[:limit]],
            "dropped": dropped,
            "considered": len(gathered), "passed": len(final)}


def library_titles(connection: sqlite3.Connection) -> set[str]:
    titles = {_squash(row[0]) for row in connection.execute("SELECT title FROM paper_metadata")}
    return titles | {_squash(row[0]) for row in connection.execute("SELECT title FROM external_works")}


def themed_candidates(connection: sqlite3.Connection, works: list[dict], source: str,
                      now: datetime | None = None) -> list[dict[str, Any]]:
    """Describe works found by theme, keeping only those that pass the quality checks and are new."""
    now_year = (now or datetime.now(timezone.utc)).year
    titles, mine = library_titles(connection), set(library_works(connection))
    kept = []
    for work in works:
        entry = Candidate(_short(work["id"]), work=work)
        if entry.work_id in mine or rejection(entry, titles, now_year, full=True, require_ties=False):
            continue
        kept.append({**describe(entry, now_year), "found_by": [source]})
    return kept


def search_works(query: str, get: Getter = http_get, now: datetime | None = None,
                 limit: int = 15) -> list[dict]:
    """OpenAlex full-text search for a theme, restricted to research outputs with abstracts."""
    from urllib.parse import quote
    found = get(f"{BASE}/works?search={quote(query)}&filter=has_abstract:true,is_retracted:false,"
                f"is_paratext:false,type:article|preprint|review&per_page={limit}&select={FULL_FIELDS}") or {}
    return found.get("results", [])


def confirm_on_openalex(results: list[dict], get: Getter = http_get) -> list[tuple[dict, dict]]:
    """Match titles from another service on OpenAlex; returns (result, OpenAlex work) for exact matches only."""
    from urllib.parse import quote
    confirmed = []
    for result in results:
        work = None
        if result.get("doi"):
            work = get(f"{BASE}/works/doi:{quote(result['doi'])}?select={FULL_FIELDS}")
        if not work or _squash(work.get("display_name") or "") != _squash(result["title"]):
            found = get(f"{BASE}/works?search={quote(result['title'])}&per_page=3&select={FULL_FIELDS}") or {}
            work = next((w for w in found.get("results", [])
                         if _squash(w.get("display_name") or "") == _squash(result["title"])), None)
        if work:
            confirmed.append((result, work))
    return confirmed


def describe(entry: Candidate, now_year: int) -> dict[str, Any]:
    """The candidate as stored and as shown to the scout."""
    work = entry.work or {}
    oa = work.get("open_access") or {}
    source = ((work.get("primary_location") or {}).get("source") or {}).get("display_name")
    return {"work_id": entry.work_id, "title": work.get("display_name"), "first_author": first_author(work),
            "year": work.get("publication_year"), "type": work.get("type"),
            "doi": (work.get("doi") or "").removeprefix("https://doi.org/") or None,
            "oa_url": oa.get("oa_url"), "venue": source, "cited_by_count": work.get("cited_by_count"),
            "percentile": percentile(work), "abstract": abstract_text(work),
            "topics": [t["display_name"] for t in (work.get("topics") or [])[:3]],
            "cited_by_library": sorted(entry.cited_by), "cites_library": sorted(entry.cites),
            "score": score(entry, now_year)}


# ---------------------------------------------------------------------- refresh schedule and state
#
# Suggestions are refreshed every REFRESH_DAYS, but only after the person says
# yes: the watcher asks with a small Windows dialog. "Keep" leaves the current
# suggestions on the map until the next question; "later" asks again the next
# day. Every answer is recorded in `scout_prompts`, and every suggestion stays
# in `suggestions` forever (the vault's "Suggestion history" lists them all).

# Weekly, chosen by the user: after reading several papers in a week, fresh suggestions help.
VERDICTS = ("useful", "not_useful", "known")
REFRESH_DAYS = 7
LATER_HOURS = 24
ANSWERS = ("refresh", "keep", "later", "prompt")  # "prompt": started by a new prompt, not by the question


def _parse(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp)


def refresh_due(connection: sqlite3.Connection, now: datetime | None = None) -> bool:
    """True when the last refresh (or decision to keep) is REFRESH_DAYS old and no 'later' is pending."""
    from datetime import timedelta
    now = now or datetime.now(timezone.utc)
    stamps = [row[0] for row in connection.execute(
        "SELECT started_at FROM suggestion_runs WHERE status='completed'")]
    stamps += [row[0] for row in connection.execute("SELECT asked_at FROM scout_prompts WHERE answer='keep'")]
    if stamps and now - max(map(_parse, stamps)) < timedelta(days=REFRESH_DAYS):
        return False
    later = [row[0] for row in connection.execute("SELECT asked_at FROM scout_prompts WHERE answer='later'")]
    return not later or now - max(map(_parse, later)) >= timedelta(hours=LATER_HOURS)


def record_answer(connection: sqlite3.Connection, answer: str, now: datetime | None = None) -> None:
    """Store the person's answer; 'keep' extends the active suggestions until after the next question."""
    from datetime import timedelta
    if answer not in ANSWERS:
        raise ValueError(f"answer must be one of {ANSWERS}")
    now = now or datetime.now(timezone.utc)
    with connection:
        connection.execute("INSERT INTO scout_prompts VALUES (?, ?)", (now.isoformat(), answer))
        if answer == "keep":
            until = (now + timedelta(days=REFRESH_DAYS * 2)).isoformat()
            connection.execute("UPDATE suggestions SET expires_at=? WHERE expires_at > ? AND expires_at < ?",
                               (until, now.isoformat(), until))


def active_suggestions(connection: sqlite3.Connection, now: datetime | None = None) -> list[dict[str, Any]]:
    """The latest suggestion of each work still on the map: not expired, and not yet in the library."""
    now = now or datetime.now(timezone.utc)
    return [s for s in suggestion_history(connection) if s["latest"] and s["state"] == "active"
            and _parse(s["expires_at"]) > now]


def suggestion_history(connection: sqlite3.Connection, now: datetime | None = None) -> list[dict[str, Any]]:
    """Every suggestion ever made, newest first, with its state: active, expired or adopted."""
    import json
    now = now or datetime.now(timezone.utc)
    adopted = {row[0] for row in connection.execute("SELECT external_id FROM external_works")}
    verdicts = ratings(connection)
    rows = connection.execute("""SELECT s.run_id, s.work_id, s.title, s.first_author, s.year, s.doi, s.oa_url,
        s.venue, s.kind, s.reason, s.abstract_quote, s.profile_basis, s.from_papers_json, s.ties_json, s.score,
        s.suggested_at, s.expires_at, r.source, s.sources_json, s.basis_kind
        FROM suggestions s JOIN suggestion_runs r ON r.id = s.run_id
        ORDER BY s.suggested_at DESC, s.score DESC, s.work_id""").fetchall()
    times: dict[str, list[str]] = {}
    for row in rows:
        times.setdefault(row[1], []).append(row[15])
    history, seen = [], set()
    for row in rows:
        (run_id, work_id, title, author, year, doi, oa_url, venue, kind, reason, quote, basis,
         from_papers, ties, score_, suggested_at, expires_at, source, sources, basis_kind) = row
        state = ("adopted" if work_id in adopted else "active" if _parse(expires_at) > now else "expired")
        history.append({"run_id": run_id, "work_id": work_id, "title": title, "first_author": author, "year": year,
                        "doi": doi, "oa_url": oa_url, "venue": venue, "kind": kind, "reason": reason,
                        "abstract_quote": quote, "profile_basis": basis, "from_papers": json.loads(from_papers),
                        "ties": json.loads(ties), "score": score_, "suggested_at": suggested_at,
                        "expires_at": expires_at, "source": source, "state": state,
                        "found_by": json.loads(sources), "basis_kind": basis_kind,
                        "rating": verdicts.get(work_id),
                        "dates": sorted(times[work_id]), "latest": work_id not in seen})
        seen.add(work_id)
    return history


def rate(connection: sqlite3.Connection, work_id: str, verdict: str, now: datetime | None = None) -> None:
    """Record the reader's rating of a suggested work; the newest rating counts.

    "known" and "not_useful" also keep the work out of later refreshes, and
    every rating is shown to the scout, so it learns what this reader values.
    """
    if verdict not in VERDICTS:
        raise ValueError(f"verdict must be one of {VERDICTS}")
    run = connection.execute("SELECT run_id FROM suggestions WHERE work_id=? ORDER BY suggested_at DESC LIMIT 1",
                             (work_id,)).fetchone()
    if run is None:
        raise ValueError("this work was never suggested")
    with connection:
        connection.execute("INSERT INTO suggestion_feedback VALUES (?, ?, ?, ?)",
                           (work_id, run[0], verdict, (now or datetime.now(timezone.utc)).isoformat()))


def ratings(connection: sqlite3.Connection) -> dict[str, str]:
    """Work ID -> the reader's latest verdict."""
    latest: dict[str, str] = {}
    for work_id, verdict in connection.execute(
            "SELECT work_id, verdict FROM suggestion_feedback ORDER BY rated_at, rowid"):
        latest[work_id] = verdict
    return latest


def ask_refresh(message: str) -> str:
    """Ask with a Windows dialog: Yes = refresh, No = keep the current ones, Cancel = ask tomorrow.

    Uses the system MessageBox through ctypes, so no extra package is needed.
    On other systems, or if no dialog can be shown, the answer is 'later'.
    """
    try:
        import ctypes
        yes_no_cancel, question, topmost, foreground = 0x3, 0x20, 0x40000, 0x10000
        answer = ctypes.windll.user32.MessageBoxW(None, message, "Vaurien Atlas: refresh reading suggestions?",
                                                   yes_no_cancel | question | topmost | foreground)
    except (AttributeError, OSError):
        return "later"
    return {6: "refresh", 7: "keep"}.get(answer, "later")


def prompt_message(connection: sqlite3.Connection, now: datetime | None = None) -> str:
    """The dialog text: what is on the map now and what each button does."""
    active = active_suggestions(connection, now)
    adopted = sum(1 for s in suggestion_history(connection, now) if s["latest"] and s["state"] == "adopted")
    since = min((s["suggested_at"][:10] for s in active), default=None)
    current = (f"{len(active)} suggestions on the map since {since}" if active else "No active suggestions")
    return (f"{current}; {adopted} already moved to your folders.\n\n"
            "Yes: find new suggestions now (about $0.01-0.02).\n"
            f"No: keep the current ones for another {REFRESH_DAYS} days.\n"
            "Cancel: ask me again tomorrow.")
