"""Citations between library papers, from OpenAlex reference lists, and how the vault shows them."""

import json
import tempfile
import unittest
from pathlib import Path

from vaurien_atlas.integrations.citations import citation_map, update_citations
from vaurien_atlas.outputs.obsidian_export import export_vault

try:
    from test_scout import ScoutLibrary
except ImportError:  # when run as tests.test_citations
    from tests.test_scout import ScoutLibrary


class CitationTests(ScoutLibrary):
    def test_reference_lists_are_fetched_once_and_become_arrows_between_papers(self):
        requests = []

        def openalex(url):
            requests.append(url)
            # W1 cites W2 (in the library), W10 (outside) and itself (ignored).
            refs = ["W2", "W10", "W1"] if "/W1?" in url else []
            return {"referenced_works": [f"https://openalex.org/{r}" for r in refs]}
        report = update_citations(self.conn, openalex)
        self.assertEqual((report["fetched"], report["citations"]), (2, 1))
        cites, cited_by = citation_map(self.conn)
        self.assertEqual((cites, cited_by), ({self.ids["W1"]: {self.ids["W2"]}}, {self.ids["W2"]: {self.ids["W1"]}}))
        update_citations(self.conn, openalex)
        self.assertEqual(len(requests), 2)  # stored lists are not fetched again

        vault = Path(self.directory.name) / "vault"
        vault.mkdir()
        export_vault(self.conn, vault)
        root = vault / "Vaurien Atlas"
        note = (root / "Papers" / "Han 2025 - Paper W1.md").read_text(encoding="utf-8")
        self.assertIn("## Citations in your library\n- Cites [[Vaurien Atlas/Papers/Ning 2025 - Paper W2|", note)
        canvas = json.loads((root / "Maps" / "Paper map.canvas").read_text(encoding="utf-8"))
        arrow = next(e for e in canvas["edges"] if e.get("label") == "cites")
        self.assertEqual((arrow["fromNode"], arrow["toNode"], arrow["color"]), (self.ids["W1"], self.ids["W2"], "5"))


if __name__ == "__main__":
    unittest.main()
