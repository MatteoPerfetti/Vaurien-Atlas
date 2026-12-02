"""One-way, deterministic export from SQLite to an Obsidian vault.

SQLite stays the source of truth; the vault is a readable view of it:

    Vaurien Atlas/
      Home.md                  dashboard: maps, reading queue, clusters, review
      Maps/Paper map.canvas    papers as cards, linked when they share topics
      Maps/Topic map.canvas    topics, linked when they appear in the same paper
      Papers/<Author Year - Title>.md
      Topics/<Topic name>.md
      Suggestions/<Author Year - Title>.md   papers the reading scout suggested
      Suggestion history.md    every suggestion ever made, and the refresh answers
      My profile.md            what the scout knows: goals and the verified CV profile
      My prompts.md            every goal and note written in the prompts window

A paper note opens with an "In brief" box (question, main contribution, key
finding, an "Open PDF" link), then its topics and the papers it shares topics
with; the long analysis sections are collapsed callouts that open on click.
A topic note opens with its papers (note, PDF link, read or not, and the
passage that justifies each link), then its definition and the topics that
appear in the same papers; broader levels (field, subfield) list the papers of
every topic below them. Topic-map cards show only that paper list.

Reading suggestions (see scout_agent.py) are red in the graph and on the paper
map while active (30 days, or longer if the person keeps them). Afterwards
their notes stay, retagged `vaurien/suggested-past` so they leave the graph
views, and "Suggestion history" lists every suggestion with its outcome.

Safety rules, because the vault holds personal writing:
- Everything is written inside one folder, `<vault>/Vaurien Atlas/`. Paths are
  built from sanitised names and checked to stay inside that folder.
- A manifest (`.vaurien-export.json`) lists every file the exporter created and
  the hash of what it last wrote. A file the exporter did not create is never
  overwritten, even if its name matches.
- In notes, generated text sits between `%% vaurien:begin %%` and
  `%% vaurien:end %%` (Obsidian comments, invisible in reading view). Anything
  written outside those markers survives every later export. The YAML
  frontmatter at the top is owned by the exporter and is rewritten.
- Canvas maps have no markers: if you move or resize cards, the map is no
  longer regenerated (reported as "kept"); delete it to get a fresh one.
  Opening a map in Obsidian reformats the file without moving cards, which
  does not count as an edit.
- Nothing is deleted unless it is a file the exporter created that is no
  longer needed *and* is byte-identical to what was last written.
- Writes are atomic (temporary file, then replace), and `dry_run` writes nothing.
- Output is deterministic (sorted, no timestamps), so an export with no
  database changes modifies no file.

Content rules:
- Paper analyses are always labelled as generated and unreviewed.
- Only accepted topics and links are exported by default; with
  `include_proposed`, proposed ones are added with a visible "Unreviewed
  proposal" marker and `review_status: proposed`. Rejected items never are.
- Paper text is untrusted: quotations are flattened to one line and characters
  that Obsidian would interpret (wikilinks, tags, comments, math, HTML) are
  neutralised, so a PDF cannot inject links, embeds or markup into the vault.
- The "Open PDF" link points to the file on this computer, so the vault
  contains local paths; it does not copy the PDF.
"""

from vaurien_atlas.core.filenames import safe_filename
from vaurien_atlas.outputs.obsidian.common import BEGIN, END, EXPORT_FOLDER, MANIFEST_NAME, inline
from vaurien_atlas.outputs.obsidian.export import ExportReport, build_notes, export_vault
from vaurien_atlas.outputs.obsidian.graph import apply_graph_colors

__all__ = ["BEGIN", "END", "EXPORT_FOLDER", "MANIFEST_NAME", "ExportReport", "apply_graph_colors", "build_notes",
           "export_vault", "inline", "safe_filename"]
