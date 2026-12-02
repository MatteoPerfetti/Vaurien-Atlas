"""Command line for every Vaurien Atlas command, one module per group (`--help` lists them in this order).

    setup       init, status, autostart, mcp-install          (setup.py; no database needed)
    updates     update, watch                                 (updates.py)
    everyday    prompts, suggest, plan-reading, export-obsidian, export-notion, profile-build  (everyday.py)
    library     sync-library, set-status, set-title, relink-pdf, rename-pdfs, link-openalex,
                link-citations, extract-titles                (library.py)
    one paper   import-pdf, process-pdf, analyze-pdf          (paper.py)
    inspect     agent-trace, analysis-stats, analysis-show, page-show  (inspection.py)
    review      review-list, review-decide, map-topics, evidence-*      (review.py)

Each group registers its commands with `register(sub)` and attaches the
function that runs them (`set_defaults(handler=...)`); `main` only reads the
settings, opens the database and calls that function.

Paid model calls happen only in update / watch (new papers, suggestion
refreshes), process-pdf, analyze-pdf and map-topics on a cache miss, suggest,
plan-reading, profile-build and extract-titles. Errors are reported with
controlled messages only.
"""

import argparse
import sqlite3
import sys
from contextlib import closing

from vaurien_atlas.app.cli import everyday, inspection, library, paper, review, setup, updates
from vaurien_atlas.core.storage import initialize_database, open_database

GROUPS = (setup, updates, everyday, library, paper, inspection, review)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vaurien-atlas", formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Turn your paper folders into an Obsidian knowledge map, with reading suggestions.",
        epilog="""Commands by purpose (details: docs/commands.md):
  setup        init, status, autostart, mcp-install
  every day    update, watch, prompts, suggest, plan-reading, export-obsidian, export-notion
  your profile profile-build
  library      sync-library, set-status, set-title, relink-pdf, rename-pdfs, link-openalex, link-citations,
               extract-titles
  one paper    import-pdf, process-pdf, analyze-pdf
  inspect      agent-trace, analysis-stats, analysis-show, page-show
  review       review-list, review-decide, evidence-list, evidence-decide, evidence-revise, map-topics""")
    sub = parser.add_subparsers(dest="command", required=True)
    for group in GROUPS:
        group.register(sub)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run one command and return its exit status."""
    args = build_parser().parse_args(argv)
    if not getattr(args, "needs_database", True):
        try:
            return args.handler(args)
        except (OSError, ValueError) as exc:
            print(f"{args.command} failed: {exc}", file=sys.stderr)
            return 2
    # Paths not given on the command line come from settings.local.toml, if present.
    try:
        from vaurien_atlas.core.settings import load_settings
        settings = load_settings()
    except (OSError, ValueError) as exc:
        print(f"Settings error: {exc}", file=sys.stderr)
        return 2
    args.db = args.db or settings.get("database")
    if hasattr(args, "vault"):
        args.vault = args.vault or settings.get("export_vault")
        if not args.vault:
            print("No vault: pass --vault or set export_vault in settings.local.toml", file=sys.stderr)
            return 2
    if not args.db:
        print("No database: pass --db or set database in settings.local.toml", file=sys.stderr)
        return 2
    args.settings = settings
    try:
        with closing(open_database(args.db)) as connection:
            initialize_database(connection)
            return args.handler(connection, args)
    except (OSError, ValueError, sqlite3.Error) as exc:
        # Shared by every command, so the message does not assume an import.
        print(f"{args.command} failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    # Convert the returned status to a shell exit code when run as a module.
    raise SystemExit(main())
