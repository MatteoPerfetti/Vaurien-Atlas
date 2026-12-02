"""The update command and the folder watcher, with a fake PDF reader, model and OpenAlex."""

import json
import tempfile
import types
import unittest
from pathlib import Path

from vaurien_atlas.core.storage import initialize_database, open_database
from vaurien_atlas.app.updater import MAX_FAILED_ATTEMPTS, plan_update, run_update, watch

try:
    from scripted_model import ScriptedClient, tool_use, turn
    from test_pipeline import analysis, fake_openalex, fake_pypdf, metadata_turn
except ImportError:  # when run as tests.test_updater
    from tests.scripted_model import ScriptedClient, tool_use, turn
    from tests.test_pipeline import analysis, fake_openalex, fake_pypdf, metadata_turn


def plan_turn():
    """The reading planner's answer (an empty ranking: the code then keeps the citation order)."""
    return turn("end_turn", [types.SimpleNamespace(type="text", text=json.dumps({"order": []}))])


def paper_turns():
    """One paper's model calls: the title, then an accepted analysis."""
    return [metadata_turn(), turn("tool_use", [tool_use("submit_analysis", analysis(2), "a")])]


class UpdaterTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        base = Path(self.directory.name)
        self.read, self.queued = base / "LETTI", base / "DA LEGGERE"
        self.read.mkdir()
        self.queued.mkdir()
        for name in ("a.pdf", "b.pdf"):
            (self.queued / name).write_bytes(b"%PDF-1.4\n" + name.encode())
        self.conn = open_database(base / "atlas.sqlite3")
        self.addCleanup(self.conn.close)
        initialize_database(self.conn)
        self.clients = []

    def update(self, script, **options):
        def factory():
            self.clients.append(1)
            return ScriptedClient(script)
        with fake_pypdf():
            return run_update(self.conn, read_folder=str(self.read), queued_folder=str(self.queued),
                              model="claude-haiku-5-5", client_factory=factory, openalex_get=fake_openalex,
                              log=lambda message: None, **options)

    def test_new_papers_are_analysed_once_and_never_again(self):
        report = self.update(paper_turns() + paper_turns() + [plan_turn()])
        self.assertEqual([p["stopped_at"] for p in report["processed"]], ["done", "done"])
        self.assertEqual(report["reading_plan"], "planned")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM analysis_runs WHERE status='completed'").fetchone()[0], 2)
        # Nothing new: no paper is processed, the plan is unchanged, and no model client is even created.
        again = self.update([])
        self.assertEqual((again["processed"], len(self.clients)), ([], 1))
        # Moving a file to the read folder only changes its status, for free.
        (self.queued / "a.pdf").rename(self.read / "a.pdf")
        self.update([])
        self.assertEqual(sorted(r[0] for r in self.conn.execute("SELECT reading_status FROM papers")), ["queued", "read"])

    def test_update_ceiling_leaves_remaining_papers_for_next_time(self):
        report = self.update(paper_turns() + [metadata_turn()], max_update_usd=0.15)
        self.assertIn("ceiling for this update", report["stopped"])
        self.assertEqual([p["reason"] for p in report["processed"]][1], "analysis skipped on request")
        # Next update analyses the paper that was left out.
        later = self.update([turn("tool_use", [tool_use("submit_analysis", analysis(2), "a")])])
        self.assertEqual(len(later["processed"]), 1)

    def test_watch_runs_after_a_change_has_settled(self):
        calls, folder = [], Path(self.directory.name) / "w"
        folder.mkdir()
        steps = iter([lambda: (folder / "new.pdf").write_bytes(b"%PDF part"),       # copy starts
                      lambda: (folder / "new.pdf").write_bytes(b"%PDF part 2"),     # still growing
                      lambda: None,                                                 # settled
                      lambda: None])
        watch(lambda: calls.append(1), [folder], sleep=lambda seconds: next(steps)(), rounds=4)
        self.assertEqual(len(calls), 2)  # once at start, once after the copy finished


    def test_paper_that_keeps_failing_is_not_retried_automatically(self):
        self.update(paper_turns() + paper_turns())
        paper_id = self.conn.execute("SELECT paper_id FROM analysis_runs LIMIT 1").fetchone()[0]
        with self.conn:
            self.conn.execute("DELETE FROM analysis_runs WHERE paper_id=?", (paper_id,))
            for i in range(MAX_FAILED_ATTEMPTS):
                self.conn.execute("""INSERT INTO agent_runs (id, kind, paper_id, model, status, started_at)
                    VALUES (?, 'analyst', ?, 'm', 'error', '2026-12-01')""", (f"failed-{i}", paper_id))
        states = sorted(item["state"] for item in plan_update(self.conn, {"queued": self.queued}))
        self.assertEqual(states, ["done", "gave_up"])

    def test_watch_keeps_going_after_a_failed_update(self):
        calls, messages = [], []

        def update():
            calls.append(1)
            raise RuntimeError("network down with provider text")
        folder = Path(self.directory.name) / "w"
        folder.mkdir()
        steps = iter([lambda: (folder / "new.pdf").write_bytes(b"%PDF"), lambda: None])
        watch(update, [folder], sleep=lambda seconds: next(steps)(), rounds=2, log=messages.append)
        self.assertEqual(len(calls), 2)
        self.assertEqual(messages, ["Update failed: RuntimeError"] * 2)  # class name only

if __name__ == "__main__":
    unittest.main()
