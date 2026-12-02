"""The library as the rest of the application reads it, with the reader's review decisions applied.

Several parts need the same facts about each paper: the Obsidian and Notion
outputs, the MCP tools, the reading scout and the reading planner. They used to
borrow private helpers from the Obsidian exporter; they now share these:
- `latest_analysis`: the newest completed analysis (a complete one preferred),
  with the reader's citation decisions and the current quote matcher applied;
- `first_claim`: the first claim of a section, with its page, as plain text
  (each output escapes it for its own format);
- `pdf_location`: where the paper's file is now;
- `papers_overview`: every library paper with name, read status, topics,
  OpenAlex keywords and latest analysis.
All of them only read the database.
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from urllib.parse import quote
from uuid import UUID

from vaurien_atlas.core.paper import reading_group
from vaurien_atlas.ingest.paper_metadata import display_name, get_metadata

SHORT = 8


def latest_analysis(connection: sqlite3.Connection, paper_id: str) -> dict | None:
    """The newest completed analysis, preferring a complete one, with review decisions applied."""
    from vaurien_atlas.review.evidence_review import show_analysis
    chosen = None
    for run_id, result_json in connection.execute("""SELECT id, result_json FROM analysis_runs
            WHERE paper_id=? AND status='completed' ORDER BY started_at DESC, rowid DESC""", (paper_id,)):
        result = json.loads(result_json)
        if chosen is None or (result.get("analysis_status") == "complete"
                              and chosen[1].get("analysis_status") != "complete"):
            chosen = (run_id, result)
        if result.get("analysis_status") == "complete":
            break
    if chosen is None:
        return None
    run_id, result = chosen
    if result.get("extractor_version"):
        try:
            # Applies the user's evidence decisions and the current quote matcher.
            result = show_analysis(connection, UUID(run_id), result["extractor_version"])
        except ValueError:
            pass  # extraction missing: show the stored result as it is
    return {**result, "run_id": run_id}


def first_claim(analysis: dict | None, section: str) -> str | None:
    """The first claim of `section` with its page, e.g. "Feedback stabilizes (p. 3)", as plain text."""
    claims = (analysis or {}).get("analysis", {}).get(section) or []
    if not claims:
        return None
    claim = claims[0]
    return f"{' '.join(claim['text'].split())} (p. {claim['evidence'][0]['page']})"


def pdf_location(connection: sqlite3.Connection, paper_id: str) -> tuple[str | None, str | None]:
    """(file name, file URI) of the most recently recorded source path that still exists.

    Newest first, so a file moved to another folder (and recorded by
    sync-library or relink-pdf) is preferred over an older copy.
    """
    paths = [row[0] for row in connection.execute(
        "SELECT path FROM paper_sources WHERE paper_id=? ORDER BY position DESC", (paper_id,))]
    for path in paths:
        if os.path.isfile(path):
            real = os.path.realpath(path)  # restores the file's real letter case on Windows
            return Path(real).name, "file:///" + quote(real.replace("\\", "/"), safe="/:")
    return (Path(paths[0]).name if paths else None), None


def papers_overview(connection: sqlite3.Connection) -> dict[str, dict]:
    """Library papers (those with a file), with name, status, topics, keywords and latest analysis."""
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
            "analysis": latest_analysis(connection, paper_id)}
    return papers
