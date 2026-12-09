#!/usr/bin/env python3
"""Step 2: components added one at a time on the full set, with quality and latency per rung.

    ladder.py --set FULL.lab.jsonl --raw FULL.raw.jsonl --lex FULL.lex.jsonl --snap garden.sqlite3
              --rr mini=RR.jsonl [mini=RR2.jsonl] --rr-t RR_TIMING.jsonl --qcap Q.jsonl
              --alias-ms 13 --tau 0.86 [--rr-depth 10] [--deadline 750] [--out L.json]

Rungs: main (today) -> +cards -> history weight 1 (offline fusion, k=5 as the daemon, and k=60)
-> +reranker over the fused top D -> +empty-topic threshold on the daemon's top cosine.

Latency per rung, per message:
  measured   the daemon's wall time (search_x) + the alias step's p95 (cards) + the reranker's wall
             time at depth D (``--rr-t``: ONNX Runtime, 3 threads; not our engine)
  cap        the measured time with the dense query cut to the first ``--cap`` characters (embed
             time scaled by the helper's measured ratio for that cap, ``--qcap``); an estimate
  par+cap    the cap, and the embedder and FTS run in parallel instead of one after the other; an
             estimate, not a measurement (the two would share the 3 cores)
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import score as S  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", required=True)
    ap.add_argument("--raw", required=True)
    ap.add_argument("--lex", required=True)
    ap.add_argument("--snap", required=True)
    ap.add_argument("--rr", nargs="*", default=[])
    ap.add_argument("--rr-t", required=True, help="reranker timing file (ms per depth)")
    ap.add_argument("--rr-depth", type=int, default=10)
    ap.add_argument("--qcap", required=True)
    ap.add_argument("--cap", default="800")
    ap.add_argument("--alias-ms", type=float, default=13.0)
    ap.add_argument("--tau", type=float, default=0.86)
    ap.add_argument("--deadline", type=float, default=750.0)
    ap.add_argument("--ids", help="only these message ids (file)")
    ap.add_argument("--out")
    a = ap.parse_args()
    import sqlite3
    db = sqlite3.connect(f"file:{a.snap}?mode=ro", uri=True)
    obs = dict(db.execute("SELECT id, observed_at FROM facts"))
    S.HIST.update(i for (i,) in db.execute("SELECT id FROM facts WHERE source_ref LIKE 'archive:%'"))
    msgs = {m["id"]: m for m in S.load(a.set) if m.get("kind") in ("garden", "empty")}
    only = {x.strip() for x in open(a.ids)} if a.ids else None
    raws = [r for r in S.load(a.raw) if r["id"] in msgs and (only is None or r["id"] in only)]
    lexd = {r["id"]: r for r in S.load(a.lex)}
    for r in raws:
        r["lexical"] = lexd[r["id"]]["lexical"]
    rr = {}
    for spec in a.rr:
        name, path = spec.split("=", 1)
        for i, r in {r["id"]: r for r in S.load(path)}.items():
            rr.setdefault(name, {}).setdefault(i, {"scores": {}})["scores"].update(r["scores"])
    rt = {r["id"]: r["ms"] for r in S.load(a.rr_t)}
    qc = {r["id"]: r for r in S.load(a.qcap)}
    d = a.rr_depth
    name = next(iter(rr))
    rungs = [
        ("main (today: k5, history 0.1)", "main", False, False),
        ("+cards", "cards", True, False),
        ("history weight 1 (k5)", "fuse:k5_dw2_lw1_hw1.0", False, False),
        ("history weight 1, k60", "fuse:k60_dw2_lw1_hw1.0", False, False),
        ("k60 +cards", "k60+cards", True, False),
        (f"k5 hw1 +reranker {name}@{d}", f"rr:{name}@{d}/hw1", False, True),
        (f"k60 +reranker {name}@{d}", f"rr:{name}@{d}/k60", False, True),
        (f"k60 +threshold cos {a.tau}", "fuse:k60_dw2_lw1_hw1.0", False, False),
    ]
    ranked, lat, latp, latc, gate = {}, {}, {}, {}, {}
    for r in raws:
        t = msgs[r["id"]].get("at") or float("inf")
        vs, gs = S.variants(r, rr, ok=lambda f, t=t: obs.get(f, 0) < t)
        cards = [c for c in ([f for f in p["card"] if obs.get(f, 0) < t][:5] for p in r.get("people", []) if p["strength"] >= 1)]
        vs["k60+cards"] = S.rrf([vs["fuse:k60_dw2_lw1_hw1.0"]] + cards) if cards else vs["fuse:k60_dw2_lw1_hw1.0"]
        gate[r["id"]] = gs["cos"]
        tu = r["timing_us"]
        q = qc.get(r["id"], {})
        ratio = (q.get(a.cap, {}).get("ms", 1.0) / q["4000"]["ms"]) if q.get("4000", {}).get("ms") else 1.0
        par = (tu["load"] + max(tu["embed"] * min(1.0, ratio) + tu["dense"], tu["lexical"]) + tu["fuse_total"]) / 1000
        par += max(0.0, r["ms"] - tu["total"] / 1000)  # socket and JSON overhead seen by the client
        cap = r["ms"] - tu["embed"] * (1.0 - min(1.0, ratio)) / 1000  # the cap alone, still sequential
        for label, v, uses_cards, uses_rr in rungs:
            ranked.setdefault(label, {})[r["id"]] = vs.get(v)
            extra = (a.alias_ms if uses_cards else 0.0) + (rt.get(r["id"], {}).get(str(d), 0.0) if uses_rr else 0.0)
            lat.setdefault(label, []).append(r["ms"] + extra)
            latp.setdefault(label, []).append(par + extra)
            latc.setdefault(label, []).append(cap + extra)
    base = S.per_msg_hit(msgs, ranked[rungs[0][0]])
    out = []
    for label, v, _, _ in rungs:
        rk = ranked[label]
        if any(x is None for x in rk.values()):
            print("skip", label, sum(1 for x in rk.values() if x is None), "missing", file=sys.stderr)
            continue
        q = S.quality(msgs, rk, gate if "threshold" in label else None, a.tau if "threshold" in label else None)
        row = {"rung": label, **q,
               "p50_ms": S.pct(lat[label], 0.5), "p95_ms": S.pct(lat[label], 0.95),
               "within_deadline": S.mean(1.0 if x <= a.deadline else 0.0 for x in lat[label]),
               "cap_p95_ms": S.pct(latc[label], 0.95),
               "cap_within_deadline": S.mean(1.0 if x <= a.deadline else 0.0 for x in latc[label]),
               "proj_p95_ms": S.pct(latp[label], 0.95),
               "proj_within_deadline": S.mean(1.0 if x <= a.deadline else 0.0 for x in latp[label]),
               "vs_main_hit@3_W/L/p": S.sign_test(S.per_msg_hit(msgs, rk), base)}
        out.append(row)
    if a.out:
        json.dump(out, open(a.out, "w"), indent=1)
    f = lambda x: "-" if x is None else (f"{x:.2f}" if isinstance(x, float) and x <= 1.5 else f"{x:.0f}")  # noqa: E731
    print("| rung | hit@3 | crit@5 | need@5 | junk | silenced | p50 | p95 | <=750 | cap p95 | cap <=750 | par+cap p95 | par+cap <=750 | vs main W/L p |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for q in out:
        print(f"| {q['rung']} | {f(q.get('hit@3'))} | {f(q.get('crit@5'))} | {f(q.get('need@5'))} | {f(q.get('junk'))} | "
              f"{f(q.get('silenced'))} | {f(q['p50_ms'])} | {f(q['p95_ms'])} | {f(q['within_deadline'])} | "
              f"{f(q['cap_p95_ms'])} | {f(q['cap_within_deadline'])} | {f(q['proj_p95_ms'])} | {f(q['proj_within_deadline'])} | {q['vs_main_hit@3_W/L/p']} |")


if __name__ == "__main__":
    main()
