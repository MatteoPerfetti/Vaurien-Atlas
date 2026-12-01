"""Check the mapper agent's tools, staging and CLI with a scripted model."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from vaurien_atlas.analyst import SECTIONS
from vaurien_atlas.analyst_agent import AgentRunError
from vaurien_atlas.cli import main
from vaurien_atlas.knowledge import ReviewStatus, Topic
from vaurien_atlas.mapper_agent import MapperTools, run_mapper_agent
from vaurien_atlas.paper import Paper, ReadingStatus
from vaurien_atlas.review import decide, list_proposals
from vaurien_atlas.storage import initialize_database, open_database, save_paper, save_topic
from vaurien_atlas.tracing import load_trace

try:
    from scripted_model import ScriptedClient, tool_use, turn
except ImportError:  # when run as tests.test_mapper_agent
    from tests.scripted_model import ScriptedClient, tool_use, turn

PAGES = ("Feedback stabilizes the system.",)


def proposals(new_topics=(), links=()):
    return {"new_topics": list(new_topics), "links": list(links)}


def link(existing_id="", new_name="", quote="Feedback stabilizes"):
    return {"existing_id": existing_id, "new_name": new_name, "page": 1, "quote": quote}


class MapperAgentTests(unittest.TestCase):
    def setUp(self):
        self.conn = open_database(":memory:")
        self.addCleanup(self.conn.close)
        initialize_database(self.conn)
        self.paper = Paper(reading_status=ReadingStatus.READ)
        save_paper(self.conn, self.paper)
        self.analysis = {name: [] for name in SECTIONS}
        self.analysis.update(unknowns=[], extraction_limitations=[])
        self.analysis["findings"] = [{"text": "Feedback stabilizes", "origin": "paper_claim",
                                      "evidence": [{"page": 1, "quote": "Feedback stabilizes"}]}]
        self.run_id = uuid4()
        sha = "c" * 64
        with self.conn:
            self.conn.execute("INSERT INTO file_fingerprints VALUES (?, ?)", (sha, str(self.paper.id)))
            self.conn.execute("INSERT INTO extractions (sha256, extractor_version, pages_json) VALUES (?, ?, ?)", (sha, "test", json.dumps(PAGES)))
            self.conn.execute("""INSERT INTO analysis_runs
                (id,paper_id,fingerprint,cache_key,model,instruction_version,status,started_at,result_json)
                VALUES (?, ?, ?, 'key', 'test', 'v1', 'completed', 'now', ?)""",
                (str(self.run_id), str(self.paper.id), sha, json.dumps({"analysis": self.analysis})))
        # A topic proposed earlier from another paper, and one the user rejected.
        self.proposed = Topic("Feedback control", "Control using measured output", aliases=("closed-loop control",))
        self.rejected = Topic("Systems", "Too generic a control concept", review_status=ReviewStatus.REJECTED)
        save_topic(self.conn, self.proposed)
        save_topic(self.conn, self.rejected)
        self.tools = MapperTools(self.conn, paper_id=str(self.paper.id), analysis=self.analysis, pages=PAGES)

    def test_search_covers_every_status_and_is_literal(self):
        # "control" matches a proposed topic by name and a rejected one by definition.
        results = self.tools.run("search_topics", {"query": "control"}).content["results"]
        self.assertEqual([(r["name"], r["status"]) for r in results],
                         [("Feedback control", "proposed"), ("Systems", "rejected")])
        # SQL wildcards in a query are matched literally.
        self.assertIn("hint", self.tools.run("search_topics", {"query": "%_"}).content)
        self.assertTrue(self.tools.run("search_topics", {"query": "x"}).is_error)

    def test_get_topic(self):
        content = self.tools.run("get_topic", {"topic_id": str(self.proposed.id)}).content
        self.assertEqual((content["status"], content["aliases"]), ("proposed", ["closed-loop control"]))
        self.assertTrue(self.tools.run("get_topic", {"topic_id": "not-a-uuid"}).is_error)
        self.assertTrue(self.tools.run("get_topic", {"topic_id": str(uuid4())}).is_error)

    def test_submit_explains_collisions_rejections_and_quotes(self):
        result = self.tools.run("submit_analysis", {})
        self.assertTrue(result.is_error)
        result = self.tools.run("submit_proposals", proposals(
            [{"name": "feedback CONTROL", "definition": "dup"}],
            [link(new_name="feedback CONTROL"), link(existing_id=str(self.rejected.id)),
             link(existing_id=str(self.proposed.id), quote="invented")]))
        self.assertTrue(result.is_error)
        problems = {p.get("problem") for p in result.content["problems"]}
        self.assertEqual(problems, {"name_exists", "topic_rejected", "quote_not_in_analysis"})
        collision = next(p for p in result.content["problems"] if p.get("problem") == "name_exists")
        self.assertEqual(collision["existing_id"], str(self.proposed.id))
        self.assertFalse(self.tools.finished)

    def scripted_run(self):
        """First submission collides with the proposed topic; the second reuses it."""
        return [
            turn("tool_use", [tool_use("search_topics", {"query": "feedback"}, "s")]),
            turn("tool_use", [tool_use("submit_proposals", proposals(
                [{"name": "Feedback control", "definition": "dup"}], [link(new_name="Feedback control")]), "a")]),
            turn("tool_use", [tool_use("submit_proposals", proposals(
                [], [link(existing_id=str(self.proposed.id))]), "b")]),
        ]

    def test_agent_reuses_proposed_topic_and_stages_for_review(self):
        summary, outcome = run_mapper_agent(ScriptedClient(self.scripted_run()), self.conn,
                                            analysis_run_id=self.run_id, extractor_version="test",
                                            model="claude-haiku-5-5")
        self.assertEqual((summary["new_topics"], summary["links"], summary["reused_topics"]), (0, 1, 1))
        pending = list_proposals(self.conn)
        self.assertEqual([t.name for t in pending["topics"]], ["Feedback control"])  # no duplicate created
        relationship = pending["relationships"][0]
        self.assertEqual(relationship.target.id, self.proposed.id)
        self.assertIn("topic_mapper_agent_v1", relationship.provenance)
        # Review order still holds: the link waits until its topic is accepted.
        with self.assertRaises(ValueError):
            decide(self.conn, "relationship", relationship.id, ReviewStatus.ACCEPTED)
        trace = load_trace(self.conn, summary["agent_run"])["runs"][0]
        self.assertEqual((trace["kind"], trace["status"], trace["turns"]), ("mapper", "finished", 3))

    def test_no_accepted_submission_stages_nothing(self):
        text = SimpleNamespace(type="text", text="I think...")
        with self.assertRaises(AgentRunError):
            run_mapper_agent(ScriptedClient([turn("end_turn", [text]), turn("end_turn", [text])]), self.conn,
                             analysis_run_id=self.run_id, extractor_version="test", model="claude-haiku-5-5")
        self.assertEqual(list_proposals(self.conn)["relationships"], [])
        self.assertEqual(self.conn.execute("SELECT status FROM agent_runs").fetchone()[0], "no_submission")

    def test_map_topics_agent_cli(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "map.sqlite3"
            target = open_database(path)
            try:
                self.conn.backup(target)
            finally:
                target.close()
            out = io.StringIO()
            with patch("vaurien_atlas.claude_provider.create_anthropic",
                       return_value=ScriptedClient(self.scripted_run())), contextlib.redirect_stdout(out):
                code = main(["map-topics", "--db", str(path), "--run", str(self.run_id),
                             "--extractor-version", "test", "--agent"])
            self.assertEqual(code, 0)
            self.assertIn("Staged 0 new topics and 1 links", out.getvalue())
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["map-topics", "--db", str(path), "--run", str(self.run_id),
                                       "--extractor-version", "test", "--agent", "--query", "x"]), 2)


if __name__ == "__main__":
    unittest.main()
