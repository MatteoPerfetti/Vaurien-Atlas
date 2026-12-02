"""Writing the vault safely: build every note, keep the reader's own text, never overwrite foreign files, remove only unedited orphans, and record everything in the manifest."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from vaurien_atlas.outputs.obsidian.common import (
    BEGIN, DEFAULT_TAIL, END, EXPORT_FOLDER, HISTORY, HOME, MANIFEST_NAME, PAPER_MAP, PROFILE, PROMPTS,
    TOPIC_MAP, _sha, _write_atomic, _yaml,
)
from vaurien_atlas.outputs.obsidian.model import _assign_paths, _collect
from vaurien_atlas.outputs.obsidian.notes import (
    _history_note, _home_note, _paper_note, _profile_note, _prompts_note, _suggestion_note, _topic_note,
)
from vaurien_atlas.outputs.obsidian.canvas import _paper_map, _topic_map


def build_notes(connection: sqlite3.Connection, include_proposed: bool = False,
                goals: str | None = None) -> dict[str, Any]:
    """Return {path relative to the export folder: (frontmatter, body) for notes, or str for raw files}."""
    lib = _collect(connection, include_proposed)
    # The goal saved in the prompts window wins over the one in settings (read only: no import here).
    saved = next((p["text"] for p in lib.reader_prompts if p["kind"] == "goal" and p["active"]), None)
    lib.goals = saved or goals
    _assign_paths(list(lib.papers.values()), "Papers")
    _assign_paths(list(lib.topics.values()), "Topics")
    _assign_paths(lib.suggestions, "Suggestions")
    files: dict[str, Any] = {HOME: _home_note(lib), PAPER_MAP: _paper_map(lib), TOPIC_MAP: _topic_map(lib)}
    files.update({p.path: _paper_note(p, lib) for p in lib.papers.values()})
    files.update({t.path: _topic_note(t, lib) for t in lib.topics.values()})
    files.update({s.path: _suggestion_note(s, lib) for s in lib.suggestions})
    if lib.history or lib.prompts:
        files[HISTORY] = _history_note(lib)
    if lib.profile or lib.goals:
        files[PROFILE] = _profile_note(lib)
    if lib.reader_prompts:
        files[PROMPTS] = _prompts_note(lib)
    return files





@dataclass
class ExportReport:
    created: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    kept_orphans: list[str] = field(default_factory=list)
    kept_edited: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    dry_run: bool = False


def _assemble(front: dict, body: str, before: str = "", after: str = DEFAULT_TAIL) -> str:
    """Frontmatter, the user's text before the block, the generated block, the user's text after it.

    The exact inverse of _split_user_parts, so re-exporting unchanged data
    reproduces the file byte for byte.
    """
    return f"---\n{_yaml(front)}\n---\n{before}{BEGIN}\n{body}\n{END}\n{after}"


def _split_user_parts(text: str) -> tuple[str, str] | None:
    """Return the user's text before and after the generated block, or None if markers are gone."""
    rest = text
    if rest.startswith("---\n"):
        end = rest.find("\n---\n", 4)
        if end == -1:
            return None
        rest = rest[end + 5:]
    begin = rest.find(BEGIN)
    end = rest.find(END, begin + len(BEGIN)) if begin != -1 else -1
    if begin == -1 or end == -1:
        return None
    return rest[:begin], rest[end + len(END):].removeprefix("\n")


def _layout(canvas_text: str) -> list | None:
    """The part of a canvas a user arranges: each card's ID, position and size."""
    try:
        nodes = json.loads(canvas_text).get("nodes", [])
        return sorted((n["id"], n["x"], n["y"], n["width"], n["height"]) for n in nodes)
    except (ValueError, KeyError, TypeError, AttributeError):
        return None  # unreadable: treat as edited and keep it


def _layout_sha(canvas_text: str) -> str | None:
    layout = _layout(canvas_text)
    return _sha(json.dumps(layout)) if layout is not None else None


def export_vault(connection: sqlite3.Connection, vault: str | Path, *, include_proposed: bool = False,
                 dry_run: bool = False, goals: str | None = None) -> ExportReport:
    """Write or update the generated files under `<vault>/Vaurien Atlas/`."""
    vault = Path(vault).resolve()
    if not vault.is_dir():
        raise ValueError("vault folder not found")
    root = vault / EXPORT_FOLDER
    manifest_path = root / MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {"version": 1, "files": {}}
    owned: dict[str, dict] = manifest.get("files", {})
    report = ExportReport(dry_run=dry_run)
    writes: dict[str, str] = {}
    files = build_notes(connection, include_proposed, goals)
    for relative, content in sorted(files.items()):
        target = (root / relative).resolve()
        if root.resolve() not in target.parents:
            raise ValueError("refusing to write outside the export folder")
        raw = isinstance(content, str)
        if not target.exists():
            writes[relative] = content if raw else _assemble(*content)
            report.created.append(relative)
            continue
        if relative not in owned:
            # Same name as a file we did not create: never overwrite it.
            report.conflicts.append(relative)
            continue
        current = target.read_text(encoding="utf-8")
        if raw:
            if current == content:
                report.unchanged.append(relative)
            elif (_sha(current) == owned[relative].get("sha256")
                  or _layout_sha(current) == owned[relative].get("layout_sha256")
                  or _layout(current) == _layout(content)):
                # Unedited since our last export, or only reformatted: Obsidian rewrites a
                # canvas it opens (different indentation, extra edge fields) without any
                # card having moved. The cards are compared with the layout we last wrote,
                # so new papers changing the map do not make it look "edited".
                writes[relative] = content
                report.updated.append(relative)
            else:
                report.kept_edited.append(relative)  # rearranged by the user: keep their version
            continue
        parts = _split_user_parts(current)
        if parts is None:
            report.conflicts.append(relative)  # generated markers were removed by hand
            continue
        new = _assemble(*content, *parts)
        if new == current:
            report.unchanged.append(relative)
        else:
            writes[relative] = new
            report.updated.append(relative)
    removals = []
    for relative, info in sorted(owned.items()):
        if relative in files:
            continue
        target = root / relative
        if not target.exists():
            removals.append(relative)
        elif _sha(target.read_text(encoding="utf-8")) == info.get("sha256"):
            removals.append(relative)
            report.removed.append(relative)
        else:
            report.kept_orphans.append(relative)  # edited since the last export: keep it
    if dry_run:
        return report
    for relative, text in writes.items():
        _write_atomic(root / relative, text)
        owned[relative] = {"sha256": _sha(text)}
        if relative.endswith(".canvas"):
            owned[relative]["layout_sha256"] = _layout_sha(text)
    for relative in removals:
        (root / relative).unlink(missing_ok=True)
        owned.pop(relative, None)
    root.mkdir(parents=True, exist_ok=True)
    _write_atomic(manifest_path, json.dumps({"version": 1, "files": owned}, indent=2, sort_keys=True))
    return report
