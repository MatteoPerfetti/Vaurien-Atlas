"""Check title extraction, its verification against page text, and manual overrides."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from vaurien_atlas.app.cli import main
from vaurien_atlas.core.paper import Paper, ReadingStatus
from vaurien_atlas.ingest.paper_metadata import (MetadataError, display_name, extract_metadata, extract_missing,
                                          get_metadata, save_metadata)
from vaurien_atlas.core.storage import initialize_database, open_database, save_paper

PAGES = ("COOPERATIVE HUNTING BEHAVIOR, PREY SELEC-\nTIVITY AND PREY HANDLING\nRobert L. Pitman\n"
         "Marine Mammal Science, 2011", "Second page text.")


def client(answer, calls=None):
    def create(**kwargs):
        if calls is not None:
            calls.append(kwargs)
        return SimpleNamespace(status="completed", output_text=json.dumps(answer),
                               usage=SimpleNamespace(input_tokens=2000, output_tokens=300))
    return SimpleNamespace(responses=SimpleNamespace(create=create))


def answer(title="Cooperative hunting behavior, prey selectivity and prey handling", author="Pitman", year=2011):
    return {"title": title, "first_author_surname": author, "year": year}


class MetadataTests(unittest.TestCase):
    def test_title_checked_against_page_ignoring_case_and_hyphenation(self):
        metadata, usage = extract_metadata(client(answer()), model="m", pages=PAGES)
        self.assertEqual(metadata, {"title": "Cooperative hunting behavior, prey selectivity and prey handling",
                                    "first_author": "Pitman", "year": 2011})

    def test_kerning_spaces_and_bracket_spacing_are_tolerated(self):
        # Real pypdf output from two papers in the library.
        pages = ("A veraging Weights Leads to Wider Optima\nPavel Izmailov",
                 "by pack ice killer whales ( Orcinus orca), type B")
        title = "Averaging Weights Leads to Wider Optima"
        self.assertEqual(extract_metadata(client(answer(title=title, author="Izmailov", year=0)), model="m",
                                          pages=pages)[0]["title"], title)
        killer = "by pack ice killer whales (Orcinus orca), type B"
        self.assertEqual(extract_metadata(client(answer(title=killer, author="", year=0)), model="m",
                                          pages=pages)[0]["title"], killer)

    def test_invented_title_is_rejected_and_unverified_parts_dropped(self):
        with self.assertRaisesRegex(MetadataError, "title not found"):
            extract_metadata(client(answer(title="Orca diets of the world")), model="m", pages=PAGES)
        metadata, _ = extract_metadata(client(answer(author="Smith", year=1999)), model="m", pages=PAGES)
        self.assertEqual((metadata["first_author"], metadata["year"]), (None, None))

    def test_display_name(self):
        self.assertEqual(display_name({"title": "T", "first_author": "Pitman", "year": 2011}), "Pitman 2011 - T")
        self.assertEqual(display_name({"title": "T", "first_author": None, "year": None}), "T")
        self.assertIsNone(display_name(None))


class MetadataStorageTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.db = Path(self.directory.name) / "meta.sqlite3"
        self.conn = open_database(self.db)
        self.addCleanup(self.conn.close)
        initialize_database(self.conn)
        self.paper = Paper(reading_status=ReadingStatus.READ)
        save_paper(self.conn, self.paper)
        with self.conn:
            self.conn.execute("INSERT INTO file_fingerprints VALUES (?, ?)", ("e" * 64, str(self.paper.id)))
            self.conn.execute("INSERT INTO extractions (sha256, extractor_version, pages_json) VALUES (?, 'test', ?)", ("e" * 64, json.dumps(PAGES)))
        self.id = str(self.paper.id)

    def test_extract_missing_skips_known_and_never_overrides_manual(self):
        calls = []
        report = extract_missing(self.conn, lambda: client(answer(), calls), model="claude-haiku-5-5")
        self.assertEqual(report[0]["name"], "Pitman 2011 - Cooperative hunting behavior, prey selectivity and prey handling")
        self.assertAlmostEqual(report[0]["cost_usd"], (2000 * 0.10 + 300 * 0.50) / 1e6)
        self.assertEqual(extract_missing(self.conn, lambda: client(answer(), calls), model="m"), [])
        self.assertEqual(len(calls), 1)
        save_metadata(self.conn, self.id, title="My title", first_author=None, year=None, source="manual")
        extract_missing(self.conn, lambda: client(answer(), calls), model="m", force=True)
        self.assertEqual(get_metadata(self.conn, self.id)["title"], "My title")

    def test_failure_is_reported_not_raised(self):
        report = extract_missing(self.conn, lambda: client(answer(title="Invented")), model="m")
        self.assertEqual((report[0]["status"], report[0]["reason"]), ("failed", "title not found on the first pages"))

    def test_set_title_command(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main(["set-title", "--db", str(self.db), "--paper", self.id, "--title", "Orcas",
                                   "--author", "Pitman", "--year", "2011"]), 0)
        self.assertEqual(get_metadata(self.conn, self.id)["source"], "manual")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(["set-title", "--db", str(self.db), "--paper",
                                   "00000000-0000-0000-0000-000000000000", "--title", "x"]), 2)


if __name__ == "__main__":
    unittest.main()
