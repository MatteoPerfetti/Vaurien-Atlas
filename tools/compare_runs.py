"""Compare single-call and agent analyses, and mapper agent runs, from local SQLite.

Usage (PowerShell, from the repository):
    .\\.venv\\Scripts\\python tools\\compare_runs.py data\\atlas.sqlite3

Prints Markdown tables. Uses only the database and never calls a model. Only
Claude runs are compared (earlier OpenAI runs have no comparable cost data).

What the numbers mean, and what they do not:
- "matched" quotations were found verbatim on their stated page; "pending"
  ones were not. Neither proves a quotation supports its claim.
- Costs are estimates from list prices (metrics.PRICES_USD_PER_MTOK).
- With one or two runs per configuration, differences may be noise; the
  min-max ranges show how much a repeat run can change.
"""

import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

from vaurien_atlas.metrics import summarize_runs


def paper_names(connection: sqlite3.Connection) -> dict[str, str]:
    """Paper ID -> a short name (title, else source file stem)."""
    names = {}
    for paper_id, title in connection.execute("SELECT id, title FROM papers"):
        source = connection.execute("SELECT path FROM paper_sources WHERE paper_id=? ORDER BY position LIMIT 1",
                                    (paper_id,)).fetchone()
        names[paper_id] = title or (Path(source[0]).stem if source else paper_id[:8])
    return names


def spread(values: list) -> str:
    values = [v for v in values if v is not None]
    if not values:
        return "-"
    low, high = min(values), max(values)
    fmt = (lambda v: f"${v:.4f}") if isinstance(low, float) and low < 1 else (lambda v: f"{v:g}")
    return fmt(low) if low == high else f"{fmt(low)}-{fmt(high)}"


def main(path: str) -> None:
    connection = sqlite3.connect(path)
    names = paper_names(connection)
    run_paper = dict(connection.execute("SELECT id, paper_id FROM analysis_runs"))
    groups = defaultdict(list)
    for run in summarize_runs(connection):
        if run["status"] != "completed" or run.get("provider") != "anthropic-api":
            continue
        groups[(names[run_paper[run["run"]]], run["mode"])].append(run)

    print("## Analyst: single call vs agent (Claude runs)\n")
    print("| Paper | Mode | Runs | Complete | Claims matched | Quotes matched | Quotes pending | Turns | Cost | Seconds |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for (paper, mode), runs in sorted(groups.items()):
        complete = sum(1 for r in runs if r["analysis_status"] == "complete")
        print(f"| {paper} | {mode} | {len(runs)} | {complete}/{len(runs)} "
              f"| {spread([r['claims_with_matched_quotes'] for r in runs])} "
              f"| {spread([r['matched_quotes'] for r in runs])} | {spread([r['pending_quotes'] for r in runs])} "
              f"| {spread([r['agent_turns'] or 1 for r in runs])} | {spread([r['estimated_cost_usd'] for r in runs])} "
              f"| {spread([r['duration_seconds'] for r in runs])} |")

    print("\n## Mapper agent runs\n")
    print("| Paper | Status | Turns | Cost | New topics | Reused topics |")
    print("|---|---|---|---|---|---|")
    for paper_id, status, turns, cost, agent_run in connection.execute(
            "SELECT paper_id, status, turns, cost_usd, id FROM agent_runs WHERE kind='mapper' ORDER BY started_at"):
        # A topic is "new" for this run if its very first link came from this run.
        new = connection.execute("""SELECT COUNT(*) FROM (SELECT target, MIN(rowid) AS first FROM relationships
            GROUP BY target) f JOIN relationships r ON r.rowid=f.first WHERE r.provenance LIKE ?""",
            (f"%agent_run={agent_run}%",)).fetchone()[0]
        links = connection.execute("SELECT COUNT(*) FROM relationships WHERE provenance LIKE ?",
                                   (f"%agent_run={agent_run}%",)).fetchone()[0]
        cost_text = f"${cost:.4f}" if cost is not None else "-"
        print(f"| {names.get(paper_id, paper_id)} | {status} | {turns} | {cost_text} | {new} | {links - new} |")

    print("\n## Topics linked to more than one paper\n")
    rows = connection.execute("""SELECT t.name, GROUP_CONCAT(DISTINCT r.paper_source) FROM topics t
        JOIN relationships r ON r.target=t.id AND r.review_status != 'rejected'
        GROUP BY t.id HAVING COUNT(DISTINCT r.paper_source) > 1 ORDER BY t.name""").fetchall()
    for name, papers in rows:
        print(f"- {name}: " + ", ".join(sorted(names.get(p, p) for p in papers.split(","))))
    if not rows:
        print("- none")
    total = connection.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM agent_runs").fetchone()[0]
    print(f"\nTotal estimated agent cost recorded in agent_runs: ${total:.4f}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: compare_runs.py DATABASE")
    main(sys.argv[1])
