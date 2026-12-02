"""Check the Obsidian exporter on temporary vaults; no real vault is touched."""

import contextlib
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from vaurien_atlas.agents.analyst.analyst import SECTIONS
from vaurien_atlas.app.cli import main
from vaurien_atlas.core.knowledge import ReviewStatus, Topic
from vaurien_atlas.outputs.obsidian_export import (BEGIN, EXPORT_FOLDER, MANIFEST_NAME, export_vault, inline,
                                           safe_filename)
from vaurien_atlas.core.paper import Paper, ReadingStatus
from vaurien_atlas.ingest.paper_metadata import save_metadata
from vaurien_atlas.review.review import decide
from vaurien_atlas.core.storage import initialize_database, open_database, save_paper, save_topic

PAGES = ("Feedback stabilizes the system. See [[Evil]] #tag $x$ <script>",)


class ObsidianExportTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.vault = Path(self.directory.name) / "vault"
        self.vault.mkdir()
        (self.vault / "Welcome.md").write_text("my own note", encoding="utf-8")
        self.db = Path(self.directory.name) / "atlas.sqlite3"
        self.conn = open_database(self.db)
        self.addCleanup(self.conn.close)
        initialize_database(self.conn)
        self.paper = Paper(reading_status=ReadingStatus.READ, title="Control: a study?")
        save_paper(self.conn, self.paper)
        analysis = {name: [] for name in SECTIONS}
        analysis.update(unknowns=["Unknown thing"], extraction_limitations=["Text only"])
        analysis["findings"] = [{"text": "Feedback stabilizes", "origin": "paper_claim",
                                 "evidence": [{"page": 1, "quote": "See [[Evil]] #tag $x$ <script>"}]}]
        run_id, sha = uuid4(), "d" * 64
        self.topic = Topic("Feedback control", "Control using measured output", aliases=("closed loop",))
        save_topic(self.conn, self.topic)
        link_id = str(uuid4())
        with self.conn:
            self.conn.execute("INSERT INTO file_fingerprints VALUES (?, ?)", (sha, str(self.paper.id)))
            self.conn.execute("INSERT INTO extractions (sha256, extractor_version, pages_json) VALUES (?, ?, ?)", (sha, "test", json.dumps(PAGES)))
            self.conn.execute("""INSERT INTO analysis_runs
                (id,paper_id,fingerprint,cache_key,model,instruction_version,status,started_at,result_json)
                VALUES (?, ?, ?, 'key', 'claude-haiku-5-5', 'v1', 'completed', 'now', ?)""",
                (str(run_id), str(self.paper.id), sha, json.dumps({
                    "analysis": analysis, "analysis_status": "complete", "mode": "agent",
                    "model": "claude-haiku-5-5", "extractor_version": "test"})))
            self.conn.execute("""INSERT INTO relationships VALUES (?, ?, NULL, ?, 'covers', 'test', 'proposed')""",
                              (link_id, str(self.paper.id), str(self.topic.id)))
            self.conn.execute("INSERT INTO relationship_evidence VALUES (?, 0, ?, ?, 'page 1')",
                              (link_id, str(self.paper.id), "Feedback stabilizes"))
        self.link_id = link_id
        self.root = self.vault / EXPORT_FOLDER

    def export(self, **options):
        return export_vault(self.conn, self.vault, **options)

    def test_accepted_only_by_default_and_proposals_marked_when_included(self):
        self.export()
        self.assertFalse((self.root / "Topics").exists())
        paper_note = (self.root / "Papers" / "Control a study.md").read_text(encoding="utf-8")
        self.assertIn("Generated analysis, not reviewed", paper_note)
        self.assertIn("- none yet", paper_note)
        self.export(include_proposed=True)
        topic_note = (self.root / "Topics" / "Feedback control.md").read_text(encoding="utf-8")
        self.assertIn("[!warning] Unreviewed proposal", topic_note)
        self.assertIn('review_status: "proposed"', topic_note)
        self.assertIn('aliases: ["closed loop"]', topic_note)
        self.assertIn(f"[[{EXPORT_FOLDER}/Papers/Control a study|", topic_note)

    def test_paper_text_cannot_inject_obsidian_syntax(self):
        self.export()
        note = (self.root / "Papers" / "Control a study.md").read_text(encoding="utf-8")
        self.assertNotIn("[[Evil]]", note)
        self.assertNotIn("<script>", note)
        self.assertIn("\\#tag", note)
        self.assertEqual(inline("a\n%%b%%"), "a % %b% %")

    def test_second_export_changes_nothing_and_user_notes_survive(self):
        self.export(include_proposed=True)
        note = self.root / "Topics" / "Feedback control.md"
        note.write_text(note.read_text(encoding="utf-8") + "My reflection.\n", encoding="utf-8")
        report = self.export(include_proposed=True)
        self.assertEqual((report.created, report.updated), ([], []))
        # Accepting the topic changes the generated part but keeps the reflection.
        decide(self.conn, "topic", self.topic.id, ReviewStatus.ACCEPTED)
        report = self.export(include_proposed=True)
        self.assertIn("Topics/Feedback control.md", report.updated)
        text = note.read_text(encoding="utf-8")
        self.assertIn("My reflection.", text)
        self.assertNotIn("Unreviewed proposal", text)
        self.assertEqual((self.vault / "Welcome.md").read_text(encoding="utf-8"), "my own note")

    def test_foreign_file_and_removed_markers_are_never_overwritten(self):
        (self.root / "Papers").mkdir(parents=True)
        foreign = self.root / "Papers" / "Control a study.md"
        foreign.write_text("someone else's note", encoding="utf-8")
        report = self.export()
        self.assertIn("Papers/Control a study.md", report.conflicts)
        self.assertEqual(foreign.read_text(encoding="utf-8"), "someone else's note")
        index = self.root / "Home.md"
        index.write_text("markers deleted by hand", encoding="utf-8")
        self.assertIn("Home.md", self.export().conflicts)

    def test_orphans_removed_only_when_unedited(self):
        self.export(include_proposed=True)
        # The topic is rejected, so its note is no longer generated.
        with self.conn:
            self.conn.execute("UPDATE topics SET review_status='rejected' WHERE id=?", (str(self.topic.id),))
        report = self.export(include_proposed=True)
        self.assertEqual(report.removed, ["Topics/Feedback control.md"])
        self.assertFalse((self.root / "Topics" / "Feedback control.md").exists())
        # An edited orphan is kept.
        with self.conn:
            self.conn.execute("UPDATE topics SET review_status='proposed' WHERE id=?", (str(self.topic.id),))
        self.export(include_proposed=True)
        note = self.root / "Topics" / "Feedback control.md"
        note.write_text(note.read_text(encoding="utf-8") + "edited", encoding="utf-8")
        with self.conn:
            self.conn.execute("UPDATE topics SET review_status='rejected' WHERE id=?", (str(self.topic.id),))
        report = self.export(include_proposed=True)
        self.assertEqual(report.kept_orphans, ["Topics/Feedback control.md"])
        self.assertTrue(note.exists())

    def test_dry_run_writes_nothing(self):
        report = self.export(dry_run=True)
        self.assertTrue(report.created)
        self.assertFalse(self.root.exists())

    def test_filenames_are_safe(self):
        self.assertEqual(safe_filename('a/b:c*?"<>|#^[x]'), "a b c x")
        self.assertEqual(safe_filename("CON"), "CON_")
        self.assertEqual(safe_filename(" .. "), "Untitled")

    def test_manifest_and_markers(self):
        self.export()
        manifest = json.loads((self.root / MANIFEST_NAME).read_text(encoding="utf-8"))
        self.assertIn("Papers/Control a study.md", manifest["files"])
        self.assertIn(BEGIN, (self.root / "Papers" / "Control a study.md").read_text(encoding="utf-8"))

    def add_second_paper(self):
        """A second paper linked to the same topic, with metadata and a real PDF file."""
        other = Paper(reading_status=ReadingStatus.QUEUED)
        save_paper(self.conn, other)
        pdf = Path(self.directory.name) / "2019 file.pdf"
        pdf.write_bytes(b"%PDF-1.4")
        link_id = str(uuid4())
        with self.conn:
            self.conn.execute("INSERT INTO paper_sources VALUES (?, 0, ?)", (str(other.id), str(pdf)))
            self.conn.execute("""INSERT INTO relationships VALUES (?, ?, NULL, ?, 'covers', 'test', 'proposed')""",
                              (link_id, str(other.id), str(self.topic.id)))
            self.conn.execute("INSERT INTO relationship_evidence VALUES (?, 0, ?, 'Feedback again', 'page 3')",
                              (link_id, str(other.id)))
        save_metadata(self.conn, str(other.id), title="Safe feedback", first_author="Sui", year=2019, source="manual")
        return other

    def test_paper_note_layout_and_linked_papers(self):
        self.add_second_paper()
        self.export(include_proposed=True)
        note = (self.root / "Papers" / "Control a study.md").read_text(encoding="utf-8")
        self.assertIn("> [!abstract] In brief", note)
        self.assertIn("**Key finding:** Feedback stabilizes (p. 1)", note)
        self.assertIn("> [!note]- Findings (1)", note)  # collapsed until clicked
        self.assertIn("[[Vaurien Atlas/Papers/Sui 2019 - Safe feedback|Sui 2019 - Safe feedback]] — 1 shared topic", note)
        other = (self.root / "Papers" / "Sui 2019 - Safe feedback.md").read_text(encoding="utf-8")
        self.assertIn("[Open PDF](file:///", other)
        self.assertIn("2019%20file.pdf", other)
        self.assertIn("PDF not found", note)  # the first paper has no source file
        home = (self.root / "Home.md").read_text(encoding="utf-8")
        self.assertIn("## Shared topics (1)", home)
        self.assertIn("## Reading order (1)", home)

    def test_canvas_maps_are_valid_and_user_layout_is_kept(self):
        self.add_second_paper()
        self.export(include_proposed=True)
        canvas = json.loads((self.root / "Maps" / "Paper map.canvas").read_text(encoding="utf-8"))
        files = [n["file"] for n in canvas["nodes"] if n["type"] == "file"]
        self.assertTrue(all((self.vault / f).exists() for f in files))
        self.assertEqual(len(canvas["edges"]), 1)
        self.assertIn("1 shared topic", canvas["edges"][0]["label"])
        self.assertTrue(any(n["type"] == "group" and n["label"].startswith("Cluster:") for n in canvas["nodes"]))
        topic_map = json.loads((self.root / "Maps" / "Topic map.canvas").read_text(encoding="utf-8"))
        self.assertEqual([n["color"] for n in topic_map["nodes"] if n["type"] == "file"], ["3"])
        path = self.root / "Maps" / "Paper map.canvas"
        # Obsidian reformats a canvas it opens; that alone must not freeze the map.
        reformatted = json.loads(path.read_text(encoding="utf-8"))
        reformatted["edges"][0]["fromSide"] = "left"
        path.write_text(json.dumps(reformatted, separators=(",", ":")), encoding="utf-8")
        save_metadata(self.conn, str(self.paper.id), title="Retitled", first_author=None, year=None, source="manual")
        self.assertIn("Maps/Paper map.canvas", self.export(include_proposed=True).updated)
        # A reformatted map still updates when new papers change the layout.
        reformatted = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps(reformatted, separators=(",", ":")), encoding="utf-8")
        third = Paper(reading_status=ReadingStatus.READ)
        save_paper(self.conn, third)
        link_id = str(uuid4())
        with self.conn:
            self.conn.execute("INSERT INTO relationships VALUES (?, ?, NULL, ?, 'covers', 'test', 'proposed')",
                              (link_id, str(third.id), str(self.topic.id)))
            self.conn.execute("INSERT INTO relationship_evidence VALUES (?, 0, ?, 'Feedback', 'page 1')",
                              (link_id, str(third.id)))
        self.assertIn("Maps/Paper map.canvas", self.export(include_proposed=True).updated)
        # The user moves a card: the map is no longer regenerated.
        path.write_text(path.read_text(encoding="utf-8").replace('"x": 40', '"x": 41', 1), encoding="utf-8")
        save_metadata(self.conn, str(self.paper.id), title="Renamed", first_author=None, year=None, source="manual")
        report = self.export(include_proposed=True)
        self.assertIn("Maps/Paper map.canvas", report.kept_edited)
        self.assertIn('"x": 41', path.read_text(encoding="utf-8"))

    def test_topic_note_opens_with_clickable_papers_and_map_cards_show_them(self):
        self.add_second_paper()
        self.export(include_proposed=True)
        note = (self.root / "Topics" / "Feedback control.md").read_text(encoding="utf-8")
        # The paper list is the first section, before the definition.
        self.assertLess(note.index("## Papers"), note.index("[!abstract] Definition"))
        self.assertIn("|Sui 2019 - Safe feedback]] · [PDF](file:///", note)
        self.assertIn("· *to read*", note)
        topic_map = json.loads((self.root / "Maps" / "Topic map.canvas").read_text(encoding="utf-8"))
        self.assertEqual({n.get("subpath") for n in topic_map["nodes"] if n["type"] == "file"}, {"#Papers"})

    def test_old_index_note_is_removed_when_unedited(self):
        self.root.mkdir(parents=True)
        old = self.root / "Vaurien Atlas.md"
        old.write_text("old index", encoding="utf-8")
        (self.root / MANIFEST_NAME).write_text(json.dumps({"version": 1, "files": {
            "Vaurien Atlas.md": {"sha256": hashlib.sha256(b"old index").hexdigest()}}}), encoding="utf-8")
        self.assertEqual(self.export().removed, ["Vaurien Atlas.md"])
        self.assertFalse(old.exists())

    def test_long_names_are_cut_at_a_word(self):
        title = ("Pitman 2012 - Cooperative hunting behavior, prey selectivity and prey handling by "
                 "pack ice killer whales (Orcinus orca), type B, in Antarctic Peninsula waters")
        name = safe_filename(title)
        self.assertLessEqual(len(name), 100)
        # A prefix of the title ending at a whole word, without trailing punctuation.
        self.assertTrue(title.startswith(name))
        self.assertIn(title[len(name)], " ,(")
        self.assertFalse(name.endswith(("," , " ", "-")))
        self.assertEqual(safe_filename(title, 120), "Pitman 2012 - Cooperative hunting behavior, prey selectivity "
                                                    "and prey handling by pack ice killer whales")

    def test_cli_command(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main(["export-obsidian", "--db", str(self.db), "--vault", str(self.vault),
                                   "--dry-run", "--include-proposed"]), 0)
        self.assertIn("Would create", out.getvalue())
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(["export-obsidian", "--db", str(self.db), "--vault",
                                   str(self.vault / "missing")]), 2)


if __name__ == "__main__":
    unittest.main()
