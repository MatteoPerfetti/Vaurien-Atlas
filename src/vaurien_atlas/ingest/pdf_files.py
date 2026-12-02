"""Rename registered PDFs to readable names ("Author Year - Title.pdf"), reversibly.

This is the only module that touches the user's original files, so it is
deliberately cautious:
- A dry run is the default; nothing moves without an explicit `apply`.
- Only files inside a folder the user names are considered.
- A file is renamed only if its bytes still match the fingerprint registered
  for that paper. An annotated or replaced file is skipped and reported,
  because there is no certainty it is the same document.
- A rename never overwrites anything: if the new name exists, the file is skipped.
- Only the name changes; the file stays in the same folder and its content is
  untouched, so the paper keeps its identity (identity is the content hash).
- Each rename updates the database paths in the same step (undoing the rename
  if the database update fails) and is logged in `file_renames`, so `undo`
  can restore the original names.

Programs that refer to these files by path (a reference manager, a PDF
reader's recent files) will lose track of renamed files.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from vaurien_atlas.outputs.obsidian_export import safe_filename
from vaurien_atlas.ingest.paper_metadata import display_name, get_metadata

MAX_FILE_NAME_CHARS = 120


@dataclass
class Rename:
    paper_id: str
    old_path: str
    new_path: str | None
    action: str  # "rename" or "skip"
    reason: str = ""


def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        for block in iter(lambda: file.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _inside(path: str, folder: Path) -> bool:
    return folder in Path(path).resolve().parents


def _db_path(path: str) -> str:
    """Paths are stored as ingestion stores them: resolved and case-normalised."""
    return os.path.normcase(str(Path(path).resolve()))


def plan_renames(connection: sqlite3.Connection, folder: str | Path) -> list[Rename]:
    """Work out every rename under `folder` without touching any file."""
    folder = Path(folder).resolve()
    if not folder.is_dir():
        raise ValueError("folder not found")
    plans: list[Rename] = []
    claimed: set[str] = set()
    for paper_id, stored in connection.execute(
            "SELECT paper_id, path FROM paper_sources ORDER BY paper_id, position").fetchall():
        if not _inside(stored, folder):
            continue
        name = display_name(get_metadata(connection, paper_id))
        if not name:
            plans.append(Rename(paper_id, stored, None, "skip", "no title yet (run extract-titles or set-title)"))
            continue
        if not os.path.isfile(stored):
            plans.append(Rename(paper_id, stored, None, "skip", "file not found at its recorded path"))
            continue
        real = os.path.realpath(stored)  # actual letter case on Windows
        owner = connection.execute("SELECT paper_id FROM file_fingerprints WHERE sha256=?",
                                   (_sha256(real),)).fetchone()
        if not owner or owner[0] != paper_id:
            plans.append(Rename(paper_id, real, None, "skip",
                                "content changed since import (for example annotated); not renamed"))
            continue
        target = str(Path(real).with_name(safe_filename(name, MAX_FILE_NAME_CHARS) + ".pdf"))
        if Path(real).name == Path(target).name:
            continue  # already has its readable name
        key = os.path.normcase(target)
        same_file = os.path.normcase(real) == key  # only the letter case differs
        if key in claimed or (os.path.exists(target) and not same_file):
            plans.append(Rename(paper_id, real, target, "skip", "a file with the new name already exists"))
            continue
        claimed.add(key)
        plans.append(Rename(paper_id, real, target, "rename"))
    return plans


def _move(connection: sqlite3.Connection, paper_id: str, old: str, new: str) -> None:
    """Rename one file and its database paths together; restore the name if the database fails."""
    os.rename(old, new)
    try:
        with connection:
            connection.execute("UPDATE imported_paths SET path=? WHERE path=?", (_db_path(new), _db_path(old)))
            connection.execute("UPDATE paper_sources SET path=? WHERE paper_id=? AND path=?",
                               (_db_path(new), paper_id, _db_path(old)))
    except BaseException:
        os.rename(new, old)
        raise


def apply_renames(connection: sqlite3.Connection, plans: list[Rename]) -> list[Rename]:
    """Carry out planned renames and log each one for undo. Returns the renames done."""
    if connection.in_transaction:
        raise ValueError("renaming requires a connection without pending changes")
    done = []
    for plan in plans:
        if plan.action != "rename":
            continue
        _move(connection, plan.paper_id, plan.old_path, plan.new_path)
        with connection:
            connection.execute("""INSERT INTO file_renames (paper_id, old_path, new_path, renamed_at)
                VALUES (?, ?, ?, ?)""", (plan.paper_id, plan.old_path, plan.new_path,
                                         datetime.now(timezone.utc).isoformat()))
        done.append(plan)
    return done


def undo_renames(connection: sqlite3.Connection, *, apply: bool = False) -> list[Rename]:
    """Restore original names, newest first; a dry run unless `apply`."""
    plans = []
    for rename_id, paper_id, old, new in connection.execute("""SELECT id, paper_id, old_path, new_path
            FROM file_renames WHERE undone_at IS NULL ORDER BY id DESC""").fetchall():
        if not os.path.isfile(new):
            plans.append(Rename(paper_id, new, old, "skip", "renamed file not found"))
            continue
        if os.path.exists(old) and os.path.normcase(old) != os.path.normcase(new):
            plans.append(Rename(paper_id, new, old, "skip", "a file with the original name exists"))
            continue
        plans.append(Rename(paper_id, new, old, "rename"))
        if apply:
            _move(connection, paper_id, new, old)
            with connection:
                connection.execute("UPDATE file_renames SET undone_at=? WHERE id=?",
                                   (datetime.now(timezone.utc).isoformat(), rename_id))
    return plans
