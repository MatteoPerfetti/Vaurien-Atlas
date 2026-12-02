"""Check agent trace storage, the version 7 migration and the agent-trace command."""

import contextlib
import io
import sqlite3
import tempfile
import unittest
from pathlib import Path

from vaurien_atlas.agents.agent_loop import AgentOutcome, Step, ToolCall
from vaurien_atlas.app.cli import main
from vaurien_atlas.core.storage import initialize_database, open_database
from vaurien_atlas.agents.tracing import AgentTracer, format_trace, load_trace

USAGE = {"input_tokens": 100, "output_tokens": 20, "cache_read_input_tokens": 900, "cache_creation_input_tokens": 0}


def step(index, *calls):
    return Step(index=index, stop_reason="tool_use", usage=dict(USAGE), duration_seconds=1.5, tool_calls=list(calls))


class TracingTests(unittest.TestCase):
    def setUp(self):
        self.conn = open_database(":memory:")
        self.addCleanup(self.conn.close)
        initialize_database(self.conn)

    def test_trace_is_written_per_step_and_loaded_by_either_id(self):
        tracer = AgentTracer(self.conn, kind="analyst", model="claude-haiku-5-5", instruction_version="v1")
        tracer.on_step(step(1, ToolCall("verify_quote", {"page": 1, "quote": "abc"}, False, "wrong_page")))
        # A partial trace is readable before the run finishes.
        self.assertEqual(load_trace(self.conn, tracer.run_id)["runs"][0]["status"], "running")
        tracer.on_step(step(2, ToolCall("submit_analysis", {"findings": "<list of 3>"}, False, "accepted")))
        tracer.link_analysis_run("analysis-123")
        tracer.finish(AgentOutcome("finished", 2, {k: v * 2 for k, v in USAGE.items()}, 0.0001,
                                   "claude-haiku-5-5", []))
        run = load_trace(self.conn, "analysis-123")["runs"][0]
        self.assertEqual((run["id"], run["status"], run["turns"], run["input_tokens"]),
                         (tracer.run_id, "finished", 2, 200))
        self.assertEqual([s["step_index"] for s in run["steps"]], [1, 2])
        self.assertEqual(run["steps"][0]["tool_calls"][0]["status"], "wrong_page")
        text = format_trace(load_trace(self.conn, tracer.run_id))
        self.assertIn("verify_quote(page=1, quote='abc') -> wrong_page", text)
        self.assertIn("[finished]", text)

    def test_failure_stores_only_the_exception_class(self):
        tracer = AgentTracer(self.conn, kind="mapper", model="m")
        tracer.fail(RuntimeError("provider detail with private text"))
        run = load_trace(self.conn, tracer.run_id)["runs"][0]
        self.assertEqual((run["status"], run["error"]), ("error", "RuntimeError"))

    def test_failed_run_records_the_cost_of_its_finished_turns(self):
        # Turns completed before a dropped connection were billed: they count toward the monthly ceiling.
        tracer = AgentTracer(self.conn, kind="analyst", model="claude-haiku-5-5")
        tracer.on_step(step(1))
        tracer.fail(RuntimeError("connection dropped"))
        run = load_trace(self.conn, tracer.run_id)["runs"][0]
        self.assertEqual((run["status"], run["turns"], run["input_tokens"]), ("error", 1, 100))
        self.assertGreater(run["cost_usd"], 0)

    def test_unknown_run_is_none(self):
        self.assertIsNone(load_trace(self.conn, "missing"))

    def test_version_six_database_gains_trace_tables(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        initialize_database(conn)
        # Undo versions 7 to 10 to simulate a version 6 database.
        for table in ("agent_steps", "suggestions", "suggestion_runs", "scout_prompts", "profiles", "reader_prompts", "suggestion_feedback", "paper_citations", "reading_plans", "agent_runs",
                      "paper_metadata", "file_renames", "external_works", "topic_sources"):
            conn.execute(f"DROP TABLE {table}")
        conn.execute("PRAGMA user_version = 6")
        conn.commit()
        initialize_database(conn)
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 14)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM agent_runs").fetchone()[0], 0)

    def test_version_nine_keeps_traces_and_allows_scout_runs(self):
        # Version 10 copies agent_runs into a new table; existing runs and their steps must survive.
        tracer = AgentTracer(self.conn, kind="analyst", model="m")
        tracer.on_step(step(1))
        for table in ("suggestion_feedback", "suggestions", "suggestion_runs", "scout_prompts", "profiles", "reader_prompts"):
            self.conn.execute(f"DROP TABLE {table}")
        self.conn.execute("PRAGMA user_version = 9")
        self.conn.commit()
        initialize_database(self.conn)
        self.assertEqual(len(load_trace(self.conn, tracer.run_id)["runs"][0]["steps"]), 1)
        self.assertEqual(self.conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)  # enforcement restored
        AgentTracer(self.conn, kind="scout", model="m")  # allowed by the new constraint

    def test_agent_trace_command(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "trace.sqlite3"
            conn = open_database(path)
            try:
                initialize_database(conn)
                tracer = AgentTracer(conn, kind="analyst", model="claude-haiku-5-5")
                tracer.on_step(step(1, ToolCall("get_page", {"page": 2}, False, None)))
            finally:
                conn.close()
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main(["agent-trace", "--db", str(path), "--run", tracer.run_id]), 0)
            self.assertIn("get_page(page=2) -> ok", out.getvalue())
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["agent-trace", "--db", str(path), "--run", "nope"]), 2)


if __name__ == "__main__":
    unittest.main()
