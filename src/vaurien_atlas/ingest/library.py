"""Keep the database in step with the user's paper folders.

The user keeps PDFs in two folders: one for papers already read and one for
papers to read. Moving a file from one to the other in the file explorer is
the natural way to say "I have read this". `sync_library` turns that into
reading status:
- a paper with a file in the read folder becomes `read`;
- a paper whose files are only in the to-read folder becomes `queued` if it
  was `read`; finer states set by hand (`reading`, `deferred`) are kept.

Papers are recognised by content (SHA-256), not by name, so a moved or
renamed file is still the same paper; its new path is recorded. Files that
are not in the library yet, or whose content changed after import (for
example a PDF annotated in a reader), are only reported: importing costs a
model run, and an edited file needs `relink-pdf` to say which paper it is.

Nothing here calls a model or modifies a PDF.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from vaurien_atlas.ingest.ingestion import import_pdf
from vaurien_atlas.core.paper import ReadingStatus
from vaurien_atlas.core.storage import _require_foreign_keys


@dataclass
class SyncEntry:
    path: str
    paper_id: str | None
    status: str  # "updated", "unchanged", "new_path", "not_in_library", "changed_since_import"
    detail: str = ""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        for block in iter(lambda: file.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _db_path(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


def resolve_id(connection: sqlite3.Connection, table: str, text: str) -> str:
    """Accept a full UUID or a unique prefix of at least 6 characters (as shown in listings)."""
    if table not in ("papers", "topics", "relationships"):
        raise ValueError("unknown table")
    text = text.strip().lower()
    if len(text) < 6:
        raise ValueError("give at least the first 6 characters of the ID")
    rows = connection.execute(f"SELECT id FROM {table} WHERE id LIKE ?", (text.replace("%", "") + "%",)).fetchall()
    if len(rows) != 1:
        raise ValueError(f"ID prefix {text!r} matches {len(rows)} records in {table}")
    return rows[0][0]


def set_status(connection: sqlite3.Connection, paper_id: str, status: ReadingStatus) -> str:
    """Set a paper's reading status; returns the previous one."""
    row = connection.execute("SELECT reading_status FROM papers WHERE id=?", (paper_id,)).fetchone()
    if row is None:
        raise ValueError("paper not found")
    with connection:
        connection.execute("UPDATE papers SET reading_status=? WHERE id=?", (ReadingStatus(status).value, paper_id))
    return row[0]


def sync_library(connection: sqlite3.Connection, *, read_folder: str, queued_folder: str,
                 dry_run: bool = False) -> list[SyncEntry]:
    """Record moved files and set reading status from the folder each paper is in."""
    _require_foreign_keys(connection)
    folders = {"read": Path(read_folder).resolve(), "queued": Path(queued_folder).resolve()}
    for folder in folders.values():
        if not folder.is_dir():
            raise ValueError(f"folder not found: {folder}")
    entries: list[SyncEntry] = []
    seen: dict[str, set[str]] = {}  # paper ID -> folders it has files in
    for label, folder in folders.items():
        for pdf in sorted(folder.rglob("*.pdf")):
            sha = _sha256(pdf)
            owner = connection.execute("SELECT paper_id FROM file_fingerprints WHERE sha256=?", (sha,)).fetchone()
            if owner is None:
                known_path = connection.execute("SELECT 1 FROM imported_paths WHERE path=?",
                                                (_db_path(pdf),)).fetchone()
                entries.append(SyncEntry(str(pdf), None, "changed_since_import" if known_path else "not_in_library",
                                         "use relink-pdf to attach it to its paper" if known_path
                                         else "import it with process-pdf"))
                continue
            paper_id = owner[0]
            seen.setdefault(paper_id, set()).add(label)
            recorded = connection.execute("SELECT sha256 FROM imported_paths WHERE path=?", (_db_path(pdf),)).fetchone()
            if recorded is None:
                entries.append(SyncEntry(str(pdf), paper_id, "new_path", "moved or renamed; path recorded"))
                if not dry_run:
                    # Same bytes: import_pdf reuses the paper and only records the new path.
                    import_pdf(connection, pdf, ReadingStatus.QUEUED)
            elif recorded[0] != sha:
                # The file at this path was edited, and its new bytes match a copy already
                # imported for `paper_id`: the identity is certain, so the path follows it.
                entries.append(SyncEntry(str(pdf), paper_id, "path_updated",
                                         "edited file matches an imported copy; path now points to that paper"))
                if not dry_run:
                    _attach_path(connection, _db_path(pdf), sha, paper_id)
    for paper_id, labels in sorted(seen.items()):
        current = connection.execute("SELECT reading_status FROM papers WHERE id=?", (paper_id,)).fetchone()[0]
        if "read" in labels:
            target = "read"
        elif current == "read":
            target = "queued"  # moved back to the to-read folder
        else:
            target = current  # keep "reading" or "deferred" set by hand
        if target != current:
            entries.append(SyncEntry(paper_id, paper_id, "updated", f"{current} -> {target}"))
            if not dry_run:
                set_status(connection, paper_id, ReadingStatus(target))
    return entries


def relink_pdf(connection: sqlite3.Connection, path: str, paper_id: str) -> None:
    """Attach a file whose content changed (e.g. annotated) to an existing paper.

    An explicit user decision: the program cannot prove that an edited file is
    the same paper, so the user says which paper it is. The new fingerprint is
    registered for that paper and the path is pointed at it. Analyses stay
    attached to the paper, so nothing needs re-running.
    """
    _require_foreign_keys(connection)
    pdf = Path(path).resolve(strict=True)
    with open(pdf, "rb") as file:
        if file.read(5) != b"%PDF-":
            raise ValueError("path must refer to a PDF file")
    if not connection.execute("SELECT 1 FROM papers WHERE id=?", (paper_id,)).fetchone():
        raise ValueError("paper not found")
    sha = _sha256(pdf)
    owner = connection.execute("SELECT paper_id FROM file_fingerprints WHERE sha256=?", (sha,)).fetchone()
    if owner:
        raise ValueError("this file is already registered" + (" to that paper" if owner[0] == paper_id else
                                                               " to another paper"))
    with connection:
        connection.execute("INSERT INTO file_fingerprints VALUES (?, ?)", (sha, paper_id))
    _attach_path(connection, _db_path(pdf), sha, paper_id)


def _attach_path(connection: sqlite3.Connection, key: str, sha: str, paper_id: str) -> None:
    """Point a recorded path at `sha` and make it a source of `paper_id` only."""
    with connection:
        connection.execute("INSERT INTO imported_paths VALUES (?, ?) ON CONFLICT(path) DO UPDATE SET sha256=excluded.sha256",
                           (key, sha))
        connection.execute("DELETE FROM paper_sources WHERE path=? AND paper_id != ?", (key, paper_id))
        if not connection.execute("SELECT 1 FROM paper_sources WHERE paper_id=? AND path=?", (paper_id, key)).fetchone():
            position = connection.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM paper_sources WHERE paper_id=?",
                                          (paper_id,)).fetchone()[0]
            connection.execute("INSERT INTO paper_sources VALUES (?, ?, ?)", (paper_id, position, key))
