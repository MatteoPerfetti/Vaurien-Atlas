"""Reading suggestions: candidate filters, the scout's checks, the refresh schedule, the profile and the vault.

OpenAlex and the model are fakes; nothing leaves the computer.
"""

import json
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from vaurien_atlas.outputs.obsidian_export import export_vault
from vaurien_atlas.core.paper import Paper, ReadingStatus
from vaurien_atlas.ingest.paper_metadata import save_metadata
from vaurien_atlas.agents.profile import redact, verify
from vaurien_atlas.agents.scout.scout_agent import run_scout
from vaurien_atlas.core.knowledge import ReviewStatus, Topic
from vaurien_atlas.core.storage import initialize_database, open_database, save_paper, save_topic
from vaurien_atlas.agents.scout.suggestions import (active_suggestions, find_candidates, rate, record_answer, refresh_due,
                                       suggestion_history)

try:
    from scripted_model import ScriptedClient, tool_use, turn
except ImportError:  # when run as tests.test_scout
    from tests.scripted_model import ScriptedClient, tool_use, turn

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
ABSTRACT = "We pretrain a forecasting model on many series and show strong zero-shot accuracy across domains."


def work(work_id, title, *, percentile=0.9, year=2024, retracted=False, abstract=ABSTRACT):
    words = {}
    for position, word in enumerate(abstract.split()):
        words.setdefault(word, []).append(position)
    return {"id": f"https://openalex.org/{work_id}", "display_name": title, "publication_year": year,
            "type": "article", "is_retracted": retracted, "is_paratext": False, "language": "en",
            "cited_by_count": 100, "citation_normalized_percentile": {"value": percentile},
            "abstract_inverted_index": words, "authorships": [{"author": {"display_name": "Ada Ansari"}}],
            "topics": [{"display_name": "Time Series"}], "doi": None, "open_access": {}, "primary_location": {}}


# Library: W1 (read) and W2 (to read). Around them:
#   W10 is cited by both          -> passes (two ties)
#   W11 is cited by W1 only, 0.6  -> dropped (one tie, not a top-1% foundation)
#   W12 is cited by both, retracted -> dropped
#   W13 cites W1 and W2           -> passes (found through the forward search)
WORKS = {"W10": work("W10", "Chronos"), "W11": work("W11", "Narrow variant", percentile=0.6),
         "W12": work("W12", "Withdrawn", retracted=True), "W13": work("W13", "Recent follow-up", year=2026)}


def fake_openalex(url):
    if "select=referenced_works" in url:
        return {"referenced_works": ["https://openalex.org/W10", "https://openalex.org/W12"]
                + (["https://openalex.org/W11"] if "/W1?" in url else [])}
    if "filter=cites:" in url:
        return {"results": [WORKS["W13"]] if "from_publication_date" not in url else []}
    if "filter=openalex:" in url:
        ids = url.split("filter=openalex:")[1].split("&")[0].split("|")
        return {"results": [WORKS[i] for i in ids if i in WORKS]}
    return None


class ScoutLibrary(unittest.TestCase):
    """A two-paper library linked to OpenAlex; shared by the suggestion tests (no tests of its own)."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.conn = open_database(":memory:")
        self.addCleanup(self.conn.close)
        initialize_database(self.conn)
        self.ids = {}
        # A shared accepted topic, so both library papers appear in the vault export.
        topic = Topic("Time Series", "Forecasting", review_status=ReviewStatus.ACCEPTED)
        save_topic(self.conn, topic)
        for work_id, status, author in (("W1", ReadingStatus.READ, "Han"), ("W2", ReadingStatus.QUEUED, "Ning")):
            paper = Paper(reading_status=status)
            save_paper(self.conn, paper)
            pid = str(paper.id)
            self.ids[work_id] = pid
            with self.conn:
                self.conn.execute("INSERT INTO paper_sources VALUES (?, 0, ?)", (pid, f"{work_id}.pdf"))
                self.conn.execute("""INSERT INTO external_works (paper_id, source, external_id, doi, publication_year, title, matched_by, keywords_json, fetched_at) VALUES (?, 'openalex', ?, NULL, 2025, ?, 'title',
                    '[]', 'now')""", (pid, work_id, f"Paper {work_id}"))
            save_metadata(self.conn, pid, title=f"Paper {work_id}", first_author=author, year=2025, source="manual")
            with self.conn:
                self.conn.execute("""INSERT INTO relationships VALUES (?, ?, NULL, ?, 'covers', 'openalex',
                    'accepted')""", (f"link-{work_id}", pid, str(topic.id)))
                self.conn.execute("INSERT INTO relationship_evidence VALUES (?, 0, ?, 'Assigned', 'openalex')",
                                  (f"link-{work_id}", pid))

    def short(self, work_id):
        return self.ids[work_id][:8]


class ScoutTests(ScoutLibrary):
    def test_only_strongly_tied_quality_candidates_pass(self):
        found = find_candidates(self.conn, fake_openalex, now=NOW)
        self.assertEqual(sorted(c["work_id"] for c in found["candidates"]), ["W10", "W13"])
        self.assertEqual(found["dropped"].get("weak_tie"), 1)               # W11
        self.assertEqual(found["dropped"].get("retracted_or_paratext"), 1)  # W12
        chronos = next(c for c in found["candidates"] if c["work_id"] == "W10")
        self.assertEqual(sorted(chronos["cited_by_library"]), sorted(self.ids.values()))
        self.assertEqual(chronos["abstract"], ABSTRACT)

    def suggestion(self, work_id, from_work, kind="deepen", quote="strong zero-shot accuracy across domains"):
        return {"work_id": work_id, "kind": kind, "from_papers": [self.short(from_work)],
                "reason": "The foundation model that both of your forecasting papers build on.",
                "abstract_quote": quote, "profile_basis": ""}

    def test_scout_corrects_rejected_claims_then_stores_suggestions(self):
        self.make_suggestions()

    def make_suggestions(self):
        # Only two candidates exist, so two suggestions are enough.
        wrong = [self.suggestion("W10", "W1", quote="a sentence that is not in the abstract"),
                 self.suggestion("W13", "W2", kind="deepen")]  # deepen from a paper still to read
        right = [self.suggestion("W10", "W1"), self.suggestion("W13", "W2", kind="prepare")]
        client = ScriptedClient([turn("tool_use", [tool_use("submit_suggestions", {"suggestions": wrong}, "a")]),
                                 turn("tool_use", [tool_use("submit_suggestions", {"suggestions": right}, "b")])])
        report = run_scout(self.conn, client, model="claude-haiku-5-5", get=fake_openalex, now=NOW,
                           undermind=lambda themes: {"results": [], "cost_usd": 0.0})
        problems = json.loads(client.requests[1]["messages"][-1]["content"][0]["content"])["problems"]
        self.assertTrue(any("abstract_quote" in p for p in problems))
        self.assertTrue(any("'deepen' needs a from_paper the reader has read" in p for p in problems))
        self.assertEqual((report["suggestions"], report["rejected_submissions"]), (2, 1))
        active = active_suggestions(self.conn, NOW)
        self.assertEqual({s["work_id"] for s in active}, {"W10", "W13"})
        self.assertEqual(active[0]["from_papers"][0] in self.ids.values(), True)
        # The scout's trace is recorded like the other agents'.
        self.assertEqual(self.conn.execute("SELECT kind, status FROM agent_runs").fetchone(), ("scout", "finished"))

    def test_ratings_steer_the_next_refresh_and_every_refresh_is_frozen(self):
        self.make_suggestions()
        first = self.conn.execute("SELECT input_json FROM suggestion_runs").fetchone()[0]
        frozen = json.loads(first)
        self.assertEqual(sorted(c["work_id"] for c in frozen["candidates"]), ["W10", "W13"])
        self.assertIn("abstract", frozen["candidates"][0])  # enough to replay without OpenAlex
        rate(self.conn, "W10", "known")
        rate(self.conn, "W13", "useful")
        self.assertEqual({s["work_id"]: s["rating"] for s in suggestion_history(self.conn, NOW)},
                         {"W10": "known", "W13": "useful"})
        # Next refresh: the known work is no longer a candidate, and the scout sees both ratings.
        retry = {"work_id": "W10", "kind": "deepen", "from_papers": [self.short("W1")], "profile_basis": "",
                 "reason": "The foundation model that both of your forecasting papers build on.",
                 "abstract_quote": "strong zero-shot accuracy across domains"}
        keep = dict(retry, work_id="W13", kind="prepare", from_papers=[self.short("W2")])
        client = ScriptedClient([turn("tool_use", [tool_use("submit_suggestions", {"suggestions": [retry]}, "a")]),
                                 turn("tool_use", [tool_use("submit_suggestions", {"suggestions": [keep]}, "b")])])
        run_scout(self.conn, client, model="claude-haiku-5-5", get=fake_openalex, now=NOW + timedelta(days=7),
                  undermind=lambda themes: {"results": [], "cost_usd": 0.0})
        problems = json.loads(client.requests[1]["messages"][-1]["content"][0]["content"])["problems"]
        self.assertTrue(any("'W10' is not a candidate" in p for p in problems))
        sent = client.requests[0]["messages"][0]["content"][0]["text"]
        self.assertIn('"rating": "known"', sent)

    def test_refresh_is_asked_every_week_and_keep_extends_the_map(self):
        self.assertTrue(refresh_due(self.conn, NOW))  # never refreshed
        record_answer(self.conn, "later", NOW)
        self.assertFalse(refresh_due(self.conn, NOW + timedelta(hours=2)))
        self.assertTrue(refresh_due(self.conn, NOW + timedelta(days=1)))
        self.make_suggestions()
        self.assertFalse(refresh_due(self.conn, NOW + timedelta(days=6)))
        self.assertTrue(refresh_due(self.conn, NOW + timedelta(days=7)))
        day28 = NOW + timedelta(days=28)
        record_answer(self.conn, "keep", day28)
        self.assertFalse(refresh_due(self.conn, day28 + timedelta(days=1)))
        # Kept suggestions stay on the map past their first 30 days ...
        self.assertEqual(len(active_suggestions(self.conn, NOW + timedelta(days=40))), 2)
        # ... and a work later added to the library is "adopted", but never leaves the history.
        with self.conn:
            self.conn.execute("UPDATE external_works SET external_id='W10' WHERE external_id='W2'")
        states = {s["work_id"]: s["state"] for s in suggestion_history(self.conn, NOW)}
        self.assertEqual(states, {"W10": "adopted", "W13": "active"})

    def test_vault_shows_suggestions_in_red_with_their_history(self):
        self.make_suggestions()
        vault = Path(self.directory.name) / "vault"
        vault.mkdir()
        export_vault(self.conn, vault, goals="Become an energy forecasting specialist")
        root = vault / "Vaurien Atlas"
        note = (root / "Suggestions" / "Ansari 2024 - Chronos.md").read_text(encoding="utf-8")
        self.assertIn('tags: ["vaurien/paper", "vaurien/suggested"]', note)
        self.assertIn("|Han 2025]]", note)  # builds on a library paper, as a link
        home = (root / "Home.md").read_text(encoding="utf-8")
        self.assertIn("## Read next (2)", home)
        self.assertIn("## Refresh of 2026-12-01 (2 suggestions)",
                      (root / "Suggestion history.md").read_text(encoding="utf-8"))
        self.assertIn("Become an energy forecasting specialist", (root / "My profile.md").read_text(encoding="utf-8"))
        canvas = json.loads((root / "Maps" / "Paper map.canvas").read_text(encoding="utf-8"))
        self.assertIn("#E53935", [n.get("color") for n in canvas["nodes"]])

    def test_profile_keeps_only_items_the_cv_supports_and_sends_no_personal_data(self):
        cv = "Ada Lovelace, ada@example.org, +39 333 123 4567\nMSc Energy Engineering 2018 - 2020\nPython, LSTM"
        text, removed = redact(cv, ["Ada", "Lovelace"])
        self.assertNotIn("Lovelace", text)
        self.assertNotIn("example.org", text)
        self.assertNotIn("333", text)
        self.assertIn("2018 - 2020", text)  # dates of study are kept
        self.assertEqual(removed, 4)
        profile, dropped = verify({"background": [{"text": "MSc in energy engineering",
                                                   "quote": "MSc Energy Engineering 2018"}],
                                   "skills": [{"area": "Deep learning", "level": "strong", "quote": "PhD on transformers"},
                                              {"area": "Python", "level": "working", "quote": "Python, LSTM"}],
                                   "experience": []}, text)
        self.assertEqual(([s["area"] for s in profile["skills"]], dropped), (["Python"], 1))


if __name__ == "__main__":
    unittest.main()
