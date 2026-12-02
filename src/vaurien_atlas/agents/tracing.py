"""Record and display agent traces (agentic roadmap, phase 2).

Tracing is how you debug an agent: when a run fails or costs too much, the
question is always "what did it do, turn by turn?". Each agent run gets a row
in `agent_runs`; each model turn gets a row in `agent_steps` with its stop
reason, token counts, duration and the tools it called (with short arguments
and the outcome label, e.g. `verify_quote(page=1) -> wrong_page`).

The agent loop does not know about SQLite: it calls `AgentTracer.on_step`
after every turn. That keeps the loop testable without a database, and lets
another tracer (a log file, a dashboard) replace this one.

Each step is committed immediately, so a crash leaves a partial trace. Stored
errors are controlled messages or exception class names only, never provider
text. Uses only the local database.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from vaurien_atlas.agents.agent_loop import USAGE_FIELDS, AgentOutcome, Step


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class AgentTracer:
    """Write one agent run and its steps; use `on_step` as the loop callback."""

    def __init__(self, connection: sqlite3.Connection, *, kind: str, model: str, paper_id: str | None = None,
                 analysis_run_id: str | None = None, instruction_version: str | None = None):
        if connection.in_transaction:
            raise ValueError("tracing requires a connection without pending changes")
        self.connection = connection
        self.run_id = str(uuid4())
        self.model = model
        self._started = time.monotonic()
        with connection:
            connection.execute("""INSERT INTO agent_runs (id, kind, paper_id, analysis_run_id, model,
                instruction_version, status, started_at) VALUES (?, ?, ?, ?, ?, ?, 'running', ?)""",
                (self.run_id, kind, paper_id, analysis_run_id, model, instruction_version, _now()))

    def on_step(self, step: Step) -> None:
        """Store one finished turn; called by agent_loop.run_agent."""
        calls = json.dumps([asdict(call) for call in step.tool_calls], ensure_ascii=False, sort_keys=True)
        with self.connection:
            self.connection.execute(f"""INSERT INTO agent_steps (run_id, step_index, stop_reason,
                {', '.join(USAGE_FIELDS)}, duration_seconds, tool_calls_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (self.run_id, step.index, step.stop_reason, *(step.usage[name] for name in USAGE_FIELDS),
                 step.duration_seconds, calls))

    def link_analysis_run(self, analysis_run_id: str) -> None:
        """Attach the analysis run that this agent run produced (known only after it is saved)."""
        with self.connection:
            self.connection.execute("UPDATE agent_runs SET analysis_run_id=? WHERE id=?",
                                    (analysis_run_id, self.run_id))

    def finish(self, outcome: AgentOutcome) -> None:
        """Record the final status, totals and estimated cost."""
        with self.connection:
            self.connection.execute(f"""UPDATE agent_runs SET status=?, finished_at=?, duration_seconds=?,
                turns=?, {', '.join(f'{name}=?' for name in USAGE_FIELDS)}, cost_usd=?, error=? WHERE id=?""",
                (outcome.status, _now(), round(time.monotonic() - self._started, 2), outcome.turns,
                 *(outcome.usage[name] for name in USAGE_FIELDS), outcome.cost_usd, outcome.error, self.run_id))

    def fail(self, exc: BaseException) -> None:
        """Record a run that ended with an exception.

        Our controlled errors carry fixed, safe messages (e.g. "Anthropic API error
        (HTTP 529, type=overloaded_error)"), which are stored to make failures
        diagnosable; any other exception is stored by class name only.
        """
        from vaurien_atlas.agents.analyst.analyst import AnalysisValidationError
        from vaurien_atlas.integrations.claude_provider import ClaudeResponseError
        from vaurien_atlas.integrations.pricing import estimate_cost
        label = type(exc).__name__
        if isinstance(exc, (ClaudeResponseError, AnalysisValidationError)):
            label = f"{label}: {exc}"
        # The turns completed before the failure were billed: total them from the stored
        # steps so the monthly ceiling counts failed runs too. A turn cut off mid-stream
        # has no usage report, so this is a lower bound.
        totals = dict(zip(USAGE_FIELDS, self.connection.execute(
            f"SELECT {', '.join(f'COALESCE(SUM({name}), 0)' for name in USAGE_FIELDS)} "
            "FROM agent_steps WHERE run_id=?", (self.run_id,)).fetchone()))
        turns = self.connection.execute("SELECT COUNT(*) FROM agent_steps WHERE run_id=?",
                                        (self.run_id,)).fetchone()[0]
        cost = estimate_cost(self.model, totals) if turns else 0.0
        with self.connection:
            self.connection.execute(f"""UPDATE agent_runs SET status='error', finished_at=?, duration_seconds=?,
                turns=?, {', '.join(f'{name}=?' for name in USAGE_FIELDS)}, cost_usd=?, error=? WHERE id=?""",
                (_now(), round(time.monotonic() - self._started, 2), turns, *(totals[name] for name in USAGE_FIELDS),
                 cost, label, self.run_id))


def load_trace(connection: sqlite3.Connection, run_id: str) -> dict[str, Any] | None:
    """Load an agent run by its own ID or by the analysis run it produced or mapped."""
    connection.row_factory = sqlite3.Row
    try:
        rows = connection.execute("SELECT * FROM agent_runs WHERE id=? OR analysis_run_id=? ORDER BY started_at",
                                  (run_id, run_id)).fetchall()
        if not rows:
            return None
        runs = []
        for row in rows:
            steps = [dict(step, tool_calls=json.loads(step["tool_calls_json"])) for step in connection.execute(
                "SELECT * FROM agent_steps WHERE run_id=? ORDER BY step_index", (row["id"],))]
            for step in steps:
                del step["tool_calls_json"]
            runs.append({**dict(row), "steps": steps})
        return {"runs": runs}
    finally:
        connection.row_factory = None


def _call_text(call: dict[str, Any]) -> str:
    arguments = ", ".join(f"{key}={value!r}" for key, value in sorted(call["arguments"].items()))
    outcome = call["status"] or ("error" if call["is_error"] else "ok")
    return f"{call['name']}({arguments}) -> {outcome}"


def format_trace(trace: dict[str, Any]) -> str:
    """Render a trace as readable text, one line per turn and tool call."""
    lines = []
    for run in trace["runs"]:
        cost = f"${run['cost_usd']:.6f}" if run["cost_usd"] is not None else "unknown"
        lines.append(f"{run['kind']} agent run {run['id']} [{run['status']}] model={run['model']} "
                     f"turns={run['turns']} cost={cost} duration={run['duration_seconds']}s")
        if run["error"]:
            lines.append(f"  error: {run['error']}")
        for step in run["steps"]:
            lines.append(f"  #{step['step_index']} {step['stop_reason']} {step['duration_seconds']}s "
                         f"in={step['input_tokens']} out={step['output_tokens']} "
                         f"cache_read={step['cache_read_input_tokens']} cache_write={step['cache_creation_input_tokens']}")
            lines.extend(f"     {_call_text(call)}" for call in step["tool_calls"])
    return "\n".join(lines)
