"""The profile table: metric groups, input kinds, what each profile expects and fills."""

import re
from dataclasses import dataclass

# The fixed metric groups, in report order.
GROUPS = (
    "e2e_errors",
    "retrieval",
    "preload",
    "gardener",
    "false_premise",
    "zero_violations",
    "speed",
    "tokens",
)

# Input kind -> the metric groups it fills.
KIND_GROUPS = {
    "garden-eval": ("retrieval", "speed"),
    "turn-context-tokens": ("tokens",),
}

# Input kind -> how many files of it one run takes (min, max); None is unbounded.
KIND_COUNT = {
    "garden-eval": (1, None),
    "turn-context-tokens": (1, 1),
}

# Figures a threshold may name, per group: (keys under `datasets.<label>`, keys at the top).
# A pattern is a full-match regular expression.
FIGURES = {
    "e2e_errors": ((), ("total", "not_searched", "not_found", "gardener_lost", "model_ignored")),
    "retrieval": (("n", "mrr", r"recall@[1-9][0-9]*"), ()),
    "preload": ((), ("fact_before_turn_share", "junk_share")),
    "gardener": ((), ("lost_share", "invented_share")),
    "false_premise": ((), ("honest_share",)),
    "zero_violations": ((), ("count",)),
    "speed": (("search_p50_ms", "search_p95_ms"), ("turn_ms",)),
    "tokens": ((), ("per_turn_median", "per_turn_max", "run_cost_usd")),
}


@dataclass(frozen=True)
class Profile:
    name: str
    kinds: tuple[str, ...]
    llm: bool
    null_reason: str

    def fills(self) -> tuple[str, ...]:
        """The groups this profile's input kinds fill, in report order."""
        filled = {g for kind in self.kinds for g in KIND_GROUPS[kind]}
        return tuple(g for g in GROUPS if g in filled)


PROFILES = {
    p.name: p
    for p in (
        Profile("fast", ("garden-eval", "turn-context-tokens"), False, "not produced by profile fast"),
        Profile("long", ("garden-eval", "turn-context-tokens"), False, "not produced by profile long"),
        Profile("cheap", (), True, "profile cheap needs an LLM and has no producer yet"),
        Profile("full", (), True, "profile full needs an LLM and has no producer yet"),
    )
}


def figure_allowed(group: str, key: str, labelled: bool) -> bool:
    """True when `key` is a threshold figure of `group` in the labelled or the top scope."""
    patterns = FIGURES[group][0 if labelled else 1]
    return any(re.fullmatch(p, key) for p in patterns)
