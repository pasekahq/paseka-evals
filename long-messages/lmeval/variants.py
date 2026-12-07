"""The fast (no LLM) variants of turning a long message into garden queries, and the three ways of
sending the sub-queries: one after another, in parallel to a pool of daemons, or as one batch.

v1 full      the message as the engine passes it today (quote wrapper included), one query
v2 noquote   the message without the quote it replies to, one query
v3 rules     rule chunks (``textrules.rule_chunks``), RRF + MMR
v4 nearest   every candidate chunk embedded in one batch; the ``TOP`` chunks closest to the garden
             (best dense cosine) are kept, RRF + MMR
v5 combo     the first chunk, then the best others by half rule score, half closeness, RRF + MMR
v6 full+rules the whole message (without quote) and the rule chunks in one batch; RRF with the
             whole-text list counted ``FULL_WEIGHT`` times, then MMR

Each run returns the final ranked facts and ``gate``: the best dense cosine among the queries
whose hits were used, which the "garden is empty on this topic" threshold compares.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from . import fusion, textrules
from .garden import Fact, Result

VARIANTS = ("v1_full", "v2_noquote", "v3_rules", "v4_nearest", "v5_combo", "v6_full_rules")
FULL_WEIGHT = 2
MODES = ("seq", "par", "batch")
PER_QUERY_K = 10
FINAL_K = 10


@dataclass
class Run:
    variant: str
    mode: str
    queries: list[str]
    facts: list[Fact]
    gate: float | None
    ms: float
    searches: int
    per_query: list[dict] = field(default_factory=list)


def engine_text(msg: dict) -> str:
    """The text the engine sees: the quote wrapper of the Telegram channel, then the message."""
    if msg.get("quote"):
        return f'[Replying to: "{msg["quote"]}"]\n\n{msg["text"]}'
    return msg["text"]


def send(pool: list, qs: list[str], mode: str, k: int = PER_QUERY_K) -> list[Result]:
    """Results of ``qs`` in order. ``pool`` holds one client per daemon; ``par`` spreads the
    queries over it, the other modes use its first client."""
    if not qs:
        return []
    if mode == "batch":
        return pool[0].search_batch(qs, k)
    if mode == "par" and len(pool) > 1 and len(qs) > 1:
        with ThreadPoolExecutor(max_workers=min(len(pool), len(qs))) as ex:
            futs = [ex.submit(pool[i % len(pool)].search, q, k) for i, q in enumerate(qs)]
            return [f.result() for f in futs]
    return [pool[0].search(q, k) for q in qs]


def _gate(results: list[Result]) -> float | None:
    vals = [r.top_cosine for r in results if r.top_cosine is not None]
    return max(vals) if vals else None


def _norm(vals: list[float]) -> list[float]:
    lo, hi = min(vals), max(vals)
    return [0.5 if hi == lo else (v - lo) / (hi - lo) for v in vals]


def run(msg: dict, variant: str, mode: str, pool: list) -> Run:
    t0 = time.perf_counter()
    if variant in ("v1_full", "v2_noquote"):
        q = engine_text(msg) if variant == "v1_full" else msg["text"]
        res = send(pool, [q], "seq")
        used, qs, n = res, [q], 1
        facts = res[0].facts[:FINAL_K]
    elif variant == "v3_rules":
        chunks = textrules.rule_chunks(msg["text"]) or [textrules.Chunk(msg["text"], msg["text"], 0, 0.0)]
        qs = [c.query for c in chunks]
        used = send(pool, qs, mode)
        n = len(qs)
        facts = fusion.merge([r.facts for r in used], FINAL_K)
    elif variant == "v6_full_rules":
        chunks = textrules.rule_chunks(msg["text"])
        qs = [msg["text"]] + [c.query for c in chunks]
        used = send(pool, qs, mode)
        n = len(qs)
        facts = fusion.mmr(fusion.rrf([used[0].facts] * FULL_WEIGHT + [r.facts for r in used[1:]]), FINAL_K)
    elif variant in ("v4_nearest", "v5_combo"):
        cands = textrules.candidates(msg["text"]) or [textrules.Chunk(msg["text"], msg["text"], 0, 0.0)]
        allq = [c.query for c in cands]
        res = send(pool, allq, mode)
        n = len(allq)
        cos = [r.top_cosine if r.top_cosine is not None else 0.0 for r in res]
        if variant == "v4_nearest":
            order = sorted(range(len(cands)), key=lambda i: (-cos[i], i))
            keep = []
            for i in order:
                if len(keep) >= textrules.TOP:
                    break
                if any(textrules.jaccard(cands[i].stems, cands[j].stems) >= textrules.NEAR_DUPLICATE for j in keep):
                    continue
                keep.append(i)
        else:
            rs, cs = _norm([c.score for c in cands]), _norm(cos)
            mix = {id(c): 0.5 * rs[i] + 0.5 * cs[i] for i, c in enumerate(cands)}
            chosen = textrules.select(cands, key=lambda c: mix[id(c)])
            keep = [cands.index(c) for c in chosen]
        used = [res[i] for i in keep]
        qs = [allq[i] for i in keep]
        facts = fusion.merge([r.facts for r in used], FINAL_K)
    else:
        raise ValueError(variant)
    ms = (time.perf_counter() - t0) * 1000
    per = [{"q": r.query, "ids": [f.fact_id for f in r.facts], "top_cosine": r.top_cosine,
            "timing_us": r.timing_us} for r in used]
    return Run(variant, mode, qs, facts, _gate(used), ms, n, per)
