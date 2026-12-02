"""Inspection commands (local only): agent traces, analysis statistics, a stored analysis, one extracted page."""

from __future__ import annotations

import json
from uuid import UUID


def register(sub) -> None:
    trace = sub.add_parser("agent-trace", help="show what an agent did, turn by turn (local only)")
    trace.add_argument("--db")
    trace.add_argument("--run", required=True, help="agent run UUID, or the analysis run it produced or mapped")
    trace.set_defaults(handler=agent_trace)
    stats = sub.add_parser("analysis-stats", help="compare recorded analysis runs (local only, no model call)")
    stats.add_argument("--db")
    stats.set_defaults(handler=analysis_stats)
    show = sub.add_parser("analysis-show", help="show a saved analysis and review state")
    show.add_argument("--db")
    show.add_argument("--run", required=True)
    show.add_argument("--extractor-version", required=True)
    show.set_defaults(handler=analysis_show)
    page_show = sub.add_parser("page-show", help="show one page of extracted source text")
    page_show.add_argument("--db")
    page_show.add_argument("--run", required=True)
    page_show.add_argument("--extractor-version", required=True)
    page_show.add_argument("--page", required=True, type=int)
    page_show.set_defaults(handler=show_page)


def agent_trace(connection, args) -> int:
    from vaurien_atlas.agents.tracing import format_trace, load_trace
    found = load_trace(connection, args.run)
    if found is None:
        raise ValueError("no agent run found for that ID")
    print(format_trace(found))
    return 0


def analysis_stats(connection, args) -> int:
    from vaurien_atlas.agents.metrics import summarize_runs
    print(json.dumps(summarize_runs(connection), ensure_ascii=False, indent=2))
    return 0


def analysis_show(connection, args) -> int:
    from vaurien_atlas.review.evidence_review import show_analysis
    print(json.dumps(show_analysis(connection, UUID(args.run), args.extractor_version), ensure_ascii=False, indent=2))
    return 0


def show_page(connection, args) -> int:
    from vaurien_atlas.review.evidence_review import show_page as page
    print(page(connection, UUID(args.run), args.extractor_version, args.page))
    return 0
