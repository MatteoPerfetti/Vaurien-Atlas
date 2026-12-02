"""A hand-written tool-use loop on the Messages API, shared by every agent.

This is the core of an agent: the model proposes tool calls, our code executes
them and returns the results, and the cycle repeats until the model finishes.
It is written by hand, instead of using the SDK's Tool Runner, so every step
is visible to a learner. A later experiment can compare it with the runner.

One turn:
1. Send the conversation so far, with the tool definitions.
2. Append the assistant message to the conversation *unchanged*, including
   thinking blocks: the API needs them to continue a turn that used tools.
3. If the model stopped to use tools (`stop_reason == "tool_use"`), run every
   requested tool and send all results back in one user message, each matched
   to its request by `tool_use_id`.
4. Stop when the tool set reports that the task is finished (for the analyst,
   an accepted `submit_analysis`), or when a limit is reached.

Guardrails, each a lesson about running agents safely:
- Turn limit: a confused model cannot loop forever.
- Cost limit: usage is counted after every turn; the loop stops before a new
  turn would probably exceed the budget. This is an estimate based on the
  previous turn, not a guarantee.
- `max_tokens` and `refusal` stop the run *without* executing that turn's tool
  calls, because a cut-off tool input may be incomplete.
- If the model ends its turn without finishing, it gets one reminder; a second
  time the run ends with status `no_submission`.
- Tool failures never crash the loop: they return to the model as
  `is_error` results so it can correct itself.

Prompt caching: the paper is sent once, in the first user message, with a
cache breakpoint. Each later turn resends it, but reads it from the cache at
about a tenth of the price. A top-level automatic breakpoint also caches the
growing conversation tail. Caching is a prefix match, so the system prompt,
tool list and paper must stay byte-identical across turns.

The loop knows nothing about papers: it receives a tool set object with
`definitions()`, `run(name, input)`, `finished` and `reminder`. The analyst and
mapper agents differ only in their tools and prompts.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from vaurien_atlas.integrations.claude_provider import refusal_error, request_settings, stream_message
from vaurien_atlas.integrations.pricing import estimate_cost

USAGE_FIELDS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
MAX_ARGUMENT_CHARS = 200


class ToolSet(Protocol):
    """What the loop needs from an agent's tools."""

    reminder: str

    @property
    def finished(self) -> bool: ...

    def definitions(self) -> list[dict[str, Any]]: ...

    def run(self, name: str, tool_input: Any) -> Any: ...


@dataclass
class ToolCall:
    """One executed tool call, summarised for tracing (no full page text)."""

    name: str
    arguments: dict[str, Any]
    is_error: bool
    status: str | None


@dataclass
class Step:
    """One model turn: why it stopped, what it cost and which tools it called."""

    index: int
    stop_reason: str | None
    usage: dict[str, int | None]
    duration_seconds: float
    tool_calls: list[ToolCall] = field(default_factory=list)


@dataclass
class AgentOutcome:
    """The result of one agent run. `status` is "finished" only on success."""

    status: str
    turns: int
    usage: dict[str, int]
    cost_usd: float | None
    served_model: str | None
    steps: list[Step]
    error: str | None = None

    def tool_counts(self) -> dict[str, int]:
        """How many times each tool was called, for metrics and tracing."""
        counts: dict[str, int] = {}
        for step in self.steps:
            for call in step.tool_calls:
                counts[call.name] = counts.get(call.name, 0) + 1
        return counts


def summarize_arguments(tool_input: Any) -> dict[str, Any]:
    """Keep short scalar arguments (page, query, quote) and describe large ones.

    Traces stay small and never duplicate whole analyses or page text.
    """
    if not isinstance(tool_input, dict):
        return {"_input": type(tool_input).__name__}
    summary: dict[str, Any] = {}
    for key, value in tool_input.items():
        if isinstance(value, (int, float, bool)) or value is None:
            summary[key] = value
        elif isinstance(value, str):
            summary[key] = value if len(value) <= MAX_ARGUMENT_CHARS else value[:MAX_ARGUMENT_CHARS] + "..."
        elif isinstance(value, (list, dict)):
            summary[key] = f"<{type(value).__name__} of {len(value)}>"
        else:
            summary[key] = f"<{type(value).__name__}>"
    return summary


def _result_status(content: Any) -> str | None:
    """Read a tool result's outcome label (e.g. "verified", "accepted") if present."""
    if not isinstance(content, dict):
        return None
    if isinstance(content.get("status"), str):
        return content["status"]
    if content.get("accepted") is True:
        return "accepted"
    if content.get("accepted") is False:
        return "rejected"
    return "error" if "error" in content else None


def _usage(message: Any) -> dict[str, int | None]:
    usage = getattr(message, "usage", None)
    return {name: getattr(usage, name, None) for name in USAGE_FIELDS}


def run_agent(client: Any, *, model: str, system: str, user_content: str, tools: ToolSet,
              max_turns: int = 12, max_cost_usd: float = 0.10, max_tokens: int = 32_000,
              on_step: Callable[[Step], None] | None = None) -> AgentOutcome:
    """Run one agent to completion or to a limit; never raises for model behaviour.

    `client` is the raw Anthropic SDK client (claude_provider.create_anthropic()).
    API and transport failures raise ClaudeResponseError (see claude_provider.stream_message).
    `on_step` receives each finished turn, e.g. to write a trace to SQLite.
    """
    if max_turns <= 0 or max_cost_usd <= 0 or max_tokens <= 0:
        raise ValueError("limits must be positive")
    settings = request_settings(model)
    definitions = tools.definitions()
    # The paper (user_content) carries an explicit breakpoint, so the expensive
    # shared prefix (tools + system + paper) is cached from the first turn.
    messages: list[dict[str, Any]] = [{"role": "user", "content": [
        {"type": "text", "text": user_content, "cache_control": {"type": "ephemeral"}}]}]
    totals = {name: 0 for name in USAGE_FIELDS}
    steps: list[Step] = []
    served_model = None
    reminded = False
    last_turn_cost = 0.0

    def outcome(status: str, error: str | None = None) -> AgentOutcome:
        return AgentOutcome(status=status, turns=len(steps), usage=dict(totals),
                            cost_usd=estimate_cost(served_model or model, totals),
                            served_model=served_model, steps=steps, error=error)

    for index in range(1, max_turns + 1):
        spent = estimate_cost(model, totals) or 0.0
        # Budget check before paying for another turn, using the last turn as the estimate.
        if spent + last_turn_cost > max_cost_usd:
            return outcome("budget_exceeded")
        request = dict(model=model, max_tokens=max_tokens, system=system, messages=messages,
                       tools=definitions, thinking={"type": settings["thinking"]},
                       output_config={"effort": settings["effort"]},
                       # Automatic breakpoint: caches the conversation tail as it grows.
                       cache_control={"type": "ephemeral"})
        if "fallbacks" in settings:
            request.update(betas=[settings["beta"]], fallbacks=settings["fallbacks"])
        started = time.monotonic()
        message = stream_message(client, request)
        served_model = getattr(message, "model", None) or served_model
        usage = _usage(message)
        for name in USAGE_FIELDS:
            totals[name] += usage[name] or 0
        last_turn_cost = (estimate_cost(model, {k: v or 0 for k, v in usage.items()}) or 0.0)
        step = Step(index=index, stop_reason=message.stop_reason, usage=usage,
                    duration_seconds=round(time.monotonic() - started, 2))
        steps.append(step)
        # The assistant turn goes back verbatim: thinking blocks must not be edited or dropped.
        messages.append({"role": "assistant", "content": message.content})

        if message.stop_reason in ("max_tokens", "refusal"):
            # A truncated or declined turn may hold incomplete tool input: run nothing.
            if on_step:
                on_step(step)
            error = ("turn reached max_tokens" if message.stop_reason == "max_tokens"
                     else str(refusal_error(message)))
            return outcome(message.stop_reason, error)

        if message.stop_reason == "tool_use":
            results = []
            for block in message.content:
                if getattr(block, "type", None) != "tool_use":
                    continue
                result = tools.run(block.name, block.input)
                step.tool_calls.append(ToolCall(block.name, summarize_arguments(block.input),
                                                result.is_error, _result_status(result.content)))
                results.append({"type": "tool_result", "tool_use_id": block.id,
                                "content": result.to_text(), "is_error": result.is_error})
            if on_step:
                on_step(step)
            if tools.finished:
                # The final tool results are not sent back: the task is complete.
                return outcome("finished")
            messages.append({"role": "user", "content": results})
            continue

        if on_step:
            on_step(step)
        if message.stop_reason == "end_turn":
            if tools.finished:
                return outcome("finished")
            if reminded:
                return outcome("no_submission")
            # One reminder: models sometimes describe the answer instead of submitting it.
            reminded = True
            messages.append({"role": "user", "content": tools.reminder})
            continue
        # pause_turn only occurs with server-side tools, which these agents do not use.
        return outcome("unexpected_stop", f"stop_reason={message.stop_reason}")

    return outcome("max_turns")
