"""The quote matcher and analysis validation shared by the analyst agent, review and mapper."""

import unittest

from vaurien_atlas.agents.analyst.analyst import AnalysisValidationError, SECTIONS, drop_reference_list, validate_analysis


def valid():
    """Build a small analysis with a verifiable quotation."""
    data = {name: [] for name in SECTIONS}
    data.update(unknowns=["Methods not found"], extraction_limitations=["Figures not extracted"])
    data["findings"] = [{"text": "A finding", "origin": "paper_claim",
                         "evidence": [{"page": 1, "quote": "supporting text"}]}]
    return data


class ValidationTests(unittest.TestCase):
    def test_whitespace_only_quote_is_replaced_by_exact_source(self):
        data = valid()
        source = ("Some supporting\n   text here.",)
        checked = validate_analysis(data, source)
        self.assertEqual(checked["findings"][0]["evidence"][0]["quote"], "supporting\n   text")
        self.assertEqual(data["findings"][0]["evidence"][0]["quote"], "supporting text")

    def test_line_break_hyphenation_matches_and_keeps_exact_source(self):
        # pypdf keeps words split at line ends; models quote them whole.
        source = ("The shallow water equa-\ntions are well-\nknown here.",)
        for quote, exact in (("water equations", "water equa-\ntions"),
                             ("are well-known", "are well-\nknown")):
            data = valid()
            data["findings"][0]["evidence"][0]["quote"] = quote
            with self.subTest(quote=quote):
                checked = validate_analysis(data, source)
                self.assertEqual(checked["findings"][0]["evidence"][0]["quote"], exact)

    def test_hyphenation_tolerance_does_not_accept_other_differences(self):
        source = ("The shallow water equa-\ntions are used.",)
        # Case, an added hyphen, missing letters or joined words are real differences, not layout.
        for quote in ("Water equations", "shallow-water equations", "water equaions", "shallowwater"):
            data = valid()
            data["findings"][0]["evidence"][0]["quote"] = quote
            with self.subTest(quote=quote), self.assertRaises(AnalysisValidationError):
                validate_analysis(data, source)

    def test_wrong_words_or_page_are_never_repaired(self):
        data = valid()
        data["findings"][0]["evidence"][0]["quote"] = "supporting invented text"
        with self.assertRaisesRegex(AnalysisValidationError, r"section=findings.*page=1"):
            validate_analysis(data, ("supporting text",))
        data["findings"][0]["evidence"][0]["quote"] = "supporting text"
        with self.assertRaises(AnalysisValidationError):
            validate_analysis(data, ("other page", "supporting text"))

    def test_only_over_long_papers_lose_their_reference_list(self):
        pages = ("intro " * 100, "body " * 100, "end\nReferences\n" + "ref " * 300, "ref " * 300)
        self.assertEqual(drop_reference_list(pages, 10_000), (pages, None))  # fits: unchanged
        trimmed, omitted = drop_reference_list(pages, 1_500)
        self.assertEqual((omitted, trimmed[2], trimmed[3]), ((3, 4), "end\n", ""))  # pages keep their numbers


if __name__ == "__main__":
    unittest.main()
