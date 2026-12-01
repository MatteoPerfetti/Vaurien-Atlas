# Vaurien Atlas

A personal research and learning application for organizing papers, exploring topics and recording learning. It will support both curiosity-driven reading and professional development. The import, analysis and review workflows are experimental; the full application is not complete.

## Intended architecture

One local Python application will start with a command-line interface and a workflow controller. SQLite will hold the authoritative structured records and processing state. Deterministic Python functions will handle predictable operations; bounded model calls will handle paper analysis and topic mapping separately.

The initial workflow is: manual PDF import → identity and duplicate checks → text extraction → paper analysis → topic mapping → deterministic validation → selective semantic review → proposals for human review → accepted knowledge → Obsidian export. Source documents are untrusted data, never instructions to the application.

The paper analyst will extract source-backed questions, contributions, methods, limitations and findings, distinguishing paper claims from interpretation. The topic mapper will reuse established topics and propose evidenced links; co-occurrence alone does not establish a prerequisite. Proposed relationships will remain separate from accepted ones.

For now, day-to-day conversation and literature discovery are intended to happen in Codex/ChatGPT when the session has access to the local project and suitable search tools. They should use tested Python retrieval operations and keep suggested papers separate from the reading queue. This depends on the session's access and plan limits; it is not an autonomous background service. Paper analysis and topic mapping may use paid API calls. A later bounded literature scout could use an Undermind integration if its standalone availability, access and costs are verified first; the chat connector alone does not establish that Python can call it. A folder watcher will reuse the manual ingestion workflow once it is reliable. Learning planning begins as an on-demand workflow.

Papers, topics, evidenced relationships, reading sessions, skill evidence, projects and goals, and processing runs will have explicit records. Reading status, demonstrated understanding, processing state and review status are distinct: reading a paper does not prove mastery.

SQLite will remain the source of truth. A deterministic, one-way exporter generates linked paper and topic notes and an index for Obsidian (see "Export to Obsidian" below); generated content and personal writing have clear ownership, and repeat exports preserve reflections. No unrestricted two-way sync is planned.

The analyst and the topic mapper also exist as tool-using agents on a hand-written loop, coordinated by a deterministic pipeline. [docs/agent-architecture.md](docs/agent-architecture.md) explains the design, the guardrails and the first measurements.

Extraction and analysis should be cached with source fingerprints and model/instruction versions. Validation precedes selective review; claims require supporting passages, and unavailable cost or usage measurements stay unknown. Model configurations will be evaluated on representative papers, including unsupported claims, relationships, correction effort and cost.

## Setup and use

Python 3.10 or newer is required. From the repository in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e .
.\.venv\Scripts\python -c "import vaurien_atlas; print(vaurien_atlas.__file__)"
```

The editable installation links the package to the source directory so edits are visible without reinstalling. Installation requires the `pypdf` dependency and may require an internet connection. Run checks with `.\.venv\Scripts\python -m unittest discover -s tests -v`. See [CHECKLIST.md](CHECKLIST.md) for progress and the next proposed task.

### Manual import

After installing dependencies, create a local data directory and use a path to a PDF you want to register:

```powershell
New-Item -ItemType Directory -Force data
.\.venv\Scripts\python -m vaurien_atlas.cli import-pdf "C:\path\to\paper.pdf" --db data\atlas.sqlite3 --status queued
```

The command registers the file and extracts page text to the local database, keyed by file fingerprint and extractor version. A repeat import reuses cached extraction. Empty and very short pages are flagged for inspection; this heuristic does not prove extraction quality and there is no OCR. Encrypted, malformed or unreadable files are reported; a failed extraction is not cached, while an already registered paper remains in the database. Extraction reads the complete PDF into memory. The original file is not modified. The example settings file is not read by the command.

The reader rejects and does not cache results when `pypdf` reports warnings; a prior extraction cache version is not reused. A small real-PDF check produced text and cache hits for three of four files; one was rejected because `pypdf` reported skipped form content. This is not a scientific accuracy or visual-layout evaluation.

### Paper analyst with Claude (default)

The default route calls Claude through the official Anthropic SDK and the paid Anthropic API, billed per token from prepaid Console credits; a Claude Pro/Max subscription does not cover these calls. Install the optional dependency with `.\.venv\Scripts\python -m pip install -e '.[claude]'`, then set `ANTHROPIC_API_KEY` in your environment or sign in with `ant auth login`. Never put the key in the repository. A spending limit in the Console is recommended.

```powershell
.\.venv\Scripts\python -m vaurien_atlas.cli analyze-pdf "C:\path\to\paper.pdf" --db data\atlas.sqlite3
```

On a cache miss this sends the extracted text to Anthropic. It uses `claude-haiku-5-5`, the cheapest current Claude model ($0.10 input / $0.50 output per million tokens, roughly a cent or less per paper), with adaptive thinking at `high` effort and a 32,000-token output ceiling, since thinking counts toward that limit; the mapper uses 16,000. Only generated tokens are billed. Pass `--model claude-sonnet-5-5` ($2 / $10) or `--model claude-opus-5-5` ($4 / $20) to compare quality against cost; the model is part of the cache key, so each model's runs are kept apart. For Sonnet and Opus, server-side refusal fallbacks are enabled (`fallbacks: "default"`): if a safety classifier declines a request, for example a false positive on a biology paper, the API retries on a model Anthropic chooses for that category, and the result records it as `served_model`. Haiku 5.5 has no server-side fallback, so a decline there is reported as a `ClaudeResponseError` with its category; retry with another model if that happens. Only transient transport errors (rate limits, server errors, network) are retried, at most twice; a completed analysis is never re-requested automatically. Refusals, truncated outputs and API errors are reported with fixed labels only, never with provider messages. These settings are part of the analysis cache key. This is phase 0 of the agentic roadmap in [CHECKLIST.md](CHECKLIST.md): a single structured call per step that later tool-using agents will be measured against.

`vaurien_atlas.analyst.analyze_paper` accepts any client with the shared `responses.create` shape (`claude_provider.ClaudeClient`, the OpenAI SDK or the ChatGPT plan adapter), an explicitly chosen model, numbered page texts as a tuple, scope and extraction limitations. It makes one analysis request without silent truncation, plus at most one targeted repair request if quotations fail source validation. Its schema separates paper claims, background and interpretations and requires supporting quotations. Local validation checks each quote appears on the stated page. Only extraction layout may differ: runs of whitespace, and words split by a hyphen at a line end (`equa-` + line break + `tion` matches `equation`). The exact page text is recorded; different words, letters, case, punctuation or page numbers are never silently repaired. On the first real paper about 80% of rejected quotations were such hyphenation artifacts. The repair call may propose replacement quotations from the same pages, and every replacement is rechecked. If support is still missing, the result is labeled `partial`: the affected claims are kept separately in `unverified_claims`, while the remaining analysis contains only source-matched quotations. The mapper requires explicit `--allow-partial` to use that subset. Neither a source match nor a partial result proves scientific accuracy; inspect the original paper. Instructions are versioned in `src/vaurien_atlas/instructions/`.

The analyst has deterministic mocked tests and live runs on four real papers through the Claude route (see the tables in [CHECKLIST.md](CHECKLIST.md)). A scientific evaluation across representative papers has not been completed. Empty sections and unknowns are allowed. Treat outputs as proposals for review.

Compare recorded runs with `.\.venv\Scripts\python -m vaurien_atlas.cli analysis-stats --db data\atlas.sqlite3`. It uses only local SQLite and shows each run's status, duration, source-matched and pending quotations (rechecked with the current matcher), tokens and an estimated cost at Anthropic list prices. Prices are hard-coded in `metrics.py` as of November 2026 and must be checked against the pricing page. Models without a price, and runs without token counts, show no estimate.

### Agents: analyst, mapper and the full pipeline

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

### Paper analyst with OpenAI routes (alternative)

An isolated ChatGPT plan sign-in smoke test is available separately from the API-key integration. Install its optional dependencies with `.\.venv\Scripts\python -m pip install -e '.[signin-test]'`, then run `.\.venv\Scripts\python tools\test_chatgpt_signin.py` in a network-enabled terminal. It opens a browser for explicit sign-in and consent, makes one short streamed request using a model returned for the account, and does not save credentials. The user reported a successful live smoke test; it does not connect the analyst or mapper to the ChatGPT plan. Model availability and plan usage limits apply.

For the next isolated test, add `--analyst-schema` to that command. This sends a short synthetic page, requests the existing analyst JSON schema and verifies at least one exact quotation against that page. It tests response compatibility, not scientific accuracy or a real paper. It still requires a new browser sign-in because the smoke test does not save credentials.

The OpenAI SDK for the API-key route is installed with `.\.venv\Scripts\python -m pip install -e '.[analyst]'`. The paper analyst also supports a first experimental ChatGPT plan integration. After installing `.[signin-test]`, use `--provider chatgpt-plan` with a model shown by the sign-in smoke test:

```powershell
.\.venv\Scripts\python -m vaurien_atlas.cli analyze-pdf "C:\path\to\paper.pdf" --db data\atlas.sqlite3 --model MODEL_FROM_TEST --provider chatgpt-plan
```

With `--provider chatgpt-plan` the model defaults to `gpt-6-luna`; no route falls back to another provider or to an API key. This route uses an OAuth client flow whose long-term support has not been verified, so treat it as fragile. On a cache miss the analyst opens the browser for authorization, sends the extracted text to OpenAI and processes a streamed structured response. The mapper also requires browser authorization for each call. Access and refresh tokens stay in memory; a new process needs a new sign-in. A stable opaque host ID, not a credential, is stored in `%LOCALAPPDATA%\VaurienAtlas\chatgpt_host_id`. An analyst cache hit requires no sign-in. Provider is part of the analyst cache key and saved result. The plan route does not support `max_output_tokens`; the application instead stops reading an excessively large response locally. This cannot guarantee a server-side output-token limit. The plan mapper has simulated tests but has not yet been evaluated live on papers from different domains.

To use the separate paid API-key provider explicitly after installing the optional dependency and configuring `OPENAI_API_KEY`, run:

```powershell
.\.venv\Scripts\python -m vaurien_atlas.cli analyze-pdf "C:\path\to\paper.pdf" --db data\atlas.sqlite3 --model YOUR_MODEL --provider openai-api
```

Choose a model supported by your API account; this command sends extracted text to OpenAI and may incur charges. It prints the analysis, including source quotations, to the terminal. Do not put credentials in the repository. No visual reading or OCR is performed, and the declared scope refers to extracted text, not verified complete coverage.

The database records the model, instruction version, input fingerprint, run status, elapsed time, available token counts and proposed result. Cost is estimated only for priced Claude models, from token counts and list prices, and remains unknown otherwise. Identical successful inputs, including partial drafts, are reused without a model call; pass `--retry-partial` to request a fresh analysis of a cached partial draft. Changes to the text, model name, provider settings, instructions, schema, scope, limits, quote-matching policy or extraction version invalidate the cache. A model alias can change behind the same name, so use a fixed model version when reproducibility matters. Failed calls are recorded without their error messages and are not cached. A run interrupted by process termination can remain `running`; it is not automatically retried or marked complete.

### Review analysis evidence

Use the run ID and extractor version reported by `analyze-pdf`. These operations use only local SQLite and never call a model:

```powershell
.\.venv\Scripts\python -m vaurien_atlas.cli analysis-show --db data\atlas.sqlite3 --run RUN_UUID --extractor-version EXTRACTOR_VERSION
.\.venv\Scripts\python -m vaurien_atlas.cli evidence-list --db data\atlas.sqlite3 --run RUN_UUID --extractor-version EXTRACTOR_VERSION
.\.venv\Scripts\python -m vaurien_atlas.cli page-show --db data\atlas.sqlite3 --run RUN_UUID --extractor-version EXTRACTOR_VERSION --page 3
.\.venv\Scripts\python -m vaurien_atlas.cli evidence-decide --db data\atlas.sqlite3 --run RUN_UUID --extractor-version EXTRACTOR_VERSION --section findings --claim 1 --evidence 2 --action replace --page 3 --quote "exact text from the extracted page"
```

`evidence-list` separates source-matched evidence from pending quotations; its claim and evidence indices refer to the original unverified claims. Use `--action reject` without `--page` or `--quote` to discard an unsupported citation. `evidence-revise` can replace or reject a source-matched citation when it does not support the claim; its indices are 1-based positions in the current `analysis-show` output, and can change after an edit. If the last matched citation is removed, the claim leaves the source-matched subset. Each decision is stored locally with an audit history; it does not assert scientific accuracy. Existing partial runs can be inspected without a new model call; older runs did not record their extraction version, so use the version originally displayed for that run. There is no graphical interface or automatic semantic approval.

### First paper record

`vaurien_atlas.paper.Paper` assigns a UUID when created and keeps it when a record is copied with changed metadata or paths. Reading status is explicit, while analysis scope defaults to `not_analyzed`; neither implies mastery. Title, DOI, arXiv ID and source paths can be absent. Paths are references only and identifiers are not checked against external sources. The record does not detect duplicate papers or verify extraction coverage.

`vaurien_atlas.storage` can initialize an empty SQLite database and save or retrieve paper records by UUID. The caller chooses the database path, creates its parent directory and closes the connection. Saving an existing ID replaces that complete record and its paths in one transaction; use a dedicated connection without unrelated pending changes. Initialization upgrades versions 1–7 to version 8 (version 7 adds the agent trace tables, version 8 paper metadata and the file rename log). Existing topics are migrated as proposed because their review status was not recorded. No database is created until explicitly requested and the example settings are not yet read.

`vaurien_atlas.ingestion.import_pdf` registers a PDF path and SHA-256 fingerprint, without modifying or copying the original. Identical bytes reuse a paper ID even under a different name; this preserves its existing reading status and retains old paths, including paths that may have moved. A previously registered path with changed contents is rejected for manual reconciliation. The header check is not full PDF validation; different versions of the same paper are not recognized as duplicates.

### Topics and relationships

`vaurien_atlas.knowledge` defines topics with a name, definition and aliases, and typed relationships: a paper covers a topic, or one topic is a prerequisite of or related to another. A prerequisite points from the prerequisite to the dependent topic. Each relationship needs a source passage, location, paper ID and provenance, and defaults to proposed for review. SQLite storage checks that referenced papers and topics exist. Validation does not establish whether a passage supports a claim or whether a location is accurate. A saved review status is a record, not yet an interactive review workflow.

Topics also have proposed, accepted or rejected review status, defaulting to proposed. `storage.search_topics` returns at most 50 accepted candidates matching a literal substring of the name or an alias; it is a basic lexical lookup, with ASCII case-insensitive matching and case-sensitive matching for non-ASCII characters, not semantic retrieval. `topic_review.validate_proposal` checks a proposed relationship against existing records and an exact passage on a numbered page of a stored extraction. These checks do not prove semantic support or prevent overly broad conceptual links.

### Propose and review topics

After completing an analysis, note its run ID and extractor version printed by `analyze-pdf`. The following command sends the analysis and a bounded set of accepted topic candidates to the model, then stages proposals for review. `--query` can be repeated up to five times; without it the candidate set is empty. Select meaningful search terms because this first version does not automatically retrieve semantically similar topics.

```powershell
.\.venv\Scripts\python -m vaurien_atlas.cli map-topics --db data\atlas.sqlite3 --run RUN_UUID --extractor-version EXTRACTOR_VERSION --query feedback
.\.venv\Scripts\python -m vaurien_atlas.cli review-list --db data\atlas.sqlite3
.\.venv\Scripts\python -m vaurien_atlas.cli review-decide --db data\atlas.sqlite3 --kind topic --id TOPIC_UUID --decision accepted
.\.venv\Scripts\python -m vaurien_atlas.cli review-decide --db data\atlas.sqlite3 --kind relationship --id RELATIONSHIP_UUID --decision accepted
```

Use `rejected` to reject a proposal. A topic must be accepted before a relationship to it can be accepted. A decision cannot yet be changed or edited through the CLI; inspect definitions and cited passages before deciding. For a partial analysis, mapping requires an explicit `--allow-partial` flag and uses only the source-matched subset; unverified claims are excluded. The mapper only proposes paper–topic links, not topic prerequisites or aliases, and its output is not automatically accepted. Quotes must occur in the saved analysis and on the corresponding extracted page, but human review is needed to judge meaning and topic specificity. The mapper uses the same provider routes and defaults as the analyst (Claude unless `--provider` says otherwise). Mapper calls are bounded and never re-requested automatically; only transient transport errors are retried on the Claude route. The single-call mapper does not persist its usage; the mapper agent (`--agent`) records it in `agent_runs`. In the first live agent runs on four papers, killer whale and machine learning topics stayed separate and two related safe-exploration papers shared five topics; topic quality has not been evaluated beyond inspection.

### Export to Obsidian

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

### Keeping everything up to date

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

#### Starting the watcher at log-in (Windows)

A scheduled task named "Vaurien Atlas watch" starts the watcher hidden at every log-in, at below-normal priority, checking the folders every 60 seconds. Between changes it only lists two folders, so it uses next to no CPU or battery. Output goes to `data/watch.log`, which is rotated past about 1 MB. A failed update is logged and the watcher keeps going.

```powershell
# Create it (once)
$root = "C:\path\to\Vaurien Atlas"
$action = New-ScheduledTaskAction -Execute "$root\.venv\Scripts\pythonw.exe" `
  -Argument "-m vaurien_atlas.cli watch --interval 60 --log data\watch.log" -WorkingDirectory $root
$settings = New-ScheduledTaskSettingsSet -Priority 7 -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew `
  -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 5)
Register-ScheduledTask -TaskName "Vaurien Atlas watch" -Action $action -Settings $settings `
  -Trigger (New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME")
# Pause, resume or remove it
Stop-ScheduledTask "Vaurien Atlas watch"; Disable-ScheduledTask "Vaurien Atlas watch"
Enable-ScheduledTask "Vaurien Atlas watch"; Start-ScheduledTask "Vaurien Atlas watch"
Unregister-ScheduledTask "Vaurien Atlas watch" -Confirm:$false
```

While the task runs there is no need to call `update` by hand.

### Topics from OpenAlex

```powershell
.\.venv\Scripts\python -m vaurien_atlas.cli link-openalex
```

Topics come from [OpenAlex](https://openalex.org), an open catalogue of scholarly works with a maintained hierarchy: domain › field › subfield › topic, about 4,500 topics across all sciences. Each paper is matched by a DOI on page 1, its arXiv ID (file name or page 1), or an exact title search. A match is kept only if the OpenAlex title equals the paper's verified title. A paper with no title yet can be matched by its arXiv ID, and then gets its title, first author and year from OpenAlex. The assigned topics (the primary one, plus any with score ≥ 0.2) and their subfield, field and domain become topics marked `source: openalex`. Their links are **accepted automatically**, with evidence "Assigned by OpenAlex with score …". OpenAlex keywords become note tags (`#kw/safe-exploration`), and the OpenAlex publication year replaces the year printed on the page, unless it was set by hand. `process-pdf` runs this step after the title. It sends titles, DOIs and arXiv IDs to OpenAlex, no personal data. Small libraries fit in the keyless daily quota; set `OPENALEX_API_KEY` for more.

The topic mapper agent now runs only with `process-pdf --with-mapper`. It is kept for a later step: proposing extra topics where OpenAlex is too broad. `review-decide --reject-all-proposed` archives pending proposals; they stay in the database as rejected.

### Reading suggestions and your profile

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

### Your prompts window

A desktop shortcut, **Vaurien Atlas - My prompts**, opens a small window (`python -m vaurien_atlas.cli prompts`):
- **What I want to do**: your goal. Saving a changed goal keeps the earlier versions.
- **Add a note**: any free prompt, such as a theme you liked or a question. Every note in use feeds the next searches.
- **All prompts**: everything you have written, newest first. A note can be switched off and on again, never deleted.

A second tab, **Rate suggestions**, lists the suggestions on the map. Each can optionally be rated *useful*, *not for me* or *already known*. A work rated *not for me* or *already known* is not offered again, and the scout sees every rating at the next refresh. Ratings are also how the scout is measured; see [docs/evaluation-plan.md](docs/evaluation-plan.md).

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

### Titles and readable file names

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

### Settings, reading folders and review

Copy [settings.example.toml](settings.example.toml) to `settings.local.toml`, which git ignores, and fill in your paths. Then `--db` and `--vault` can be omitted from every command. Relative paths are resolved against the repository, and placeholders starting with `path/to` are ignored.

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

## Personal data

The repository is public. Keep PDFs, CVs, private notes, credentials, databases, extracted text and logs outside version control. The ignore rules provide a safeguard, not a guarantee: inspect `git status` and staged changes before committing. Original papers and the existing vault remain in their current locations.

## test to run on VS Code per the mapper
python -m vaurien_atlas.cli map-topics --db data\vaurien-first-test.sqlite3 --run a629276a-4061-4a63-a08b-058899b2771c --extractor-version pypdf:6.21.4:v2 --allow-partial
