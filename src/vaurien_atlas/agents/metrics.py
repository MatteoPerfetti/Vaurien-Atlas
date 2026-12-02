"""Summarize recorded analysis runs so model configurations can be compared.

Phase 0 of the agentic roadmap measures the single-call baseline: how many
claims and quotations survive source validation, how many tokens and seconds a
run takes, and an estimated cost. Later agent versions are judged against these
numbers. Uses only local SQLite and never calls a model.

Limitations: source matching is not semantic review, so a high match rate does
not prove the analysis is correct. Costs are estimates from list prices.
"""

import json
import sqlite3

from vaurien_atlas.agents.analyst.analyst import SECTIONS, AnalysisValidationError, prepare_evidence_review

# USD per million tokens, Anthropic list prices as of 2026-11. Verify on the
# pricing page before relying on them. Models without an entry get no estimate.
# Haiku 5.5 costs 5x more for prompts over 100K tokens; the analyst's input
# bound (200,000 characters, roughly 50-70K tokens) keeps requests below that.
PRICES_USD_PER_MTOK = {
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50},
    "claude-sonnet-5-5": {"input": 2.0, "output": 10.0},
    "claude-opus-5-5": {"input": 4.0, "output": 20.0},
}


# Prompt caching multipliers on the base input price: reads cost about 0.1x and
# 5-minute cache writes 1.25x. `input_tokens` already excludes both, so the total
# prompt size is input + cache read + cache write.
CACHE_READ_MULTIPLIER = 0.1
CACHE_WRITE_MULTIPLIER = 1.25


def estimate_cost(model: str | None, usage: dict | None) -> float | None:
    """Estimate one run's cost; unknown prices or token counts stay None.

    Cache fields are optional because older single-call runs (phase 0) did not use the cache.
    """
    price = PRICES_USD_PER_MTOK.get(model or "")
    if not price or not usage or usage.get("input_tokens") is None or usage.get("output_tokens") is None:
        return None
    cache_read = usage.get("cache_read_input_tokens") or 0
    cache_write = usage.get("cache_creation_input_tokens") or 0
    prompt = (usage["input_tokens"] + cache_read * CACHE_READ_MULTIPLIER
              + cache_write * CACHE_WRITE_MULTIPLIER) * price["input"]
    return (prompt + usage["output_tokens"] * price["output"]) / 1_000_000


def _round(value: float | None) -> float | None:
    """Keep estimates readable; Haiku runs cost fractions of a cent, so keep six decimals."""
    return round(value, 6) if value is not None else None


def _pages(connection: sqlite3.Connection, fingerprint: str, extractor_version: str | None) -> tuple | None:
    """Find the extraction a run used; older runs did not record its version."""
    if extractor_version:
        rows = connection.execute("SELECT pages_json FROM extractions WHERE sha256=? AND extractor_version=?",
                                  (fingerprint, extractor_version)).fetchall()
    else:
        rows = connection.execute("SELECT pages_json FROM extractions WHERE sha256=?", (fingerprint,)).fetchall()
    # With several candidate extractions the right one cannot be chosen safely.
    return tuple(json.loads(rows[0][0])) if len(rows) == 1 else None


def summarize_runs(connection: sqlite3.Connection) -> list[dict]:
    """Return one comparable record per analysis run, oldest first."""
    summaries = []
    for run_id, fingerprint, model, status, started, duration, failure, result_json in connection.execute(
            """SELECT id, fingerprint, model, status, started_at, duration_seconds, failure_type, result_json
               FROM analysis_runs ORDER BY started_at, rowid"""):
        entry = {"run": run_id, "status": status, "model": model, "started_at": started,
                 "duration_seconds": round(duration, 1) if duration is not None else None, "failure_type": failure}
        if result_json:
            result = json.loads(result_json)
            pages = _pages(connection, fingerprint, result.get("extractor_version"))
            # Re-check stored quotations with the current matcher, as the review
            # commands do; a matcher improvement then shows up without a model call.
            rechecked = False
            if pages is not None:
                try:
                    result = prepare_evidence_review(result, pages)
                    rechecked = True
                except AnalysisValidationError:
                    pass
            analysis = result["analysis"]
            unverified = result.get("unverified_claims", [])
            usage = result.get("usage")
            agent = result.get("agent") or {}
            entry.update({
                "mode": result.get("mode", "single"),
                "agent_status": agent.get("status"),
                "agent_turns": agent.get("turns"),
                "provider": result.get("provider"),
                "served_model": result.get("served_model"),
                "analysis_status": result.get("analysis_status"),
                "rechecked_with_current_matcher": rechecked,
                # A claim with both matched and pending quotations is counted in both columns.
                "claims_with_matched_quotes": sum(len(analysis[name]) for name in SECTIONS),
                "matched_quotes": sum(len(claim["evidence"]) for name in SECTIONS for claim in analysis[name]),
                "claims_with_pending_quotes": len(unverified),
                "pending_quotes": sum(len(item["pending_evidence"]) if "pending_evidence" in item
                                      else len(item["claim"]["evidence"]) for item in unverified),
                "input_tokens": (usage or {}).get("input_tokens"),
                "output_tokens": (usage or {}).get("output_tokens"),
                "cache_read_input_tokens": (usage or {}).get("cache_read_input_tokens"),
                "cache_creation_input_tokens": (usage or {}).get("cache_creation_input_tokens"),
                "estimated_cost_usd": _round(estimate_cost(result.get("served_model") or model, usage)),
            })
        summaries.append(entry)
    return summaries
