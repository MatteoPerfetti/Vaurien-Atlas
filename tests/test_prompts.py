"""The reader's prompts, the Undermind bridge, and a suggestion justified by a note instead of citations."""

import json
import types
import unittest
from datetime import datetime, timedelta, timezone

from vaurien_atlas.reader.prompts import (add_note, current_goal, interest_lines, list_prompts, prompt_refresh_due,
                                   set_active, set_goal)
from vaurien_atlas.agents.scout.scout_agent import run_scout
from vaurien_atlas.core.storage import initialize_database, open_database
from vaurien_atlas.integrations.undermind import UndermindError, parse_results, search
from vaurien_atlas.agents.scout.suggestions import active_suggestions

try:
    from scripted_model import ScriptedClient, tool_use, turn
    from test_scout import WORKS, ScoutLibrary, fake_openalex, work
except ImportError:  # when run as tests.test_prompts
    from tests.scripted_model import ScriptedClient, tool_use, turn
    from tests.test_scout import WORKS, ScoutLibrary, fake_openalex, work

BATTERY = work("W20", "Machine learning for solid-state electrolytes",
               abstract="We screen solid-state electrolytes with machine learning to speed up battery materials discovery.")


class PromptTests(unittest.TestCase):
    def setUp(self):
        self.conn = open_database(":memory:")
        self.addCleanup(self.conn.close)
        initialize_database(self.conn)

    def test_goals_keep_their_history_and_notes_are_switched_not_deleted(self):
        self.assertEqual(current_goal(self.conn, "AI for science"), "AI for science")  # imported from settings
        self.assertTrue(set_goal(self.conn, "AI for science and cleantech"))
        self.assertFalse(set_goal(self.conn, "AI for science and cleantech"))  # unchanged: no new version
        note = add_note(self.conn, "Loved a talk on battery materials")
        set_active(self.conn, note, False)
        self.assertEqual([(p["kind"], p["active"]) for p in list_prompts(self.conn)],
                         [("note", False), ("goal", True), ("goal", False)])
        self.assertEqual(interest_lines(self.conn), ["Goal: AI for science and cleantech"])

    def test_a_new_note_refreshes_once_prompts_are_quiet(self):
        add_note(self.conn, "Physical AI for robots")
        written = datetime.fromisoformat(list_prompts(self.conn)[0]["updated_at"])
        self.assertFalse(prompt_refresh_due(self.conn, written + timedelta(minutes=1)))
        self.assertTrue(prompt_refresh_due(self.conn, written + timedelta(minutes=3)))
        with self.conn:  # a refresh after the note settles it
            self.conn.execute("""INSERT INTO suggestion_runs (id, source, started_at, status)
                VALUES ('r', 'openalex', ?, 'completed')""", ((written + timedelta(minutes=3)).isoformat(),))
        self.assertFalse(prompt_refresh_due(self.conn, written + timedelta(minutes=10)))

    def test_undermind_answer_is_parsed_and_failures_are_controlled(self):
        answer = 'Here you go:\n```json\n[{"theme": 1, "title": " ML  for electrolytes ", "year": 2023, "doi": "10.1/x"},' \
                 ' {"theme": 9, "title": "Out of range theme", "doi": "not-a-doi"}, {"title": ""}]\n```'
        self.assertEqual(parse_results(answer, themes=2), [
            {"theme": 1, "title": "ML for electrolytes", "doi": "10.1/x", "year": 2023},
            {"theme": None, "title": "Out of range theme", "doi": None, "year": None}])
        fake = lambda command, **kw: types.SimpleNamespace(returncode=0, stdout=json.dumps(
            {"result": answer, "total_cost_usd": 0.01}))
        result = search(["battery materials"], cli=__file__, run=fake)
        self.assertEqual((len(result["results"]), result["cost_usd"]), (2, 0.01))
        broken = lambda command, **kw: types.SimpleNamespace(returncode=1, stdout="not json")
        with self.assertRaises(UndermindError):
            search(["battery materials"], cli=__file__, run=broken)


class NoteDrivenSuggestionTests(ScoutLibrary):
    """Reuses the two-paper library of test_scout."""

    def test_untied_work_needs_a_quoted_prompt_and_records_its_sources(self):
        add_note(self.conn, "Loved a talk on AI for battery materials")
        WORKS["W20"] = BATTERY
        self.addCleanup(WORKS.pop, "W20")

        def openalex(url):
            if "/works/doi:" in url:
                return BATTERY
            return fake_openalex(url)
        undermind = lambda themes: {"results": [{"theme": 1, "title": BATTERY["display_name"], "doi": "10.1/b",
                                                 "year": 2024}], "cost_usd": 0.0}
        tied = {"work_id": "W10", "kind": "deepen", "from_papers": [self.short("W1")], "profile_basis": "",
                "reason": "The foundation model that both of your forecasting papers build on.",
                "abstract_quote": "strong zero-shot accuracy across domains"}
        battery = {"work_id": "W20", "kind": "explore", "from_papers": [], "profile_basis": "",
                   "reason": "Machine learning for battery materials, the theme of your latest note.",
                   "abstract_quote": "battery materials discovery"}
        fixed = dict(battery, profile_basis="AI for battery materials")
        # Three candidates exist (two tied, one from Undermind), so three suggestions are required.
        recent = dict(tied, work_id="W13", kind="prepare", from_papers=[self.short("W2")],
                      reason="A recent follow-up that builds on the forecasting paper still in your queue.")
        client = ScriptedClient([
            turn("tool_use", [tool_use("submit_suggestions", {"suggestions": [tied, recent, battery]}, "a")]),
            turn("tool_use", [tool_use("submit_suggestions", {"suggestions": [tied, recent, fixed]}, "b")])])
        report = run_scout(self.conn, client, model="claude-haiku-5-5", get=openalex, undermind=undermind,
                           now=datetime(2026, 12, 1, tzinfo=timezone.utc))
        problems = json.loads(client.requests[1]["messages"][-1]["content"][0]["content"])["problems"]
        self.assertTrue(any("profile_basis quoting the goal, a note" in p for p in problems))
        self.assertEqual(report["sources_used"], ["library", "undermind"])
        stored = {s["work_id"]: s for s in active_suggestions(self.conn, datetime(2026, 12, 2, tzinfo=timezone.utc))}
        self.assertEqual((stored["W20"]["found_by"], stored["W20"]["basis_kind"]), (["undermind"], "note"))
        # The scout saw the reader's note among its inputs.
        self.assertIn("Loved a talk on AI for battery materials", client.requests[0]["messages"][0]["content"][0]["text"])


if __name__ == "__main__":
    unittest.main()
