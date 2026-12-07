"""Merging the ranked lists of several sub-queries: reciprocal rank fusion, then maximal marginal
relevance over the facts' content stems (no vectors needed on the client)."""

from __future__ import annotations

from .garden import Fact
from . import textrules

RRF_K = 60.0
MMR_LAMBDA = 0.7


def rrf(lists: list[list[Fact]], k: float = RRF_K) -> list[tuple[Fact, float]]:
    """Facts of all lists by the sum of ``1 / (k + rank)``, best first, ties by first appearance."""
    score: dict[str, float] = {}
    first: dict[str, tuple[int, Fact]] = {}
    order = 0
    for lst in lists:
        for rank, f in enumerate(lst, start=1):
            score[f.fact_id] = score.get(f.fact_id, 0.0) + 1.0 / (k + rank)
            if f.fact_id not in first:
                first[f.fact_id] = (order, f)
                order += 1
    ids = sorted(score, key=lambda i: (-score[i], first[i][0]))
    return [(first[i][1], score[i]) for i in ids]


def mmr(ranked: list[tuple[Fact, float]], k: int, lam: float = MMR_LAMBDA) -> list[Fact]:
    """Greedy MMR: relevance is the fused score scaled to [0, 1], similarity the Jaccard index of
    content stems between fact texts."""
    if not ranked:
        return []
    top = ranked[0][1] or 1.0
    pool = [(f, s / top, textrules.content_stems(f.text)) for f, s in ranked]
    out: list[tuple[Fact, set]] = []
    while pool and len(out) < k:
        best_i, best_v = 0, -1e9
        for i, (f, rel, st) in enumerate(pool):
            sim = max((textrules.jaccard(st, o[1]) for o in out), default=0.0)
            v = lam * rel - (1 - lam) * sim
            if v > best_v:
                best_i, best_v = i, v
        f, _, st = pool.pop(best_i)
        out.append((f, st))
    return [f for f, _ in out]


def merge(lists: list[list[Fact]], k: int) -> list[Fact]:
    return mmr(rrf(lists), k)
