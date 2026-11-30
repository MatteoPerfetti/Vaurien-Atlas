"""Run the deterministic pipeline end to end with a fake PDF reader and a scripted model."""

import contextlib
import io
import json
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from vaurien_atlas.analyst import SECTIONS
from vaurien_atlas.cli import main
from vaurien_atlas.paper import ReadingStatus
from vaurien_atlas.pipeline import process_pdf
from vaurien_atlas.review import list_proposals
from vaurien_atlas.storage import initialize_database, open_database

try:
    from scripted_model import ScriptedClient, tool_use, turn
except ImportError:  # when run as tests.test_pipeline
    from tests.scripted_model import ScriptedClient, tool_use, turn

PAGES = ("Stochastic Weight Averaging improves generalization.",
         "We demonstrate that SWA leads to solutions that are wider.")


def analysis(page=2):
    data = {name: [] for name in SECTIONS}
    data.update(unknowns=[], extraction_limitations=[])
    data["findings"] = [{"text": "Wider solutions", "origin": "paper_claim",
                         "evidence": [{"page": page, "quote": "SWA leads to solutions"}]}]
    return data


def metadata_turn():
    """The title call: a plain JSON answer, checked against page 1."""
    answer = {"title": "Stochastic Weight Averaging improves generalization", "first_author_surname": "",
              "year": 0}
    return turn("end_turn", [types.SimpleNamespace(type="text", text=json.dumps(answer))])


def full_script(analyst_page=2):
    """Title call, analyst submits once, mapper proposes one specific topic."""
    mapper = {"new_topics": [{"name": "Stochastic Weight Averaging", "definition": "Averaging SGD weights"}],
              "links": [{"existing_id": "", "new_name": "Stochastic Weight Averaging", "page": 2,
                         "quote": "SWA leads to solutions"}]}
    return [metadata_turn(),
            turn("tool_use", [tool_use("submit_analysis", analysis(analyst_page), "a")]),
            turn("tool_use", [tool_use("submit_proposals", mapper, "m")])]


def fake_pypdf():
    page = lambda text: types.SimpleNamespace(extract_text=lambda: text)
    reader = lambda stream: types.SimpleNamespace(is_encrypted=False, pages=[page(t) for t in PAGES])
    return patch.dict("sys.modules", {"pypdf": types.SimpleNamespace(__version__="test", PdfReader=reader)})


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.pdf = Path(self.directory.name) / "paper.pdf"
        self.pdf.write_bytes(b"%PDF-1.4\nsynthetic")
        self.conn = open_database(":memory:")
        self.addCleanup(self.conn.close)
        initialize_database(self.conn)

    def process(self, factory, **options):
        with fake_pypdf():
            return process_pdf(self.conn, str(self.pdf), status=ReadingStatus.QUEUED, model="claude-haiku-5-5",
                               client_factory=factory, **options)

    def test_full_run_then_everything_cached(self):
        calls = []

        def factory():
            calls.append(1)
            return ScriptedClient(full_script())
        report = self.process(factory)
        self.assertEqual([s["step"] for s in report.steps], ["import", "extract", "metadata", "analyst", "mapper"])
        self.assertEqual(report.steps[2]["name"], "Stochastic Weight Averaging improves generalization")
        self.assertEqual((report.stopped_at, report.steps[4]["status"]), ("review", "staged"))
        self.assertEqual(len(list_proposals(self.conn)["relationships"]), 1)
        self.assertEqual(len(calls), 1)  # one client shared by both agents
        # Second run: no model call, nothing staged twice, no cost.
        again = self.process(factory)
        self.assertEqual([s["status"] for s in again.steps],
                         ["duplicate", "cached", "known", "cached", "already_mapped"])
        self.assertEqual((len(calls), again.cost_usd), (1, 0.0))
        self.assertEqual(len(list_proposals(self.conn)["relationships"]), 1)

    def test_partial_analysis_stops_before_mapping(self):
        # The analyst submits a wrong page and then runs out of turns: partial result.
        script = [metadata_turn(), turn("tool_use", [tool_use("submit_analysis", analysis(page=1), "a")])]
        with patch("vaurien_atlas.analyst_agent.DEFAULT_MAX_TURNS", 1):
            report = self.process(lambda: ScriptedClient(script))
        self.assertEqual(report.stopped_at, "analyst")
        self.assertEqual(report.steps[-1]["analysis_status"], "partial")
        self.assertEqual(list_proposals(self.conn)["relationships"], [])

    def test_model_failure_is_reported_not_raised(self):
        text = types.SimpleNamespace(type="text", text="no")
        report = self.process(lambda: ScriptedClient([metadata_turn(), turn("end_turn", [text]),
                                                      turn("end_turn", [text])]))
        self.assertEqual((report.stopped_at, report.steps[-1]["error"]), ("analyst", "AgentRunError"))

    def test_process_pdf_command(self):
        db = str(Path(self.directory.name) / "cli.sqlite3")
        out = io.StringIO()
        with fake_pypdf(), patch("vaurien_atlas.claude_provider.create_anthropic",
                                 return_value=ScriptedClient(full_script())), contextlib.redirect_stdout(out):
            self.assertEqual(main(["process-pdf", str(self.pdf), "--db", db, "--status", "queued"]), 0)
        text = out.getvalue()
        self.assertIn("mapper: staged", text)
        self.assertIn("Stopped at review", text)
        self.assertIn("review-list", text)


if __name__ == "__main__":
    unittest.main()
