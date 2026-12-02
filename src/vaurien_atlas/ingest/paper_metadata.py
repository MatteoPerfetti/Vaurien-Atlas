"""Readable paper metadata: title, first author and year, from page 1.

File names such as `1803.05407v3.pdf` say nothing about a paper, so notes and
files need a real title. A small model call reads the first two pages and
proposes title, first author and year; the code then checks them against the
page text, in the same spirit as quotation matching:
- the title must occur on those pages (ignoring case, spacing and hyphens,
  see _occurs), otherwise it is rejected;
- the author surname and the year are kept only if they occur too.

The user can always set metadata by hand (`set-title`). Manual values are
marked `source='manual'` and an extraction never overwrites them.

Cost: one short Haiku call per paper, about a tenth of a cent.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from importlib.resources import files
from typing import Any

from vaurien_atlas.core.schema import strict_object

METADATA_VERSION = "paper_metadata_v1"
SCHEMA = strict_object({"title": {"type": "string"}, "first_author_surname": {"type": "string"},
                  "year": {"type": "integer"}})
MAX_CHARS_PER_PAGE = 12_000
MAX_TITLE_CHARS = 300


class MetadataError(ValueError):
    """Extraction failed or could not be verified; messages are fixed labels."""


def _squash(text: str) -> str:
    """Drop whitespace, hyphens and soft hyphens, and fold case."""
    return re.sub(r"[\s\-­]+", "", text).casefold()


def _occurs(text: str, source: str) -> bool:
    """True if the letters, digits and punctuation of `text` appear in order in `source`.

    Spacing is ignored entirely. pypdf inserts spaces inside words when a font
    is kerned ("A veraging Weights") and next to brackets ("( Orcinus orca)"),
    and titles are often broken across lines with hyphens or printed in
    capitals. This is looser than quotation matching, which must also locate
    the exact page text, but an invented or altered title still fails.
    """
    squashed = _squash(text)
    return bool(squashed) and squashed in _squash(source)


def extract_metadata(client: Any, *, model: str, pages: tuple[str, ...],
                     max_output_tokens: int = 8000) -> tuple[dict[str, Any], Any]:
    """Return ({title, first_author, year}, usage) checked against the first pages."""
    first = [page[:MAX_CHARS_PER_PAGE] for page in pages[:2]]
    if not any(page.strip() for page in first):
        raise MetadataError("no text on the first pages")
    instructions = files("vaurien_atlas").joinpath(f"instructions/{METADATA_VERSION}.txt").read_text(encoding="utf-8")
    payload = json.dumps({"pages": [{"page": i, "text": t} for i, t in enumerate(first, 1)]}, ensure_ascii=False)
    response = client.responses.create(model=model, instructions=instructions, input=payload,
                                       max_output_tokens=max_output_tokens, store=False,
                                       text={"format": {"type": "json_schema", "name": "paper_metadata",
                                                        "strict": True, "schema": SCHEMA}})
    usage = getattr(response, "usage", None)
    try:
        data = json.loads(response.output_text)
    except (TypeError, json.JSONDecodeError) as exc:
        raise MetadataError("invalid metadata JSON") from exc
    if not isinstance(data, dict) or set(data) != {"title", "first_author_surname", "year"}:
        raise MetadataError("invalid metadata fields")
    title, author, year = data["title"], data["first_author_surname"], data["year"]
    if not isinstance(title, str) or not isinstance(author, str) or type(year) is not int:
        raise MetadataError("invalid metadata types")
    title = " ".join(title.split())
    source = "\n".join(first)
    if not title or len(title) > MAX_TITLE_CHARS or not _occurs(title, source):
        raise MetadataError("title not found on the first pages")
    author = " ".join(author.split())
    current_year = datetime.now(timezone.utc).year
    return {"title": title,
            "first_author": author if author and len(author) <= 60 and _occurs(author, source) else None,
            "year": year if 1900 <= year <= current_year + 1 and str(year) in source else None}, usage


def save_metadata(connection: sqlite3.Connection, paper_id: str, *, title: str, first_author: str | None,
                  year: int | None, source: str) -> bool:
    """Store metadata; returns False if a manual entry would be replaced by an automatic one."""
    if source not in ("model", "manual", "openalex") or not title or not title.strip():
        raise ValueError("title and a valid source are required")
    existing = connection.execute("SELECT source FROM paper_metadata WHERE paper_id=?", (paper_id,)).fetchone()
    if existing and existing[0] == "manual" and source != "manual":
        return False
    with connection:
        connection.execute("""INSERT INTO paper_metadata (paper_id, title, first_author, year, source, updated_at)
            VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(paper_id) DO UPDATE SET title=excluded.title,
            first_author=excluded.first_author, year=excluded.year, source=excluded.source,
            updated_at=excluded.updated_at""",
            (paper_id, " ".join(title.split()), first_author, year, source, datetime.now(timezone.utc).isoformat()))
    return True


def get_metadata(connection: sqlite3.Connection, paper_id: str) -> dict[str, Any] | None:
    row = connection.execute("SELECT title, first_author, year, source FROM paper_metadata WHERE paper_id=?",
                             (paper_id,)).fetchone()
    return dict(zip(("title", "first_author", "year", "source"), row)) if row else None


def display_name(metadata: dict[str, Any] | None) -> str | None:
    """"Author Year - Title" (parts omitted when unknown), or None without metadata."""
    if not metadata:
        return None
    prefix = " ".join(str(part) for part in (metadata.get("first_author"), metadata.get("year")) if part)
    return f"{prefix} - {metadata['title']}" if prefix else metadata["title"]


def paper_pages(connection: sqlite3.Connection, paper_id: str) -> tuple[str, ...] | None:
    """The most recent extraction of any file registered for this paper."""
    row = connection.execute("""SELECT e.pages_json FROM extractions e JOIN file_fingerprints f
        ON f.sha256=e.sha256 WHERE f.paper_id=? ORDER BY e.rowid DESC LIMIT 1""", (paper_id,)).fetchone()
    return tuple(json.loads(row[0])) if row else None


def extract_missing(connection: sqlite3.Connection, client_factory, *, model: str, force: bool = False,
                    paper_ids: list[str] | None = None) -> list[dict[str, Any]]:
    """Extract metadata for papers that lack it (or all, with force); manual entries are kept.

    Returns one report entry per paper attempted. The client is created only if needed.
    """
    from vaurien_atlas.integrations.pricing import estimate_cost

    client = None
    report = []
    ids = paper_ids or [row[0] for row in connection.execute("SELECT id FROM papers ORDER BY rowid")]
    for paper_id in ids:
        existing = get_metadata(connection, paper_id)
        if existing and (not force or existing["source"] == "manual"):
            continue
        pages = paper_pages(connection, paper_id)
        if pages is None:
            report.append({"paper": paper_id, "status": "skipped", "reason": "no extracted text"})
            continue
        if client is None:
            client = client_factory()
        try:
            metadata, usage = extract_metadata(client, model=model, pages=pages)
        except Exception as exc:
            # Fixed labels only: our own errors carry safe messages, others only their type.
            reason = str(exc) if isinstance(exc, MetadataError) else type(exc).__name__
            report.append({"paper": paper_id, "status": "failed", "reason": reason})
            continue
        save_metadata(connection, paper_id, source="model", **metadata)
        cost = estimate_cost(model, {"input_tokens": getattr(usage, "input_tokens", None),
                                     "output_tokens": getattr(usage, "output_tokens", None)})
        report.append({"paper": paper_id, "status": "extracted", "name": display_name(metadata), "cost_usd": cost})
    return report
