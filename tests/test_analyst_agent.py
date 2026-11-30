"""Check the analyst agent, its storage and CLI integration with a scripted model."""

import contextlib
import io
import json
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from vaurien_atlas.analysis_workflow import run_analysis
from vaurien_atlas.analyst import SECTIONS
from vaurien_atlas.analyst_agent import AgentRunError, analyze_paper_agent
from vaurien_atlas.cli import main
from vaurien_atlas.paper import Paper, ReadingStatus
from vaurien_atlas.storage import initialize_database, open_database, save_paper
from vaurien_atlas.tracing import load_trace

try:
    from scripted_model import ScriptedClient, tool_use, turn
except ImportError:  # when run as tests.test_analyst_agent
    from tests.scripted_model import ScriptedClient, tool_use, turn

PAGES = ("Stochastic Weight Averaging improves generalization.",
         "We demonstrate that SWA leads to solutions that are wider.")


def analysis(*pages):
    """One finding per requested page, each citing the SWA sentence."""
    data = {name: [] for name in SECTIONS}
    data.update(unknowns=[], extraction_limitations=[])
    data["findings"] = [{"text": f"Claim {i}", "origin": "paper_claim",
                         "evidence": [{"page": page, "quote": "SWA leads to solutions"}]}
                        for i, page in enumerate(pages, 1)]
    data["methods"] = [{"text": "Averaging", "origin": "paper_claim",
                        "evidence": [{"page": 1, "quote": "Stochastic Weight Averaging"}]}]
    return data


def corrected_run():
    """The baseline failure: cite page 1, get told it is page 2, resubmit."""
    return [turn("tool_use", [tool_use("submit_analysis", analysis(1), "a")], usage=(3000, 800, 0, 2500)),
            turn("tool_use", [tool_use("submit_analysis", analysis(2), "b")], usage=(200, 700, 2500, 900))]


def agent(turns, **limits):
    return analyze_paper_agent(ScriptedClient(turns), model="claude-haiku-5-5", pages=PAGES,
                               scope="full_text", extraction_limitations=["Text only."], **limits)


class AnalystAgentTests(unittest.TestCase):
    def test_rejected_submission_is_corrected_and_result_matches_baseline_shape(self):
        result, outcome = agent(corrected_run())
        self.assertEqual(result["analysis_status"], "complete")
        self.assertEqual(result["analysis"]["findings"][0]["evidence"][0]["page"], 2)
        self.assertEqual((result["mode"], result["instruction_version"]), ("agent", "analyst_agent_v1"))
        self.assertEqual(result["agent"]["submissions"], 2)
        self.assertEqual(result["agent"]["rejected_submissions"], 1)
        self.assertEqual(result["usage"]["cache_read_input_tokens"], 2500)
        for key in ("analysis", "unverified_claims", "scope", "model", "served_model", "usage"):
            self.assertIn(key, result)

    def test_limits_keep_source_matched_claims_as_partial(self):
        # Turn limit reached after one rejected submission: methods verified, findings did not.
        result, outcome = agent([turn("tool_use", [tool_use("submit_analysis", analysis(1), "a")])], max_turns=1)
        self.assertEqual(outcome.status, "max_turns")
        self.assertEqual(result["analysis_status"], "partial")
        self.assertEqual(len(result["analysis"]["methods"]), 1)
        self.assertEqual(result["analysis"]["findings"], [])
        self.assertEqual(result["unverified_claims"][0]["pending_evidence"][0]["evidence"]["page"], 1)

    def test_no_submission_is_an_error(self):
        text = types.SimpleNamespace(type="text", text="done")
        with self.assertRaises(AgentRunError):
            agent([turn("end_turn", [text]), turn("end_turn", [text])])


class AgentWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.conn = open_database(":memory:")
        self.addCleanup(self.conn.close)
        initialize_database(self.conn)
        self.paper = Paper(reading_status=ReadingStatus.QUEUED)
        save_paper(self.conn, self.paper)
        self.sha = "b" * 64
        with self.conn:
            self.conn.execute("INSERT INTO file_fingerprints VALUES (?, ?)", (self.sha, str(self.paper.id)))
            self.conn.execute("INSERT INTO extractions VALUES (?, ?, ?)", (self.sha, "test", json.dumps(PAGES)))

    def run_mode(self, factory, mode, **extra):
        return run_analysis(self.conn, factory, paper_id=self.paper.id, fingerprint=self.sha, pages=PAGES,
                            extractor_version="test", model="claude-haiku-5-5", scope="full_text",
                            extraction_limitations=["Text only."], provider="anthropic-api",
                            max_output_tokens=32_000, mode=mode, **extra)

    def test_agent_run_is_stored_traced_and_cached(self):
        calls = []

        def factory():
            calls.append(1)
            return ScriptedClient(corrected_run())
        run_id, result, cached = self.run_mode(factory, "agent")
        self.assertFalse(cached)
        stored = self.conn.execute("SELECT instruction_version, status FROM analysis_runs WHERE id=?",
                                   (str(run_id),)).fetchone()
        self.assertEqual(stored, ("analyst_agent_v1", "completed"))
        trace = load_trace(self.conn, str(run_id))["runs"][0]
        self.assertEqual((trace["kind"], trace["status"], trace["turns"]), ("analyst", "finished", 2))
        self.assertEqual(trace["steps"][0]["tool_calls"][0]["status"], "rejected")
        # A second identical request is served from the cache without a model call.
        again, _, cached = self.run_mode(factory, "agent")
        self.assertEqual((again, cached, len(calls)), (run_id, True, 1))

    def test_fresh_bypasses_the_cache(self):
        first, _, _ = self.run_mode(lambda: ScriptedClient(corrected_run()), "agent")
        second, _, cached = self.run_mode(lambda: ScriptedClient(corrected_run()), "agent", fresh=True)
        self.assertFalse(cached)
        self.assertNotEqual(first, second)

    def test_modes_do_not_share_cache_entries(self):
        self.run_mode(lambda: ScriptedClient(corrected_run()), "agent")
        response = types.SimpleNamespace(status="completed", output_text=json.dumps(analysis(2)), usage=None)
        single = types.SimpleNamespace(responses=types.SimpleNamespace(create=lambda **kwargs: response))
        _, result, cached = self.run_mode(lambda: single, "single")
        self.assertFalse(cached)
        self.assertNotIn("agent", result)

    def test_agent_failure_marks_both_runs(self):
        text = types.SimpleNamespace(type="text", text="done")
        with self.assertRaises(AgentRunError):
            self.run_mode(lambda: ScriptedClient([turn("end_turn", [text]), turn("end_turn", [text])]), "agent")
        self.assertEqual(self.conn.execute("SELECT status FROM analysis_runs").fetchone()[0], "failed")
        # The trace keeps the agent's real outcome and usage, not just "error".
        self.assertEqual(self.conn.execute("SELECT status, turns, input_tokens FROM agent_runs").fetchone(),
                         ("no_submission", 2, 2000))

    def test_agent_requires_claude(self):
        with self.assertRaises(ValueError):
            run_analysis(self.conn, lambda: None, paper_id=self.paper.id, fingerprint=self.sha, pages=PAGES,
                         extractor_version="test", model="m", scope="full_text", extraction_limitations=[],
                         provider="openai-api", mode="agent")


class AgentCliTests(unittest.TestCase):
    def test_analyze_pdf_agent_flag(self):
        with tempfile.TemporaryDirectory() as directory:
            pdf = Path(directory) / "paper.pdf"
            pdf.write_bytes(b"%PDF-1.4\nsynthetic")
            db = str(Path(directory) / "agent.sqlite3")
            page = lambda text: types.SimpleNamespace(extract_text=lambda: text)
            reader = lambda stream: types.SimpleNamespace(is_encrypted=False, pages=[page(t) for t in PAGES])
            fake_pypdf = types.SimpleNamespace(__version__="test", PdfReader=reader)
            out = io.StringIO()
            with patch.dict("sys.modules", {"pypdf": fake_pypdf}), \
                 patch("vaurien_atlas.claude_provider.create_anthropic", return_value=ScriptedClient(corrected_run())), \
                 contextlib.redirect_stdout(out):
                self.assertEqual(main(["import-pdf", str(pdf), "--db", db, "--status", "queued"]), 0)
                self.assertEqual(main(["analyze-pdf", str(pdf), "--db", db, "--agent"]), 0)
            self.assertIn("Agent: finished after 2 turns", out.getvalue())
            self.assertIn("agent-trace --run", out.getvalue())
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["analyze-pdf", str(pdf), "--db", db, "--agent",
                                       "--provider", "openai-api", "--model", "x"]), 2)
                self.assertEqual(main(["analyze-pdf", str(pdf), "--db", db, "--max-cost", "0.05"]), 2)


if __name__ == "__main__":
    unittest.main()
