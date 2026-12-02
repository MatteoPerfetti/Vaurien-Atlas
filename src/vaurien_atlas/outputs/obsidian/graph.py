"""Colour groups in Obsidian's graph settings and bookmarked graph views (opt-in; edits .obsidian/)."""

from __future__ import annotations

import json
from pathlib import Path
from vaurien_atlas.outputs.obsidian.common import GRAPH_GROUPS, _write_atomic


def apply_graph_colors(vault: str | Path) -> bool:
    """Add colour groups (read, to read, topics, suggested) to Obsidian's graph and graph bookmarks.

    This edits `.obsidian/graph.json`, which belongs to the user, so it runs only
    when explicitly requested. It keeps every other setting and every colour
    group not starting with `tag:#vaurien/`, saves a copy as
    `graph.json.vaurien-backup` first, and returns True if anything changed.
    Obsidian keeps settings in memory: close it before running, or the next
    graph change in Obsidian may overwrite these groups.
    """
    path = Path(vault).resolve() / ".obsidian" / "graph.json"
    if not path.parent.is_dir():
        raise ValueError("not an Obsidian vault (no .obsidian folder)")
    current = path.read_text(encoding="utf-8") if path.exists() else "{}"
    data = json.loads(current)
    ours = [{"query": query, "color": {"a": 1, "rgb": rgb}} for query, rgb in GRAPH_GROUPS]
    kept = [g for g in data.get("colorGroups", []) if not str(g.get("query", "")).startswith("tag:#vaurien/")]
    changed = data.get("colorGroups") != kept + ours
    if changed:
        if path.exists():
            _write_atomic(path.with_name("graph.json.vaurien-backup"), current)
        data["colorGroups"] = kept + ours
        _write_atomic(path, json.dumps(data, indent=2))
    # Bookmarked graph views keep their own copy of the colour groups: update those too.
    bookmarks = path.with_name("bookmarks.json")
    if bookmarks.exists():
        saved = bookmarks.read_text(encoding="utf-8")
        marks = json.loads(saved)
        touched = False
        for item in marks.get("items", []):
            options = item.get("options") if item.get("type") == "graph" else None
            if isinstance(options, dict):
                others = [g for g in options.get("colorGroups", [])
                          if not str(g.get("query", "")).startswith("tag:#vaurien/")]
                if options.get("colorGroups") != others + ours:
                    options["colorGroups"] = others + ours
                    touched = True
        if touched:
            _write_atomic(bookmarks.with_name("bookmarks.json.vaurien-backup"), saved)
            _write_atomic(bookmarks, json.dumps(marks, indent=2))
            changed = True
    return changed
