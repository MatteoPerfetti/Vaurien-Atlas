"""What the export needs from the database, gathered once: papers, topics, links, suggestions, prompts, profile, citations and the reading plan, with their note paths."""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote
from vaurien_atlas.core.filenames import safe_filename
from vaurien_atlas.review.library_view import latest_analysis as _latest_analysis
from vaurien_atlas.review.library_view import pdf_location as _pdf_location


@dataclass
class _Paper:
    id: str
    name: str
    reading_status: str
    source_file: str | None
    pdf_uri: str | None
    metadata: dict | None
    analysis: dict | None = None
    openalex_id: str | None = None
    keywords: list[str] = field(default_factory=list)
    path: str = ""

    @property
    def short(self) -> str:
        """"Author Year" when known, for compact labels on maps."""
        meta = self.metadata or {}
        short = " ".join(str(p) for p in (meta.get("first_author"), meta.get("year")) if p)
        return short or self.name


@dataclass
class _Topic:
    id: str
    name: str
    definition: str
    status: str
    aliases: list[str]
    source: str | None = None       # "openalex", or None for topics proposed by our mapper
    external_id: str | None = None  # e.g. T10001, or subfields/1702
    level: str = "topic"            # domain, field, subfield or topic
    parent_id: str | None = None
    path: str = ""

    @property
    def url(self) -> str | None:
        return f"https://openalex.org/{self.external_id}" if self.source == "openalex" else None


@dataclass
class _Link:
    paper_id: str
    topic_id: str
    status: str
    quote: str
    location: str


@dataclass
class _Suggestion:
    """A work the scout suggested, as its latest suggestion describes it."""
    data: dict
    path: str = ""

    @property
    def id(self) -> str:
        return self.data["work_id"]

    @property
    def name(self) -> str:
        d = self.data
        head = " ".join(str(x) for x in (d["first_author"], d["year"]) if x)
        return f"{head} - {d['title']}" if head else d["title"]

    @property
    def active(self) -> bool:
        return self.data["state"] == "active"


@dataclass
class _Library:
    papers: dict[str, _Paper]
    topics: dict[str, _Topic]
    links: list[_Link]
    pending: tuple[int, int]
    include_proposed: bool
    suggestions: list[_Suggestion] = field(default_factory=list)  # latest entry of each suggested work
    history: list[dict] = field(default_factory=list)              # every suggestion row, newest first
    prompts: list[tuple[str, str]] = field(default_factory=list)   # (date, answer) of refresh questions
    reader_prompts: list[dict] = field(default_factory=list)       # goals and notes, newest first
    reading_plan: list[dict] = field(default_factory=list)         # to-read papers in suggested order
    cites: dict[str, set[str]] = field(default_factory=dict)       # paper -> library papers it cites
    cited_by: dict[str, set[str]] = field(default_factory=dict)    # paper -> library papers citing it
    profile: dict | None = None
    goals: str | None = None

    def topics_of(self, paper_id: str) -> set[str]:
        return {link.topic_id for link in self.links if link.paper_id == paper_id}

    def papers_of(self, topic_id: str) -> set[str]:
        return {link.paper_id for link in self.links if link.topic_id == topic_id}

    def shared_topics(self) -> dict[tuple[str, str], list[str]]:
        """Pairs of papers (sorted IDs) -> topic IDs they share."""
        pairs: dict[tuple[str, str], list[str]] = defaultdict(list)
        for topic_id in sorted(self.topics):
            members = sorted(self.papers_of(topic_id))
            for i, a in enumerate(members):
                for b in members[i + 1:]:
                    pairs[(a, b)].append(topic_id)
        return pairs

    def co_occurring(self) -> dict[tuple[str, str], list[str]]:
        """Pairs of topics (sorted IDs) -> paper IDs in which both appear."""
        pairs: dict[tuple[str, str], list[str]] = defaultdict(list)
        for paper_id in sorted(self.papers):
            members = sorted(self.topics_of(paper_id))
            for i, a in enumerate(members):
                for b in members[i + 1:]:
                    pairs[(a, b)].append(paper_id)
        return pairs


def _collect(connection: sqlite3.Connection, include_proposed: bool) -> _Library:
    from vaurien_atlas.ingest.paper_metadata import display_name, get_metadata

    statuses = ("accepted", "proposed") if include_proposed else ("accepted",)
    marks = ",".join("?" * len(statuses))
    topics = {}
    for topic_id, name, definition, status, source, external_id, level, parent in connection.execute(
            f"""SELECT t.id, t.name, t.definition, t.review_status, s.source, s.external_id, s.level,
                       s.parent_topic_id
                FROM topics t LEFT JOIN topic_sources s ON s.topic_id=t.id
                WHERE t.review_status IN ({marks})""", statuses):
        aliases = [a for (a,) in connection.execute(
            "SELECT alias FROM topic_aliases WHERE topic_id=? ORDER BY position", (topic_id,))]
        topics[topic_id] = _Topic(topic_id, name, definition, status, aliases, source, external_id,
                                  level or "topic", parent)
    links = []
    for paper_id, topic_id, status, passage, location in connection.execute(f"""
            SELECT r.paper_source, r.target, r.review_status, e.passage, e.location FROM relationships r
            JOIN relationship_evidence e ON e.relationship_id=r.id AND e.position=0
            WHERE r.relation_type='covers' AND r.review_status IN ({marks})
            ORDER BY r.id""", statuses):
        if topic_id in topics:
            links.append(_Link(paper_id, topic_id, status, passage, location))
    linked_papers = {link.paper_id for link in links}
    papers = {}
    for paper_id, reading_status, title in connection.execute("SELECT id, reading_status, title FROM papers"):
        analysis = _latest_analysis(connection, paper_id)
        if analysis is None and paper_id not in linked_papers:
            continue  # nothing useful to show yet
        source_file, pdf_uri = _pdf_location(connection, paper_id)
        metadata = get_metadata(connection, paper_id)
        name = (display_name(metadata) or title
                or (Path(source_file).stem if source_file else f"Paper {paper_id[:8]}"))
        work = connection.execute("SELECT external_id, keywords_json FROM external_works WHERE paper_id=?",
                                  (paper_id,)).fetchone()
        papers[paper_id] = _Paper(paper_id, name, reading_status, source_file, pdf_uri, metadata, analysis,
                                  work[0] if work else None,
                                  [k["name"] for k in json.loads(work[1])] if work else [])
    links = [link for link in links if link.paper_id in papers]
    pending = (connection.execute("SELECT COUNT(*) FROM topics WHERE review_status='proposed'").fetchone()[0],
               connection.execute("SELECT COUNT(*) FROM relationships WHERE review_status='proposed'").fetchone()[0])
    lib = _Library(papers, topics, links, pending, include_proposed)
    _collect_suggestions(connection, lib)
    return lib


def _collect_suggestions(connection: sqlite3.Connection, lib: _Library) -> None:
    """Suggestions, refresh answers and the reader profile (tables from schema version 10)."""
    from vaurien_atlas.agents.profile import latest_profile
    from vaurien_atlas.agents.scout.suggestions import suggestion_history
    lib.history = suggestion_history(connection)
    lib.suggestions = [_Suggestion(entry) for entry in lib.history if entry["latest"]]
    lib.prompts = [(row[0][:10], row[1]) for row in connection.execute(
        "SELECT asked_at, answer FROM scout_prompts ORDER BY asked_at DESC")]
    lib.profile = latest_profile(connection)
    from vaurien_atlas.reader.prompts import list_prompts
    lib.reader_prompts = list_prompts(connection)
    from vaurien_atlas.integrations.citations import citation_map
    lib.cites, lib.cited_by = citation_map(connection)
    from vaurien_atlas.agents.reading_planner import latest_plan
    plan = latest_plan(connection)
    lib.reading_plan = plan["plan"] if plan else []


def _assign_paths(items: list, folder: str) -> None:
    """Give each item a unique note path; collisions get a short ID suffix, deterministically."""
    used: set[str] = set()
    for item in sorted(items, key=lambda x: (x.name.casefold(), x.id)):
        base = safe_filename(item.name)
        name = base if base.casefold() not in used else f"{base} ({item.id[:8]})"
        used.add(name.casefold())
        item.path = f"{folder}/{name}.md"
