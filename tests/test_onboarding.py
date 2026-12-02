"""First-run setup for someone who clones the repository: settings, database, autostart script."""

import tempfile
import unittest
from pathlib import Path

from vaurien_atlas.app.onboarding import TASK_NAME, autostart_script, init
from vaurien_atlas.reader.prompts import current_goal
from vaurien_atlas.core.settings import load_settings
from vaurien_atlas.core.storage import open_database


class OnboardingTests(unittest.TestCase):
    def test_init_writes_readable_settings_and_a_ready_database_without_overwriting(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / "vault").mkdir()
            settings_file = base / "settings.local.toml"
            done = init(read=str(base / "Read"), queued=str(base / "To read"), vault=str(base / "vault"),
                        goals="AI for science", settings_file=settings_file)
            self.assertEqual(len(done), 4)
            loaded = load_settings(settings_file)
            self.assertEqual(Path(loaded["queued_papers"]), (base / "To read").resolve())
            self.assertTrue((base / "Read").is_dir())  # paper folders are created
            connection = open_database(loaded["database"])
            try:
                self.assertEqual(current_goal(connection), "AI for science")
            finally:
                connection.close()
            with self.assertRaisesRegex(ValueError, "already exists"):
                init(read="a", queued="b", vault=str(base / "vault"), settings_file=settings_file)
            with self.assertRaisesRegex(ValueError, "vault folder not found"):
                init(read=str(base / "r"), queued=str(base / "q"), vault=str(base / "missing"),
                     settings_file=base / "other.toml")

    def test_autostart_script_creates_and_removes_only_its_own_objects(self):
        install = autostart_script(True, repository=Path("C:/repo"))
        self.assertIn(f"-TaskName '{TASK_NAME}'", install)
        self.assertIn("-Priority 7", install)  # below normal: the watcher must stay light
        self.assertIn("vaurien_atlas.cli prompts", install)
        remove = autostart_script(False, repository=Path("C:/repo"))
        self.assertIn(f"Unregister-ScheduledTask -TaskName '{TASK_NAME}'", remove)
        self.assertNotIn("Register-ScheduledTask -TaskName", remove.replace("Unregister", ""))


if __name__ == "__main__":
    unittest.main()
