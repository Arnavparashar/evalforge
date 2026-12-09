"""USD prices per 1M tokens, used to put a cost on each LLM span.

Defaults are Groq's on-demand rates as last reported (Dec 2026) and could not be verified on
groq.com, which doesn't show a price table to non-browser clients. Override with
SAMPLE_APP_PRICES='{"model": [input_per_1m, output_per_1m], ...}'. A model with no known price
gets cost None (unknown) rather than a guess.
"""

import json
import os

_DEFAULT_PRICES: dict[str, tuple[float, float]] = {
    "openai/gpt-oss-20b": (0.17, 0.36),
}


def prices() -> dict[str, tuple[float, float]]:
    table = dict(_DEFAULT_PRICES)
    override = os.environ.get("SAMPLE_APP_PRICES")
    if override:
        table.update({k: (float(v[0]), float(v[1])) for k, v in json.loads(override).items()})
    return table


def cost_usd(model: str, prompt_tokens: int | None, completion_tokens: int | None) -> float | None:
    price = prices().get(model)
    if price is None or prompt_tokens is None or completion_tokens is None:
        return None
    return (prompt_tokens * price[0] + completion_tokens * price[1]) / 1_000_000
