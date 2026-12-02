"""Helpers shared by several command groups: model choice, safe error messages, logs and refreshes."""

from __future__ import annotations

import sys
from pathlib import Path

from vaurien_atlas.integrations.claude_provider import DEFAULT_MODEL as CLAUDE_DEFAULT_MODEL

LOG_MAX_BYTES = 1_000_000


def resolve_model(args) -> str:
    """Use the explicit --model, or the default Claude model."""
    return getattr(args, "model", None) or CLAUDE_DEFAULT_MODEL


def describe_failure(exc: Exception) -> str:
    """Show messages only from our controlled error classes, never raw provider errors."""
    from vaurien_atlas.agents.analyst.analyst import AnalysisValidationError
    from vaurien_atlas.integrations.claude_provider import ClaudeResponseError
    if isinstance(exc, (AnalysisValidationError, ClaudeResponseError)):
        return f"{type(exc).__name__}: {exc}"
    return type(exc).__name__


def redirect_output_to_log(path: Path) -> None:
    """Append stdout and stderr to `path`, keeping one previous file once it passes ~1 MB.

    The watcher started at log-in runs under pythonw, which has no console, so
    without this its progress and errors would be lost.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size > LOG_MAX_BYTES:
        path.replace(path.with_suffix(path.suffix + ".old"))
    stream = open(path, "a", encoding="utf-8", buffering=1)  # line-buffered: readable while running
    sys.stdout = sys.stderr = stream


def refresh_outputs(connection, args) -> None:
    """Refresh the vault (and the Notion page, if configured) after the library or suggestions change."""
    vault = args.settings.get("export_vault")
    if vault:
        from vaurien_atlas.outputs.obsidian import export_vault
        export_vault(connection, vault, include_proposed=True, goals=args.settings.get("goals"))
    sync_notion(connection, args)


def sync_notion(connection, args, force: bool = False) -> str:
    """Rewrite the Notion page when the digest changed; never fails the calling command."""
    if not args.settings.get("notion_page"):
        return "no Notion page configured"
    from vaurien_atlas.outputs.notion_digest import sync
    try:
        result = sync(connection, args.db, args.settings["notion_page"], goals=args.settings.get("goals"),
                      cli=args.settings.get("claude_cli"), force=force)
    except Exception as exc:  # noqa: BLE001 - Notion is a copy; the database and vault are already up to date
        result = f"not updated ({describe_failure(exc)})"
    print(f"  Notion page: {result}")
    return result


def run_scout(connection, args, max_cost: float | None = None) -> dict:
    """One paid suggestion refresh, within the monthly ceiling shared with the analyst."""
    from functools import partial
    from vaurien_atlas.agents.scout.scout_agent import DEFAULT_MAX_COST_USD, run_scout as run
    from vaurien_atlas.app.updater import DEFAULT_MONTHLY_MAX_USD, monthly_spend
    from vaurien_atlas.integrations.claude_provider import create_anthropic
    from vaurien_atlas.integrations.undermind import search as undermind_search
    budget = max_cost or DEFAULT_MAX_COST_USD
    if monthly_spend(connection) + budget > DEFAULT_MONTHLY_MAX_USD:
        raise ValueError("monthly ceiling reached: no refresh until next month")
    return run(connection, create_anthropic(), model=resolve_model(args), goals=args.settings.get("goals"),
               max_cost_usd=budget, log=print, undermind=partial(undermind_search, cli=args.settings.get("claude_cli")))


def report_scout(report: dict) -> None:
    print(f"{report['suggestions']} suggestions from {report.get('candidates', 0)} checked candidates; "
          f"sources used: {', '.join(report.get('sources_used', [])) or 'none'}; "
          f"scout searches {report.get('searches', 0)}, turns {report.get('turns', 0)}, "
          f"rejected submissions {report.get('rejected_submissions', 0)}, cost ${report.get('cost_usd') or 0:.4f}.")


def plan(connection, args, force: bool = False) -> dict:
    """Compute the reading order (free when nothing changed), within the monthly ceiling."""
    from vaurien_atlas.agents.reading_planner import plan_reading
    from vaurien_atlas.app.updater import DEFAULT_MONTHLY_MAX_USD, PLAN_MAX_USD, monthly_spend
    from vaurien_atlas.integrations.claude_provider import create_client
    if monthly_spend(connection) + PLAN_MAX_USD > DEFAULT_MONTHLY_MAX_USD:
        raise ValueError("monthly ceiling reached: no new reading plan until next month")
    return plan_reading(connection, create_client, model=resolve_model(args), goals=args.settings.get("goals"),
                        force=force)


def paper_name(connection, paper_id: str) -> str:
    """'Author Year - Title' when known, else the first characters of the ID."""
    from vaurien_atlas.ingest.paper_metadata import display_name, get_metadata
    return display_name(get_metadata(connection, paper_id)) or paper_id[:8]
