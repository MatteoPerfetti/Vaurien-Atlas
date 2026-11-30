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
"""

from __future__ import annotations

import tomllib
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[2]
SETTINGS_FILE = REPOSITORY / "settings.local.toml"
KNOWN_PATHS = ("database", "export_vault", "read_papers", "queued_papers", "extracted_text")


def load_settings(path: Path | None = None) -> dict[str, str]:
    """Return the configured paths, or an empty dict when no settings file exists."""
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
    return {key: str((path.parent / value).resolve()) for key, value in paths.items()
            if isinstance(value, str) and value.strip() and not value.startswith("path/to")}
