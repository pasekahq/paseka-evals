"""What model calls would cost at the API list prices."""

from collections import defaultdict

SOURCE = "https://platform.claude.com/docs/en/about-claude/pricing"
TOKENS = ("input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens")
# USD per million tokens, in the order of TOKENS. A cache write has the price of the one-hour cache, which paseka's
# engine asks for by default.
PRICES = {
    "claude-fable-5-2": (8.0, 0.20, 16.0, 40.0),
    "claude-opus-5-6": (4.0, 0.20, 8.0, 20.0),
    "claude-opus-5-5": (4.0, 0.20, 8.0, 20.0),
    "claude-sonnet-5-6": (2.0, 0.10, 4.0, 10.0),
    "claude-sonnet-5-5": (2.0, 0.10, 4.0, 10.0),
    "claude-haiku-4-5": (1.0, 0.10, 2.0, 5.0),
}


def cost(calls: list[tuple[str, dict | None]]) -> dict:
    """The tokens and the USD of `calls`, each a model and its counts by TOKENS. `usd` is null for a model without a
    price, and for the whole when it has such a model. A call that reports no tokens is only counted."""
    models, uncounted = defaultdict(lambda: dict.fromkeys(TOKENS, 0)), 0
    for model, usage in calls:
        if usage is None or usage["output_tokens"] is None:
            uncounted += 1
            continue
        for kind in TOKENS:
            models[model][kind] += usage[kind]
    by_model = {}
    for model, tokens in sorted(models.items()):
        price = PRICES.get(model)
        by_model[model] = {**tokens, "usd": price and round(sum(
            tokens[kind] * usd for kind, usd in zip(TOKENS, price)) / 1e6, 4)}
    unpriced = [model for model in by_model if model not in PRICES]
    return {"by_model": by_model, "calls": len(calls), "calls_without_tokens": uncounted,
            "models_without_price": unpriced,
            **{kind: sum(m[kind] for m in by_model.values()) for kind in TOKENS},
            "usd": None if unpriced else round(sum(m["usd"] for m in by_model.values()), 4)}
