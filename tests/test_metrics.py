"""Check run summaries and cost estimates using only local SQLite."""

import json
import unittest
from uuid import uuid4

from vaurien_atlas.agents.analyst.analyst import SECTIONS
from vaurien_atlas.agents.metrics import summarize_runs
from vaurien_atlas.integrations.pricing import estimate_cost
from vaurien_atlas.core.paper import Paper, ReadingStatus
from vaurien_atlas.core.storage import initialize_database, open_database, save_paper


class MetricsTests(unittest.TestCase):
    def setUp(self):
        self.conn = open_database(":memory:")
        self.addCleanup(self.conn.close)
        initialize_database(self.conn)
        paper = Paper(reading_status=ReadingStatus.QUEUED)
        save_paper(self.conn, paper)
        self.sha = "b" * 64
        with self.conn:
            self.conn.execute("INSERT INTO file_fingerprints VALUES (?, ?)", (self.sha, str(paper.id)))
            self.conn.execute("INSERT INTO extractions (sha256, extractor_version, pages_json) VALUES (?, ?, ?)",
                              (self.sha, "reader-v1", json.dumps(["The equa-\ntion holds."])))
        self.paper_id = str(paper.id)

    def add_run(self, status, result=None, failure=None):
        with self.conn:
            self.conn.execute("""INSERT INTO analysis_runs (id,paper_id,fingerprint,cache_key,model,instruction_version,
                status,started_at,duration_seconds,result_json,failure_type) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (str(uuid4()), self.paper_id, self.sha, "key", "claude-opus-5-5", "v", status,
                 "2026-11-29T10:00:00", 12.34, json.dumps(result) if result else None, failure))

    def test_estimate_uses_list_prices_and_keeps_unknowns(self):
        self.assertAlmostEqual(estimate_cost("claude-opus-5-5", {"input_tokens": 1_000_000, "output_tokens": 100_000}), 6.0)
        self.assertIsNone(estimate_cost("unpriced-model", {"input_tokens": 1, "output_tokens": 1}))
        self.assertIsNone(estimate_cost("claude-opus-5-5", {"input_tokens": None, "output_tokens": 1}))

    def test_old_partial_run_is_rechecked_with_current_matcher(self):
        # Stored as unverified by an older matcher; the hyphenated quote now matches.
        analysis = {name: [] for name in SECTIONS}
        analysis.update(unknowns=[], extraction_limitations=[])
        claim = {"text": "Claim", "origin": "paper_claim", "evidence": [{"page": 1, "quote": "equation holds"}]}
        self.add_run("completed", {"analysis": analysis, "analysis_status": "partial", "provider": "anthropic-api",
            "unverified_claims": [{"section": "findings", "claim_index": 1, "claim": claim, "reason": "x"}],
            "usage": {"input_tokens": 2000, "output_tokens": 1000}})
        self.add_run("failed", failure="ClaudeResponseError")
        completed, failed = summarize_runs(self.conn)
        self.assertTrue(completed["rechecked_with_current_matcher"])
        self.assertEqual((completed["matched_quotes"], completed["pending_quotes"]), (1, 0))
        self.assertEqual(completed["analysis_status"], "complete")
        self.assertEqual(completed["estimated_cost_usd"], 0.028)
        self.assertEqual((failed["status"], failed["failure_type"]), ("failed", "ClaudeResponseError"))
        self.assertNotIn("matched_quotes", failed)
