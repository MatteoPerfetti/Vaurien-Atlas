# Development log

The project diary: what was built, decisions, live measurements and known issues, newest entries at the end of "Completed". For using the application, see the [README](../README.md).

## Completed

- Inspected the GitHub repository and the top level of the paper library; the repository initially contained a README and Python ignore template.
- Established a local checkout on the Desktop and documented the intended architecture and privacy boundaries.
- Added project-specific ignore rules. Verify with the `git check-ignore` examples below and inspect `git status --short`.
- Added an installable, empty Python package and documented virtual-environment setup. An offline editable-install smoke check used the locally available build backend; Python 3.14.6 imported the package successfully.
- Added placeholder settings for future local paths; the application does not yet read or validate them.
- Added an in-memory validated paper record with UUID identity, independent reading status and analysis scope. Run `python -m unittest discover -s tests -v` in the installed environment to verify its core behavior.
- Added in-memory topic, evidence and relationship records with typed endpoints and proposed review status; structural checks are covered by the same unit-test command.
- Added SQLite save and retrieval for paper records. Tests cover reopening a database, updates and rollback on a failed source insert.
- Added SQLite storage for topics, relationships and evidence, with reference checks, review status and a version 1 to 2 migration. Tests cover reopening, failed updates and migration.
- Added manual PDF fingerprint registration and exact-byte duplicate detection; tests use synthetic files and check renamed copies and changed paths.
- Implemented page extraction, SQLite extraction cache and a manual import command. On four local PDFs, three extracted and reused cache; one raised a pypdf warning about skipped form content and is now rejected instead of cached. Text presence does not verify formulas, figures or scientific accuracy.
- Added a versioned analyst instruction and structured, source-checked one-call OpenAI integration. Mock tests cover valid output, invented quotes, incomplete responses and input bounds; live model use and scientific evaluation remain outstanding.
- Added SQLite analysis runs and a cache tied to the paper, extraction, model and instruction inputs. Tests cover reuse, invalidation, failed calls and mismatched source text.
- Added an explicit `analyze-pdf` command; it uses a previously imported file, reports text-only limitations and prints the proposed analysis. Real API execution remains unverified.
- Added topic review states and a version 6 migration; existing topics remain proposed until explicitly reviewed.
- Added bounded literal lookup over accepted topic names and aliases, plus deterministic checks that proposed links cite an exact passage on a stored paper page. These checks do not establish semantic support.
- Added a separate, bounded topic mapper that proposes existing or new paper-topic links from a completed analysis and stages evidence-backed proposals atomically. Tests use a simulated model; live model quality, mapper usage logging, aliases and topic-to-topic proposals remain outstanding.
- Added commands to list, accept or reject proposals; a topic must be accepted before its link. Editing and reversing decisions are not yet available.
- Prepared an isolated, non-persistent ChatGPT plan sign-in smoke test with a simulated-flow test. The user reported live authentication and basic inference succeeded; this does not yet integrate the analyst or mapper.
- User reported the basic ChatGPT plan sign-in smoke test succeeded. Added a separate structured analyst-schema test with synthetic text.
- User reported the structured analyst-schema smoke test succeeded. Added an experimental one-session ChatGPT plan provider for the paper analyst, with provider-specific cache keys and simulated streaming/CLI tests. A live full-paper analyst run remains unverified; the topic mapper still uses the API-key provider.
- A first live full-paper analyst run failed with a generic ValueError; its cause was not recorded. Added controlled, non-sensitive diagnostics for future attempts, tested with simulated failures.
- A second live run failed because a quote did not match its stated page. Added v2 instructions requesting short exact quotations, whitespace-only matching against source text, and safe section/page diagnostics; real-paper retry remains outstanding.
- A later live retry again failed on a research-question quote. Added at most one bounded model call to seek exact replacement quotations on the same pages; all replacements are revalidated. If repair fails, source-matched claims are saved in a clearly partial draft and unverified claims are kept separately for review. Simulated tests cover this behavior; the live flow remains unverified.
- Separated matched and pending evidence per claim, including older partial runs. Added local commands to inspect, replace or reject citations and preserve review history; all replacement quotes are checked against the selected extracted page.
- Connected the topic mapper to the ChatGPT plan provider and made `gpt-6-luna` the default for analyst and mapper. The mapper integration is tested with a simulated client, not yet with a live model or unrelated papers.
- Prepared a second, unrelated real PDF in the isolated test database: 21 pages extracted without a reported reader warning. No model analysis was run for this paper yet.
- Diagnosed the partial live run locally: of 26 rejected quotations, 13 failed only because of line-end hyphenation in pypdf text, 1 also differed in case, 7 already matched (excluded because another quote of the same claim failed) and 5 were genuine paraphrases.
- Quote matching now also tolerates line-end hyphenation and still records exact page text (policy `partial_review_v3`). Rechecked without a model call, the existing partial run has 33 source-matched and 6 pending quotations instead of 16 claims pending.
- Phase 0: added a Claude provider (`anthropic-api`, default `claude-haiku-5-5`, adaptive thinking, `high` effort; server-side refusal fallbacks for Sonnet/Opus, which support them) as the default for analyst and mapper, and an `analysis-stats` command reporting matched/pending quotations, tokens, duration and estimated cost. Covered by simulated tests.
- Fixed token accounting: a rejected evidence repair previously discarded all usage; every request is now counted, and unknown stays unknown.
- Phase 0 live baseline with `claude-haiku-5-5` (2026-11-30, test database):

  | Paper | Status | Claims with matched quotes | Pending quotes | Tokens in / out | Cost | Time |
  |---|---|---|---|---|---|---|
  | SWA (ML, 12 pages) | partial | 23 (26 quotes) | 3 | 26,061 / 12,582 | $0.0089 | 56 s |
  | Pitman 2011 (killer whales, 21 pages) | complete | 44 (44 quotes) | 0 | 32,312 / 19,214 | $0.0128 | 77 s |

  Observations: all 5 pending quotations across two SWA runs are verbatim text cited on an adjacent page (1 vs 2, 10 vs 9); none were invented. The repair step cannot fix this because it only searches the cited page. Two runs on the same paper produced 38 and 25 claims, so evaluations need several runs per paper. Output tokens (including thinking) are about 70% of the cost. Earlier OpenAI run on SWA for reference: 24 claims matched, 6 pending.

- Phase 1, step 1: added the analyst agent's tools (`agent_tools.py`): `get_page`, `search_text`, `verify_quote` and `submit_analysis`, with strict schemas. `verify_quote` reports `wrong_page` with the pages where a quotation does occur, plus `case_mismatch`, `ambiguous` and `not_found` hints. `submit_analysis` uses the phase 0 validation and refuses until every citation verifies. Offline tests only; applied to the three pending quotations of the second SWA run, all were reported as `wrong_page`, found on page 2. The agent loop is not written yet.
- Phase 1, step 2: hand-written agent loop (`agent_loop.py`) shared by all agents. Turn and cost limits, one reminder when the model stops without submitting, no tool execution on `max_tokens`/`refusal`, tool errors returned as `is_error` results, prompt caching (explicit breakpoint on the paper plus automatic caching of the conversation tail) and cache-aware cost estimates. The streamed call and its controlled error messages are shared with the single-call adapter (`claude_provider.stream_message`). Tested with scripted turns and with the real SDK against an in-memory transport; not yet run live.
- Phase 2: agent tracing. Schema version 7 adds `agent_runs` and `agent_steps` (each turn's stop reason, tokens, duration and tool calls with short arguments and outcome label; no page text). `AgentTracer` is the loop's `on_step` callback and commits every step. New local command `agent-trace --run ID` accepts an agent run ID or the analysis run it produced or mapped. The test database was backed up to `data/vaurien-first-test.backup-2026-11-30-v6.sqlite3` before its migration.
- Phase 1, step 3: analyst agent (`analyst_agent.py`, instructions `analyst_agent_v1`). Same page payload and validation as the single call; same result shape plus an `agent` block, so storage, stats, mapper and evidence review work unchanged. If limits stop it after a rejected submission, source-matched claims are kept as `partial`. `analyze-pdf --agent [--max-cost USD]`; the mode is part of the cache key (single-call keys unchanged). First live runs (Haiku, 2026-11-30):

  | Paper | Mode | Status | Claims / quotes matched | Pending | Turns | Cost | Time |
  |---|---|---|---|---|---|---|---|
  | SWA | single call | partial | 23 / 26 | 3 | 1 | $0.0089 | 56 s |
  | SWA | agent | complete | 27 / 50 | 0 | 4 (30 verify_quote, 1 submission) | $0.0143 | 77 s |
  | Pitman 2011 | single call | complete | 44 / 44 | 0 | 1 | $0.0128 | 77 s |
  | Pitman 2011 | agent | complete | 32 / 51 | 0 | 6 (55 verify_quote, 2 submissions) | $0.0245 | 111 s |

  On SWA, `verify_quote` reported `wrong_page` for the same sentence the baseline mis-cited, and the agent fixed it before submitting. On the clean paper the agent cost about twice as much and made fewer but better-supported claims. Prompt caching worked: almost all input was read from or written to the cache. One run per paper, so variability is not yet measured.
- Phase 3: mapper agent (`mapper_agent.py`, instructions `topic_mapper_agent_v1`). Tools: `search_topics` over accepted, proposed and rejected topics (name, alias, definition), `get_topic` with passages from linked papers, and `submit_proposals`, which reports name collisions (with the existing ID to reuse), links to rejected topics, duplicate links and quotations not in the analysis before anything is written. Tools are read-only; staging happens once, after an accepted submission, through `stage_proposals`, which can now link to still-proposed topics (`allow_proposed_candidates`). Review order is unchanged: a link is accepted only after its topic. The validated analysis is passed in the first message instead of through a `list_evidence` tool, since the agent always needs all of it and it stays cached. `map-topics --agent [--max-cost USD]`. Live runs on both papers (Haiku): 4 specific topics each (e.g. "Stochastic Weight Averaging", "Wave-wash hunting by killer whales"), no generic or cross-domain topic, 4 turns and about $0.003 per paper. Topic reuse is covered by offline tests only, since the two papers share no concept.
- Phase 5 (first part): deterministic orchestrator `pipeline.py` and command `process-pdf PDF --db --status [--max-cost USD] [--allow-partial]`: import, extract, analyst agent, mapper agent, then stop for review. Plain code rather than an orchestrating agent, because the steps are fixed. Idempotent: a rerun reuses every cache and does not map the same analysis twice. One cost ceiling per paper (default $0.20) shared by both agents; a partial analysis stops before mapping; the model client is created only when needed. Live runs (2026-11-30): SWAG (`1902.02476v2.pdf`) stopped at extraction with the known pypdf skipped-content warning, at no cost. SafeOpt (`sui15icml-long.pdf`): complete analysis, 6 new topics, $0.020. The related NeurIPS 2019 safe-exploration paper: complete analysis, 3 new topics plus 5 reused from SafeOpt (after 14 catalogue searches), $0.019. Result: a two-paper "safe exploration" cluster, with the killer whale and SWA topics kept separate. Some proposed topics are broad (e.g. "Gaussian process"); review decides.
- Obsidian export (`obsidian_export.py`, command `export-obsidian --db --vault PATH [--include-proposed] [--dry-run]`): one-way and deterministic. It writes only inside `<vault>/Vaurien Atlas/` (papers, topics, an index note) with full-path wikilinks. A manifest records every file it created and the hash it wrote. It never overwrites files it did not create, keeps everything outside the `%% vaurien:begin/end %%` markers, and deletes an orphan only if it is unedited. Writes are atomic. Analyses are labelled as generated and unreviewed; proposals appear only with `--include-proposed`, with a visible "Unreviewed proposal" callout. Paper text is flattened and neutralised (wikilinks, tags, comments, math, HTML) so a PDF cannot inject markup. Live test on the user's vault `Knowledge map` (2026-11-30): backed up to `data/vault-backup-2026-11-30/`, dry run, then export with `--include-proposed` created 22 notes (4 papers, 17 topics, index). A second export changed nothing, and the two existing notes and `.obsidian` settings kept identical hashes.
- Phase 4 (first measurement): `analyze-pdf --fresh` bypasses the cache to measure run-to-run variability, and `tools/compare_runs.py DATABASE` prints comparison tables from SQLite. Claude runs on the two baseline papers (2026-11-30; ranges are min-max):

  | Paper | Mode | Runs | Complete | Claims matched | Quotes matched | Quotes pending | Turns | Cost per run |
  |---|---|---|---|---|---|---|---|---|
  | SWA | single call | 3 | 1/3 | 23-36 | 26-41 | 0-3 | 1 | $0.009-$0.010 |
  | SWA | agent | 2 | 2/2 | 27-40 | 50-66 | 0 | 3-4 | $0.014-$0.026 |
  | Pitman 2011 | single call | 2 | 2/2 | 28-44 | 40-44 | 0 | 1 | $0.011-$0.013 |
  | Pitman 2011 | agent | 2 | 2/2 | 32-38 | 51-56 | 0 | 4-6 | $0.022-$0.025 |

  Findings: the agent completed every run with no pending quotation, while the single call left the harder SWA paper partial in 2 of 3 runs. The agent cost about 1.5-2.5x more, mostly output and thinking tokens around its many `verify_quote` calls (30-55 per run). Claim counts vary by up to about 40% between identical runs, so single runs prove little. The mapper agent cost $0.003-$0.005 per paper. Total model spend for this plan was about $0.15 of the $1 budget. Not yet measured: whether claims are scientifically right, and topic quality beyond inspection.
- Readable titles: schema version 8 adds `paper_metadata` (title, first author, year, with source `model` or `manual`) and `file_renames`. `extract-titles` makes one small Haiku call per paper and keeps a title only if it occurs on the first two pages (case, spacing and hyphens ignored, because pypdf inserts spaces inside words such as "A veraging"). Author and year are kept only if they appear there too. `set-title` sets values by hand, and they are never overwritten. `process-pdf` now extracts the title after extraction. Live: titles for all 5 papers with text, about $0.0005 each. The years printed on the page can differ from the conference year (Izmailov 2019 is the arXiv version of a 2018 paper).
- Obsidian presentation redesign: `Home.md` dashboard, `Maps/Paper map.canvas` and `Maps/Topic map.canvas` (cards in labelled clusters), paper notes named "Author Year - Title" with an "In brief" box, an Open PDF link, linked papers by shared topics and collapsed analysis sections, and topic notes with related topics. A rearranged map is kept, not regenerated. Live on the vault (backup `data/vault-backup-2026-11-30-b/`): old notes were replaced and an immediate second export changed nothing. The two Obsidian welcome notes had already been deleted in Obsidian before this export, and are in the first backup.
- `rename-pdfs --folder F [--apply] [--undo]`: renames PDFs to "Author Year - Title.pdf" with a dry run by default. Only files inside the folder are renamed, only if their bytes match the registration, and never over an existing file. Database paths are updated and every rename is logged for undo. Dry run on the library: 3 renames proposed; the annotated Pitman PDF and the untitled SWAG PDF are skipped. Not applied; the user decides.

- Roadmap step 1 (code). These run locally with no model calls:
  - `settings.local.toml` support (database, vault, read and to-read folders), so `--db` and `--vault` are optional.
  - `sync-library`: reading status follows the `LETTI` / `DA LEGGERE` folders, recognised by content. Moved files get their path recorded, and an edited file matching an imported copy is reattached to that paper.
  - `set-status` and `relink-pdf`.
  - Readable `review-list` with short IDs, and batch `review-decide --accept/--reject [--with-links]`.
  - Paper tags `vaurien/read` / `vaurien/to-read`, coloured cards plus a legend in the paper map, and opt-in `export-obsidian --graph-colors`, which adds graph colour groups and keeps the user's settings and a backup. Colours chosen by the user: purple for read, orange for to read, blue for topics. Applied to the vault with Obsidian closed.
  - The single graph of everything was a tangle, because Home and the maps link to every note. `Home.md` now lists tag filters for separate graph views: papers only (`tag:#vaurien/paper`) and topics only (`tag:#vaurien/topic`). The user created both as graph bookmarks in Obsidian and confirmed they work (2026-11-30).
  - Canvas maps reformatted by Obsidian on opening are no longer treated as user-edited; only moved or resized cards are.
  - Live: the sync reattached the annotated Pitman original in `DA LEGGERE` to the analysed paper, so the duplicate record no longer has a file and it can now be renamed. The other 22 PDFs in the two folders are reported as not yet in the library.

- Topics from OpenAlex. The user judged the mapper's topics too paper-specific: "Stochastic Weight Averaging" was proposed, while SGD (107 mentions in the paper) was not, so nothing connected papers on model training. After surveying existing vocabularies (OpenAlex, CSO, Papers with Code, AIO, ACM CCS, ORKG), the user chose OpenAlex's maintained hierarchy (domain › field › subfield › topic), whose topic level matches the desired granularity.
  - Schema version 9 adds `external_works` and `topic_sources`, and allows `paper_metadata.source = openalex`.
  - `link-openalex` matches each paper by DOI, arXiv ID or exact title, accepted only if the title equals the verified one. It imports topics with their hierarchy as **accepted** topics with provenance (decided by the user), keywords as tags, and the publication year.
  - `process-pdf` links after the title step; the mapper runs only with `--with-mapper`.
  - The 17 mapper topics and 22 links were archived as rejected (`review-decide --reject-all-proposed`).
  - Live, free: all 5 papers matched (2 arXiv, 1 DOI, 2 title), including SWAG, whose text extraction fails, so its title came from OpenAlex. Topics: Stochastic Gradient Optimization Techniques (SWA); Advanced Bandit Algorithms Research (Sui and Turchetta, now linked); Gaussian Processes and Bayesian Inference plus Adversarial Robustness (SWAG); Marine animal studies overview (Pitman, a broad topic).
  - Canvas maps remember the layout last written, so new papers no longer make them look user-edited.

- Automatic updates. `update` processes only new or not yet analysed PDFs in the read / to-read folders, one at a time: import, extract, title, OpenAlex, analyst agent. It then refreshes statuses and OpenAlex and exports the vault. `watch` polls the folders and runs `update` once a change has settled. Paid analysis has three ceilings ($0.15 per paper, $1 per update, $3 per month from `agent_runs`), and three API or network failures in a row pause analysis for that update. `--dry-run` lists the plan; `--no-analysis` runs only the free steps. A PDF that cannot be read but is already identified by OpenAlex is not retried, and a PDF over the 200,000-character analysis limit is reported as `too_long`.
- First library run (2026-11-30, three updates):
  - 20 new papers analysed for $0.40. With the earlier 4, the library has 24 analysed papers.
  - Not analysed: one paper whose streamed answer was cut twice by the network (retried at the next update), the WIREs hydrogen review (too long), and SWAG (unreadable text).
  - Problems found and fixed live: network errors raised while reading a streamed answer escaped as `ReadError`; pypdf returned surrogate halves for math letters, which broke storage; the failure breaker counted too-long inputs as outages; error labels were not stored. Each now has a test.
  - Topics shared by several papers: Time Series Analysis and Forecasting (6 papers), Advanced Bandit Algorithms Research (3), plus Energy Load and Power Forecasting, Software Engineering Research (the two technical-debt papers), Chemical Looping and Adversarial Robustness (2 each). The last pairs Guo's calibration paper with SWAG, which is plausible but loose: an OpenAlex limitation to revisit in step 2b.

- Unattended watcher and clickable topics (2026-12-01):
  - A Windows scheduled task, "Vaurien Atlas watch", starts `watch` hidden at log-in, at below-normal priority, every 60 s, logging to `data/watch.log`. This was approved by the user, who wanted it light on energy and triggered by new papers.
  - A failed update is logged and the watcher continues.
  - Papers whose analysis failed three times are `gave_up` and no longer retried, to avoid paying every day for one broken file.
  - Failed agent runs now record the cost of their completed turns, so they count toward the monthly ceiling. Before this, the 7 failed runs had no recorded cost.
  - Topic notes open with their paper list: note link, PDF link, read or to read. Fields and subfields list the papers of every topic below them. Topic-map cards show only that list (`subpath: #Papers`).
  - The user saw old mapper topics in the graph after they had been removed from the vault. Obsidian's stale cache was the cause; Settings → General → Rebuild vault cache.
  - Noted for step 2b, left as is by the user's choice (no manual steps): OpenAlex files "Advanced Bandit Algorithms Research" under Social Sciences › Decision Sciences, so the SafeOpt papers are not connected to Artificial Intelligence. Their AI topics score 0.000–0.035.

- Reading suggestions and reader profile (2026-12-01):
  - Schema version 10 adds `suggestion_runs`, `suggestions` (every suggestion forever), `scout_prompts` and `profiles`, and allows `agent_runs.kind = scout`. The migration rebuilds `agent_runs` with foreign keys off, then checks references; on the real database all 38 runs and 133 steps were kept.
  - Candidates (`suggestions.py`, free): works cited by or citing the library on OpenAlex, kept only with two or more ties (or one for a top-1% work), a quality type, not retracted, an abstract, and above-median field-normalised citations. First real run: 1,696 works considered, 71 passed, in 96 requests (about a minute). The top ones were sensible foundations, for example Chronos (cited by 6 library papers), Temporal Fusion Transformers, DeepAR, Rasmussen's GP book, "SGD as Approximate Bayesian Inference" and safe Bayesian optimisation.
  - Scout agent (`scout_agent.py`, Haiku): chooses 5–10 suggestions through `submit_suggestions`, which checks ties, abstract quotes, profile quotes and kind against reading status.
  - Profile (`profile.py`): CV read locally, personal data removed, one model call, and only items whose quote is found in the CV are kept.
  - Vault: red suggestions (graph group plus bookmarked views), the Read next section, the Suggestion history and My profile notes, and red cards on the paper map. Past suggestions keep their notes, retagged so they leave the graph views.
  - Watcher: every 7 days (changed from 15 at the user's request, to keep up with weekly reading) a Windows dialog (Yes / No = keep / Cancel = tomorrow). It is not asked until goals are set, and settings are re-read every round.
  - Goals were given by the user, and the first live refresh (goals only) made 9 suggestions for $0.0073.

- Prompts window, Undermind and every source in each suggestion (2026-12-01):
  - Profile built by the user from the redacted CV: 4 background, 8 skills and 6 experience items, none dropped, $0.003. A rule now also removes third parties' names after "Supervisor", "Relatore" and similar labels; it was found in the dry run.
  - Schema version 11:
    - `reader_prompts` (goal versions and notes, switched off rather than deleted);
    - `suggestions.sources_json` and `basis_kind`, and the kind `explore`;
    - `scout_prompts.answer = prompt`.
  - Prompts window (tkinter) with a desktop shortcut. A new or changed prompt refreshes the suggestions after two quiet minutes, without asking.
  - Undermind (`undermind.py`): headless Claude Code with only Undermind's read-only search tools. Titles are confirmed on OpenAlex and quality-checked. It was verified live before building.
  - Scout v2: a `search_works` tool (OpenAlex, at most 4 per run). An untied work must quote the goal, a note or the profile; `explore` must quote the goal or a note.
  - First full live run:
    - Undermind found 8 works; 7 were confirmed on OpenAlex and 2 passed the checks.
    - The scout ran 3 searches of its own, and 2 lists were rejected and fixed.
    - 7 suggestions were made from all three sources, for $0.0147.
    - Several were at the AI-for-science and cleantech intersection, for example Bayesian optimisation for self-driving materials labs and for polymer electrolytes.

- Evaluations E1 and E2 (2026-12-01, see [evaluation-plan.md](evaluation-plan.md)):
  - Schema version 12 adds `suggestion_feedback` (ratings) and `suggestion_runs.input_json` (each refresh frozen: candidates with abstracts, reader lines, library, earlier suggestions and the scout's search results).
  - The prompts window has a "Rate suggestions" tab. Works rated not for me or already known are never offered again, and scout instructions v3 show every rating to the scout.
  - The analyst evaluation is postponed by decision: recommending well is the system's purpose, and the analyst's citations are already verified.

- Repository cleanup for people who clone it (2026-12-01):
  - Removed the OpenAI and ChatGPT-plan routes (code, tests and sign-in script); Claude through the Anthropic API is the only route. The provider name stays in the analysis cache key, so no analysis is redone.
  - Removed old scout instructions v1 and v2.
  - Added the MIT licence. `pyproject` now requires Python 3.11+ (needed by `tomllib`) and installs `anthropic`.
  - New `init` (settings file, folders, database, first goal), `autostart --install/--remove` (Windows task and prompts shortcut) and `status` (health check). The help text groups commands by purpose.
  - The README is now a short user guide. Details moved to `docs/commands.md`, and this diary to `docs/development-log.md`.
- Citations between library papers (roadmap step 3.1, 2026-12-01):
  - Schema version 13 adds `external_works.references_json`, `paper_citations` and `extractions.warnings_json`.
  - `link-citations` and every `update` fetch each paper's OpenAlex reference list once and rebuild the citations. The scout reuses the stored lists, which saves 25 requests per refresh.
  - In the vault, paper notes gain "Citations in your library" and the paper map shows cyan arrows.
  - First real run: 15 citations, for example Turchetta 2019 cites Sui 2015 and Gelbart 2014, Maddox 2019 cites Izmailov 2018 and Guo 2017, Marxer 2017 cites Scheffe 2012, and five papers cite LoRA.
- Known issues fixed (2026-12-01):
  - **SWAG:** pypdf warned on one figure-heavy page (page 14), and the whole paper used to be rejected. Warnings are now kept per page and passed to the analyst as a limitation. SWAG was analysed (complete, $0.019).
  - **WIREs review (250,000 characters):** a paper over the input limit now has its final reference list left out (pages 40–51 here), stated as a limitation; other papers are unchanged. It was analysed (complete, $0.029).
  - **Duplicate Pitman record:** deleted. It had no file, analysis or links left.

- Single-call analyst and mapper removed (2026-12-01, decided with the user):
  - The agents replaced them. The phase 0 measurements above remain the record of the comparison.
  - Removed: `analyze_paper` and its repair request, `propose_topics`, their four instruction files, and `tools/compare_runs.py`. `analyze-pdf` and `map-topics` always use the agents; `--agent` is still accepted.
  - The removed instructions were part of every analysis cache key. To avoid paying again, analyses made before the change are reused for the same file, model and agent version. Runs made after carry `cache_scheme: 2` and match only their exact key.

- Reading planner (roadmap step 6.3, 2026-12-01):
  - `reading_planner.py` and `plan-reading`. Schema version 14 adds `reading_plans`.
  - Facts come from code (citations), the ranking and reasons from one Haiku call, and the rule "read what a paper cites first" is enforced by code (`dependency_order`). The model's answer is validated.
  - The plan is recomputed in `update` and after prompt changes only when its inputs change.
  - Home shows "Reading order" instead of the alphabetical queue.
  - First real plan: 10 papers for $0.0015. Sculley 2015 was placed before Idowu 2024 and Tang 2021, which cite it. Dai 2026 and Qin 2025 come first, building on LoRA and Liang 2026, already read. The off-goal papers (albatross, social influence, killer whales) come last.

- Your own Claude as the research assistant (2026-12-01):
  - Instead of a question window that would pay per question through the API, the library is exposed to the user's own Claude through a local MCP server (`mcp_server.py` over `library_tools.py`; mcp SDK 2.3). There are 8 tools, all read-only except `add_note`.
  - Registered in Claude Code (user scope) and verified end to end: a question was answered through the tools. A first test exposed an ambiguous name match ("LoRA" inside "Exploration"); whole-word matches now win. Errors reach Claude as readable ToolError messages.
  - `mcp-install` registers it with Claude Code and Claude Desktop for anyone who clones the repository.
  - Notion: a digest generated by code (`notion_digest.py`) is pushed to a private Notion page through Claude Code headless with only the Notion tools allowed, only when it changed (about 30,000 characters, 50 seconds per push). It is wired into `update` and refreshes, and `export-notion` pushes on demand.

- Code layout, step 1 of 3 (2026-12-01):
  - The 39 flat modules were moved with `git mv` into layer packages (`core`, `ingest`, `integrations`, `agents/{analyst,mapper,scout}`, `review`, `reader`, `outputs`, `assistant`, `app`), with imports rewritten and no logic changed.
  - `vaurien_atlas.cli` and `vaurien_atlas.mcp_server` remain as stable entry points (scheduled task, shortcut, MCP registration), and `python -m vaurien_atlas` also works.
  - The 166 tests pass, as before the move. Earlier messages that mentioned 177–182 tests miscounted.
  - Next: step 2 (move shared helpers out of `obsidian_export`, a shared Claude Code runner, unify review) and step 3 (split `obsidian_export.py` and `cli.py`).

- Code layout, step 2 of 3 (2026-12-02):
  - Dependencies now point only downwards, enforced by `tests/test_layers.py`. Five upward imports were removed.
  - New shared modules:
    - `review/library_view.py`: the latest analysis with review decisions, the first claim as plain text, the PDF location and the papers overview. These were private helpers of the Obsidian exporter and the MCP tools, borrowed by the scout, the planner and Notion.
    - `integrations/claude_code.py`: one headless Claude Code runner, used by Undermind and Notion.
    - `integrations/pricing.py`: cost estimates.
    - `core/schema.py`: strict JSON objects.
    - `core/filenames.py`: safe file names.
    - `reading_group` moved to `core/paper.py`.
  - `review/topic_review.py` was removed: an early validator no longer used by the application (the mapper uses `topic_mapper.validate_topic_proposals`). Its storage tests remain in `test_topic_storage.py`.
  - Checked on real data: the vault export and the Notion digest are byte-identical to before. 167 tests pass (one removed with the validator, two added for the layers).

- Code layout, step 3 of 3 (2026-12-02):
  - `outputs/obsidian_export.py` (1,063 lines) became the package `outputs/obsidian/` along its existing sections:
    - `common` (names, colours, text neutralisation, links, atomic writes);
    - `model` (data from the database);
    - `notes`, `canvas` and `graph`;
    - `export` (manifest, keeping the reader's text, writing).

    Each module imports only from the ones before it, and the package exposes the same public names.
  - `app/cli.py` (859 lines, one function with a 33-branch if-chain) became the package `app/cli/`:
    - one module per command group: `setup`, `updates`, `everyday`, `library`, `paper`, `inspection`, `review`;
    - shared helpers in `common`.

    Each group registers its commands and their handlers, `main` only dispatches, and `--help` lists the commands by group.
  - Checked: all 33 commands are present with a handler, 167 tests pass, and the vault export is unchanged on real data. The only difference reported was Obsidian's own reformatting of the topic map.

- Fresh-clone test and README review (2026-12-02):
  - Cloned from GitHub into a temporary folder, created a new venv and followed the README. The steps were install, tests (167), `init` with test folders, `status`, a free `update`, the vault and the MCP server. Everything worked, and the folder was deleted afterwards.
  - Found and documented: on Windows, the `anthropic` package has file names long enough to break the install in deeply nested folders unless long paths are enabled. The README now says to clone into a short path.
  - Fixed:
    - `status` now says when the watcher task belongs to another copy of the repository.
    - Free mode (`--no-analysis`) no longer asks the model for titles, so it never calls a model; titles come from OpenAlex.
    - `autostart --install --no-analysis` runs the watcher in free mode, without the weekly suggestion question.
  - README rewritten:
    - an Anthropic API key and a Claude subscription are separate;
    - how to set the key;
    - a table of which features need what;
    - how to use the library with ChatGPT (Codex CLI with the same MCP server; ChatGPT on the web only takes remote HTTPS servers);
    - what works without any subscription and without any API key;
    - privacy for Notion and assistants.

## Decisions

- Build one local Python application; SQLite is the structured source of truth.
- Keep analysis and topic mapping separate, with human review before accepting proposed connections.
- Export to an isolated Obsidian vault first; preserve personal writing and original files.
- Work one small task at a time; Vaultcraft is not part of the implementation.
- Topic links should be specific and evidence-backed; unrelated marine biology and engineering papers should remain in separate clusters absent a supported, reviewed connection. Avoid generic links that create misleading clusters.
- The project is also a vehicle for learning to build agentic systems on a real case. Make a step agentic only where exploration and feedback help (analyst, mapper, later a scout); import, fingerprinting, extraction and caching stay deterministic. Agents get validators as tools, may only write proposals, and every turn is traced.
- Use Claude through the Anthropic API for model calls. Default to `claude-haiku-5-5` to keep cost low (Opus was judged too expensive); compare Sonnet/Opus on the same papers only when the metrics show Haiku falls short. The OpenAI routes remain available but are no longer the default; the ChatGPT plan OAuth route is considered fragile.
- Write the first agent loop by hand on the Messages API to learn its mechanics, then compare with the SDK Tool Runner and Managed Agents.
- The pipeline that coordinates the agents is plain code, not an orchestrating agent, because its steps are fixed. An orchestrating agent is deferred to the scout phase, where the task is open-ended (confirmed with the user, 2026-11-30).
- Shared vocabulary: OpenAlex topics are the primary topic layer and are accepted automatically, marked with their source. Our own mapper topics are reserved for gaps OpenAlex covers too broadly (for example marine biology, MLOps), to be identified once the whole library is processed (decided with the user, 2026-11-30).
- The Obsidian export goes to the user's real vault `Knowledge map`, but only into its `Vaurien Atlas/` subfolder, after a backup. Proposals may be exported if clearly marked as unreviewed (decided with the user, 2026-11-30).
- Use an available chat session (Claude Code or similar) for daily conversation and literature discovery instead of calling the API from the application for those interactions.
- Consider an automated literature scout with Undermind later if actual costs are acceptable and a supported standalone integration is verified. Chat tool availability alone does not prove standalone access.

## Agentic roadmap

0. Single-call Claude baseline with metrics (done; see the baseline table above).
1. Analyst agent: hand-written tool loop with `get_page`, `search_text`, `verify_quote` and `submit_analysis`; submission is rejected until quotations validate. Bounded turns (done, live-tested).
2. Tracing: `agent_runs` / `agent_steps` tables recording each turn, tool call, token count and stop reason (done).
3. Mapper agent: tools to search accepted and proposed topics, read a topic and propose a link; read-only database access except staging proposals. Resolves name collisions with proposed topics (done, live-tested).
4. Evaluations: scout first (E1 ratings and E2 frozen refreshes done; E3 metrics and LLM judge, then E4 replays, once 20–30 ratings exist); analyst evaluation postponed. See docs/evaluation-plan.md.
5. Orchestration: deterministic `process-pdf` pipeline (done), reading scout (done), learning planner as a reading order (done). The research assistant is the user's own Claude through the MCP server (no separate orchestrating agent).

See [agent-architecture.md](agent-architecture.md) for the design and the reasons behind it.

## Next proposed task

State on 2026-12-01, by roadmap step ([roadmap.md](roadmap.md)):
1. Review and small fixes: done. The 17 mapper proposals were archived when topics moved to OpenAlex.
2. Whole library: done with `update` and the watcher. All 27 papers are analysed, including SWAG and the WIREs review.
3. Better connections: citations between library papers are done (15 found). Topic-to-topic relations and duplicate detection matter less with OpenAlex topics.
4. Evaluation: E1 and E2 done. E3 and E4 wait for 20–30 ratings. The analyst evaluation is postponed.
5. Framework comparison (Tool Runner, Managed Agents): open.
6. New agents:
   - the reading scout is done;
   - the research assistant (questions over the library) is open;
   - the learning planner (reading order) is done.
2b. OpenAlex gaps (own topics where OpenAlex is too broad): open. The user prefers automatic rather than manual steps.

## Known issues

- Annotating a PDF changes its bytes. `sync-library` reattaches it automatically when an earlier copy matches; otherwise use `relink-pdf`. Paper identity across annotated versions is still based on file fingerprints.

## Reproduce the privacy check

From this repository in PowerShell:

```powershell
git check-ignore -v sample.pdf .env data/library.sqlite3 data/extracted/paper.txt private/reflection.md logs/run.log settings.local.toml
git status --short
```

These examples test ignore patterns, not every possible sensitive file. Always inspect staged content before committing.
