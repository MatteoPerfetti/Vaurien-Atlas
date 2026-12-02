"""Persisted analysis runs: cache reuse, invalidation, failures and partial results (scripted agent, no network)."""

import json
import unittest
from unittest.mock import patch

from vaurien_atlas.agents.analyst.analysis_workflow import run_analysis
from vaurien_atlas.core.paper import Paper, ReadingStatus
from vaurien_atlas.core.storage import initialize_database, open_database, save_paper

try:
    from scripted_model import ScriptedClient, tool_use, turn
    from test_analyst_agent import PAGES, analysis, corrected_run
except ImportError:  # when run as tests.test_analysis_workflow
    from tests.scripted_model import ScriptedClient, tool_use, turn
    from tests.test_analyst_agent import PAGES, analysis, corrected_run


class AnalysisWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.conn = open_database(":memory:")
        self.addCleanup(self.conn.close)
        initialize_database(self.conn)
        self.paper = Paper(reading_status=ReadingStatus.QUEUED)
        save_paper(self.conn, self.paper)
        self.sha = "a" * 64
        with self.conn:
            self.conn.execute("INSERT INTO file_fingerprints VALUES (?, ?)", (self.sha, str(self.paper.id)))
            self.conn.execute("INSERT INTO extractions (sha256, extractor_version, pages_json) VALUES (?, ?, ?)",
                              (self.sha, "reader-v1", json.dumps(PAGES)))
        self.kwargs = dict(paper_id=self.paper.id, fingerprint=self.sha, pages=PAGES, extractor_version="reader-v1",
                           model="claude-haiku-5-5", scope="full_text", extraction_limitations=["figures missing"])
        self.calls = 0

    def factory(self):
        """A scripted agent that corrects one quotation, counting how often a model is needed."""
        self.calls += 1
        return ScriptedClient(corrected_run())

    def test_cache_reuse_and_invalidation_on_model_settings_or_limitations(self):
        first, result, cached = run_analysis(self.conn, self.factory, **self.kwargs)
        self.assertFalse(cached)
        second, same, cached = run_analysis(self.conn, self.factory, **self.kwargs)
        self.assertEqual((first, cached, self.calls), (second, True, 1))
        run_analysis(self.conn, self.factory, **(self.kwargs | {"model": "claude-sonnet-5-5"}))
        run_analysis(self.conn, self.factory, **(self.kwargs | {"extraction_limitations": ["new limitation"]}))
        from vaurien_atlas.integrations import claude_provider
        with patch.dict(claude_provider.SETTINGS, {"effort": "low"}):  # a setting that can change the answer
            run_analysis(self.conn, self.factory, **self.kwargs)
        self.assertEqual(self.calls, 4)

    def test_analyses_from_before_the_key_change_are_reused(self):
        # Runs made while the single-call analyst existed had other cache keys; they must not be paid for again.
        with self.conn:
            self.conn.execute("""INSERT INTO analysis_runs (id, paper_id, fingerprint, cache_key, model,
                instruction_version, status, started_at, result_json) VALUES ('00000000-0000-0000-0000-000000000001',
                ?, ?, 'old-key', 'claude-haiku-5-5', 'analyst_agent_v1', 'completed', 'earlier', ?)""",
                (str(self.paper.id), self.sha, json.dumps({"analysis": analysis(2), "analysis_status": "complete",
                                                            "extractor_version": "reader-v1"})))
        run_id, _, cached = run_analysis(self.conn, self.factory, **self.kwargs)
        self.assertEqual((str(run_id), cached, self.calls), ("00000000-0000-0000-0000-000000000001", True, 0))

    def test_failure_recorded_and_never_reused(self):
        # Error messages may contain sensitive details, so only the type is saved.
        def broken():
            raise RuntimeError("sensitive details")
        with self.assertRaises(RuntimeError):
            run_analysis(self.conn, broken, **self.kwargs)
        row = self.conn.execute("SELECT status, failure_type, result_json FROM analysis_runs").fetchone()
        self.assertEqual(row, ("failed", "RuntimeError", None))
        _, _, cached = run_analysis(self.conn, self.factory, **self.kwargs)
        self.assertFalse(cached)

    def test_rejects_mismatched_extracted_pages(self):
        with self.assertRaises(ValueError):
            run_analysis(self.conn, self.factory, **(self.kwargs | {"pages": ("other",)}))
        self.assertEqual(self.calls, 0)

    def test_partial_is_cached_and_can_be_explicitly_retried(self):
        # The agent submits a wrong page once and runs out of turns: a partial draft is kept.
        partial = lambda: ScriptedClient([turn("tool_use", [tool_use("submit_analysis", analysis(1), "a")])])
        kwargs = self.kwargs | {"max_turns": 1}
        _, result, cached = run_analysis(self.conn, partial, **kwargs)
        self.assertEqual((result["analysis_status"], cached), ("partial", False))
        _, _, cached = run_analysis(self.conn, partial, **kwargs)
        self.assertTrue(cached)
        _, _, cached = run_analysis(self.conn, partial, **kwargs, retry_partial=True)
        self.assertFalse(cached)


if __name__ == "__main__":
    unittest.main()
