"""Stable entry point for the command line: `python -m vaurien_atlas.cli ...`.

The commands live in vaurien_atlas.app.cli; this module keeps the short name
used by the scheduled task, the desktop shortcut, the docs and `pyproject`.
"""

from vaurien_atlas.app.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
