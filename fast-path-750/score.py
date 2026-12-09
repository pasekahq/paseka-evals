#!/usr/bin/env python3
"""Stage 4: variants and metrics from the raw retrieval, the labels and the reranker scores.

    score.py --set LABELLED.jsonl --raw RAW.jsonl [--rr NAME=RR.jsonl ...] [--card-n 5]
             [--deadline 750] [--out M.json] [--ids FILE]

LABELLED: the set with ``kind`` (garden|empty), ``needed``, ``critical``, ``self`` per message.
Metrics follow lmeval.metrics (hit@3, crit@5, need@5, junk on empty topics, silenced). Variants:

  main            the daemon's hybrid order (RRF of FTS and e5), what the engine gets today
  dense           e5 cosine over all current facts (for reference)
  cards           RRF (k=5) of main and the matched people's cards (top ``card-n`` by cosine each)
  cards_first     the best card fact of each matched group first, then main
  rr:NAME@D       main's top D reordered by the cross-encoder NAME, the rest after
  rr:NAME@D+cards RRF of that and the cards
  rr:NAME@D/hw1   the same over the offline fusion with history weight 1 (k=5), /k60 with k=60
Gates for the empty-topic threshold: ``cos`` the daemon's top dense cosine, ``ce:NAME@D`` the best
cross-encoder logit in the top D. Latency: the daemon's wall time plus the reranker's at depth D.
"""
from __future__ import annotations

import argparse
import json
import random


def load(path):
    with open(path, encoding="utf-8") as fh:
        return [json.loads(x) for x in fh if x.strip()]


HIST: set = set()


def rrf(lists, k=5.0, weights=None, hw=1.0):
    """Weighted RRF; ``hw`` multiplies the fused score of history-archive facts (the garden's
    history_weight, ADR-0081)."""
    s = {}
    for j, lst in enumerate(lists):
        w = weights[j] if weights else 1.0
        for i, x in enumerate(lst):
            s[x] = s.get(x, 0.0) + w / (k + i + 1)
    if hw != 1.0:
        s = {x: v * (hw if x in HIST else 1.0) for x, v in s.items()}
    return [x for x, _ in sorted(s.items(), key=lambda kv: (-kv[1], kv[0]))]


def pct(xs, q):
    if not xs:
        return None
    s = sorted(xs)
    return s[min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))]


def mean(xs):
    xs = list(xs)
    return sum(xs) / len(xs) if xs else None


def variants(r, rr, card_n=5, min_strength=1.0, ok=lambda f: True):
    main = [f for f, _ in r["hybrid"] if ok(f)]
    out = {"main": main, "dense": [f for f, _ in r["dense"] if ok(f)]}
    gates = {"cos": r.get("top_cosine")}
    if r.get("lexical") is not None:
        lex = [f for f, _ in r["lexical"] if ok(f)]
        dense = out["dense"]
        out["lex"] = lex
        for k in (5, 60):
            for dw, lw in ((2, 1), (2, 0.5), (1, 0)):
                for hw in (0.1, 0.5, 1.0):
                    out[f"fuse:k{k}_dw{dw}_lw{lw}_hw{hw}"] = rrf([dense[:100], lex[:100]] if lw else [dense[:100]], k, [dw, lw] if lw else [dw], hw)
    cards = []
    firsts = []
    for p in r.get("people", []):
        if p["strength"] < min_strength:
            continue
        c = [f for f in p["card"] if ok(f)]
        cards.append(c[:card_n])
        if c:
            firsts.append(c[0])
    out["cards"] = rrf([main] + cards) if cards else main
    out["cards_first"] = list(dict.fromkeys(firsts + main))
    bases = {"": main}
    if "fuse:k5_dw2_lw1_hw1.0" in out:
        bases["/hw1"] = out["fuse:k5_dw2_lw1_hw1.0"]
        bases["/k60"] = out["fuse:k60_dw2_lw1_hw1.0"]
    for name, rows in rr.items():
        row = rows.get(r["id"])
        if not row:
            continue
        sc = row["scores"]
        for bname, base in bases.items():
            for d in (10, 20, 30, 50):
                top = base[:d]
                scored = [f for f in top if f in sc]
                # scores exist for the unfiltered top D; a few later facts may move up once
                # facts observed after the message are dropped: they keep their place after
                if len(scored) < 0.5 * len(top):
                    continue
                ranked = sorted(scored, key=lambda f: -sc[f]) + [f for f in top if f not in sc] + base[d:]
                out[f"rr:{name}@{d}{bname}"] = ranked
                out[f"rr:{name}@{d}{bname}+cards"] = rrf([ranked] + cards) if cards else ranked
                gates[f"ce:{name}@{d}{bname}"] = max((sc[f] for f in scored), default=None)
    return out, gates


def quality(msgs, ranked, gate=None, tau=None):
    g = [i for i in ranked if msgs[i]["kind"] == "garden" and msgs[i].get("needed")]
    e = [i for i in ranked if msgs[i]["kind"] == "empty"]

    def res(i):
        if tau is not None and gate is not None and gate.get(i) is not None and gate[i] < tau:
            return []
        sf = set(msgs[i].get("self", []))
        return [f for f in ranked[i] if f not in sf]

    o = {"n_garden": len(g), "n_empty": len(e)}
    if g:
        o["hit@3"] = mean(1.0 if set(res(i)[:3]) & set(msgs[i]["needed"]) else 0.0 for i in g)
        o["crit@5"] = mean(len(set(res(i)[:5]) & set(msgs[i]["critical"])) / len(msgs[i]["critical"])
                           for i in g if msgs[i].get("critical"))
        o["need@5"] = mean(len(set(res(i)[:5]) & set(msgs[i]["needed"])) / len(msgs[i]["needed"]) for i in g)
        o["silenced"] = mean(0.0 if res(i) else 1.0 for i in g)
    if e:
        o["junk"] = mean(1.0 if res(i)[:5] else 0.0 for i in e)
    return o


def per_msg_hit(msgs, ranked, k=3):
    return {i: (1 if set([f for f in ranked[i] if f not in set(msgs[i].get("self", []))][:k]) & set(msgs[i]["needed"]) else 0)
            for i in ranked if msgs[i]["kind"] == "garden" and msgs[i].get("needed")}


def sign_test(a, b):
    """Two-sided exact sign test on paired 0/1 outcomes: wins, losses, p."""
    from math import comb
    w = sum(1 for i in a if a[i] > b.get(i, 0))
    l_ = sum(1 for i in a if a[i] < b.get(i, 0))
    n = w + l_
    if n == 0:
        return w, l_, 1.0
    k = min(w, l_)
    p = min(1.0, 2 * sum(comb(n, j) for j in range(k + 1)) / 2 ** n)
    return w, l_, round(p, 4)


def ceiling(msgs, raws, obs=None):
    obs = obs or {}
    o = {}
    raws = [dict(r, hybrid=[x for x in r["hybrid"] if obs.get(x[0], 0) < (msgs[r["id"]].get("at") or float("inf"))],
                 dense=[x for x in r["dense"] if obs.get(x[0], 0) < (msgs[r["id"]].get("at") or float("inf"))]) for r in raws]
    g = [r for r in raws if msgs[r["id"]]["kind"] == "garden" and msgs[r["id"]].get("critical")]
    for d in (3, 5, 10, 20, 30, 50):
        o[f"crit_any_in_main@{d}"] = mean(1.0 if set(f for f, _ in r["hybrid"][:d]) & set(msgs[r["id"]]["critical"]) else 0.0 for r in g)
        o[f"crit_share_in_main@{d}"] = mean(len(set(f for f, _ in r["hybrid"][:d]) & set(msgs[r["id"]]["critical"])) / len(msgs[r["id"]]["critical"]) for r in g)
    o["crit_any_in_dense@50"] = mean(1.0 if set(f for f, _ in r["dense"][:50]) & set(msgs[r["id"]]["critical"]) else 0.0 for r in g)
    o["n"] = len(g)
    return o


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", required=True)
    ap.add_argument("--raw", required=True)
    ap.add_argument("--rr", nargs="*", default=[])
    ap.add_argument("--card-n", type=int, default=5)
    ap.add_argument("--min-strength", type=float, default=1.0)
    ap.add_argument("--deadline", type=float, default=750.0)
    ap.add_argument("--ids")
    ap.add_argument("--taus", default="")
    ap.add_argument("--lex", help="FTS-only lists (lexical.py) for offline fusion weights")
    ap.add_argument("--snap", help="garden snapshot: drop facts observed at or after a message's time")
    ap.add_argument("--out")
    a = ap.parse_args()
    obs = {}
    if a.snap:
        import sqlite3
        db = sqlite3.connect(f"file:{a.snap}?mode=ro", uri=True)
        obs = dict(db.execute("SELECT id, observed_at FROM facts"))
        HIST.update(i for (i,) in db.execute("SELECT id FROM facts WHERE source_ref LIKE 'archive:%'"))
    msgs = {m["id"]: m for m in load(a.set) if m.get("kind") in ("garden", "empty")}
    only = {x.strip() for x in open(a.ids)} if a.ids else None
    raws = [r for r in load(a.raw) if r["id"] in msgs and (only is None or r["id"] in only)]
    if a.lex:
        lexd = {r["id"]: r for r in load(a.lex)}
        for r in raws:
            if r["id"] in lexd:
                r["lexical"] = lexd[r["id"]]["lexical"]
    rr = {}
    for spec in a.rr:
        name, path = spec.split("=", 1)
        rows = {r["id"]: r for r in load(path)}
        if name in rr:  # a second file of the same model: merge scores, keep the first's timing
            for i, r in rows.items():
                if i in rr[name]:
                    rr[name][i] = dict(rr[name][i], scores={**r["scores"], **rr[name][i]["scores"]})
                else:
                    rr[name][i] = r
        else:
            rr[name] = rows
    ranked, gates, lat = {}, {}, {}
    for r in raws:
        t = msgs[r["id"]].get("at") or float("inf")
        vs, gs = variants(r, rr, a.card_n, a.min_strength, ok=lambda f, t=t: obs.get(f, 0) < t)
        for v, lst in vs.items():
            ranked.setdefault(v, {})[r["id"]] = lst
        for gname, x in gs.items():
            gates.setdefault(gname, {})[r["id"]] = x
        for v in vs:
            ms = r["ms"]
            if v.startswith("rr:"):
                name, d = v[3:].split("+")[0].split("/")[0].split("@")
                timing = rr.get(name + "_t", rr[name])
                ms += timing.get(r["id"], {}).get("ms", {}).get(d, 0.0)
            lat.setdefault(v, []).append(ms)
    out = {"ceiling": ceiling(msgs, raws, obs), "variants": {}}
    base = per_msg_hit(msgs, ranked["main"])
    for v in sorted(ranked, key=lambda x: (x != "main", x)):
        if len(ranked[v]) < len(raws):
            continue
        q = quality(msgs, ranked[v])
        ms = lat[v]
        q.update({"p50_ms": pct(ms, 0.5), "p95_ms": pct(ms, 0.95),
                  "within_deadline": mean(1.0 if x <= a.deadline else 0.0 for x in ms)})
        q["vs_main_hit@3_W/L/p"] = sign_test(per_msg_hit(msgs, ranked[v]), base)
        out["variants"][v] = q
    # thresholds: for each gate, the sweep over its observed values
    out["gates"] = {}
    for gname, gv in gates.items():
        v = "main" if gname == "cos" else "rr:" + gname[3:]
        if v not in ranked:
            continue
        vals = sorted({round(x, 3) for x in gv.values() if x is not None})
        if a.taus and gname == "cos":
            vals = [float(t) for t in a.taus.split(",")]
        sweep = []
        for tau in vals[:: max(1, len(vals) // 60)]:
            q = quality(msgs, ranked[v], gv, tau)
            sweep.append({"tau": tau, "hit@3": q.get("hit@3"), "crit@5": q.get("crit@5"),
                          "junk": q.get("junk"), "silenced": q.get("silenced")})
        out["gates"][gname] = sweep
    if a.out:
        json.dump(out, open(a.out, "w"), indent=1)
    print(json.dumps({"ceiling": out["ceiling"]}, indent=1))
    print("| variant | n | hit@3 | crit@5 | need@5 | junk | p50 | p95 | <=dl | vs main W/L p |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    f = lambda x: "-" if x is None else (f"{x:.2f}" if isinstance(x, float) and x <= 1.5 else f"{x:.0f}")  # noqa: E731
    for v, q in out["variants"].items():
        print(f"| {v} | {q['n_garden']}+{q['n_empty']} | {f(q.get('hit@3'))} | {f(q.get('crit@5'))} | {f(q.get('need@5'))} | "
              f"{f(q.get('junk'))} | {f(q['p50_ms'])} | {f(q['p95_ms'])} | {f(q['within_deadline'])} | {q['vs_main_hit@3_W/L/p']} |")


if __name__ == "__main__":
    random.seed(0)
    main()
