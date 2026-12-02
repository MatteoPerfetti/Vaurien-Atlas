"""Check OpenAlex matching rules and topic import with canned responses (never the network)."""

import json
import tempfile
import unittest
from pathlib import Path

from vaurien_atlas.ingest.ingestion import import_pdf
from vaurien_atlas.integrations.openalex import link_all, link_paper
from vaurien_atlas.core.paper import ReadingStatus
from vaurien_atlas.ingest.paper_metadata import get_metadata, save_metadata
from vaurien_atlas.core.storage import initialize_database, open_database


def work(title, topics=(("T1", "Advanced Bandit Algorithms Research", 0.95), ("T2", "Reinforcement Learning in Robotics", 0.04)),
         year=2019, keywords=("safe exploration",)):
    hierarchy = {"domain": {"id": "https://openalex.org/domains/3", "display_name": "Physical Sciences"},
                 "field": {"id": "https://openalex.org/fields/17", "display_name": "Computer Science"},
                 "subfield": {"id": "https://openalex.org/subfields/1702", "display_name": "Artificial Intelligence"}}
    return {"id": "https://openalex.org/W9", "display_name": title, "publication_year": year,
            "doi": "https://doi.org/10.1/x", "authorships": [{"author": {"display_name": "Matteo Turchetta"}}],
            "keywords": [{"display_name": k, "score": 0.5} for k in keywords],
            "topics": [{"id": f"https://openalex.org/{i}", "display_name": n, "score": s, **hierarchy}
                       for i, n, s in topics]}


class OpenAlexTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.conn = open_database(Path(self.directory.name) / "a.sqlite3")
        self.addCleanup(self.conn.close)
        initialize_database(self.conn)
        self.requests = []

    def paper(self, name, content=b"x", title="Safe Exploration for Interactive Machine Learning"):
        path = Path(self.directory.name) / name
        path.write_bytes(b"%PDF-1.4\n" + content)
        paper_id = str(import_pdf(self.conn, path, ReadingStatus.READ).paper_id)
        if title:
            save_metadata(self.conn, paper_id, title=title, first_author="Turchetta", year=2020, source="model")
        return paper_id

    def get(self, answers):
        def fake(url):
            self.requests.append(url)
            for fragment, answer in answers.items():
                if fragment in url:
                    return answer
            return None
        return fake

    def test_title_match_imports_hierarchy_and_accepted_links_with_provenance(self):
        first = self.paper("a.pdf")
        second = self.paper("b.pdf", b"y")
        get = self.get({"/works?search=": {"results": [work("SAFE exploration for interactive machine-learning")]},
                        "/topics/": {"description": "Bandits."}})
        self.assertEqual(link_paper(self.conn, first, get)["topics"], ["Advanced Bandit Algorithms Research"])
        link_paper(self.conn, second, get)
        # Domain, field, subfield and the one topic above the score threshold, shared by both papers.
        levels = dict(self.conn.execute("SELECT level, COUNT(*) FROM topic_sources GROUP BY level").fetchall())
        self.assertEqual(levels, {"domain": 1, "field": 1, "subfield": 1, "topic": 1})
        rows = self.conn.execute("SELECT review_status, provenance FROM relationships").fetchall()
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(status == "accepted" and p.startswith("openalex; work=W9; topic=T1") for status, p in rows))
        self.assertEqual(get_metadata(self.conn, first)["year"], 2019)  # OpenAlex year replaces page-1 year
        stored = json.loads(self.conn.execute("SELECT keywords_json FROM external_works").fetchone()[0])
        self.assertEqual(stored[0]["name"], "safe exploration")

    def test_a_different_title_is_never_accepted(self):
        paper = self.paper("a.pdf")
        report = link_paper(self.conn, paper, self.get({"/works?search=": {"results": [work("Another paper")]}}))
        self.assertEqual(report["status"], "not_found")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM relationships").fetchone()[0], 0)

    def test_untitled_paper_matched_by_arxiv_file_name_gets_openalex_metadata(self):
        paper = self.paper("1902.02476v2.pdf", title=None)
        get = self.get({"doi:10.48550/arXiv.1902.02476": work("A Simple Baseline for Bayesian Uncertainty"),
                        "/topics/": {}})
        report = link_paper(self.conn, paper, get)
        self.assertEqual(report["matched_by"], "arxiv")
        self.assertEqual(get_metadata(self.conn, paper)["source"], "openalex")

    def test_manual_metadata_is_kept_and_linked_papers_are_skipped(self):
        paper = self.paper("a.pdf")
        save_metadata(self.conn, paper, title="Safe Exploration for Interactive Machine Learning",
                      first_author="Turchetta", year=2020, source="manual")
        get = self.get({"/works?search=": {"results": [work("Safe Exploration for Interactive Machine Learning")]},
                        "/topics/": {}})
        link_all(self.conn, get)
        self.assertEqual(get_metadata(self.conn, paper)["year"], 2020)
        count = len(self.requests)
        self.assertEqual(link_all(self.conn, get), [])  # already linked: no request
        self.assertEqual(len(self.requests), count)


if __name__ == "__main__":
    unittest.main()
