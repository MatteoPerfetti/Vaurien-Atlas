"""Link papers to OpenAlex and import its topic classification.

OpenAlex (openalex.org) is an open catalogue of scholarly works. It assigns
each work topics from a maintained four-level hierarchy (domain > field >
subfield > topic, about 4,500 topics across all sciences) plus keywords. Using
it as the shared vocabulary means papers on, say, model training meet at
"Stochastic Gradient Optimization Techniques" instead of each paper getting
its own invented topic.

How a paper is matched, from most to least certain:
1. a DOI printed on page 1;
2. an arXiv ID (file name or page 1), looked up as its arXiv DOI;
3. an exact title search.
A match is accepted only if the OpenAlex title equals the paper's verified
title (ignoring case, spacing and hyphens); a DOI or arXiv match is also
accepted for a paper without a title yet, whose metadata then comes from
OpenAlex. Nothing is guessed: unmatched papers are reported.

What is stored, with its provenance:
- the work's ID, DOI, year, keywords and how it was matched (`external_works`);
- each assigned topic (score >= MIN_TOPIC_SCORE, and always the primary one)
  with its subfield, field and domain, as topics marked `source=openalex` in
  `topic_sources`;
- a `covers` link per topic, **accepted** (the user decided that an external
  curated classification needs no review; it can still be rejected), whose
  evidence says "assigned by OpenAlex" with the score.

Privacy: requests send titles, DOIs and arXiv IDs of the user's papers, and no
personal data. An optional free key (`OPENALEX_API_KEY`) raises the daily
quota; small libraries fit in the keyless quota.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from vaurien_atlas.core.knowledge import ReviewStatus, Topic
from vaurien_atlas.ingest.paper_metadata import _squash, get_metadata, paper_pages, save_metadata
from vaurien_atlas.core.storage import _require_foreign_keys, save_topic

BASE = "https://api.openalex.org"
WORK_FIELDS = "id,display_name,publication_year,doi,topics,keywords,authorships"
MIN_TOPIC_SCORE = 0.2
LEVELS = ("domain", "field", "subfield", "topic")
_DOI = re.compile(r"\b(10\.\d{4,9}/[^\s\"<>]+)")
_ARXIV = re.compile(r"(?:arXiv:)?(\d{4}\.\d{4,5})(?:v\d+)?", re.IGNORECASE)

Getter = Callable[[str], dict | None]


class OpenAlexError(ValueError):
    """A request failed; the message holds only a status or a fixed label."""


def http_get(url: str, attempts: int = 2) -> dict | None:
    """GET a JSON document; None for 404 (not found), OpenAlexError otherwise.

    A timeout or dropped connection is retried once; rate limits and server
    errors are reported, not retried in a loop.
    """
    key = os.environ.get("OPENALEX_API_KEY")
    if key:
        url += ("&" if "?" in url else "?") + "api_key=" + urllib.parse.quote(key)
    request = urllib.request.Request(url, headers={"User-Agent": "vaurien-atlas"})
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise OpenAlexError(f"OpenAlex HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            if attempt + 1 == attempts:
                raise OpenAlexError("could not reach OpenAlex") from exc
    return None


def _short(openalex_url: str) -> str:
    """https://openalex.org/T10001 -> T10001; subfield URLs keep their kind, e.g. subfields/1702."""
    return openalex_url.removeprefix("https://openalex.org/")


def _identifiers(connection: sqlite3.Connection, paper_id: str) -> tuple[list[str], list[str]]:
    """DOI and arXiv ID candidates from page 1 and from file names."""
    pages = paper_pages(connection, paper_id) or ("",)
    first = pages[0][:6000]
    dois = [m.rstrip(".,;)]") for m in _DOI.findall(first)][:2]
    arxiv = [m for m in _ARXIV.findall(first) if "arxiv" in first.lower()][:1]
    for (path,) in connection.execute("SELECT path FROM paper_sources WHERE paper_id=?", (paper_id,)):
        match = re.match(r"(\d{4}\.\d{4,5})(v\d+)?$", Path(path).stem)
        if match:
            arxiv.append(match.group(1))
    return dois, list(dict.fromkeys(arxiv))


def _title_matches(work: dict, title: str | None) -> bool:
    return bool(title) and _squash(work.get("display_name") or "") == _squash(title)


def find_work(connection: sqlite3.Connection, paper_id: str, get: Getter = http_get) -> tuple[dict | None, str]:
    """Return (work, how it was matched) or (None, reason)."""
    metadata = get_metadata(connection, paper_id)
    title = metadata["title"] if metadata else None
    dois, arxiv_ids = _identifiers(connection, paper_id)
    candidates = [(doi, "doi") for doi in dois] + [(f"10.48550/arXiv.{a}", "arxiv") for a in arxiv_ids]
    for doi, how in candidates:
        work = get(f"{BASE}/works/doi:{urllib.parse.quote(doi)}?select={WORK_FIELDS}")
        # A page-1 DOI can belong to a cited work; an untitled paper trusts only its own identifier.
        if work and (_title_matches(work, title) or (not title and how == "arxiv")):
            return work, how
    if title:
        found = get(f"{BASE}/works?search={urllib.parse.quote(title)}&per_page=5&select={WORK_FIELDS}")
        for work in (found or {}).get("results", []):
            if _title_matches(work, title):
                return work, "title"
    return None, "no OpenAlex work with this DOI, arXiv ID or exact title"


def _ensure_topic(connection: sqlite3.Connection, *, external_id: str, level: str, name: str,
                  definition: str, parent: str | None) -> str:
    """Return the local topic for an OpenAlex entity, creating it (accepted) if needed."""
    row = connection.execute("SELECT topic_id FROM topic_sources WHERE external_id=?", (external_id,)).fetchone()
    if row:
        return row[0]
    topic = Topic(name, definition, review_status=ReviewStatus.ACCEPTED)
    save_topic(connection, topic)
    with connection:
        connection.execute("INSERT INTO topic_sources VALUES (?, 'openalex', ?, ?, ?)",
                           (str(topic.id), external_id, level, parent))
    return str(topic.id)


def _import_topic(connection: sqlite3.Connection, entry: dict, get: Getter) -> str:
    """Create the topic and its domain > field > subfield chain; return the topic's local ID."""
    parent = None
    for level in ("domain", "field", "subfield"):
        node = entry[level]
        parent_name = None if parent is None else connection.execute(
            "SELECT name FROM topics WHERE id=?", (parent,)).fetchone()[0]
        definition = f"OpenAlex {level}" + (f" within {parent_name}." if parent_name else ".")
        parent = _ensure_topic(connection, external_id=_short(node["id"]), level=level,
                               name=node["display_name"], definition=definition, parent=parent)
    topic_id = _short(entry["id"])
    if not connection.execute("SELECT 1 FROM topic_sources WHERE external_id=?", (topic_id,)).fetchone():
        details = get(f"{BASE}/topics/{topic_id}?select=description") or {}
        definition = details.get("description") or f"OpenAlex topic within {entry['subfield']['display_name']}."
    else:
        definition = ""
    return _ensure_topic(connection, external_id=topic_id, level="topic", name=entry["display_name"],
                         definition=definition, parent=parent)


def link_paper(connection: sqlite3.Connection, paper_id: str, get: Getter = http_get) -> dict[str, Any]:
    """Match one paper on OpenAlex and import its topics and keywords; returns a report entry."""
    _require_foreign_keys(connection)
    work, how = find_work(connection, paper_id, get)
    if work is None:
        return {"paper": paper_id, "status": "not_found", "reason": how}
    work_id = _short(work["id"])
    keywords = [{"name": k["display_name"], "score": round(k.get("score") or 0, 3)} for k in work.get("keywords") or []]
    with connection:
        connection.execute("""INSERT INTO external_works (paper_id, source, external_id, doi, publication_year,
            title, matched_by, keywords_json, fetched_at) VALUES (?, 'openalex', ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(paper_id) DO UPDATE SET external_id=excluded.external_id, doi=excluded.doi,
            publication_year=excluded.publication_year, title=excluded.title, matched_by=excluded.matched_by,
            keywords_json=excluded.keywords_json, fetched_at=excluded.fetched_at""",
            (paper_id, work_id, (work.get("doi") or "").removeprefix("https://doi.org/") or None,
             work.get("publication_year"), work["display_name"], how,
             json.dumps(keywords, ensure_ascii=False), datetime.now(timezone.utc).isoformat()))
    # The publication year from OpenAlex beats the year printed on page 1 (arXiv versions, issues).
    metadata = get_metadata(connection, paper_id)
    authors = work.get("authorships") or []
    surname = (authors[0]["author"]["display_name"].split() or [None])[-1] if authors else None
    if metadata is None:
        save_metadata(connection, paper_id, title=work["display_name"], first_author=surname,
                      year=work.get("publication_year"), source="openalex")
    elif metadata["source"] == "model" and work.get("publication_year"):
        save_metadata(connection, paper_id, title=metadata["title"], first_author=metadata["first_author"],
                      year=work["publication_year"], source="model")
    topics = work.get("topics") or []
    chosen = [t for i, t in enumerate(topics) if i == 0 or (t.get("score") or 0) >= MIN_TOPIC_SCORE]
    names = []
    for entry in chosen:
        topic_id = _import_topic(connection, entry, get)
        names.append(entry["display_name"])
        if connection.execute("SELECT 1 FROM relationships WHERE paper_source=? AND target=? AND relation_type='covers'",
                              (paper_id, topic_id)).fetchone():
            continue
        score = entry.get("score") or 0
        relation_id = str(uuid4())
        with connection:
            connection.execute("""INSERT INTO relationships (id, paper_source, topic_source, target, relation_type,
                provenance, review_status) VALUES (?, ?, NULL, ?, 'covers', ?, 'accepted')""",
                (relation_id, paper_id, topic_id, f"openalex; work={work_id}; topic={_short(entry['id'])}; score={score:.2f}"))
            connection.execute("INSERT INTO relationship_evidence VALUES (?, 0, ?, ?, ?)",
                               (relation_id, paper_id, f"Assigned by OpenAlex with score {score:.2f}",
                                f"openalex {work_id}"))
    return {"paper": paper_id, "status": "linked", "work": work_id, "matched_by": how, "topics": names,
            "keywords": [k["name"] for k in keywords]}


def link_all(connection: sqlite3.Connection, get: Getter = http_get, *, force: bool = False,
             paper_ids: list[str] | None = None) -> list[dict[str, Any]]:
    """Link every paper not linked yet (or all, with force); errors are reported per paper.

    Papers without any recorded file (e.g. a duplicate record whose file now
    belongs to another paper) are skipped, so they do not reappear in exports.
    """
    ids = paper_ids or [row[0] for row in connection.execute(
        "SELECT id FROM papers p WHERE EXISTS (SELECT 1 FROM paper_sources s WHERE s.paper_id=p.id) ORDER BY rowid")]
    report = []
    for paper_id in ids:
        if not force and connection.execute("SELECT 1 FROM external_works WHERE paper_id=?", (paper_id,)).fetchone():
            continue
        try:
            report.append(link_paper(connection, paper_id, get))
        except OpenAlexError as exc:
            report.append({"paper": paper_id, "status": "failed", "reason": str(exc)})
    return report


def keywords_of(connection: sqlite3.Connection, paper_id: str) -> list[str]:
    row = connection.execute("SELECT keywords_json FROM external_works WHERE paper_id=?", (paper_id,)).fetchone()
    return [k["name"] for k in json.loads(row[0])] if row else []
