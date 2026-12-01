# Command reference

Every command, grouped by what you want to do. Paths can be left out once `settings.local.toml` exists (run `init`). The day-to-day ones come first; the later sections are for inspecting or correcting single runs, and for development.

## Setup

```powershell
# First time: paper folders, vault, settings.local.toml and the database (asks for what is not given)
.\.venv\Scripts\python -m vaurien_atlas.cli init --read "C:\Papers\Read" --queued "C:\Papers\To read" --vault "C:\Notes\My vault"
# Is everything in place? (settings, folders, API key, database, Claude Code, watcher)
.\.venv\Scripts\python -m vaurien_atlas.cli status
```

`init` never replaces an existing `settings.local.toml` without `--force`. The vault folder must already exist (create it in Obsidian first); the paper folders are created if missing.

## Citations between your papers

```powershell
.\.venv\Scripts\python -m vaurien_atlas.cli link-citations
```

This lists which library papers cite each other, from the reference lists that OpenAlex records for each paper. It is free and deterministic, and `update` runs it after new papers. Each list is fetched once and reused by the reading scout. In the vault, paper notes get a "Citations in your library" section, and the paper map shows cyan arrows from the citing paper to the cited one. A missing arrow does not prove a paper is uncited: OpenAlex sometimes misses references, especially for preprints.

## Keeping everything up to date

```powershell
# What would be processed, and the spend so far this month
.\.venv\Scripts\python -m vaurien_atlas.cli update --dry-run
# Process new papers one at a time, then refresh statuses, OpenAlex and the vault
.\.venv\Scripts\python -m vaurien_atlas.cli update
# Do it automatically: watch the two folders and update after every change (Ctrl+C to stop)
.\.venv\Scripts\python -m vaurien_atlas.cli watch
```

`update` uses the folders and vault from `settings.local.toml`. For each PDF in the read / to-read folders that is new or not yet analysed, it runs the pipeline: import, extract, title, OpenAlex topics and the analyst agent. It then refreshes reading statuses and OpenAlex links and exports the vault. Papers already analysed are never analysed again, and are not even attempted.

Paid analysis has three limits:
- $0.15 per paper;
- $1 per update (`--max-cost`): no new paper starts if it could exceed it, and the rest wait for the next update;
- $3 per calendar month (`--monthly-max`), from the costs recorded in `agent_runs`. When it is reached, the free steps continue.

Three failed analyses in a row pause analysis for that update. `--no-analysis` runs only the free steps. A PDF whose text cannot be extracted but which OpenAlex already identified is not retried. `watch` runs an update at start and again once a change in the folders has settled, so a file still being copied is not read half-written.

A paper whose analysis has failed three times (errors, or runs cut off by a shutdown) is marked `gave_up` and not retried automatically; `analyze-pdf --agent` retries it by hand. The cost of the turns completed before a failure is recorded, so failed runs count toward the monthly ceiling.

### Starting the watcher at log-in (Windows)

A scheduled task named "Vaurien Atlas watch" starts the watcher hidden at every log-in, at below-normal priority, checking the folders every 60 seconds. Between changes it only lists two folders, so it uses next to no CPU or battery. Output goes to `data/watch.log`, which is rotated past about 1 MB. A failed update is logged and the watcher keeps going.

```powershell
# Create the task and the desktop shortcut to the prompts window, and start the watcher
.\.venv\Scripts\python -m vaurien_atlas.cli autostart --install
# Remove both
.\.venv\Scripts\python -m vaurien_atlas.cli autostart --remove
# Pause or resume without removing
Stop-ScheduledTask "Vaurien Atlas watch"; Disable-ScheduledTask "Vaurien Atlas watch"
Enable-ScheduledTask "Vaurien Atlas watch"; Start-ScheduledTask "Vaurien Atlas watch"
```

On other systems, run `watch` from a terminal or from your own scheduler (cron, launchd, systemd).

While the task runs there is no need to call `update` by hand.

## Reading suggestions and your profile

```powershell
# Free: list the checked candidates around your library (nothing is stored)
.\.venv\Scripts\python -m vaurien_atlas.cli suggest --candidates-only
# Show the CV text that would be sent, with personal data removed; sends nothing
.\.venv\Scripts\python -m vaurien_atlas.cli profile-build --dry-run
# Build the profile (one small model call; rebuilt only when the CV file changes)
.\.venv\Scripts\python -m vaurien_atlas.cli profile-build
# Refresh the suggestions now (about $0.01-0.02); the watcher normally asks you every week
.\.venv\Scripts\python -m vaurien_atlas.cli suggest
```

## Your prompts window

A desktop shortcut, **Vaurien Atlas - My prompts**, opens a small window (`python -m vaurien_atlas.cli prompts`):
- **What I want to do**: your goal. Saving a changed goal keeps the earlier versions.
- **Add a note**: any free prompt, such as a theme you liked or a question. Every note in use feeds the next searches.
- **All prompts**: everything you have written, newest first. A note can be switched off and on again, never deleted.

A second tab, **Rate suggestions**, lists the suggestions on the map. Each can optionally be rated *useful*, *not for me* or *already known*. A work rated *not for me* or *already known* is not offered again, and the scout sees every rating at the next refresh. Ratings are also how the scout is measured; see [evaluation-plan.md](evaluation-plan.md).

A change refreshes the suggestions automatically about two minutes later, while the watcher runs, so several notes written in a row lead to one refresh. The vault note **My prompts** shows the same list.

Every suggestion draws on all the sources:
1. **Library citations (OpenAlex, free, deterministic).** These are the works your papers cite and the works that cite them. Each needs ties to at least two of your papers, or one if it is in the top 1% of its field and year. It must also be an article, preprint, review, book or chapter, not retracted, with an abstract, and above the median of citations for its field and year. OpenAlex's generic "related works" are not used.
2. **Undermind.** It searches your goal and your newest notes. Undermind is connected to your Claude account, not to this program, so the program runs Claude Code headless (`claude -p`) with only Undermind's read-only search tools allowed. Every title it returns is confirmed on OpenAlex and passes the same quality checks, except the citation tie. If Claude Code is missing or fails, the refresh goes on without it.
3. **The scout's own searches.** The scout agent (Haiku) can call `search_works` on OpenAlex, at most 4 times, for themes in your prompts that the candidates do not cover.
4. **The choice.** The scout picks 5–10 works using the library, your goal, your notes and your CV profile. It can only finish through a checking tool:
   - from_papers must be library papers really tied to the work;
   - a work without a tie needs a passage quoted from your goal, a note or the profile;
   - it must quote the work's abstract;
   - its kind must fit: *deepen* starts from a paper you have read, *prepare* from one still to read, *fill a gap* needs a profile line, *explore* needs your goal or a note.

   Rejected lists come back with every problem. Each suggestion records which sources found it and what motivated it (goal, a dated note or the CV), and the vault shows both. Scout runs are traced and count toward the monthly ceiling. The headless Undermind session uses your Claude login, and its cost is only logged.

In Obsidian:
- Active suggestions are **red** in the graph and on the paper map, and listed under **Read next** in Home.
- After 30 days they leave the map. "No, keep them" on the refresh question extends them.
- Their notes and the **Suggestion history** note keep every suggestion ever made, with its outcome: on the map, expired, or in your library once you add the PDF.
- **My profile** shows exactly what the scout is told.

Every week the watcher asks with a Windows dialog whether to refresh:
- **Yes** refreshes.
- **No** keeps the current suggestions for another week.
- **Cancel** asks again tomorrow.

It asks only after you have written your goals in `settings.local.toml`.

The profile comes from the CV set under `[profile]` in `settings.local.toml`:
- The CV is read locally.
- Before the single model call, e-mail addresses, phone numbers, links, tax codes, birth dates, street addresses and the words in `redact_names` are removed.
- Every profile item must quote the redacted CV and is dropped otherwise.
- The goals are your own words and are used as written.

## Export to Obsidian

```powershell
.\.venv\Scripts\python -m vaurien_atlas.cli export-obsidian --db data\atlas.sqlite3 --vault "C:\path\to\vault" --dry-run
.\.venv\Scripts\python -m vaurien_atlas.cli export-obsidian --db data\atlas.sqlite3 --vault "C:\path\to\vault" --include-proposed
```

The exporter writes only inside `<vault>\Vaurien Atlas\`:
- `Home.md`, a dashboard with links to the maps, the reading queue, the topics shared by several papers and the review status;
- `Maps\Paper map.canvas` and `Maps\Topic map.canvas`, Obsidian Canvas boards where papers (or topics) are cards in labelled clusters, joined when they share topics (or appear in the same paper);
- `Papers\Author Year - Title.md`, one note per paper. Each opens with an "In brief" box (question, main contribution, key finding and an **Open PDF** link to the file on this computer), then lists its topics, with the passage that justifies each, and the papers it shares topics with. The full analysis follows in collapsed sections that open on click;
- `Topics\<name>.md`, one note per topic, with its definition, papers and related topics.

By default only accepted topics and links are exported; `--include-proposed` adds proposals with a visible "Unreviewed proposal" marker. Paper analyses are always labelled as generated and unreviewed. If you rearrange a map, it is kept as you left it and no longer regenerated; delete it to get a fresh one. The Open PDF links contain local file paths.

Your writing is protected:
- Generated text sits between `%% vaurien:begin ... %%` and `%% vaurien:end %%`, which are Obsidian comments. Anything you write outside those markers survives later exports; the frontmatter at the top belongs to the exporter.
- A manifest (`.vaurien-export.json`) records the files the exporter created. A file it did not create is never overwritten.
- A note that is no longer generated is deleted only if it is unedited since the last export.
- Repeating an export without database changes modifies nothing. `--dry-run` writes nothing.

Quotations from papers are flattened and neutralised, so text inside a PDF cannot create links, tags or markup in the vault. Back up a vault before its first export. Note names use the paper's title when known, otherwise the file name.

## Topics from OpenAlex

```powershell
.\.venv\Scripts\python -m vaurien_atlas.cli link-openalex
```

Topics come from [OpenAlex](https://openalex.org), an open catalogue of scholarly works with a maintained hierarchy: domain › field › subfield › topic, about 4,500 topics across all sciences. Each paper is matched by a DOI on page 1, its arXiv ID (file name or page 1), or an exact title search. A match is kept only if the OpenAlex title equals the paper's verified title. A paper with no title yet can be matched by its arXiv ID, and then gets its title, first author and year from OpenAlex. The assigned topics (the primary one, plus any with score ≥ 0.2) and their subfield, field and domain become topics marked `source: openalex`. Their links are **accepted automatically**, with evidence "Assigned by OpenAlex with score …". OpenAlex keywords become note tags (`#kw/safe-exploration`), and the OpenAlex publication year replaces the year printed on the page, unless it was set by hand. `process-pdf` runs this step after the title. It sends titles, DOIs and arXiv IDs to OpenAlex, no personal data. Small libraries fit in the keyless daily quota; set `OPENALEX_API_KEY` for more.

The topic mapper agent now runs only with `process-pdf --with-mapper`. It is kept for a later step: proposing extra topics where OpenAlex is too broad. `review-decide --reject-all-proposed` archives pending proposals; they stay in the database as rejected.

## Settings, reading folders and review

Copy [settings.example.toml](../settings.example.toml) to `settings.local.toml`, which git ignores, and fill in your paths. Then `--db` and `--vault` can be omitted from every command. Relative paths are resolved against the repository, and placeholders starting with `path/to` are ignored.

```powershell
# Reading status follows your folders: files in read_papers are "read", files only in queued_papers are "queued"
.\.venv\Scripts\python -m vaurien_atlas.cli sync-library --dry-run
.\.venv\Scripts\python -m vaurien_atlas.cli sync-library
# Set a status by hand (IDs can be shortened to their first 6+ characters)
.\.venv\Scripts\python -m vaurien_atlas.cli set-status --paper 09f8818b --status reading
# Attach an edited (e.g. annotated) PDF to its paper, so it is recognised again
.\.venv\Scripts\python -m vaurien_atlas.cli relink-pdf "C:\path\to\annotated.pdf" --paper 09f8818b
# Readable review, then several decisions at once (short IDs from the listing)
.\.venv\Scripts\python -m vaurien_atlas.cli review-list
.\.venv\Scripts\python -m vaurien_atlas.cli review-decide --accept 8b298121,1c2d3e4f --reject 5a6b7c8d --with-links
# Colour the Obsidian graph: purple read, orange to read, blue topics, red suggested (close Obsidian first)
.\.venv\Scripts\python -m vaurien_atlas.cli export-obsidian --include-proposed --graph-colors
```

`sync-library` recognises papers by content, so a file moved from the to-read folder to the read folder, or renamed, is still the same paper; its new path is recorded and the paper becomes read. `reading` and `deferred`, set by hand, are kept while a file stays in the to-read folder. An edited file whose new content matches a copy already imported is reattached to that paper automatically. Files not yet in the library, or edited files with no match, are only reported. `--with-links` applies a topic's decision to its proposed links. `review-list --json` prints the raw records. `--graph-colors` edits `.obsidian/graph.json`: it keeps all other settings and colour groups, saves a backup next to the file, and adds four groups based on the tags `vaurien/read`, `vaurien/to-read`, `vaurien/topic` and `vaurien/suggested` that the export writes into each note. Bookmarked graph views keep their own copy of the colours, so they are updated too (with a backup of `bookmarks.json`).

## Titles and readable file names

```powershell
# Title, first author and year from page 1 of every paper without them (about 0.05 cents each)
.\.venv\Scripts\python -m vaurien_atlas.cli extract-titles --db data\atlas.sqlite3
# Correct one by hand; extraction never overwrites a manual entry
.\.venv\Scripts\python -m vaurien_atlas.cli set-title --db data\atlas.sqlite3 --paper PAPER_UUID --title "..." --author Pitman --year 2011
# Rename PDFs in a folder to "Author Year - Title.pdf": shows the plan only, until --apply
.\.venv\Scripts\python -m vaurien_atlas.cli rename-pdfs --db data\atlas.sqlite3 --folder "C:\path\to\papers"
.\.venv\Scripts\python -m vaurien_atlas.cli rename-pdfs --db data\atlas.sqlite3 --folder "C:\path\to\papers" --apply
# Restore the original names (also a dry run until --apply)
.\.venv\Scripts\python -m vaurien_atlas.cli rename-pdfs --db data\atlas.sqlite3 --folder "C:\path\to\papers" --undo --apply
```

A proposed title is kept only if it occurs on the first two pages; case, spacing and hyphens may differ, because pypdf often inserts spaces inside words. Author and year are kept only if they appear there too. The year is the one printed on the page, which may be an arXiv or issue year. `process-pdf` extracts the title automatically.

`rename-pdfs` changes only names, inside the folder you give, never content. It renames a file only if its bytes still match the registered fingerprint, so an annotated PDF is skipped. It never overwrites an existing file, updates the database paths, and logs every rename for `--undo`. Programs that refer to files by path, such as reference managers, will lose track of renamed files.

## Agents: analyst, mapper and the full pipeline

The same tasks can run as tool-using agents (Claude only). Instead of one answer, the model works in a loop with tools: the analyst checks its own quotations (`verify_quote` reports, for example, that a sentence is on page 2, not page 1) and must keep going until `submit_analysis` accepts; the mapper searches existing topics of every review status and reuses them instead of creating duplicates. Both stop at turn and cost limits and never accept anything.

```powershell
# Analyst agent for one imported PDF (default cost ceiling $0.10)
.\.venv\Scripts\python -m vaurien_atlas.cli analyze-pdf "C:\path\to\paper.pdf" --db data\atlas.sqlite3 --agent
# Mapper agent for a completed analysis run (default ceiling $0.05); it chooses its own topic searches
.\.venv\Scripts\python -m vaurien_atlas.cli map-topics --db data\atlas.sqlite3 --run RUN_UUID --extractor-version EXTRACTOR_VERSION --agent
# Everything for one PDF: import, extract, analyst agent, mapper agent, then stop for review (ceiling $0.20 per paper)
.\.venv\Scripts\python -m vaurien_atlas.cli process-pdf "C:\path\to\paper.pdf" --db data\atlas.sqlite3 --status read
# What an agent did, turn by turn (local only)
.\.venv\Scripts\python -m vaurien_atlas.cli agent-trace --db data\atlas.sqlite3 --run RUN_UUID
# Compare single-call and agent runs, and mapper runs (local only)
.\.venv\Scripts\python tools\compare_runs.py data\atlas.sqlite3
```

`process-pdf` is idempotent: a rerun reuses every cache and never maps the same analysis twice, so it costs nothing. A partial analysis stops before mapping unless `--allow-partial` is given. The agent mode is part of the analysis cache key; `analyze-pdf --fresh` forces a new paid run, to measure how much results vary. With Haiku 5.5 the analyst agent cost about 1.5-2.6 cents per paper in the first runs (1.5-2.5 times the single call) and completed every run without pending quotations; the mapper agent cost under half a cent per paper. Each agent run and turn is recorded in the `agent_runs` and `agent_steps` tables (schema version 7). Tool arguments are stored in short form; page text is not copied there.

## Single-call analyst (phase 0 baseline)

The default route calls Claude through the official Anthropic SDK and the paid Anthropic API, billed per token from prepaid Console credits; a Claude Pro/Max subscription does not cover these calls. The Anthropic SDK is installed with the package; set `ANTHROPIC_API_KEY` in your environment or sign in with `ant auth login`. Never put the key in the repository. A spending limit in the Console is recommended.

```powershell
.\.venv\Scripts\python -m vaurien_atlas.cli analyze-pdf "C:\path\to\paper.pdf" --db data\atlas.sqlite3
```

On a cache miss this sends the extracted text to Anthropic. It uses `claude-haiku-5-5`, the cheapest current Claude model ($0.10 input / $0.50 output per million tokens, roughly a cent or less per paper), with adaptive thinking at `high` effort and a 32,000-token output ceiling, since thinking counts toward that limit; the mapper uses 16,000. Only generated tokens are billed. Pass `--model claude-sonnet-5-5` ($2 / $10) or `--model claude-opus-5-5` ($4 / $20) to compare quality against cost; the model is part of the cache key, so each model's runs are kept apart. For Sonnet and Opus, server-side refusal fallbacks are enabled (`fallbacks: "default"`): if a safety classifier declines a request, for example a false positive on a biology paper, the API retries on a model Anthropic chooses for that category, and the result records it as `served_model`. Haiku 5.5 has no server-side fallback, so a decline there is reported as a `ClaudeResponseError` with its category; retry with another model if that happens. Only transient transport errors (rate limits, server errors, network) are retried, at most twice; a completed analysis is never re-requested automatically. Refusals, truncated outputs and API errors are reported with fixed labels only, never with provider messages. These settings are part of the analysis cache key. This is phase 0 of the agentic roadmap in [development-log.md](development-log.md): a single structured call per step that later tool-using agents will be measured against.

`vaurien_atlas.analyst.analyze_paper` accepts any client with the shared `responses.create` shape (`claude_provider.ClaudeClient`), an explicitly chosen model, numbered page texts as a tuple, scope and extraction limitations. It makes one analysis request without silent truncation, plus at most one targeted repair request if quotations fail source validation. Its schema separates paper claims, background and interpretations and requires supporting quotations. Local validation checks each quote appears on the stated page. Only extraction layout may differ: runs of whitespace, and words split by a hyphen at a line end (`equa-` + line break + `tion` matches `equation`). The exact page text is recorded; different words, letters, case, punctuation or page numbers are never silently repaired. On the first real paper about 80% of rejected quotations were such hyphenation artifacts. The repair call may propose replacement quotations from the same pages, and every replacement is rechecked. If support is still missing, the result is labeled `partial`: the affected claims are kept separately in `unverified_claims`, while the remaining analysis contains only source-matched quotations. The mapper requires explicit `--allow-partial` to use that subset. Neither a source match nor a partial result proves scientific accuracy; inspect the original paper. Instructions are versioned in `src/vaurien_atlas/instructions/`.

The analyst has deterministic mocked tests and live runs on four real papers through the Claude route (see the tables in [development-log.md](development-log.md)). A scientific evaluation across representative papers has not been completed. Empty sections and unknowns are allowed. Treat outputs as proposals for review.

Compare recorded runs with `.\.venv\Scripts\python -m vaurien_atlas.cli analysis-stats --db data\atlas.sqlite3`. It uses only local SQLite and shows each run's status, duration, source-matched and pending quotations (rechecked with the current matcher), tokens and an estimated cost at Anthropic list prices. Prices are hard-coded in `metrics.py` as of November 2026 and must be checked against the pricing page. Models without a price, and runs without token counts, show no estimate.

## Review analysis evidence

Use the run ID and extractor version reported by `analyze-pdf`. These operations use only local SQLite and never call a model:

```powershell
.\.venv\Scripts\python -m vaurien_atlas.cli analysis-show --db data\atlas.sqlite3 --run RUN_UUID --extractor-version EXTRACTOR_VERSION
.\.venv\Scripts\python -m vaurien_atlas.cli evidence-list --db data\atlas.sqlite3 --run RUN_UUID --extractor-version EXTRACTOR_VERSION
.\.venv\Scripts\python -m vaurien_atlas.cli page-show --db data\atlas.sqlite3 --run RUN_UUID --extractor-version EXTRACTOR_VERSION --page 3
.\.venv\Scripts\python -m vaurien_atlas.cli evidence-decide --db data\atlas.sqlite3 --run RUN_UUID --extractor-version EXTRACTOR_VERSION --section findings --claim 1 --evidence 2 --action replace --page 3 --quote "exact text from the extracted page"
```

`evidence-list` separates source-matched evidence from pending quotations; its claim and evidence indices refer to the original unverified claims. Use `--action reject` without `--page` or `--quote` to discard an unsupported citation. `evidence-revise` can replace or reject a source-matched citation when it does not support the claim; its indices are 1-based positions in the current `analysis-show` output, and can change after an edit. If the last matched citation is removed, the claim leaves the source-matched subset. Each decision is stored locally with an audit history; it does not assert scientific accuracy. Existing partial runs can be inspected without a new model call; older runs did not record their extraction version, so use the version originally displayed for that run. There is no graphical interface or automatic semantic approval.

## Propose and review topics

After completing an analysis, note its run ID and extractor version printed by `analyze-pdf`. The following command sends the analysis and a bounded set of accepted topic candidates to the model, then stages proposals for review. `--query` can be repeated up to five times; without it the candidate set is empty. Select meaningful search terms because this first version does not automatically retrieve semantically similar topics.

```powershell
.\.venv\Scripts\python -m vaurien_atlas.cli map-topics --db data\atlas.sqlite3 --run RUN_UUID --extractor-version EXTRACTOR_VERSION --query feedback
.\.venv\Scripts\python -m vaurien_atlas.cli review-list --db data\atlas.sqlite3
.\.venv\Scripts\python -m vaurien_atlas.cli review-decide --db data\atlas.sqlite3 --kind topic --id TOPIC_UUID --decision accepted
.\.venv\Scripts\python -m vaurien_atlas.cli review-decide --db data\atlas.sqlite3 --kind relationship --id RELATIONSHIP_UUID --decision accepted
```

Use `rejected` to reject a proposal. A topic must be accepted before a relationship to it can be accepted. A decision cannot yet be changed or edited through the CLI; inspect definitions and cited passages before deciding. For a partial analysis, mapping requires an explicit `--allow-partial` flag and uses only the source-matched subset; unverified claims are excluded. The mapper only proposes paper–topic links, not topic prerequisites or aliases, and its output is not automatically accepted. Quotes must occur in the saved analysis and on the corresponding extracted page, but human review is needed to judge meaning and topic specificity. The mapper uses Claude with the same defaults as the analyst. Mapper calls are bounded and never re-requested automatically; only transient transport errors are retried. The single-call mapper does not persist its usage; the mapper agent (`--agent`) records it in `agent_runs`. In the first live agent runs on four papers, killer whale and machine learning topics stayed separate and two related safe-exploration papers shared five topics; topic quality has not been evaluated beyond inspection.

## Manual import

After installing dependencies, create a local data directory and use a path to a PDF you want to register:

```powershell
New-Item -ItemType Directory -Force data
.\.venv\Scripts\python -m vaurien_atlas.cli import-pdf "C:\path\to\paper.pdf" --db data\atlas.sqlite3 --status queued
```

The command registers the file and extracts page text to the local database, keyed by file fingerprint and extractor version. A repeat import reuses cached extraction. Empty and very short pages are flagged for inspection; this heuristic does not prove extraction quality and there is no OCR. Encrypted, malformed or unreadable files are reported; a failed extraction is not cached, while an already registered paper remains in the database. Extraction reads the complete PDF into memory. The original file is not modified. The example settings file is not read by the command.

The reader rejects and does not cache results when `pypdf` reports warnings; a prior extraction cache version is not reused. A small real-PDF check produced text and cache hits for three of four files; one was rejected because `pypdf` reported skipped form content. This is not a scientific accuracy or visual-layout evaluation.
