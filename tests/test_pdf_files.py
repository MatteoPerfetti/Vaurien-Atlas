"""Check PDF renaming on temporary files: dry run, safety skips, database paths and undo."""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from vaurien_atlas.app.cli import main
from vaurien_atlas.ingest.ingestion import import_pdf
from vaurien_atlas.core.paper import ReadingStatus
from vaurien_atlas.ingest.paper_metadata import save_metadata
from vaurien_atlas.ingest.pdf_files import apply_renames, plan_renames, undo_renames
from vaurien_atlas.core.storage import initialize_database, open_database


class RenameTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.base = Path(self.directory.name)
        self.library = self.base / "library"
        self.library.mkdir()
        self.db = self.base / "atlas.sqlite3"
        self.conn = open_database(self.db)
        self.addCleanup(self.conn.close)
        initialize_database(self.conn)

    def add(self, name, content, title=None, folder=None):
        path = (folder or self.library) / name
        path.write_bytes(b"%PDF-1.4\n" + content)
        registration = import_pdf(self.conn, path, ReadingStatus.READ)
        if title:
            save_metadata(self.conn, str(registration.paper_id), title=title, first_author="Izmailov", year=2018,
                          source="manual")
        return path, registration

    def test_dry_run_changes_nothing_then_apply_renames_and_updates_paths(self):
        path, registration = self.add("1803.05407v3.pdf", b"swa", title="Averaging Weights: Wider Optima?")
        plans = plan_renames(self.conn, self.library)
        self.assertEqual([p.action for p in plans], ["rename"])
        self.assertTrue(path.exists())  # planning moves nothing
        apply_renames(self.conn, plans)
        new = self.library / "Izmailov 2018 - Averaging Weights Wider Optima.pdf"
        self.assertTrue(new.exists())
        self.assertFalse(path.exists())
        # The same file at its new path is still the same paper, and nothing remains to rename.
        again = import_pdf(self.conn, new, ReadingStatus.READ)
        self.assertEqual((again.paper_id, again.is_duplicate), (registration.paper_id, True))
        self.assertEqual(plan_renames(self.conn, self.library), [])

    def test_unsafe_cases_are_skipped(self):
        annotated, _ = self.add("annotated.pdf", b"orca", title="Orcas")
        annotated.write_bytes(b"%PDF-1.4\norca + highlights")  # changed after import
        self.add("untitled.pdf", b"no title")
        self.add("clash.pdf", b"clash", title="Clash")
        (self.library / "Izmailov 2018 - Clash.pdf").write_bytes(b"someone else's file")
        outside = self.base / "outside"
        outside.mkdir()
        self.add("elsewhere.pdf", b"outside", title="Elsewhere", folder=outside)
        reasons = sorted(p.reason for p in plan_renames(self.conn, self.library))
        self.assertEqual(len(reasons), 3)  # the file outside the folder is not even considered
        self.assertTrue(any("content changed" in r for r in reasons))
        self.assertTrue(any("no title" in r for r in reasons))
        self.assertTrue(any("already exists" in r for r in reasons))
        self.assertEqual((self.library / "Izmailov 2018 - Clash.pdf").read_bytes(), b"someone else's file")

    def test_undo_restores_names_and_paths(self):
        path, registration = self.add("1803.05407v3.pdf", b"swa", title="SWA")
        apply_renames(self.conn, plan_renames(self.conn, self.library))
        self.assertEqual([p.action for p in undo_renames(self.conn)], ["rename"])  # dry run first
        self.assertFalse(path.exists())
        undo_renames(self.conn, apply=True)
        self.assertTrue(path.exists())
        self.assertEqual(import_pdf(self.conn, path, ReadingStatus.READ).paper_id, registration.paper_id)
        self.assertEqual(undo_renames(self.conn), [])

    def test_cli_is_a_dry_run_by_default(self):
        path, _ = self.add("1803.05407v3.pdf", b"swa", title="SWA")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main(["rename-pdfs", "--db", str(self.db), "--folder", str(self.library)]), 0)
        self.assertIn("Would rename: 1803.05407v3.pdf", out.getvalue())
        self.assertIn("Dry run", out.getvalue())
        self.assertTrue(path.exists())
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["rename-pdfs", "--db", str(self.db), "--folder", str(self.library), "--apply"]), 0)
        self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
