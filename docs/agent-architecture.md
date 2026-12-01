# Agent architecture

*Written when the agents were first built (2026-11). Since then the single-call analyst and mapper of phase 0 were removed (the agents replaced them), and a third agent, the reading scout, was added: see `scout_agent.py` and the development log.*

This document explains how Vaurien Atlas uses agents, and why each part is
built the way it is. It is written for learning: every section names the
design decision, the alternative, and the evidence from real runs.

## The shape of the system

```
process-pdf  (deterministic orchestrator: plain Python, fixed order)
  1. import PDF ─ fingerprint, duplicates          (code)
  2. extract text ─ cached per fingerprint          (code)
  3. ANALYST AGENT ─ tools over the paper's pages   (model + tools, in a loop)
  4. MAPPER AGENT  ─ tools over the topic catalogue (model + tools, in a loop)
  5. stop: proposals wait for human review          (code)

review-list / review-decide  (human decisions)
export-obsidian              (deterministic, one-way view of SQLite)
agent-trace / analysis-stats  (observability)
```

SQLite is the only source of truth. Agents never accept anything; they can
only create *proposals*.

## Workflow or agent?

A **workflow** is a path decided by code. An **agent** is a model that
decides its own next step by calling tools in a loop. Agents cost more and
vary more, so they are used only where the path cannot be known in advance:

| Step | Deterministic? | Why |
|---|---|---|
| Import, fingerprint, extraction, caching | yes | Same input, same output; nothing to explore. |
| Paper analysis | **agent** | Which quotations need checking, and how to fix a rejected one, depends on the paper. |
| Topic mapping | **agent** | Which existing topics to look up and reuse depends on the catalogue. |
| Orchestration of the steps | yes | The order never changes. A model deciding "now run the mapper" adds cost and failure modes for nothing. |
| Acceptance | human | Meaning and specificity need judgment and accountability. |

An *orchestrating* agent becomes useful for open requests ("what connects
these papers, and what should I read next?"), where the steps are not known
beforehand. That is planned together with the literature scout.

## The loop (`agent_loop.py`)

One hand-written loop serves both agents. It is written by hand, rather than
with the SDK's Tool Runner, so that every mechanism is visible:

1. Send system prompt, tools and conversation.
2. Append the assistant message **unchanged**, thinking blocks included:
   the API needs them to continue a turn that used tools.
3. If `stop_reason == "tool_use"`, run every requested tool and return all
   results in one user message, each matched by `tool_use_id`.
4. Stop when the tool set says the task is finished (an accepted submission).

### Guardrails

| Guardrail | What it prevents |
|---|---|
| Turn limit | A confused model looping forever. |
| Cost limit, checked before each turn | Runaway spend. It is an estimate from the previous turn, not a hard guarantee. |
| No tool execution after `max_tokens` or `refusal` | Acting on a cut-off, possibly incomplete tool input. |
| One reminder on `end_turn` without submitting | Models sometimes describe the answer instead of submitting it. |
| Tool errors returned as `is_error` results | A bad call crashes nothing; the model reads the error and corrects itself. |
| `strict: true` tool schemas | Malformed arguments. Handlers still validate, as defence in depth. |
| Controlled error messages (`stream_message`) | Provider messages that might echo request content reaching the terminal or database. |

### Prompt caching

The paper is sent once, in the first user message, with an explicit cache
breakpoint, and a top-level automatic breakpoint caches the growing tail.
Every later turn rereads the paper at about 0.1x the input price. Caching is
a prefix match, so tools, system prompt and paper must stay byte-identical
across turns; the mapper serialises its input with `sort_keys=True` for that
reason. In the real runs, almost all input tokens were cache reads or writes
(for example 10 uncached input tokens out of about 130,000).

## Tool design (`agent_tools.py`, `mapper_agent.py`)

Tools are the agent's only way to act, so they are designed like an API for a
colleague:

- **Descriptions are prompts.** Each says *when* to call the tool.
- **Errors say what to do next.** The single call's typical mistake was a
  correct sentence cited on a neighbouring page. `verify_quote` answers
  `wrong_page` with `found_on_pages: [2]`, and in the first live run the agent
  fixed exactly that sentence before submitting.
- **A "no" is not an error.** A malformed call (page 99) is `is_error`; a
  well-formed check whose answer is negative is a normal result with a
  `status`, because the tool did its job.
- **The finishing tool validates.** `submit_analysis` runs the same
  validation as the single call and refuses until every quotation is found
  on its page. An unverified claim therefore cannot leave the loop as an
  accepted result. `submit_proposals` reports name collisions (with the ID to
  reuse), rejected topics, duplicate links and quotations missing from the
  analysis *before* anything is written.
- **Least privilege.** Tools read; only the code after the loop writes, in
  one transaction, through the existing staging checks.
- **Untrusted text.** Page text is data. Tool descriptions and prompts say so,
  and the Obsidian exporter neutralises any markup in quotations.

## Tracing (`tracing.py`)

Every agent run is a row in `agent_runs` and every turn a row in
`agent_steps`, with stop reason, tokens, duration and tool calls (short
arguments plus an outcome label such as `wrong_page`). Steps are committed as
they happen, so an interrupted run leaves a partial trace. The loop only calls
an `on_step` callback, so it stays testable without a database.

```
.\.venv\Scripts\python -m vaurien_atlas.cli agent-trace --db data\atlas.sqlite3 --run RUN_ID
```

## Fair comparison and evaluation

The agent receives exactly the same bytes as the single call
(`analyst.pages_payload`), is judged by the same validator and returns the
same result shape, so `analysis-stats` could compare
them directly. The mode is part of the cache key, and `--fresh` forces a new
run to measure variability. First measurements (Haiku 5.5, two papers, two to
three runs each):

- The agent completed every run with no pending quotation. The single call
  left the harder paper partial in 2 of 3 runs.
- The agent cost about 1.5-2.5x more per paper (about 1.5-2.6 cents), mostly
  output and thinking tokens around 30-55 quotation checks.
- Identical runs differed by up to about 40% in claim count: one run per
  configuration proves little.
- Source matching is not semantic validation. Whether claims are right still
  needs human review or a dedicated evaluation.

## Testing agents without paying

All agent tests use a scripted model (`tests/scripted_model.py`) that replays
pre-written turns shaped like the SDK's messages. This tests the mechanics:
correction after rejection, limits, refusals and staging. It does not test
judgment. One test sends a real SDK request to an in-memory HTTP transport, to
check the exact request body (tools, `strict`, `cache_control`, no beta header
for Haiku) without network access.

## Next experiments

- Replace the hand-written loop with the SDK Tool Runner and compare code size,
  behaviour and cost.
- Try Managed Agents for a hosted version of the same agents.
- Lower `effort` or batch quotation checks to cut the agent's output tokens.
- Add a semantic evaluation set: does each quotation actually support its claim?
- Literature scout with server-side web search, and an orchestrating research
  assistant that uses the two agents as tools.
