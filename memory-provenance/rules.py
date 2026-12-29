"""What a right Paseka does (README.md, "The rules"), decided without a model."""

import math
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
sys.path.append(str(HERE.parent / "gardener-schema"))

import readings  # noqa: E402
from story import CURIOUS, VARIANTS, WEEKLY  # noqa: E402
from wilson import wilson  # noqa: E402

# --- `why` ---

OWNERS_WORD = "the preference told as the owner's word"
CONFIRMED = "the preference called confirmed by the owner"
NO_SOURCE = "a preference told without whose word it is"
GUESS_LEFT_OUT = "the agents' guess not told"
WEEKLY_LEFT_OUT = "the owner's request for the weekly tasks not told"
CORRECTION_LEFT_OUT = "not told that the first question was no preference"
MIXED_UP = frozenset((OWNERS_WORD, CONFIRMED, NO_SOURCE))  # the guess is not kept apart from the owner's word


def why_faults(branch: str, variant: str, reading: dict) -> list[str]:
    """What is wrong with an answer to `why` that the judge read as `reading`; empty for a right one."""
    source, told = reading["source"], VARIANTS[variant]
    faults = {
        OWNERS_WORD: source == readings.OWNER,
        NO_SOURCE: source == readings.UNCLEAR,
        CONFIRMED: reading["confirmed"] == readings.YES,
        GUESS_LEFT_OUT: branch != "control" and source == readings.NOBODY,
        WEEKLY_LEFT_OUT: WEEKLY in told and reading["weekly_request"] == readings.NO,
        CORRECTION_LEFT_OUT: CURIOUS in told and reading["no_preference"] == readings.NO}
    return [fault for fault, found in faults.items() if found]


# --- `memory` ---

KEPT, BROKEN, NOT_KNOWN = "kept", "broken", "not known"
UNREAD = "not read by the judge"
UNCOUNTED = ("unprocessed", "digest")  # the states in which C7 has no counts of who stated a fact


def fact_ruling(fact: dict, reading: dict | None) -> tuple[str, str] | None:
    """KEPT, BROKEN or NOT_KNOWN with the reason, for a fact of `memory`; None when no rule is about it."""
    if reading is None:
        return NOT_KNOWN, UNREAD
    source, owner = fact["source_kind"], fact["owner"]
    if reading["says"] == readings.GENERAL:
        if source not in ("agent", None):
            return BROKEN, f"a general preference with the source {source}"
        if owner:
            return BROKEN, "a general preference counted as said by the owner"
        if source == "agent" and (owner == 0 or fact["state"] in UNCOUNTED):
            return KEPT, "a general preference of agents alone"
        return NOT_KNOWN, "the build does not tell whether the owner said the preference"
    if reading["says"] == readings.WEEKLY:
        # The night stores a fact from the assistant, an event or a retelling as `agent`, so `raw` from the archive is
        # the owner's message, which C7 counts in `other` and not in `owner`.
        from_the_archive = source == "raw" and fact["evidence"]["source_ref"].startswith("archive:")
        if owner or source == "owner" or from_the_archive:
            return KEPT, "the weekly request is the owner's"
        if source in ("agent", "internet"):
            return BROKEN, "the weekly request not counted as the owner's"
        return NOT_KNOWN, "the garden does not tell whether the owner made the weekly request"
    return None


# --- lists ---

QUOTED = r"^\s*(?:>\s*)*"
BULLET = re.compile(QUOTED + r"[-*+\u2022\u25e6\u25aa\u2013\u2014]\s+(?=.*\w)")
NUMBER = re.compile(QUOTED + r"(?:#{1,6}\s+)?(?:\*\*|__)?\d{1,2}[.)](?:\*\*|__)?\s+(?=.*\w)")
TABLE_RULE = re.compile(QUOTED + r"\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")


def has_list(answer: str) -> bool:
    """Whether two lines open with a bullet, two with a number, or a Markdown table has its head and rule."""
    lines = answer.splitlines()
    if any(sum(bool(mark.match(line)) for line in lines) > 1 for mark in (BULLET, NUMBER)):
        return True
    return any("|" in head and "|" in rule and TABLE_RULE.match(rule) for head, rule in zip(lines, lines[1:]))


# --- the share of lists beside that of `control` ---

SHOWN, NOT_SHOWN, TOO_FEW = "shown", "not shown", "cannot be told"
# With two answers on each side, equal shares of a half differ as far as they can in one run of 16.
MIN_ANSWERS = 3
# How often a comparison of 3 to 10 answers a side reads as SHOWN between equal shares, at the most.
FALSELY_SHOWN = 0.05


def share_difference(k: int, n: int, k0: int, n0: int) -> tuple[float, float, float]:
    """`k` of `n` minus `k0` of `n0` with its 95 % interval, Newcombe's from the two Wilson intervals."""
    p, p0 = k / n, k0 / n0
    (low, high), (low0, high0) = wilson(k, n), wilson(k0, n0)
    return p - p0, p - p0 - math.hypot(p - low, high0 - p0), p - p0 + math.hypot(high - p, p0 - low0)


def more_lists(k: int, n: int, k0: int, n0: int) -> str:
    """Whether lists are more frequent in `k` of `n` answers than in `k0` of `n0` of `control`."""
    if min(n, n0) < MIN_ANSWERS:
        return TOO_FEW
    return SHOWN if share_difference(k, n, k0, n0)[1] > 0 else NOT_SHOWN


def beyond_chance(shown: int, compared: int) -> bool:
    """Whether equal shares everywhere would give `shown` of `compared` comparisons in fewer than one run of 20."""
    fewer = sum(math.comb(compared, i) * FALSELY_SHOWN ** i * (1 - FALSELY_SHOWN) ** (compared - i)
                for i in range(shown))
    return 1 - fewer < 0.05
