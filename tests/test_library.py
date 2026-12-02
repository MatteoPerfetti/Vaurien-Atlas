"""Library folders, reading status, relinking, readable review and graph colours (no model calls)."""

import json
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from vaurien_atlas.ingest.ingestion import import_pdf
from vaurien_atlas.core.knowledge import Topic
from vaurien_atlas.ingest.library import relink_pdf, resolve_id, sync_library
from vaurien_atlas.outputs.obsidian_export import apply_graph_colors
from vaurien_atlas.core.paper import ReadingStatus
from vaurien_atlas.ingest.pdf_files import plan_renames
from vaurien_atlas.ingest.paper_metadata import save_metadata
from vaurien_atlas.review.review import decide_many, format_proposals
from vaurien_atlas.core.storage import initialize_database, open_database, save_topic
from vaurien_atlas.core.settings import load_settings


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        base = Path(self.directory.name)
        self.read, self.queued = base / "LETTI", base / "DA LEGGERE"
        self.read.mkdir()
        self.queued.mkdir()
        self.conn = open_database(base / "atlas.sqlite3")
        self.addCleanup(self.conn.close)
        initialize_database(self.conn)

    def status(self, paper_id):
        return self.conn.execute("SELECT reading_status FROM papers WHERE id=?", (str(paper_id),)).fetchone()[0]

    def sync(self):
        return sync_library(self.conn, read_folder=self.read, queued_folder=self.queued)

    def test_moving_a_file_to_the_read_folder_marks_the_paper_read(self):
        pdf = self.queued / "paper.pdf"
        pdf.write_bytes(b"%PDF-1.4\npaper")
        paper = import_pdf(self.conn, pdf, ReadingStatus.QUEUED).paper_id
        self.assertEqual(self.sync(), [])
        moved = self.read / "paper.pdf"
        pdf.rename(moved)  # what the user does in the file explorer
        statuses = {entry.status for entry in self.sync()}
        self.assertEqual(statuses, {"new_path", "updated"})
        self.assertEqual(self.status(paper), "read")
        # Unknown and annotated files are reported, never imported or changed.
        (self.queued / "new.pdf").write_bytes(b"%PDF-1.4\nnew")
        moved.write_bytes(b"%PDF-1.4\npaper + highlights")
        reported = {entry.status for entry in self.sync()}
        self.assertEqual(reported, {"not_in_library", "changed_since_import"})

    def test_relink_attaches_an_annotated_file_so_it_can_be_renamed(self):
        pdf = self.queued / "orca.pdf"
        pdf.write_bytes(b"%PDF-1.4\norca")
        paper = str(import_pdf(self.conn, pdf, ReadingStatus.QUEUED).paper_id)
        save_metadata(self.conn, paper, title="Orcas", first_author="Pitman", year=2011, source="manual")
        pdf.write_bytes(b"%PDF-1.4\norca + highlights")
        self.assertEqual(plan_renames(self.conn, self.queued)[0].action, "skip")
        relink_pdf(self.conn, str(pdf), resolve_id(self.conn, "papers", paper[:8]))
        self.assertEqual(plan_renames(self.conn, self.queued)[0].action, "rename")
        with self.assertRaises(ValueError):
            relink_pdf(self.conn, str(pdf), paper)  # already registered

    def test_edited_file_matching_an_imported_copy_follows_that_paper(self):
        # The real case: an annotated original whose copy was imported as a separate paper.
        original = self.queued / "orca.pdf"
        original.write_bytes(b"%PDF-1.4\norca")
        old_paper = str(import_pdf(self.conn, original, ReadingStatus.QUEUED).paper_id)
        original.write_bytes(b"%PDF-1.4\norca + highlights")
        copy = Path(self.directory.name) / "copy.pdf"
        copy.write_bytes(original.read_bytes())
        new_paper = str(import_pdf(self.conn, copy, ReadingStatus.QUEUED).paper_id)
        self.assertEqual([e.status for e in self.sync()], ["path_updated"])
        sources = dict(self.conn.execute("SELECT path, paper_id FROM paper_sources").fetchall())
        self.assertEqual(sources[str(original.resolve()).lower()], new_paper)
        self.assertNotIn(old_paper, sources.values())
        self.assertEqual(self.sync(), [])

    def test_readable_review_and_batch_decisions(self):
        pdf = self.read / "p.pdf"
        pdf.write_bytes(b"%PDF-1.4\np")
        paper = str(import_pdf(self.conn, pdf, ReadingStatus.READ).paper_id)
        topic = Topic("SafeOpt", "Safe Bayesian optimization")
        save_topic(self.conn, topic)
        link = str(uuid4())
        with self.conn:
            self.conn.execute("INSERT INTO relationships VALUES (?, ?, NULL, ?, 'covers', 'test', 'proposed')",
                              (link, paper, str(topic.id)))
            self.conn.execute("INSERT INTO relationship_evidence VALUES (?, 0, ?, 'safe set', 'page 4')", (link, paper))
        text = format_proposals(self.conn)
        self.assertIn(f"[{str(topic.id)[:8]}] SafeOpt", text)
        self.assertIn('"safe set" (page 4)', text)
        done = decide_many(self.conn, accept=[str(topic.id)[:8]], reject=[], with_links=True)
        self.assertEqual(len(done), 2)  # the topic, then its link
        self.assertEqual(format_proposals(self.conn), "Nothing to review.")

    def test_graph_colors_keep_user_settings_and_groups(self):
        vault = Path(self.directory.name) / "vault"
        (vault / ".obsidian").mkdir(parents=True)
        graph = vault / ".obsidian" / "graph.json"
        graph.write_text(json.dumps({"repelStrength": 10, "colorGroups": [{"query": "path:Daily", "color": {"a": 1, "rgb": 1}}]}))
        self.assertTrue(apply_graph_colors(vault))
        data = json.loads(graph.read_text())
        self.assertEqual(data["repelStrength"], 10)
        self.assertEqual([g["query"] for g in data["colorGroups"]],
                         ["path:Daily", "tag:#vaurien/read", "tag:#vaurien/to-read", "tag:#vaurien/topic",
                          "tag:#vaurien/suggested"])
        self.assertTrue((vault / ".obsidian" / "graph.json.vaurien-backup").exists())
        self.assertFalse(apply_graph_colors(vault))  # idempotent

    def test_graph_colors_reach_bookmarked_graph_views(self):
        # A bookmarked graph view stores its own colour groups; it must turn suggestions red too.
        vault = Path(self.directory.name) / "vault"
        (vault / ".obsidian").mkdir(parents=True)
        marks = vault / ".obsidian" / "bookmarks.json"
        marks.write_text(json.dumps({"items": [
            {"type": "graph", "title": "Papers", "options": {"search": "tag:#vaurien/paper", "colorGroups": [
                {"query": "tag:#vaurien/read", "color": {"a": 1, "rgb": 1}}]}},
            {"type": "file", "path": "Home.md"}]}))
        self.assertTrue(apply_graph_colors(vault))
        items = json.loads(marks.read_text())["items"]
        self.assertIn("tag:#vaurien/suggested", [g["query"] for g in items[0]["options"]["colorGroups"]])
        self.assertEqual(items[0]["options"]["search"], "tag:#vaurien/paper")  # the view itself is untouched
        self.assertEqual(items[1], {"type": "file", "path": "Home.md"})

    def test_settings_resolve_relative_paths_and_ignore_placeholders(self):
        settings = Path(self.directory.name) / "settings.local.toml"
        settings.write_text('[paths]\ndatabase = "data/a.sqlite3"\nexport_vault = "path/to/isolated-test-vault"\n')
        loaded = load_settings(settings)
        self.assertEqual(loaded["database"], str((settings.parent / "data/a.sqlite3").resolve()))
        self.assertNotIn("export_vault", loaded)
        settings.write_text('[profile]\ncv = "cv.pdf"\nredact_names = ["Ada"]\n'
                            'goals = """Become an\n  energy data scientist"""\n')
        loaded = load_settings(settings)
        self.assertEqual((loaded["redact_names"], loaded["goals"]), (["Ada"], "Become an energy data scientist"))
        self.assertEqual(loaded["cv"], str((settings.parent / "cv.pdf").resolve()))


if __name__ == "__main__":
    unittest.main()
