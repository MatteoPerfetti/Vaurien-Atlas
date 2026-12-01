# Evaluation plan

Agentic systems get better through measurements, not prompt edits made by feel. This plan measures the reading scout first, because recommending well is what the system is for. Evaluating the analyst is postponed: its citations are already checked, so its worst error is an incomplete summary rather than a false one.

## E1. Ratings (done)

Signals about each suggestion:

- **Adopted.** The PDF was added to `LETTI` or `DA LEGGERE`, so the work now belongs to a library paper on OpenAlex. This is automatic.
- **Rated.** In the prompts window, tab "Rate suggestions": *useful*, *not for me*, or *already known*. Rating is optional.
- **Ignored.** The suggestion expired with no action. This is not counted as negative, because the reader may simply not have had time.

Ratings are stored in `suggestion_feedback`, newest rating per work. They also steer the scout:

- works rated *not for me* or *already known* are never offered again;
- the scout sees every rating at the next refresh (instructions `scout_agent_v3`).

## E2. Frozen refreshes (done)

Each refresh stores in `suggestion_runs.input_json` the following:

- everything the scout received: candidates with abstracts, the reader lines (goal, notes, CV profile), the library and earlier suggestions;
- the results of its own `search_works` calls.

The same refresh can therefore be replayed later with another model, other instructions or other filters, on identical inputs. Without this, two versions could never be compared fairly, because OpenAlex, Undermind and the reader's notes keep changing.

## E3. Scout metrics (next, once there are 20–30 ratings)

These metrics are deterministic and come from the database:

- rejected submissions per refresh;
- turns and cost;
- source mix (library, search, Undermind);
- whether every recent note received a suggestion;
- library areas covered;
- repetition rate.

These come from the reader:

- share of rated suggestions that are useful;
- share adopted within 30 days.

An LLM judge (a stronger model) will score each suggestion on a fixed rubric:

- relevance to the goal and notes;
- a specific reason rather than a generic one;
- novelty with respect to the library.

The judge is trusted only after it agrees with at least 80% of the reader's ratings.

## E4. Experiments on frozen refreshes

A command such as `eval-scout` will replay the last N refreshes with a variant and write a comparison table (the vault note "Evaluation report"). The first questions to answer:

1. Haiku or Sonnet as the scout: is the gain worth the cost?
2. A looser quality filter for Undermind results, of which only 2 of 7 passed in the first run.
3. Instructions v3 against a v4.

Each experiment costs a few cents, within the monthly ceiling.

## E5. Analyst (postponed)

This step uses a reference set of 5–6 papers the reader has read, each with 3–5 key points. For each configuration, every paper is analysed 3 times and these are measured:

- key points found, judged by meaning;
- citation precision;
- unsupported claims;
- cost;
- variance.

A full round costs about $0.20–0.35. This step will be done only if a concrete doubt about the "In brief" notes or about cost arises.
