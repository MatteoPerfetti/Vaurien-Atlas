"""Inspect and explicitly accept or reject topic and relationship proposals."""

import sqlite3
from uuid import UUID

from vaurien_atlas.core.knowledge import ReviewStatus
from vaurien_atlas.core.storage import _require_foreign_keys, get_relationship, get_topic


def list_proposals(connection: sqlite3.Connection, limit: int = 50) -> dict:
    """Return pending objects with their definitions and supporting evidence."""
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    topics = connection.execute("SELECT id FROM topics WHERE review_status='proposed' ORDER BY name, id LIMIT ?", (limit,)).fetchall()
    relations = connection.execute("SELECT id FROM relationships WHERE review_status='proposed' ORDER BY id LIMIT ?", (limit,)).fetchall()
    return {"topics": [get_topic(connection, UUID(row[0])) for row in topics],
            "relationships": [get_relationship(connection, UUID(row[0])) for row in relations]}


SHORT_ID = 8  # characters of a UUID shown in listings; enough to be unique in a personal library


def format_proposals(connection: sqlite3.Connection) -> str:
    """A readable review list: each proposed topic with its definition, papers and quotations.

    Short IDs in brackets can be passed to `decide_many`. Links to topics that
    are already accepted are listed separately, since only they can be decided alone.
    """
    from vaurien_atlas.ingest.paper_metadata import display_name, get_metadata

    def paper_name(paper_id: str) -> str:
        return display_name(get_metadata(connection, paper_id)) or f"paper {paper_id[:SHORT_ID]}"

    def links_to(topic_id: str):
        return connection.execute("""SELECT r.id, r.paper_source, e.passage, e.location FROM relationships r
            JOIN relationship_evidence e ON e.relationship_id=r.id AND e.position=0
            WHERE r.target=? AND r.review_status='proposed' ORDER BY r.id""", (topic_id,)).fetchall()

    lines = []
    topics = connection.execute("""SELECT id, name, definition FROM topics WHERE review_status='proposed'
                                   ORDER BY name COLLATE NOCASE""").fetchall()
    lines.append(f"Proposed topics ({len(topics)}):")
    for topic_id, name, definition in topics:
        short = definition if len(definition) <= 220 else definition[:217] + "..."
        lines += ["", f"[{topic_id[:SHORT_ID]}] {name}", f"    {short}"]
        for link_id, paper_id, passage, location in links_to(topic_id):
            lines.append(f"    link [{link_id[:SHORT_ID]}] {paper_name(paper_id)}: \"{' '.join(passage.split())}\" ({location})")
    orphan_links = connection.execute("""SELECT r.id, r.paper_source, t.name, e.passage, e.location FROM relationships r
        JOIN topics t ON t.id=r.target AND t.review_status='accepted'
        JOIN relationship_evidence e ON e.relationship_id=r.id AND e.position=0
        WHERE r.review_status='proposed' ORDER BY t.name""").fetchall()
    if orphan_links:
        lines += ["", f"Proposed links to accepted topics ({len(orphan_links)}):"]
        for link_id, paper_id, topic_name, passage, location in orphan_links:
            lines.append(f"[{link_id[:SHORT_ID]}] {paper_name(paper_id)} -> {topic_name}: "
                         f"\"{' '.join(passage.split())}\" ({location})")
    if not topics and not orphan_links:
        return "Nothing to review."
    lines += ["", "Decide with: review-decide --accept ID,ID --reject ID --with-links"]
    return "\n".join(lines)


def decide_many(connection: sqlite3.Connection, *, accept: list[str], reject: list[str],
                with_links: bool = False) -> list[str]:
    """Apply several decisions given as short IDs; topics first, so their links can follow.

    With `with_links`, deciding a topic applies the same decision to its
    proposed links. Returns one line per decision taken.
    """
    from vaurien_atlas.ingest.library import resolve_id

    def resolve(prefix: str) -> tuple[str, str]:
        found = []
        for kind, table in (("topic", "topics"), ("relationship", "relationships")):
            try:
                found.append((kind, resolve_id(connection, table, prefix)))
            except ValueError:
                pass
        if len(found) != 1:
            raise ValueError(f"ID {prefix!r} does not identify exactly one proposal")
        return found[0]

    if set(accept) & set(reject):
        raise ValueError("the same ID cannot be accepted and rejected")
    items = [(resolve(p), ReviewStatus.ACCEPTED) for p in accept] + [(resolve(p), ReviewStatus.REJECTED) for p in reject]
    done = []
    for (kind, item_id), decision in sorted(items, key=lambda item: item[0][0] != "topic"):
        decide(connection, kind, UUID(item_id), decision)
        done.append(f"{kind} {item_id[:SHORT_ID]}: {decision.value}")
        if kind == "topic" and with_links:
            for (link_id,) in connection.execute("""SELECT id FROM relationships WHERE target=?
                    AND review_status='proposed'""", (item_id,)).fetchall():
                decide(connection, "relationship", UUID(link_id), decision)
                done.append(f"  link {link_id[:SHORT_ID]}: {decision.value}")
    return done


def reject_all_proposed(connection: sqlite3.Connection) -> tuple[int, int]:
    """Reject every pending topic and link at once; returns (topics, links) rejected.

    Used to archive a whole generation of proposals (for example after moving
    to OpenAlex topics). Rejected records stay in the database with their
    provenance, so they can still be compared or inspected.
    """
    _require_foreign_keys(connection)
    with connection:
        links = connection.execute("UPDATE relationships SET review_status='rejected' WHERE review_status='proposed'").rowcount
        topics = connection.execute("UPDATE topics SET review_status='rejected' WHERE review_status='proposed'").rowcount
    return topics, links


def decide(connection: sqlite3.Connection, kind: str, item_id: UUID, decision: ReviewStatus) -> None:
    """Apply one explicit decision atomically; reviewed records are not overwritten."""
    _require_foreign_keys(connection)
    if connection.in_transaction:
        raise ValueError("review requires a connection without pending changes")
    if kind not in ("topic", "relationship") or not isinstance(item_id, UUID):
        raise ValueError("invalid review item")
    if decision not in (ReviewStatus.ACCEPTED, ReviewStatus.REJECTED) or not isinstance(decision, ReviewStatus):
        raise ValueError("decision must be accepted or rejected")
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        if kind == "topic":
            item = get_topic(connection, item_id)
            table = "topics"
        else:
            item = get_relationship(connection, item_id)
            table = "relationships"
            if item and decision == ReviewStatus.ACCEPTED:
                # A link cannot become accepted while any topic is unreviewed.
                for endpoint in (item.source, item.target):
                    if endpoint.kind.value == "topic":
                        topic = get_topic(connection, endpoint.id)
                        if not topic or topic.review_status != ReviewStatus.ACCEPTED:
                            raise ValueError("accept all linked topics before accepting a relationship")
        if item is None or item.review_status != ReviewStatus.PROPOSED:
            raise ValueError("item is missing or was already reviewed")
        connection.execute(f"UPDATE {table} SET review_status=? WHERE id=? AND review_status='proposed'",
                           (decision.value, str(item_id)))
