"""SQLite persistence for paper records. Callers own and close connections."""

import sqlite3
from pathlib import Path
from uuid import UUID

from vaurien_atlas.core.paper import AnalysisScope, Paper, ReadingStatus
from vaurien_atlas.core.knowledge import EntityRef, EntityType, Evidence, Relationship, RelationType, ReviewStatus, Topic


def open_database(path: str | Path) -> sqlite3.Connection:
    """Open or create a database; its parent directory must already exist.

    Initialize a fresh database with initialize_database before using it.
    """
    connection = sqlite3.connect(str(path))
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize_database(connection: sqlite3.Connection) -> None:
    """Create schema version 14 or upgrade an earlier supported database.

    This commits schema initialization or migration.
    """
    # Refuse unknown schemas rather than guessing how to migrate their data.
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version == 14:
        return
    if version not in (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13):
        raise ValueError(f"unsupported database schema version: {version}")
    if version == 0 and connection.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' LIMIT 1").fetchone():
        raise ValueError("cannot initialize a nonempty unversioned database")
    if connection.in_transaction:
        raise ValueError("initialize with no pending transaction")
    # Rebuilding a table that other tables reference (agent_runs, for v10) needs foreign
    # key enforcement off; SQLite only allows switching it outside a transaction. The
    # result is checked with foreign_key_check before committing.
    enforced = connection.execute("PRAGMA foreign_keys").fetchone()[0]
    connection.execute("PRAGMA foreign_keys = OFF")
    try:
        _migrate(connection, version)
    finally:
        connection.execute(f"PRAGMA foreign_keys = {'ON' if enforced else 'OFF'}")


def _migrate(connection: sqlite3.Connection, version: int) -> None:
    """Create or upgrade the schema in one transaction, rolling back on failure."""
    with connection:
        connection.execute("BEGIN")
        # Each schema version adds tables required by a later workflow.
        if version == 0:
            connection.execute("""CREATE TABLE papers (
            id TEXT PRIMARY KEY, reading_status TEXT NOT NULL,
            title TEXT, doi TEXT, arxiv_id TEXT, analysis_scope TEXT NOT NULL
        )""")
            connection.execute("""CREATE TABLE paper_sources (
            paper_id TEXT NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
            position INTEGER NOT NULL, path TEXT NOT NULL,
            PRIMARY KEY (paper_id, position), UNIQUE (paper_id, path)
        )""")
        if version < 2:
            _create_knowledge_schema(connection)
        if version < 3:
            connection.execute("""CREATE TABLE file_fingerprints (
            sha256 TEXT PRIMARY KEY, paper_id TEXT NOT NULL REFERENCES papers(id)
        )""")
            connection.execute("""CREATE TABLE imported_paths (
            path TEXT PRIMARY KEY, sha256 TEXT NOT NULL REFERENCES file_fingerprints(sha256)
        )""")
        if version < 4:
            connection.execute("""CREATE TABLE extractions (
            sha256 TEXT NOT NULL REFERENCES file_fingerprints(sha256),
            extractor_version TEXT NOT NULL, pages_json TEXT NOT NULL,
            PRIMARY KEY (sha256, extractor_version)
        )""")
        if version < 5:
            connection.execute("""CREATE TABLE analysis_runs (
            id TEXT PRIMARY KEY, paper_id TEXT NOT NULL REFERENCES papers(id),
            fingerprint TEXT NOT NULL REFERENCES file_fingerprints(sha256),
            cache_key TEXT NOT NULL, model TEXT NOT NULL, instruction_version TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('running', 'completed', 'failed')),
            started_at TEXT NOT NULL, finished_at TEXT, duration_seconds REAL,
            result_json TEXT, failure_type TEXT
        )""")
            connection.execute("CREATE INDEX analysis_cache_idx ON analysis_runs(cache_key, status)")
        if version < 6:
            # Existing topics have never had an explicit review state; do not assume acceptance.
            connection.execute("""ALTER TABLE topics ADD COLUMN review_status TEXT NOT NULL
                               DEFAULT 'proposed' CHECK (review_status IN ('proposed', 'accepted', 'rejected'))""")
        if version < 7:
            _create_agent_trace_schema(connection)
        if version < 8:
            _create_metadata_schema(connection)
        if version < 9:
            _create_openalex_schema(connection, rebuild_metadata=version == 8)
        if version < 10:
            _create_suggestion_schema(connection, rebuild_agent_runs=True)
        if version < 11:
            _create_prompt_schema(connection)
        if version < 12:
            _create_evaluation_schema(connection)
        if version < 13:
            _create_citation_schema(connection)
        if version < 14:
            connection.execute("""CREATE TABLE IF NOT EXISTS reading_plans (
                id TEXT PRIMARY KEY, created_at TEXT NOT NULL, input_hash TEXT NOT NULL, model TEXT NOT NULL,
                plan_json TEXT NOT NULL, input_tokens INTEGER, output_tokens INTEGER, cost_usd REAL
            )""")  # version 14: reading order of the to-read papers (see reading_planner.py)
        if connection.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("migration would leave broken references")
        connection.execute("PRAGMA user_version = 14")


_AGENT_RUNS_COLUMNS = """(
    id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK (kind IN ('analyst', 'mapper', 'scout')),
    paper_id TEXT REFERENCES papers(id), analysis_run_id TEXT,
    model TEXT NOT NULL, instruction_version TEXT, status TEXT NOT NULL,
    started_at TEXT NOT NULL, finished_at TEXT, duration_seconds REAL, turns INTEGER,
    input_tokens INTEGER, output_tokens INTEGER,
    cache_read_input_tokens INTEGER, cache_creation_input_tokens INTEGER,
    cost_usd REAL, error TEXT
)"""


def _create_citation_schema(connection: sqlite3.Connection) -> None:
    """Citations between library papers, and extraction warnings per page (schema version 13).

    - `external_works.references_json`: the OpenAlex IDs of the works a paper
      cites, fetched once (a published reference list does not change) and
      reused by the reading scout instead of asking OpenAlex every refresh.
    - `paper_citations`: "paper A cites paper B", both in the library, derived
      deterministically from those lists. Rebuilt whenever papers are added.
    - `extractions.warnings_json`: reader warnings by page (e.g. pypdf skipping
      content on one figure-heavy page). Such an extraction is now kept, and
      the warning is passed to the analyst as a stated limitation, instead of
      rejecting the whole paper.
    """
    _add_column(connection, "external_works", "references_json TEXT")
    connection.execute("""CREATE TABLE IF NOT EXISTS paper_citations (
        citing_paper_id TEXT NOT NULL REFERENCES papers(id), cited_paper_id TEXT NOT NULL REFERENCES papers(id),
        source TEXT NOT NULL CHECK (source IN ('openalex')),
        PRIMARY KEY (citing_paper_id, cited_paper_id)
    )""")
    _add_column(connection, "extractions", "warnings_json TEXT")


def _add_column(connection: sqlite3.Connection, table: str, definition: str) -> None:
    """Add a column unless the table already has it (or does not exist in a partial test database)."""
    existing = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
    if existing and definition.split()[0] not in existing:
        connection.execute(f"ALTER TABLE {table} ADD COLUMN {definition}")


def _create_evaluation_schema(connection: sqlite3.Connection) -> None:
    """What is needed to measure the scout (schema version 12).

    - `suggestion_feedback`: the reader's rating of a suggested work (useful,
      not for me, already known), from the prompts window. One row per
      rating; the newest counts. Adoption (the PDF added to the library) is
      not stored here: it is read from `external_works` when needed.
    - `suggestion_runs.input_json`: everything the scout received in that
      refresh (candidates with abstracts, reader lines, library, earlier
      suggestions) plus the results of its own searches, so the same refresh
      can be replayed later with another model or other instructions.
    """
    connection.execute("""CREATE TABLE suggestion_feedback (
        work_id TEXT NOT NULL, run_id TEXT REFERENCES suggestion_runs(id),
        verdict TEXT NOT NULL CHECK (verdict IN ('useful', 'not_useful', 'known')),
        rated_at TEXT NOT NULL
    )""")
    connection.execute("CREATE INDEX suggestion_feedback_work_idx ON suggestion_feedback(work_id)")
    connection.execute("ALTER TABLE suggestion_runs ADD COLUMN input_json TEXT")


def _create_prompt_schema(connection: sqlite3.Connection) -> None:
    """The reader's own prompts, and where each suggestion came from (schema version 11).

    - `reader_prompts`: the goal ("what I want to do", one active version at a
      time, older versions kept) and free notes ("I loved this theme"),
      written in the prompts window. Nothing is deleted: a note can only be
      switched off, so the full list of prompts stays visible.
    - `suggestions` gains `sources_json` (which searches found the work:
      library citations, the scout's OpenAlex searches, Undermind) and
      `basis_kind` (what motivated it: goal, note or CV profile), and the kind
      "explore" for suggestions that open a theme from the reader's prompts.
    - `scout_prompts.answer` may be "prompt": a refresh started by a new prompt
      rather than by the weekly question.
    Both tables are rebuilt because SQLite cannot alter a CHECK constraint;
    nothing references them, so their rows are simply copied.
    """
    connection.execute("""CREATE TABLE reader_prompts (
        id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK (kind IN ('goal', 'note')),
        text TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        active INTEGER NOT NULL CHECK (active IN (0, 1))
    )""")
    connection.execute("ALTER TABLE suggestions RENAME TO suggestions_v10")
    connection.execute("DROP INDEX IF EXISTS suggestions_work_idx")
    connection.execute(_SUGGESTIONS_TABLE)
    connection.execute("""INSERT INTO suggestions (run_id, work_id, title, first_author, year, doi, oa_url, venue,
        kind, reason, abstract_quote, profile_basis, from_papers_json, ties_json, score, suggested_at, expires_at,
        sources_json, basis_kind)
        SELECT run_id, work_id, title, first_author, year, doi, oa_url, venue, kind, reason, abstract_quote,
        profile_basis, from_papers_json, ties_json, score, suggested_at, expires_at, '["library"]',
        CASE WHEN profile_basis LIKE '%' THEN 'goal' END FROM suggestions_v10""")
    connection.execute("DROP TABLE suggestions_v10")
    connection.execute("CREATE INDEX suggestions_work_idx ON suggestions(work_id)")
    connection.execute("ALTER TABLE scout_prompts RENAME TO scout_prompts_v10")
    connection.execute("""CREATE TABLE scout_prompts (
        asked_at TEXT NOT NULL, answer TEXT NOT NULL CHECK (answer IN ('refresh', 'keep', 'later', 'prompt'))
    )""")
    connection.execute("INSERT INTO scout_prompts SELECT * FROM scout_prompts_v10")
    connection.execute("DROP TABLE scout_prompts_v10")


_SUGGESTIONS_TABLE = """CREATE TABLE suggestions (
    run_id TEXT NOT NULL REFERENCES suggestion_runs(id), work_id TEXT NOT NULL,
    title TEXT NOT NULL, first_author TEXT, year INTEGER, doi TEXT, oa_url TEXT, venue TEXT,
    kind TEXT NOT NULL CHECK (kind IN ('deepen', 'prepare', 'fill_gap', 'explore')),
    reason TEXT NOT NULL, abstract_quote TEXT NOT NULL, profile_basis TEXT,
    from_papers_json TEXT NOT NULL, ties_json TEXT NOT NULL, score REAL,
    suggested_at TEXT NOT NULL, expires_at TEXT NOT NULL,
    sources_json TEXT NOT NULL DEFAULT '["library"]',
    basis_kind TEXT CHECK (basis_kind IN ('goal', 'note', 'profile')),
    PRIMARY KEY (run_id, work_id)
)"""


def _create_suggestion_schema(connection: sqlite3.Connection, rebuild_agent_runs: bool) -> None:
    """Tables for the reading scout and the reader's profile (schema version 10).

    - `suggestion_runs`: one row per refresh, with how many works were considered.
    - `suggestions`: every suggestion ever made, one row per work per refresh, so
      the full history survives after a suggestion leaves the vault map. A work
      suggested again in a later refresh gets a new row.
    - `scout_prompts`: the answers to "refresh the suggestions?" (refresh, keep
      the current ones, ask later), which pace the next question.
    - `profiles`: the reader profile built from the CV (personal data removed
      before the model call), one row per CV version, with only verified items.
    - `agent_runs.kind` may now be 'scout'. SQLite cannot alter a CHECK
      constraint, so the table is copied into a new one (foreign keys to it are
      kept by name; see initialize_database).
    """
    if rebuild_agent_runs:
        connection.execute("CREATE TABLE agent_runs_v10 " + _AGENT_RUNS_COLUMNS)
        connection.execute("INSERT INTO agent_runs_v10 SELECT * FROM agent_runs")
        connection.execute("DROP TABLE agent_runs")
        connection.execute("ALTER TABLE agent_runs_v10 RENAME TO agent_runs")
        connection.execute("CREATE INDEX agent_runs_analysis_idx ON agent_runs(analysis_run_id)")
    connection.execute("""CREATE TABLE suggestion_runs (
        id TEXT PRIMARY KEY, source TEXT NOT NULL CHECK (source IN ('openalex', 'undermind')),
        started_at TEXT NOT NULL, finished_at TEXT,
        status TEXT NOT NULL CHECK (status IN ('running', 'completed', 'failed')),
        considered INTEGER, candidates INTEGER, agent_run_id TEXT REFERENCES agent_runs(id), error TEXT
    )""")
    connection.execute("""CREATE TABLE suggestions (
        run_id TEXT NOT NULL REFERENCES suggestion_runs(id), work_id TEXT NOT NULL,
        title TEXT NOT NULL, first_author TEXT, year INTEGER, doi TEXT, oa_url TEXT, venue TEXT,
        kind TEXT NOT NULL CHECK (kind IN ('deepen', 'prepare', 'fill_gap')),
        reason TEXT NOT NULL, abstract_quote TEXT NOT NULL, profile_basis TEXT,
        from_papers_json TEXT NOT NULL, ties_json TEXT NOT NULL, score REAL,
        suggested_at TEXT NOT NULL, expires_at TEXT NOT NULL,
        PRIMARY KEY (run_id, work_id)
    )""")
    connection.execute("CREATE INDEX suggestions_work_idx ON suggestions(work_id)")
    connection.execute("""CREATE TABLE scout_prompts (
        asked_at TEXT NOT NULL, answer TEXT NOT NULL CHECK (answer IN ('refresh', 'keep', 'later'))
    )""")
    connection.execute("""CREATE TABLE profiles (
        id TEXT PRIMARY KEY, cv_sha256 TEXT NOT NULL, created_at TEXT NOT NULL, model TEXT NOT NULL,
        profile_json TEXT NOT NULL, redactions INTEGER NOT NULL, dropped_items INTEGER NOT NULL,
        input_tokens INTEGER, output_tokens INTEGER, cost_usd REAL
    )""")


def _create_openalex_schema(connection: sqlite3.Connection, rebuild_metadata: bool) -> None:
    """Link papers to OpenAlex works and record where each topic comes from.

    - `external_works`: the OpenAlex work matched to a paper, how it was matched
      (DOI, arXiv ID or exact title) and its keywords.
    - `topic_sources`: for topics imported from an external classification, the
      source, its ID, the level in its hierarchy (domain, field, subfield,
      topic) and the broader topic. Topics without a row here were proposed by
      our own mapper.
    - `paper_metadata.source` may now also be "openalex".
    """
    connection.execute("""CREATE TABLE external_works (
        paper_id TEXT PRIMARY KEY REFERENCES papers(id), source TEXT NOT NULL CHECK (source IN ('openalex')),
        external_id TEXT NOT NULL, doi TEXT, publication_year INTEGER, title TEXT NOT NULL,
        matched_by TEXT NOT NULL CHECK (matched_by IN ('doi', 'arxiv', 'title')),
        keywords_json TEXT NOT NULL, fetched_at TEXT NOT NULL
    )""")
    connection.execute("""CREATE TABLE topic_sources (
        topic_id TEXT PRIMARY KEY REFERENCES topics(id), source TEXT NOT NULL CHECK (source IN ('openalex')),
        external_id TEXT NOT NULL UNIQUE, level TEXT NOT NULL CHECK (level IN ('domain', 'field', 'subfield', 'topic')),
        parent_topic_id TEXT REFERENCES topics(id)
    )""")
    if rebuild_metadata:
        # A version 8 table only allows 'model' and 'manual'. SQLite cannot alter a
        # CHECK constraint, so the table is rebuilt with its rows. (Older databases
        # get the new table directly from _create_metadata_schema.)
        connection.execute("ALTER TABLE paper_metadata RENAME TO paper_metadata_v8")
        connection.execute(_PAPER_METADATA_TABLE)
        connection.execute("INSERT INTO paper_metadata SELECT * FROM paper_metadata_v8")
        connection.execute("DROP TABLE paper_metadata_v8")


_PAPER_METADATA_TABLE = """CREATE TABLE paper_metadata (
    paper_id TEXT PRIMARY KEY REFERENCES papers(id), title TEXT NOT NULL,
    first_author TEXT, year INTEGER,
    source TEXT NOT NULL CHECK (source IN ('model', 'manual', 'openalex')), updated_at TEXT NOT NULL
)"""


def _create_metadata_schema(connection: sqlite3.Connection) -> None:
    """Create tables for readable paper metadata and an undo log of file renames.

    Metadata lives apart from `papers` so its provenance is explicit: `source`
    is "model" (extracted from page 1 and checked against its text), "manual"
    (set by the user, never overwritten automatically) or "openalex".
    """
    connection.execute(_PAPER_METADATA_TABLE)
    connection.execute("""CREATE TABLE file_renames (
        id INTEGER PRIMARY KEY, paper_id TEXT NOT NULL REFERENCES papers(id),
        old_path TEXT NOT NULL, new_path TEXT NOT NULL, renamed_at TEXT NOT NULL, undone_at TEXT
    )""")


def _create_agent_trace_schema(connection: sqlite3.Connection) -> None:
    """Create tables that record every agent run and each of its turns.

    A trace answers "what did the agent do, and what did it cost?" without
    storing page text twice: tool arguments are kept short (see
    agent_loop.summarize_arguments). Steps are written as they happen, so an
    interrupted run still leaves a readable partial trace.
    """
    connection.execute("""CREATE TABLE agent_runs (
        id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK (kind IN ('analyst', 'mapper')),
        paper_id TEXT REFERENCES papers(id), analysis_run_id TEXT,
        model TEXT NOT NULL, instruction_version TEXT, status TEXT NOT NULL,
        started_at TEXT NOT NULL, finished_at TEXT, duration_seconds REAL, turns INTEGER,
        input_tokens INTEGER, output_tokens INTEGER,
        cache_read_input_tokens INTEGER, cache_creation_input_tokens INTEGER,
        cost_usd REAL, error TEXT
    )""")
    connection.execute("""CREATE TABLE agent_steps (
        run_id TEXT NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
        step_index INTEGER NOT NULL, stop_reason TEXT,
        input_tokens INTEGER, output_tokens INTEGER,
        cache_read_input_tokens INTEGER, cache_creation_input_tokens INTEGER,
        duration_seconds REAL, tool_calls_json TEXT NOT NULL,
        PRIMARY KEY (run_id, step_index)
    )""")
    connection.execute("CREATE INDEX agent_runs_analysis_idx ON agent_runs(analysis_run_id)")


def _create_knowledge_schema(connection: sqlite3.Connection) -> None:
        """Create topic, relation and evidence tables with reference checks."""
        connection.execute("""CREATE TABLE topics (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, definition TEXT NOT NULL
        )""")
        connection.execute("""CREATE TABLE topic_aliases (
            topic_id TEXT NOT NULL REFERENCES topics(id) ON DELETE CASCADE,
            position INTEGER NOT NULL, alias TEXT NOT NULL,
            PRIMARY KEY (topic_id, position)
        )""")
        connection.execute("""CREATE TABLE relationships (
            id TEXT PRIMARY KEY, paper_source TEXT REFERENCES papers(id),
            topic_source TEXT REFERENCES topics(id), target TEXT NOT NULL REFERENCES topics(id),
            relation_type TEXT NOT NULL, provenance TEXT NOT NULL, review_status TEXT NOT NULL,
            CHECK ((relation_type = 'covers' AND paper_source IS NOT NULL AND topic_source IS NULL)
                OR (relation_type IN ('related', 'prerequisite') AND paper_source IS NULL
                    AND topic_source IS NOT NULL AND topic_source != target)),
            CHECK (review_status IN ('proposed', 'accepted', 'rejected'))
        )""")
        connection.execute("""CREATE TABLE relationship_evidence (
            relationship_id TEXT NOT NULL REFERENCES relationships(id) ON DELETE CASCADE,
            position INTEGER NOT NULL, paper_id TEXT NOT NULL REFERENCES papers(id),
            passage TEXT NOT NULL, location TEXT NOT NULL,
            PRIMARY KEY (relationship_id, position)
        )""")


def save_paper(connection: sqlite3.Connection, paper: Paper) -> None:
    """Insert or replace a paper and its paths atomically; commits the transaction.

    Use a dedicated connection without unrelated pending changes. Same-ID saves
    replace the full record; no duplicate detection or concurrency merging occurs.
    """
    if not isinstance(paper, Paper):
        raise ValueError("paper must be a Paper")
    # Upsert the record and replace its ordered paths in the same transaction.
    with connection:
        connection.execute("""INSERT INTO papers
            (id, reading_status, title, doi, arxiv_id, analysis_scope)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET reading_status=excluded.reading_status,
              title=excluded.title, doi=excluded.doi, arxiv_id=excluded.arxiv_id,
              analysis_scope=excluded.analysis_scope""",
            (str(paper.id), paper.reading_status.value, paper.title, paper.doi,
             paper.arxiv_id, paper.analysis_scope.value))
        connection.execute("DELETE FROM paper_sources WHERE paper_id = ?", (str(paper.id),))
        connection.executemany("INSERT INTO paper_sources (paper_id, position, path) VALUES (?, ?, ?)",
                               ((str(paper.id), i, path) for i, path in enumerate(paper.source_files)))


def get_paper(connection: sqlite3.Connection, paper_id: UUID) -> Paper | None:
    """Read a paper by ID, returning None if it is absent."""
    if not isinstance(paper_id, UUID):
        raise ValueError("paper_id must be a UUID")
    row = connection.execute("""SELECT id, reading_status, title, doi, arxiv_id, analysis_scope
                                FROM papers WHERE id = ?""", (str(paper_id),)).fetchone()
    if row is None:
        return None
    paths = connection.execute("SELECT path FROM paper_sources WHERE paper_id = ? ORDER BY position",
                               (str(paper_id),)).fetchall()
    return Paper(id=UUID(row[0]), reading_status=ReadingStatus(row[1]), title=row[2],
                 doi=row[3], arxiv_id=row[4], analysis_scope=AnalysisScope(row[5]),
                 source_files=tuple(path[0] for path in paths))


def _require_foreign_keys(connection: sqlite3.Connection) -> None:
    """Require reference checks before writing dependent records."""
    if not connection.execute("PRAGMA foreign_keys").fetchone()[0]:
        raise ValueError("foreign keys must be enabled; use open_database")


def save_topic(connection: sqlite3.Connection, topic: Topic) -> None:
    """Save the full topic and aliases atomically, committing the transaction."""
    _require_foreign_keys(connection)
    if not isinstance(topic, Topic):
        raise ValueError("topic must be a Topic")
    with connection:
        connection.execute("""INSERT INTO topics (id, name, definition, review_status) VALUES (?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET name=excluded.name, definition=excluded.definition,
            review_status=excluded.review_status""",
            (str(topic.id), topic.name, topic.definition, topic.review_status.value))
        connection.execute("DELETE FROM topic_aliases WHERE topic_id = ?", (str(topic.id),))
        connection.executemany("INSERT INTO topic_aliases VALUES (?, ?, ?)",
                               ((str(topic.id), i, alias) for i, alias in enumerate(topic.aliases)))


def get_topic(connection: sqlite3.Connection, topic_id: UUID) -> Topic | None:
    """Reconstruct a topic and its ordered aliases, or return None."""
    if not isinstance(topic_id, UUID):
        raise ValueError("topic_id must be a UUID")
    row = connection.execute("SELECT name, definition, review_status FROM topics WHERE id = ?", (str(topic_id),)).fetchone()
    if row is None:
        return None
    aliases = connection.execute("SELECT alias FROM topic_aliases WHERE topic_id = ? ORDER BY position",
                                 (str(topic_id),)).fetchall()
    return Topic(id=topic_id, name=row[0], definition=row[1], aliases=tuple(a[0] for a in aliases),
                 review_status=ReviewStatus(row[2]))


def search_topics(connection: sqlite3.Connection, query: str, limit: int = 10) -> tuple[Topic, ...]:
    """Find up to 50 accepted topics by literal name or alias substring.

    SQLite LIKE matches ASCII case-insensitively; non-ASCII case is exact.
    Results are candidates only and do not imply a conceptual relationship.
    """
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must be nonblank")
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("limit must be between 1 and 50")
    # Escape SQL wildcards so user input is treated as literal text.
    term = query.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    pattern = f"%{term}%"
    rows = connection.execute("""SELECT id FROM topics t WHERE review_status='accepted' AND
        (name LIKE ? ESCAPE '\\' OR EXISTS (SELECT 1 FROM topic_aliases a
        WHERE a.topic_id=t.id AND a.alias LIKE ? ESCAPE '\\'))
        ORDER BY name COLLATE NOCASE, id LIMIT ?""", (pattern, pattern, limit)).fetchall()
    return tuple(get_topic(connection, UUID(row[0])) for row in rows)


def save_relationship(connection: sqlite3.Connection, relationship: Relationship) -> None:
    """Save a relationship and evidence atomically; referenced records must exist."""
    _require_foreign_keys(connection)
    if not isinstance(relationship, Relationship):
        raise ValueError("relationship must be a Relationship")
    # Separate source columns let SQLite enforce paper and topic references.
    paper_source = str(relationship.source.id) if relationship.source.kind == EntityType.PAPER else None
    topic_source = str(relationship.source.id) if relationship.source.kind == EntityType.TOPIC else None
    with connection:
        connection.execute("""INSERT INTO relationships
            (id, paper_source, topic_source, target, relation_type, provenance, review_status)
            VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET
            paper_source=excluded.paper_source, topic_source=excluded.topic_source,
            target=excluded.target, relation_type=excluded.relation_type,
            provenance=excluded.provenance, review_status=excluded.review_status""",
            (str(relationship.id), paper_source, topic_source, str(relationship.target.id),
             relationship.relation_type.value, relationship.provenance, relationship.review_status.value))
        # Replace evidence together with the relationship; rollback preserves both on error.
        connection.execute("DELETE FROM relationship_evidence WHERE relationship_id = ?", (str(relationship.id),))
        connection.executemany("INSERT INTO relationship_evidence VALUES (?, ?, ?, ?, ?)",
            ((str(relationship.id), i, str(e.paper_id), e.passage, e.location)
             for i, e in enumerate(relationship.evidence)))


def get_relationship(connection: sqlite3.Connection, relationship_id: UUID) -> Relationship | None:
    """Reconstruct a relationship and its ordered evidence, or return None."""
    if not isinstance(relationship_id, UUID):
        raise ValueError("relationship_id must be a UUID")
    row = connection.execute("""SELECT paper_source, topic_source, target, relation_type, provenance,
        review_status FROM relationships WHERE id = ?""", (str(relationship_id),)).fetchone()
    if row is None:
        return None
    evidence_rows = connection.execute("""SELECT paper_id, passage, location FROM relationship_evidence
        WHERE relationship_id = ? ORDER BY position""", (str(relationship_id),)).fetchall()
    source = EntityRef(EntityType.PAPER, UUID(row[0])) if row[0] else EntityRef(EntityType.TOPIC, UUID(row[1]))
    return Relationship(id=relationship_id, source=source, target=EntityRef(EntityType.TOPIC, UUID(row[2])),
                        relation_type=RelationType(row[3]), provenance=row[4], review_status=ReviewStatus(row[5]),
                        evidence=tuple(Evidence(UUID(e[0]), e[1], e[2]) for e in evidence_rows))
