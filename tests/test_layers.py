"""The code layout rule: a module imports only from its own layer or the layers below.

    core  <  ingest, integrations  <  agents, review, reader  <  outputs, assistant  <  app

This keeps the architecture readable from the folder structure: data and rules
never depend on agents, agents never depend on how results are shown, and only
`app` wires everything together. Imports inside functions count too.
"""

import ast
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "src" / "vaurien_atlas"
LAYERS = {"core": 0, "ingest": 1, "integrations": 1, "agents": 2, "review": 2, "reader": 2,
          "outputs": 3, "assistant": 3, "app": 4}


class LayerTests(unittest.TestCase):
    def test_no_module_imports_from_a_higher_layer(self):
        violations = []
        for path in sorted(PACKAGE.rglob("*.py")):
            parts = path.relative_to(PACKAGE).parts
            if len(parts) == 1:
                continue  # the entry points at the package root may import anything
            layer = LAYERS[parts[0]]
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("vaurien_atlas."):
                    target = node.module.split(".")[1]
                    if LAYERS.get(target, 0) > layer:
                        violations.append(f"{'/'.join(parts)}:{node.lineno} imports {node.module}")
        self.assertEqual(violations, [])

    def test_every_package_folder_has_a_layer(self):
        folders = {p.name for p in PACKAGE.iterdir() if p.is_dir() and (p / "__init__.py").exists()}
        self.assertEqual(folders - set(LAYERS), set())


if __name__ == "__main__":
    unittest.main()
