"""Check the analyst agent's tools offline, with synthetic pages and no model calls."""

import json
import unittest

from vaurien_atlas.agents.analyst.agent_tools import MAX_SEARCH_RESULTS, PaperTools
from vaurien_atlas.agents.analyst.analyst import ANALYSIS_SCHEMA, SECTIONS

# Page 2 reproduces the baseline's failure: a verbatim sentence cited as page 1.
PAGES = (
    "Stochastic Weight Averaging improves generalization.\nThe shallow-water equa-\ntions are solved.",
    "We demonstrate that SWA leads to solutions that are wider.",
    "",
)


def analysis(page=1, quote="improves generalization"):
    """A minimal analysis with one finding citing one quotation."""
    data = {name: [] for name in SECTIONS}
    data.update(unknowns=[], extraction_limitations=[])
    data["findings"] = [{"text": "A finding", "origin": "paper_claim",
                         "evidence": [{"page": page, "quote": quote}]}]
    return data


class AgentToolTests(unittest.TestCase):
    def setUp(self):
        self.tools = PaperTools(PAGES)

    def test_definitions_are_strict_and_serialisable(self):
        definitions = self.tools.definitions()
        self.assertEqual([d["name"] for d in definitions],
                         ["get_page", "search_text", "verify_quote", "submit_analysis"])
        for definition in definitions:
            self.assertTrue(definition["strict"])
            self.assertFalse(definition["input_schema"]["additionalProperties"])
        self.assertIs(definitions[3]["input_schema"], ANALYSIS_SCHEMA)
        json.dumps(definitions)

    def test_get_page_and_bad_pages(self):
        result = self.tools.run("get_page", {"page": 2})
        self.assertFalse(result.is_error)
        self.assertEqual(result.content["text"], PAGES[1])
        self.assertIn("note", self.tools.run("get_page", {"page": 3}).content)
        for page in (0, 4, "2", True, 1.0):
            with self.subTest(page=page):
                self.assertTrue(self.tools.run("get_page", {"page": page}).is_error)
        self.assertTrue(self.tools.run("get_page", {"page": 1, "extra": 1}).is_error)

    def test_dispatch_rejects_unknown_tools_and_non_objects(self):
        self.assertIn("available", self.tools.run("delete_database", {}).content["error"])
        self.assertTrue(self.tools.run("get_page", ["page", 1]).is_error)

    def test_search_is_literal_case_insensitive_and_hyphenation_tolerant(self):
        result = self.tools.run("search_text", {"query": "shallow-water EQUATIONS"})
        self.assertEqual(result.content["total_matches"], 1)
        self.assertEqual(result.content["matches"][0]["page"], 1)
        # Regex syntax in a query is matched literally, never interpreted.
        self.assertEqual(self.tools.run("search_text", {"query": "w.*r"}).content["total_matches"], 0)
        self.assertIn("hint", self.tools.run("search_text", {"query": "absent phrase"}).content)
        self.assertTrue(self.tools.run("search_text", {"query": "ab"}).is_error)

    def test_search_reports_truncation(self):
        tools = PaperTools(("word " * (MAX_SEARCH_RESULTS + 5),))
        result = tools.run("search_text", {"query": "word"})
        self.assertEqual(len(result.content["matches"]), MAX_SEARCH_RESULTS)
        self.assertEqual(result.content["total_matches"], MAX_SEARCH_RESULTS + 5)
        self.assertIn("note", result.content)

    def test_verify_returns_exact_source_text(self):
        result = self.tools.run("verify_quote", {"page": 1, "quote": "shallow-water equations"})
        self.assertFalse(result.is_error)
        self.assertEqual(result.content["status"], "verified")
        self.assertEqual(result.content["source_text"], "shallow-water equa-\ntions")

    def test_verify_points_to_the_correct_page(self):
        result = self.tools.run("verify_quote", {"page": 1, "quote": "SWA leads to solutions"})
        self.assertFalse(result.is_error)  # the tool worked; the answer is "not on this page"
        self.assertEqual(result.content["status"], "wrong_page")
        self.assertEqual(result.content["found_on_pages"], [2])

    def test_verify_explains_case_ambiguity_and_absence(self):
        case = self.tools.run("verify_quote", {"page": 1, "quote": "stochastic weight averaging"}).content
        self.assertEqual((case["status"], case["source_text"]), ("case_mismatch", "Stochastic Weight Averaging"))
        tools = PaperTools(("the equa-\ntion and the equa-\n  tion",))
        self.assertEqual(tools.run("verify_quote", {"page": 1, "quote": "equation"}).content["status"], "ambiguous")
        self.assertEqual(self.tools.run("verify_quote", {"page": 1, "quote": "a paraphrase"}).content["status"],
                         "not_found")
        self.assertTrue(self.tools.run("verify_quote", {"page": 1, "quote": "  "}).is_error)

    def test_submit_rejects_until_citations_verify(self):
        rejected = self.tools.run("submit_analysis", analysis(page=1, quote="SWA leads to solutions"))
        self.assertTrue(rejected.is_error)
        self.assertFalse(rejected.content["accepted"])
        problem = rejected.content["problems"][0]
        self.assertEqual((problem["section"], problem["claim"], problem["evidence"]), ("findings", 1, 1))
        self.assertEqual((problem["status"], problem["found_on_pages"]), ("wrong_page", [2]))
        self.assertIsNone(self.tools.accepted)

        accepted = self.tools.run("submit_analysis", analysis(page=2, quote="SWA leads to solutions"))
        self.assertFalse(accepted.is_error)
        self.assertEqual(accepted.content["claims"], 1)
        self.assertEqual(self.tools.accepted["findings"][0]["evidence"][0]["page"], 2)
        # Once accepted, the result cannot be replaced by a later submission.
        self.assertTrue(self.tools.run("submit_analysis", analysis()).is_error)

    def test_submit_reports_structure_and_invalid_locations(self):
        broken = analysis()
        del broken["unknowns"]
        result = self.tools.run("submit_analysis", broken)
        self.assertTrue(result.is_error)
        self.assertIn("sections", result.content["error"])
        result = self.tools.run("submit_analysis", analysis(page=99))
        self.assertEqual(result.content["problems"][0]["status"], "invalid_location")
        self.assertIsNone(self.tools.accepted)

    def test_submit_canonicalises_quotes_to_page_text(self):
        result = self.tools.run("submit_analysis", analysis(quote="shallow-water equations"))
        self.assertFalse(result.is_error)
        self.assertEqual(self.tools.accepted["findings"][0]["evidence"][0]["quote"], "shallow-water equa-\ntions")

    def test_results_serialise_for_tool_result_blocks(self):
        text = self.tools.run("get_page", {"page": 1}).to_text()
        self.assertEqual(json.loads(text)["page"], 1)

    def test_pages_are_required(self):
        with self.assertRaises(ValueError):
            PaperTools(())


if __name__ == "__main__":
    unittest.main()
