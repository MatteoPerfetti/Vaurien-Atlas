"""Run, record and reuse proposed analyses in local SQLite."""

import hashlib
import json
import time
from datetime import datetime, timezone
from importlib.resources import files
from uuid import UUID, uuid4

from vaurien_atlas.analyst import ANALYSIS_POLICY_VERSION, ANALYSIS_SCHEMA, INSTRUCTION_VERSION, REPAIR_SCHEMA, REPAIR_VERSION, analyze_paper, validate_analysis
from vaurien_atlas.storage import _require_foreign_keys

# Claude through the Anthropic API is the only route. The provider name stays in the
# cache key and the saved result, so analyses made earlier are still recognised.
PROVIDER = "anthropic-api"


MODES = ("single", "agent")


def run_analysis(connection, client_factory, *, paper_id: UUID, fingerprint: str, pages: tuple[str, ...],
                 extractor_version: str, model: str, scope: str, extraction_limitations: list[str],
                 max_input_chars: int = 200_000, max_output_tokens: int = 4000,
                 retry_partial: bool = False, mode: str = "single", max_turns: int | None = None,
                 max_cost_usd: float | None = None, fresh: bool = False):
    """Return (run_id, result, cached); client_factory is only called on cache miss.

    mode="single" is the phase 0 call (client_factory returns a `responses.create`
    client). mode="agent" runs the analyst agent (client_factory returns the raw
    Anthropic client) and traces every turn in agent_runs/agent_steps.
    fresh=True ignores the cache and always makes a new (paid) run, e.g. to
    measure how much results vary between runs on the same input.
    """
    if mode not in MODES:
        raise ValueError("unknown analysis mode")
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
    from vaurien_atlas.analyst import drop_reference_list
    pages, omitted = drop_reference_list(pages, max_input_chars)
    if omitted:
        extraction_limitations = extraction_limitations + [
            f"The reference list (pages {omitted[0]}-{omitted[1]}) was left out to fit the input limit."]
    # Hash every input that can affect the analysis to prevent stale cache hits.
    instructions = files("vaurien_atlas").joinpath(f"instructions/{INSTRUCTION_VERSION}.txt").read_text(encoding="utf-8")
    repair_instructions = files("vaurien_atlas").joinpath(f"instructions/{REPAIR_VERSION}.txt").read_text(encoding="utf-8")
    inputs = {"provider": PROVIDER, "paper_id": str(paper_id), "fingerprint": fingerprint, "pages": pages,
              "extractor_version": extractor_version, "model": model, "scope": scope,
              "limitations": extraction_limitations, "instruction_version": INSTRUCTION_VERSION,
              "instructions": instructions, "schema": ANALYSIS_SCHEMA,
              "repair_version": REPAIR_VERSION, "repair_instructions": repair_instructions, "repair_schema": REPAIR_SCHEMA,
              "analysis_policy_version": ANALYSIS_POLICY_VERSION,
              "max_input_chars": max_input_chars, "max_output_tokens": max_output_tokens}
    # Effort, thinking and fallback settings change the answer, so they belong in the key.
    from vaurien_atlas.claude_provider import request_settings
    inputs["provider_settings"] = request_settings(model)
    if mode == "agent":
        # Added only for agent runs so existing single-call cache keys stay valid.
        from vaurien_atlas import analyst_agent
        max_turns = max_turns or analyst_agent.DEFAULT_MAX_TURNS
        max_cost_usd = max_cost_usd or analyst_agent.DEFAULT_MAX_COST_USD
        inputs.update(mode="agent", agent_instruction_version=analyst_agent.AGENT_INSTRUCTION_VERSION,
                      agent_instructions=analyst_agent.instructions(),
                      agent_tools_version=analyst_agent.AGENT_TOOLS_VERSION,
                      max_turns=max_turns, max_cost_usd=max_cost_usd)
    key = hashlib.sha256(json.dumps(inputs, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    row = connection.execute("SELECT id, result_json FROM analysis_runs WHERE cache_key=? AND status='completed' ORDER BY rowid DESC LIMIT 1", (key,)).fetchone()
    if row and not fresh:
        # Revalidate cached quotations against the supplied source pages.
        result = json.loads(row[1])
        result["analysis"] = validate_analysis(result["analysis"], pages)
        if not (retry_partial and result.get("analysis_status") == "partial"):
            return UUID(row[0]), result, True
    # Persist the running state before making a potentially long model call.
    run_id = uuid4()
    started = datetime.now(timezone.utc).isoformat()
    instruction_version = inputs.get("agent_instruction_version", INSTRUCTION_VERSION)
    with connection:
        connection.execute("INSERT INTO analysis_runs (id,paper_id,fingerprint,cache_key,model,instruction_version,status,started_at) VALUES (?,?,?,?,?,?,?,?)",
                           (str(run_id), str(paper_id), fingerprint, key, model, instruction_version, "running", started))
    begin = time.monotonic()
    tracer = None
    try:
        if mode == "agent":
            from vaurien_atlas.analyst_agent import analyze_paper_agent
            from vaurien_atlas.tracing import AgentTracer
            tracer = AgentTracer(connection, kind="analyst", model=model, paper_id=str(paper_id),
                                 analysis_run_id=str(run_id), instruction_version=instruction_version)
            result, outcome = analyze_paper_agent(client_factory(), model=model, pages=pages, scope=scope,
                extraction_limitations=extraction_limitations, max_input_chars=max_input_chars,
                max_output_tokens=max_output_tokens, max_turns=max_turns, max_cost_usd=max_cost_usd,
                on_step=tracer.on_step)
            tracer.finish(outcome)
        else:
            result = analyze_paper(client_factory(), model=model, pages=pages, scope=scope,
                                   extraction_limitations=extraction_limitations, max_input_chars=max_input_chars,
                                   max_output_tokens=max_output_tokens)
        result["provider"] = PROVIDER
        result["extractor_version"] = extractor_version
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
            connection.execute("UPDATE analysis_runs SET status='failed',finished_at=?,duration_seconds=?,failure_type=? WHERE id=?",
                               (datetime.now(timezone.utc).isoformat(), time.monotonic()-begin, type(exc).__name__, str(run_id)))
        raise
    # A completed result remains a proposal; this does not accept its claims.
    with connection:
        connection.execute("UPDATE analysis_runs SET status='completed',finished_at=?,duration_seconds=?,result_json=? WHERE id=?",
                           (datetime.now(timezone.utc).isoformat(), time.monotonic()-begin, encoded, str(run_id)))
    return run_id, result, False
