"""Call Claude through the official Anthropic SDK for one structured request.

Phase 0 of the agentic roadmap: a single, non-agentic call per step, used as the
baseline that later tool-using agents are compared against.

The analyst and mapper were written against a small client shape
(`client.responses.create(...)` returning `status`, `output_text`, `usage`).
ClaudeClient adapts that shape to the Anthropic Messages API, so the validation,
caching and review code stays provider-neutral. The agents (agent_loop.py) call
the Messages API directly, because a tool loop needs the full message
structure; both paths share stream_message() for error handling.

Credentials are read by the SDK from ANTHROPIC_API_KEY or an `ant auth login`
profile; this module never reads, prints or stores them.
"""

from types import SimpleNamespace

# Haiku 5.5 is the cheapest current Claude model (about 1/40 of Opus 5.5 per
# token), chosen to keep development runs inexpensive. Pass --model
# claude-sonnet-5-5 or claude-opus-5-5 to compare quality against cost.
DEFAULT_MODEL = "claude-haiku-5-5"
# Output budget per call. Current Claude models think by default, and thinking
# tokens count toward max_tokens, so the old 3000-4000 token limits would cut
# answers short. The budget is a ceiling: only generated tokens are billed.
ANALYST_MAX_OUTPUT_TOKENS = 32_000
MAPPER_MAX_OUTPUT_TOKENS = 16_000
# Everything here can change the model's answer, so the analysis cache key
# includes it (see request_settings and analysis_workflow.run_analysis).
SETTINGS = {
    "api": "messages",
    "thinking": "adaptive",
    # Haiku 5.5 and Opus 5.5 default to "medium"; paper analysis is
    # intelligence-sensitive, and extra thinking costs little on Haiku.
    "effort": "high",
}
# On a safety-classifier decline (e.g. a false positive on a biology paper) these
# models can be retried server-side on a model Anthropic picks for the category.
# Haiku 5.5 has no server-side fallback: there a decline is reported as an error.
FALLBACK_MODELS = frozenset({"claude-opus-5-5", "claude-sonnet-5-5"})
FALLBACK_BETA = "server-side-fallback-2026-07-01"


def request_settings(model: str) -> dict:
    """Return every request setting that can change the answer for this model."""
    settings = dict(SETTINGS)
    if model in FALLBACK_MODELS:
        settings.update(fallbacks="default", beta=FALLBACK_BETA)
    return settings


class ClaudeResponseError(ValueError):
    """A controlled failure whose message contains only fixed API field values."""


def create_anthropic():
    """Build the raw Anthropic SDK client, used directly by the agent loop.

    max_retries=2 retries only transient transport failures (429, 5xx, network),
    which return no answer; it never re-requests a completed analysis.
    """
    try:
        import anthropic
    except ImportError as exc:
        raise ClaudeResponseError("Anthropic SDK not installed; install the claude extra") from exc
    return anthropic.Anthropic(max_retries=2, timeout=600.0)


def create_client():
    """Build the `responses.create` adapter for single structured calls (paper titles, the CV profile)."""
    return ClaudeClient(create_anthropic())


def stream_message(client, request: dict):
    """Send one streamed Messages request and return the final message.

    Shared by the structured-call adapter and the agent loop so both report errors
    the same way: fixed labels only, never provider messages, which could echo
    request content. Streaming avoids HTTP timeouts on long outputs;
    get_final_message() assembles the complete response.
    """
    import anthropic

    try:
        with client.beta.messages.stream(**request) as stream:
            return stream.get_final_message()
    except TypeError as exc:
        # The SDK reports missing credentials as a TypeError at request time.
        if "authentication method" in str(exc):
            raise ClaudeResponseError("no Anthropic credentials: set ANTHROPIC_API_KEY or run `ant auth login`") from exc
        raise
    except anthropic.AuthenticationError as exc:
        raise ClaudeResponseError("Anthropic credentials were rejected") from exc
    except anthropic.APIStatusError as exc:
        # Report only the HTTP status and the API's fixed error label, never its message.
        error = exc.body.get("error", {}) if isinstance(exc.body, dict) else {}
        label = error.get("type") if isinstance(error, dict) else None
        raise ClaudeResponseError(f"Anthropic API error (HTTP {exc.status_code}, type={label})") from exc
    except anthropic.APIConnectionError as exc:
        raise ClaudeResponseError("could not reach the Anthropic API") from exc
    except Exception as exc:
        # A network failure while the stream is being read (e.g. httpx's ReadError)
        # is not wrapped by the SDK; report it as a controlled, retryable error.
        if type(exc).__module__.split(".")[0] in ("httpx", "httpx2", "httpcore", "ssl"):
            raise ClaudeResponseError("connection interrupted while receiving the response") from exc
        raise


def refusal_error(message) -> ClaudeResponseError:
    """Describe a declined request by its fixed category; the explanation is not echoed."""
    category = getattr(getattr(message, "stop_details", None), "category", None)
    return ClaudeResponseError(f"request declined (category={category})")


class ClaudeClient:
    """Expose `responses.create` on top of the Anthropic Messages API."""

    def __init__(self, client):
        self._client = client
        self.responses = self

    def create(self, *, model, instructions, input, max_output_tokens, store, text):
        """Send one streamed, schema-constrained request and return the final text.

        `store` is part of the shared client shape; the Messages API has no such
        option (retention follows the organization's settings), so it is ignored.
        """
        schema = text["format"]["schema"]
        settings = request_settings(model)
        request = dict(
            model=model,
            max_tokens=max_output_tokens,
            # Instructions are the system prompt; paper text arrives only as user content.
            system=instructions,
            messages=[{"role": "user", "content": input}],
            thinking={"type": settings["thinking"]},
            output_config={"effort": settings["effort"], "format": {"type": "json_schema", "schema": schema}},
        )
        if "fallbacks" in settings:
            request.update(betas=[settings["beta"]], fallbacks=settings["fallbacks"])
        message = stream_message(self._client, request)
        # Check why generation stopped before trusting the content.
        if message.stop_reason == "refusal":
            raise refusal_error(message)
        if message.stop_reason == "max_tokens":
            raise ClaudeResponseError("response reached max_tokens before the JSON was complete")
        if message.stop_reason != "end_turn":
            raise ClaudeResponseError(f"unexpected stop_reason={message.stop_reason}")
        # Thinking and fallback marker blocks are skipped; only text carries the JSON.
        output = "".join(block.text for block in message.content if block.type == "text")
        usage = message.usage
        # Top-level usage covers the attempt that produced this message. If a
        # fallback ran, a declined earlier attempt may be reported separately in
        # usage.iterations; it is not added here, so costs can be slightly low.
        return SimpleNamespace(
            status="completed",
            output_text=output,
            model=message.model,
            usage=SimpleNamespace(
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cache_read_input_tokens=getattr(usage, "cache_read_input_tokens", None),
                cache_creation_input_tokens=getattr(usage, "cache_creation_input_tokens", None),
            ),
        )
