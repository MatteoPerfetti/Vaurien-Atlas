"""Reading order: the model ranks, the code checks its answer and enforces 'cited papers first'."""

import json
import unittest
from types import SimpleNamespace

from vaurien_atlas.core.paper import Paper, ReadingStatus
from vaurien_atlas.ingest.paper_metadata import save_metadata
from vaurien_atlas.agents.reading_planner import dependency_order, plan_reading
from vaurien_atlas.core.storage import initialize_database, open_database, save_paper


class ReadingPlannerTests(unittest.TestCase):
    def setUp(self):
        self.conn = open_database(":memory:")
        self.addCleanup(self.conn.close)
        initialize_database(self.conn)
        self.ids = {}
        for name, status in (("Liang", ReadingStatus.QUEUED), ("Dai", ReadingStatus.QUEUED),
                             ("Marxer", ReadingStatus.QUEUED), ("Scheffe", ReadingStatus.READ)):
            paper = Paper(reading_status=status)
            save_paper(self.conn, paper)
            self.ids[name] = str(paper.id)
            with self.conn:
                self.conn.execute("INSERT INTO paper_sources VALUES (?, 0, ?)", (str(paper.id), f"{name}.pdf"))
            save_metadata(self.conn, str(paper.id), title=f"{name} paper", first_author=name, year=2026,
                          source="manual")
        with self.conn:  # Dai cites Liang (both to read); Marxer cites Scheffe (read)
            self.conn.executemany("INSERT INTO paper_citations VALUES (?, ?, 'openalex')",
                                  [(self.ids["Dai"], self.ids["Liang"]), (self.ids["Marxer"], self.ids["Scheffe"])])
        self.calls = []

    def client(self, order):
        def create(**request):
            self.calls.append(request)
            return SimpleNamespace(output_text=json.dumps({"order": order}),
                                   usage=SimpleNamespace(input_tokens=1000, output_tokens=200))
        return lambda: SimpleNamespace(responses=SimpleNamespace(create=create))

    def test_model_ranking_is_checked_and_cited_papers_come_first(self):
        short = {name: pid[:8] for name, pid in self.ids.items()}
        order = [{"paper": short["Dai"], "reason": "Closest to the goal.", "basis": "cleantech"},
                 {"paper": short["Dai"], "reason": "Repeated.", "basis": ""},              # dropped
                 {"paper": "unknown1", "reason": "Not a paper.", "basis": ""},             # dropped
                 {"paper": short["Marxer"], "reason": "Builds on a read paper.", "basis": "invented quote"}]
        plan = plan_reading(self.conn, self.client(order), model="claude-haiku-5-5", goals="AI for cleantech")
        names = {pid: name for name, pid in self.ids.items()}
        steps = plan["plan"]
        # Liang was not ranked, but Dai cites it, so it is moved before Dai.
        self.assertEqual([names[s["paper_id"]] for s in steps], ["Liang", "Dai", "Marxer"])
        self.assertTrue(steps[0]["moved_by_citations"])
        self.assertEqual(steps[1]["basis"], "cleantech")   # quoted from the goal line
        self.assertIsNone(steps[2]["basis"])               # not in any reader line: discarded
        self.assertIn("cites Scheffe 2026 - Scheffe paper (read)", steps[2]["facts"])
        # Nothing changed: the stored plan is reused without a model call.
        again = plan_reading(self.conn, self.client(order), model="claude-haiku-5-5", goals="AI for cleantech")
        self.assertEqual((again["status"], len(self.calls)), ("unchanged", 1))

    def test_dependency_order_keeps_the_ranking_otherwise(self):
        self.assertEqual(dependency_order(["c", "a", "b"], {"a": ["b"]}), ["c", "b", "a"])
        self.assertEqual(sorted(dependency_order(["a", "b"], {"a": ["b"], "b": ["a"]})), ["a", "b"])  # a cycle ends


if __name__ == "__main__":
    unittest.main()
