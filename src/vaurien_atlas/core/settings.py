"""Optional local settings, so commands do not need the same paths every time.

The file `settings.local.toml` sits in the repository root and is ignored by
git, because it holds personal paths. Copy `settings.example.toml` to create
it. Relative paths are resolved against the repository root. Command-line
options always win over settings.

    [paths]
    database = "data/atlas.sqlite3"
    export_vault = "C:/Users/me/Documents/My vault"
    read_papers = "C:/Users/me/Papers/Read"          # papers already read
    queued_papers = "C:/Users/me/Papers/To read"     # papers still to read

    [profile]                                        # optional, for the reading scout
    cv = "C:/Users/me/Papers/CV.pdf"                 # read locally; personal data removed before any model call
    redact_names = ["Ada", "Lovelace"]               # words removed from the CV text (your name)
    goals = "2-3 lines on where you want to go"      # given to the scout as written
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

REPOSITORY = Path(__file__).resolve().parents[3]  # src/vaurien_atlas/core/settings.py -> repository
SETTINGS_FILE = REPOSITORY / "settings.local.toml"
KNOWN_PATHS = ("database", "export_vault", "read_papers", "queued_papers", "extracted_text")


def load_settings(path: Path | None = None) -> dict[str, Any]:
    """Return the configured paths and profile, or an empty dict when no settings file exists."""
    path = path or SETTINGS_FILE
    if not path.is_file():
        return {}
    with open(path, "rb") as file:
        data = tomllib.load(file)
    paths = data.get("paths", {})
    unknown = set(paths) - set(KNOWN_PATHS)
    if unknown:
        raise ValueError(f"unknown settings in [paths]: {', '.join(sorted(unknown))}")
    # Placeholders from the example file are treated as unset.
    settings: dict[str, Any] = {key: str((path.parent / value).resolve()) for key, value in paths.items()
                                if isinstance(value, str) and value.strip() and not value.startswith("path/to")}
    profile = data.get("profile", {})
    unknown = set(profile) - {"cv", "redact_names", "goals", "claude_cli"}
    if unknown:
        raise ValueError(f"unknown settings in [profile]: {', '.join(sorted(unknown))}")
    if isinstance(profile.get("cv"), str) and profile["cv"].strip() and not profile["cv"].startswith("path/to"):
        settings["cv"] = str((path.parent / profile["cv"]).resolve())
    names = profile.get("redact_names", [])
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise ValueError("redact_names must be a list of words")
    settings["redact_names"] = [n.strip() for n in names if n.strip()]
    if isinstance(profile.get("claude_cli"), str) and profile["claude_cli"].strip():
        settings["claude_cli"] = profile["claude_cli"]  # Claude Code executable, for Undermind
    notion = data.get("notion", {})
    if set(notion) - {"page"}:
        raise ValueError(f"unknown settings in [notion]: {', '.join(sorted(set(notion) - {'page'}))}")
    if isinstance(notion.get("page"), str) and notion["page"].strip():
        settings["notion_page"] = notion["page"].strip()  # page rewritten with the library digest
    goals = profile.get("goals")
    if isinstance(goals, str) and goals.strip():
        settings["goals"] = " ".join(goals.split())
    return settings
