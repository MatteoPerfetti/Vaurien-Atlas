"""Run, record and reuse paper analyses (by the analyst agent) in local SQLite.

Each analysis is cached under a key that hashes every input that can change the
answer: the paper bytes and pages, the model and its settings, the agent's
instructions and tools, the limits. Asking again with the same inputs reuses
the stored result for free; `fresh=True` forces a new paid run (to measure
run-to-run variability) and `retry_partial` reruns a partial one.

Until 2026-12 the project also had a single-call analyst (phase 0). Its
instructions were part of every key, so removing it changed the keys. To
avoid paying again for analyses made before, a miss on the key falls back to
the latest *older* completed run of the same agent version on the same file
and model (`_previous_agent_run`). Runs made since carry `cache_scheme: 2` and
are found only by their exact key, so changing a setting still means a new run.
"""

CACHE_SCHEME = 2

import hashlib
import json
import time
from datetime import datetime, timezone
from uuid import UUID, uuid4

from vaurien_atlas.agents.analyst.analyst import ANALYSIS_POLICY_VERSION, ANALYSIS_SCHEMA, validate_analysis
from vaurien_atlas.core.storage import _require_foreign_keys

# Claude through the Anthropic API is the only route. The provider name stays in the
# cache key and the saved result, so analyses made earlier are still recognised.
PROVIDER = "anthropic-api"


def _previous_agent_run(connection, *, paper_id: UUID, fingerprint: str, model: str, extractor_version: str,
                        instruction_version: str):
    """The latest completed run of this agent version on the same file, model and extraction, if any."""
    for run_id, result_json in connection.execute("""SELECT id, result_json FROM analysis_runs
            WHERE paper_id=? AND fingerprint=? AND model=? AND instruction_version=? AND status='completed'
            ORDER BY started_at DESC, rowid DESC""", (str(paper_id), fingerprint, model, instruction_version)):
        result = json.loads(result_json)
        if result.get("extractor_version") == extractor_version and "cache_scheme" not in result:
            return run_id, result
    return None


def run_analysis(connection, client_factory, *, paper_id: UUID, fingerprint: str, pages: tuple[str, ...],
                 extractor_version: str, model: str, scope: str, extraction_limitations: list[str],
                 max_input_chars: int = 200_000, max_output_tokens: int = 32_000,
                 retry_partial: bool = False, max_turns: int | None = None,
                 max_cost_usd: float | None = None, fresh: bool = False):
    """Return (run_id, result, cached). `client_factory` returns the raw Anthropic client and is
    called only on a cache miss, so a cached answer needs no API key. Every agent turn is traced
    in agent_runs/agent_steps."""
    from vaurien_atlas.agents.analyst import analyst_agent
    from vaurien_atlas.agents.analyst.analyst import drop_reference_list
    from vaurien_atlas.integrations.claude_provider import request_settings
    _require_foreign_keys(connection)
    if connection.in_transaction:
        raise ValueError("analysis requires a connection without pending changes")
    if not isinstance(paper_id, UUID):
        raise ValueError("paper_id must be a UUID")
    # Ensure the source and extraction belong to the paper being analyzed.
    row = connection.execute("SELECT paper_id FROM file_fingerprints WHERE sha256=?", (fingerprint,)).fetchone()
    if not row or row[0] != str(paper_id):
        raise ValueError("fingerprint does not belong to this paper")
    extraction = connection.execute("SELECT pages_json FROM extractions WHERE sha256=? AND extractor_version=?",
                                    (fingerprint, extractor_version)).fetchone()
    if not extraction or tuple(json.loads(extraction[0])) != pages:
        raise ValueError("pages do not match the stored extraction")
    # A paper over the limit loses its final reference list (and says so); others are unchanged.
    pages, omitted = drop_reference_list(pages, max_input_chars)
    if omitted:
        extraction_limitations = extraction_limitations + [
            f"The reference list (pages {omitted[0]}-{omitted[1]}) was left out to fit the input limit."]
    max_turns = max_turns or analyst_agent.DEFAULT_MAX_TURNS
    max_cost_usd = max_cost_usd or analyst_agent.DEFAULT_MAX_COST_USD
    instruction_version = analyst_agent.AGENT_INSTRUCTION_VERSION
    # Hash every input that can affect the analysis to prevent stale cache hits.
    inputs = {"provider": PROVIDER, "paper_id": str(paper_id), "fingerprint": fingerprint, "pages": pages,
              "extractor_version": extractor_version, "model": model, "scope": scope,
              "limitations": extraction_limitations, "schema": ANALYSIS_SCHEMA,
              "analysis_policy_version": ANALYSIS_POLICY_VERSION,
              "max_input_chars": max_input_chars, "max_output_tokens": max_output_tokens,
              # Effort, thinking and fallback settings change the answer, so they belong in the key.
              "provider_settings": request_settings(model),
              "mode": "agent", "agent_instruction_version": instruction_version,
              "agent_instructions": analyst_agent.instructions(),
              "agent_tools_version": analyst_agent.AGENT_TOOLS_VERSION,
              "max_turns": max_turns, "max_cost_usd": max_cost_usd}
    key = hashlib.sha256(json.dumps(inputs, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    if not fresh:
        found = connection.execute("""SELECT id, result_json FROM analysis_runs WHERE cache_key=?
            AND status='completed' ORDER BY rowid DESC LIMIT 1""", (key,)).fetchone()
        found = found or _previous_agent_run(connection, paper_id=paper_id, fingerprint=fingerprint, model=model,
                                             extractor_version=extractor_version,
                                             instruction_version=instruction_version)
        if found:
            result = found[1] if isinstance(found[1], dict) else json.loads(found[1])
            # Revalidate cached quotations against the supplied source pages.
            result["analysis"] = validate_analysis(result["analysis"], pages)
            if not (retry_partial and result.get("analysis_status") == "partial"):
                return UUID(found[0]), result, True
    # Persist the running state before making a potentially long model call.
    run_id = uuid4()
    started = datetime.now(timezone.utc).isoformat()
    with connection:
        connection.execute("""INSERT INTO analysis_runs (id,paper_id,fingerprint,cache_key,model,instruction_version,
            status,started_at) VALUES (?,?,?,?,?,?,?,?)""",
            (str(run_id), str(paper_id), fingerprint, key, model, instruction_version, "running", started))
    begin = time.monotonic()
    tracer = None
    try:
        from vaurien_atlas.agents.tracing import AgentTracer
        tracer = AgentTracer(connection, kind="analyst", model=model, paper_id=str(paper_id),
                             analysis_run_id=str(run_id), instruction_version=instruction_version)
        result, outcome = analyst_agent.analyze_paper_agent(
            client_factory(), model=model, pages=pages, scope=scope, extraction_limitations=extraction_limitations,
            max_input_chars=max_input_chars, max_output_tokens=max_output_tokens, max_turns=max_turns,
            max_cost_usd=max_cost_usd, on_step=tracer.on_step)
        tracer.finish(outcome)
        result["provider"] = PROVIDER
        result["extractor_version"] = extractor_version
        result["cache_scheme"] = CACHE_SCHEME
        encoded = json.dumps(result, ensure_ascii=False)
    except Exception as exc:
        if tracer is not None:
            # An agent that simply never submitted still has a real status and usage to record.
            outcome = getattr(exc, "outcome", None)
            if outcome is not None:
                tracer.finish(outcome)
            else:
                tracer.fail(exc)
        # Record only the error type, avoiding sensitive exception details in SQLite.
        with connection:
            connection.execute("""UPDATE analysis_runs SET status='failed',finished_at=?,duration_seconds=?,
                failure_type=? WHERE id=?""", (datetime.now(timezone.utc).isoformat(), time.monotonic() - begin,
                                               type(exc).__name__, str(run_id)))
        raise
    # A completed result remains a proposal; this does not accept its claims.
    with connection:
        connection.execute("""UPDATE analysis_runs SET status='completed',finished_at=?,duration_seconds=?,
            result_json=? WHERE id=?""", (datetime.now(timezone.utc).isoformat(), time.monotonic() - begin,
                                          encoded, str(run_id)))
    return run_id, result, False
