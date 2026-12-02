# Code comments

Write code comments and docstrings in English. Explain the purpose of each module and the important steps, decisions, and limitations so the project remains understandable to a learner. Keep comments accurate when code changes, and avoid restating every obvious expression.

# Code layout

The package `src/vaurien_atlas/` is organised by layer, and a module imports only from its own layer or the layers below:

    core  <  ingest, integrations  <  agents, review, reader  <  outputs, assistant  <  app

`tests/test_layers.py` enforces this rule. Shared facts about the library belong in `review/library_view.py`, and running Claude Code headless belongs in `integrations/claude_code.py`; do not borrow private helpers from another module.
