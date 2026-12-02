"""Estimated cost of Claude API calls, from token counts and list prices.

Every paid step (agents, titles, profile, reading plan) records its cost with
`estimate_cost`, and the monthly ceiling adds these estimates up. They are
estimates from list prices, not invoices.
"""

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
