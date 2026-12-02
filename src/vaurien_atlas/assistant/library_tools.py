"""Questions about the library, answered from SQLite: the tools behind the MCP server.

These functions are what an assistant (Claude Desktop, Claude Code) can call
through `mcp_server.py` to answer free questions about your papers using your
own subscription instead of paid API calls. They return plain dictionaries,
so they are tested without MCP.

All of them only read the database, except `add_note`, which adds a note to
your prompts (the same as the prompts window) so the next suggestion refresh
takes it into account. Paper text and analyses are returned as data, with
page numbers, so the assistant can cite them.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from vaurien_atlas.agents.analyst.analyst import SECTIONS

MAX_RESULTS = 10
SHORT = 8


def _papers(connection: sqlite3.Connection) -> dict[str, dict]:
    """Library papers (those with a file), with name, status, topics, keywords and latest analysis."""
    from vaurien_atlas.outputs.obsidian_export import _latest_analysis, reading_group
    from vaurien_atlas.ingest.paper_metadata import display_name, get_metadata
    papers = {}
    for paper_id, status in connection.execute("""SELECT id, reading_status FROM papers p
            WHERE EXISTS (SELECT 1 FROM paper_sources s WHERE s.paper_id = p.id)"""):
        work = connection.execute("SELECT external_id, keywords_json FROM external_works WHERE paper_id=?",
                                  (paper_id,)).fetchone()
        papers[paper_id] = {
            "id": paper_id[:SHORT], "name": display_name(get_metadata(connection, paper_id)) or paper_id[:SHORT],
            "status": "read" if reading_group(status) == "read" else "to read",
            "topics": [r[0] for r in connection.execute("""SELECT t.name FROM relationships r JOIN topics t
                ON t.id = r.target WHERE r.paper_source=? AND r.review_status='accepted' ORDER BY t.name""",
                (paper_id,))],
            "keywords": [k["name"] for k in json.loads(work[1])] if work else [],
            "openalex": f"https://openalex.org/{work[0]}" if work else None,
            "analysis": _latest_analysis(connection, paper_id)}
    return papers


def _find_paper(papers: dict[str, dict], paper: str) -> str:
    """Resolve an ID prefix or a part of the name; refuse an ambiguous or unknown reference."""
    key = (paper or "").strip().casefold()
    matches = [p for p, info in papers.items() if p.startswith(key) or key in info["name"].casefold()]
    if len(matches) > 1:
        # "LoRA" is also inside "exploration": prefer names containing it as a whole word.
        whole = [p for p in matches if re.search(rf"(?<!\w){re.escape(key)}(?!\w)", papers[p]["name"].casefold())]
        matches = whole if len(whole) == 1 else matches
    if len(matches) != 1:
        names = ", ".join(papers[p]["name"] for p in matches[:5])
        raise ValueError(f"no paper matches {paper!r}" if not matches
                         else f"{len(matches)} papers match {paper!r}: {names}; be more specific")
    return matches[0]


def _claims(analysis: dict | None) -> dict[str, list[str]]:
    """Each section's claims as 'claim (p. N: "quote")' lines."""
    out: dict[str, list[str]] = {}
    content = (analysis or {}).get("analysis") or {}
    for section in SECTIONS:
        lines = []
        for claim in content.get(section) or []:
            evidence = "; ".join(f'p. {e["page"]}: "{e["quote"]}"' for e in claim.get("evidence", []))
            lines.append(f"{claim['text']} ({evidence})" if evidence else claim["text"])
        if lines:
            out[section] = lines
    return out


def library_overview(connection: sqlite3.Connection) -> dict[str, Any]:
    """Start here: the reader's goal, counts, reading order, current suggestions and main topics."""
    from vaurien_atlas.reader.prompts import interest_lines
    from vaurien_atlas.agents.reading_planner import latest_plan
    from vaurien_atlas.agents.scout.suggestions import active_suggestions
    papers = _papers(connection)
    topics: dict[str, int] = {}
    for info in papers.values():
        for topic in info["topics"]:
            topics[topic] = topics.get(topic, 0) + 1
    plan = latest_plan(connection)
    return {"reader": interest_lines(connection),
            "papers": {"read": sum(p["status"] == "read" for p in papers.values()),
                       "to_read": sum(p["status"] == "to read" for p in papers.values())},
            "reading_order": [papers[s["paper_id"]]["name"] for s in (plan["plan"] if plan else [])
                              if s["paper_id"] in papers and papers[s["paper_id"]]["status"] == "to read"],
            "suggestions": [f"{s['first_author'] or ''} {s['year'] or ''} - {s['title']}".strip()
                            for s in active_suggestions(connection)],
            "topics_shared_by_several_papers": sorted((t for t, n in topics.items() if n > 1),
                                                      key=lambda t: -topics[t])}


def search_papers(connection: sqlite3.Connection, query: str) -> list[dict[str, Any]]:
    """Papers whose title, topics, keywords or analysis mention the query words, best first."""
    words = [w for w in re.findall(r"\w+", (query or "").casefold()) if len(w) > 2]
    if not words:
        raise ValueError("give a few words to search for")
    results = []
    for info in _papers(connection).values():
        claims = [line for lines in _claims(info["analysis"]).values() for line in lines]
        fields = [info["name"]] + info["topics"] + info["keywords"] + claims
        text = " ".join(fields).casefold()
        score = sum(text.count(w) for w in words) + 3 * sum(w in info["name"].casefold() for w in words)
        if score:
            hits = [line for line in claims if any(w in line.casefold() for w in words)][:3]
            results.append({"id": info["id"], "name": info["name"], "status": info["status"],
                            "topics": info["topics"], "matching_claims": hits, "score": score})
    return sorted(results, key=lambda r: -r["score"])[:MAX_RESULTS]


def get_paper(connection: sqlite3.Connection, paper: str) -> dict[str, Any]:
    """Everything about one paper: status, topics, keywords, citations in the library and its analysis."""
    from vaurien_atlas.integrations.citations import citation_map
    from vaurien_atlas.outputs.obsidian_export import _pdf_location
    papers = _papers(connection)
    paper_id = _find_paper(papers, paper)
    info = papers[paper_id]
    cites, cited_by = citation_map(connection)
    analysis = info["analysis"] or {}
    return {"id": info["id"], "name": info["name"], "status": info["status"], "topics": info["topics"],
            "keywords": info["keywords"], "openalex": info["openalex"],
            "pdf": _pdf_location(connection, paper_id)[1],
            "cites": [papers[p]["name"] for p in cites.get(paper_id, ()) if p in papers],
            "cited_by": [papers[p]["name"] for p in cited_by.get(paper_id, ()) if p in papers],
            "analysis_status": analysis.get("analysis_status", "not analyzed"),
            "analysis": _claims(analysis),
            "unknowns": (analysis.get("analysis") or {}).get("unknowns", []),
            "note": "Generated analysis, not reviewed; quotations were checked against the stated pages."}


def papers_on_topic(connection: sqlite3.Connection, topic: str) -> dict[str, Any]:
    """The library papers linked to topics whose name contains `topic` (OpenAlex or own topics)."""
    key = (topic or "").strip().casefold()
    if len(key) < 3:
        raise ValueError("give at least three letters of the topic name")
    papers = _papers(connection)
    found: dict[str, list[str]] = {}
    for info in papers.values():
        for name in info["topics"]:
            if key in name.casefold():
                found.setdefault(name, []).append(f"{info['name']} ({info['status']})")
    return {"topics": found} if found else {"topics": {}, "note": f"no topic name contains {topic!r}"}


def reading_order(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    """The to-read papers in the suggested order, with the reason and the citation facts."""
    from vaurien_atlas.agents.reading_planner import latest_plan
    papers = _papers(connection)
    plan = latest_plan(connection)
    return [{"position": i, "name": papers[s["paper_id"]]["name"], "reason": s.get("reason"),
             "facts": s.get("facts", [])}
            for i, s in enumerate((s for s in (plan["plan"] if plan else [])
                                   if s["paper_id"] in papers and papers[s["paper_id"]]["status"] == "to read"), 1)]


def suggestions(connection: sqlite3.Connection, include_past: bool = False) -> list[dict[str, Any]]:
    """Papers suggested to read next (or every suggestion ever, with include_past)."""
    from vaurien_atlas.agents.scout.suggestions import active_suggestions, suggestion_history
    items = [s for s in suggestion_history(connection) if s["latest"]] if include_past \
        else active_suggestions(connection)
    return [{"title": s["title"], "author": s["first_author"], "year": s["year"], "kind": s["kind"],
             "reason": s["reason"], "from_the_abstract": s["abstract_quote"], "found_by": s["found_by"],
             "state": s["state"], "rating": s["rating"], "suggested_on": [d[:10] for d in s["dates"]],
             "link": f"https://doi.org/{s['doi']}" if s.get("doi") else f"https://openalex.org/{s['work_id']}"}
            for s in items]


def my_profile(connection: sqlite3.Connection) -> dict[str, Any]:
    """What the system knows about the reader: goal, notes in use, and the CV profile (verified items)."""
    from vaurien_atlas.agents.profile import latest_profile, profile_lines
    from vaurien_atlas.reader.prompts import interest_lines
    profile = latest_profile(connection)
    return {"goal_and_notes": interest_lines(connection),
            "cv_profile": profile_lines(profile["profile"], None) if profile else []}


def add_note(connection: sqlite3.Connection, text: str) -> str:
    """Add a note to the reader's prompts; the watcher refreshes the suggestions a couple of minutes later."""
    from vaurien_atlas.reader.prompts import SETTLE_MINUTES, add_note as save
    save(connection, text)
    return (f"Note saved. If the watcher is running, suggestions refresh in about {SETTLE_MINUTES} minutes; "
            "otherwise run `suggest`.")
