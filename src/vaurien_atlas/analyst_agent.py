"""The analyst agent: the phase 0 analysis task, done with tools in a loop.

Compared with the single call (analyst.analyze_paper), the model can check its
own quotations (`verify_quote`), look passages up (`search_text`) and is told
exactly what is wrong when a submission is rejected. It must keep going until
`submit_analysis` accepts, or a turn or cost limit stops it.

To keep the comparison with the baseline fair:
- the paper is sent with exactly the same bytes (analyst.pages_payload);
- submissions are validated by the same function (analyst.validate_analysis);
- the result has the same shape as analyze_paper's, so storage, analysis-stats,
  the mapper and the evidence review commands work unchanged.

If the agent stops without an accepted submission but did submit something
well-formed, its source-matched claims are kept as a `partial` draft and the
rest goes to `unverified_claims`, exactly like a failed repair in phase 0.
Nothing is ever accepted on the user's behalf: the result remains a proposal.
"""

from __future__ import annotations

from importlib.resources import files
from typing import Any, Callable

from .agent_loop import AgentOutcome, Step, run_agent
from .agent_tools import PaperTools
from .analyst import (AnalysisValidationError, check_analysis_inputs, pages_payload, prepare_evidence_review,
                      separate_unverified, validate_analysis)

AGENT_INSTRUCTION_VERSION = "analyst_agent_v1"
# Version of the tool set's behaviour and descriptions; part of the cache key.
AGENT_TOOLS_VERSION = "paper_tools_v1"
# Defaults chosen from the phase 0 baseline: a single call costs about $0.01,
# so $0.10 leaves room for several verification turns without runaway spend.
DEFAULT_MAX_TURNS = 12
DEFAULT_MAX_COST_USD = 0.10


class AgentRunError(AnalysisValidationError):
    """The agent ended without any usable submission; the message is a fixed label.

    `outcome` keeps the run's status, turns and usage, so the trace still records
    what the failed run did and cost.
    """

    def __init__(self, message: str, outcome: AgentOutcome | None = None):
        super().__init__(message)
        self.outcome = outcome


def instructions() -> str:
    return files("vaurien_atlas").joinpath(f"instructions/{AGENT_INSTRUCTION_VERSION}.txt").read_text(encoding="utf-8")


def analyze_paper_agent(client: Any, *, model: str, pages: tuple[str, ...], scope: str,
                        extraction_limitations: list[str], max_input_chars: int = 200_000,
                        max_output_tokens: int = 32_000, max_turns: int = DEFAULT_MAX_TURNS,
                        max_cost_usd: float = DEFAULT_MAX_COST_USD,
                        on_step: Callable[[Step], None] | None = None) -> tuple[dict[str, Any], AgentOutcome]:
    """Run the analyst agent and return (result, outcome).

    `client` is the raw Anthropic SDK client. Raises AgentRunError if nothing
    usable was submitted, and ClaudeResponseError for API failures.
    """
    check_analysis_inputs(model=model, pages=pages, scope=scope, extraction_limitations=extraction_limitations,
                          max_input_chars=max_input_chars, max_output_tokens=max_output_tokens)
    tools = PaperTools(pages)
    outcome = run_agent(client, model=model, system=instructions(),
                        user_content=pages_payload(scope, extraction_limitations, pages), tools=tools,
                        max_turns=max_turns, max_cost_usd=max_cost_usd, max_tokens=max_output_tokens,
                        on_step=on_step)
    unverified_claims: list = []
    if tools.accepted is not None:
        analysis = tools.accepted
    elif tools.last_rejected is not None:
        # Keep what verified from the last attempt; the rest waits for human review.
        issues: list = []
        draft = validate_analysis(tools.last_rejected, pages, _missing=issues)
        analysis, unverified_claims = separate_unverified(draft, issues, pages)
    else:
        raise AgentRunError(f"agent ended without a usable submission (status={outcome.status})", outcome)
    result = {
        "analysis": analysis,
        "analysis_status": "partial" if unverified_claims else "complete",
        "unverified_claims": unverified_claims,
        "scope": scope,
        "input_extraction_limitations": list(extraction_limitations),
        "model": model,
        "served_model": outcome.served_model,
        "instruction_version": AGENT_INSTRUCTION_VERSION,
        "mode": "agent",
        "usage": dict(outcome.usage),
        "agent": {"status": outcome.status, "turns": outcome.turns, "tool_calls": outcome.tool_counts(),
                  "submissions": tools.submissions, "rejected_submissions": tools.rejected_submissions,
                  "cost_usd": outcome.cost_usd, "error": outcome.error},
    }
    return (prepare_evidence_review(result, pages) if unverified_claims else result), outcome
