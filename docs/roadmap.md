# Roadmap: next steps

Written 2026-11-30, after the agent architecture and the Obsidian export were
working end to end. Each step lists its goal, what it teaches about agentic
systems, the expected model cost (Claude Haiku 5.5 list prices) and how to
check it is done. Steps are ordered so that each one produces the data or the
tools the next one needs.

## Where we are

- Two agents (analyst, mapper) on a hand-written loop, a deterministic
  `process-pdf` pipeline, tracing, first measurements: see
  [agent-architecture.md](agent-architecture.md).
- Obsidian export to the real vault: home dashboard, paper and topic notes,
  two Canvas maps. Titles extracted and verified. Rename of PDFs available, not
  yet applied.
- Five papers in the test database, 17 topics and 22 links awaiting review.
  Total model spend so far: under $0.20.

## Step 1. Review and small fixes (user + about 1 hour of code, no model cost)

Status 2026-11-30: code done (items 2 to 5, plus folder-based reading status
with `sync-library` and graph colours). The user's review (item 1) remains.

1. **Review the proposals.** Run `review-list` and `review-decide`, then
   export again. This is the first human verdict on topic quality, and the
   accept and reject rates become an evaluation signal (step 4).
2. **A friendlier review.** `review-list` prints raw JSON. Add a readable
   listing (topic, definition, papers, quotation) and accept or reject several
   items in one command.
3. **Reading status.** Add `set-status --paper ID --status read`, since
   re-importing keeps the first status. The Pitman paper is marked as queued.
4. **Re-link an annotated PDF.** Add `relink-pdf PATH --paper ID`, an
   explicit user action that registers the new fingerprint of an edited file
   for an existing paper, keeping one paper record. This fixes the duplicate
   Pitman record and lets annotated files be renamed.
5. **Settings file.** Read `settings.local.toml` (database, vault, library
   folders) so commands no longer need `--db` and `--vault` every time.

Done when the review is complete, the vault shows accepted knowledge, and the
duplicate Pitman record is merged.

## Step 2. Process the whole library (about $1 for 30 papers)

1. A `process-library FOLDER` command: run `process-pdf` on each PDF, with a
   cost ceiling for the whole batch, a summary at the end, and a stop on
   repeated failures. It skips papers already done, thanks to the caches.
2. Fix the extraction failure on the SWAG paper: try a second extractor, or
   raise pypdf's form-object limit for that file only.
3. Mark private documents (for example a CV) so they are never sent to a model.

*Learning:* batch orchestration, budgets across many runs, failure handling.
More papers also make the topic map and every later measurement meaningful.
Done when every readable paper has a title, an analysis and proposed topics.

## Step 2b. Fill the gaps in OpenAlex topics (after step 2; about $0.10)

Topics now come from OpenAlex (see the development log). Once the whole library is
linked, list the papers whose only topic is broad (for example "Marine animal
studies overview") and the OpenAlex keywords shared by several papers. Then let
the mapper agent propose extra topics only there, anchored on keywords and
attached under the matching OpenAlex subfield, for review. Measure the result
against a small gold set of expected topics written by the user.

## Step 3. Better connections between papers (about $0.10 to $0.50)

1. **Citation links (deterministic, free).** Parse each paper's reference
   list and match entries against library titles, creating `cites`
   relationships ("Turchetta 2019 cites Sui 2015"). These are the most
   reliable paper-to-paper connections and need no model.
2. **Topic-to-topic relations.** Let the mapper agent propose `prerequisite`
   and `related` links between topics, each with a quotation and human review.
   Show them as arrows on the topic map and in topic notes.
3. **Find duplicate topics.** Before proposing a topic, compare it with
   existing topics by meaning, not only by name, using a local embedding model
   or a cheap model call. Report likely duplicates for merging.

*Learning:* when a deterministic method beats an agent (citations), and how
to give an agent a better retrieval tool.

## Step 4. Evaluation (about $0.50; the core learning step)

1. **Semantic evaluation set.** Sample about 50 claims with their quotations
   and label by hand whether each quotation supports its claim. Then build a
   model judge, measure how well it agrees with the hand labels, and use it on
   single-call and agent analyses.
2. **Topic quality.** Use review decisions as labels (accepted, rejected,
   merged) and track them by mapper version.
3. **Cost tuning with a quality bar.** Try `effort: medium`, fewer
   `verify_quote` calls (batching them, or verifying only uncertain pages) and
   a cheaper check order, and keep only changes that do not lower the scores.

*Learning:* evals, judges and their validation, measuring variability across
runs, optimising cost without losing quality. Done when every prompt or
model change is judged by numbers instead of impressions.

## Step 5. Compare agent frameworks (about $0.20)

1. Rewrite the analyst with the SDK's Tool Runner, and compare code size,
   behaviour, traces and cost with the hand-written loop.
2. Build a Managed Agents version of the analyst and compare hosting, state
   and observability.

*Learning:* what frameworks hide, and when owning the loop is worth it.

## Step 6. New agents (about $0.50 to $2, depending on use)

1. **Research assistant.** An orchestrating agent for open questions over the
   library ("what connects these papers?", "which paper explains this
   concept?"). Its tools are read-only searches over topics and analyses, and
   it answers with citations to notes. This is where an orchestrating agent
   earns its place, unlike the fixed pipeline.
2. **Literature scout.** It proposes papers related to the user's clusters,
   using server-side web search or Undermind, and lists them in a "Suggested"
   section of Home. It never imports them automatically.
3. **Learning planner.** It orders papers to read for a goal, using
   prerequisite relations from step 3.

*Learning:* multi-agent design (agents as tools), open-ended tasks, external
tools, guardrails for actions that reach outside the library.

## Recommended order

Steps 1 and 2 first: they are cheap and produce the data everything else
needs. Then step 3.1 (citations, free) and step 4 (evaluation), before any
further prompt or model tuning. Steps 5 and 6 build on a measured, populated
library.
