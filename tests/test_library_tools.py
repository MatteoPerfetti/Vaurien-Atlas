"""The tools that answer questions about the library (behind the MCP server), on a small fake library."""

import unittest

from vaurien_atlas.assistant.library_tools import add_note, get_paper, library_overview, papers_on_topic, search_papers
from vaurien_atlas.core.paper import Paper, ReadingStatus
from vaurien_atlas.ingest.paper_metadata import save_metadata
from vaurien_atlas.reader.prompts import list_prompts
from vaurien_atlas.core.storage import initialize_database, open_database, save_paper


class LibraryToolTests(unittest.TestCase):
    def setUp(self):
        self.conn = open_database(":memory:")
        self.addCleanup(self.conn.close)
        initialize_database(self.conn)
        self.ids = {}
        for author, title, status in (("Hu", "LoRA: Low-Rank Adaptation", ReadingStatus.READ),
                                      ("Sui", "Safe Exploration for Optimization", ReadingStatus.READ),
                                      ("Qin", "CoRA: Covariate-Aware Adaptation", ReadingStatus.QUEUED)):
            paper = Paper(reading_status=status)
            save_paper(self.conn, paper)
            self.ids[author] = str(paper.id)
            with self.conn:
                self.conn.execute("INSERT INTO paper_sources VALUES (?, 0, ?)", (str(paper.id), f"{author}.pdf"))
            save_metadata(self.conn, str(paper.id), title=title, first_author=author, year=2022, source="manual")
        with self.conn:
            self.conn.execute("INSERT INTO paper_citations VALUES (?, ?, 'openalex')", (self.ids["Qin"], self.ids["Hu"]))

    def test_papers_are_found_by_name_with_whole_words_first(self):
        # "lora" is also inside "Exploration"; the whole word wins.
        found = get_paper(self.conn, "LoRA")
        self.assertEqual((found["name"], found["cited_by"]), ("Hu 2022 - LoRA: Low-Rank Adaptation",
                                                              ["Qin 2022 - CoRA: Covariate-Aware Adaptation"]))
        with self.assertRaisesRegex(ValueError, "2 papers match"):
            get_paper(self.conn, "Adaptation")
        with self.assertRaisesRegex(ValueError, "no paper matches"):
            get_paper(self.conn, "Transformers")

    def test_overview_search_topics_and_notes(self):
        self.assertEqual(library_overview(self.conn)["papers"], {"read": 2, "to_read": 1})
        self.assertEqual([r["name"][:3] for r in search_papers(self.conn, "covariate adaptation")][0], "Qin")
        self.assertEqual(papers_on_topic(self.conn, "time series")["topics"], {})
        self.assertIn("Note saved", add_note(self.conn, "Physical AI for robots"))
        self.assertEqual(list_prompts(self.conn)[0]["text"], "Physical AI for robots")


if __name__ == "__main__":
    unittest.main()
