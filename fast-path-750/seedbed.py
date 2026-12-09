#!/usr/bin/env python3
"""Seedbed parity: were a message's critical facts already in the garden when it was sent, or
still in the seedbed (written, not yet processed by the night run), where today's search reaches
them by FTS only? For the seedbed ones: their rank by FTS alone (a lexical-only daemon) against
their rank in the hybrid (what dense parity for seedbed records would give).

    seedbed.py --set LABELLED --raw RAW --snap garden.sqlite3 --lex-sock SOCK --out S.json"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "long-messages"))

from lmeval.garden import DaemonGarden  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", required=True)
    ap.add_argument("--raw", required=True)
    ap.add_argument("--snap", required=True)
    ap.add_argument("--lex-sock", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    db = sqlite3.connect(f"file:{a.snap}?mode=ro", uri=True)
    facts = {fid: (rec, obs) for fid, rec, obs in db.execute("SELECT id, recorded_at, observed_at FROM facts")}
    seed_of = {}
    for written, processed, outcome in db.execute(
            "SELECT written_at, processed_at, outcome FROM seedbed WHERE outcome LIKE '%fact_id%'"):
        for o in json.loads(outcome):
            if o.get("fact_id"):
                seed_of[o["fact_id"]] = (written, processed)
    msgs = {json.loads(x)["id"]: json.loads(x) for x in open(a.set, encoding="utf-8")}
    raws = {json.loads(x)["id"]: json.loads(x) for x in open(a.raw, encoding="utf-8")}
    lex = DaemonGarden(a.lex_sock, patched=True, private=True)
    rows = []
    for i, m in msgs.items():
        if m.get("kind") != "garden" or not m.get("critical") or i not in raws:
            continue
        t = m["at"]
        ok = lambda f: facts.get(f, (0, 0))[1] < t  # noqa: E731
        hyb = [f for f, _ in raws[i]["hybrid"] if ok(f)]
        lx = [f.fact_id for f in lex.search(m["text"], 50).facts if ok(f.fact_id)]
        for f in m["critical"]:
            rec, obs = facts.get(f, (None, None))
            seed = seed_of.get(f)
            if rec is not None and rec < t:
                where = "garden"
            elif seed and seed[0] < t:
                where = "seedbed"
            else:
                where = "not yet written"
            rows.append({"id": i, "fact": f, "where": where,
                         "hybrid_rank": hyb.index(f) + 1 if f in hyb else None,
                         "lexical_rank": lx.index(f) + 1 if f in lx else None})
    n = len(rows)
    out = {"critical_facts": n}
    for w in ("garden", "seedbed", "not yet written"):
        sub = [r for r in rows if r["where"] == w]
        out[w] = {"n": len(sub), "share": len(sub) / n if n else None,
                  "in_hybrid_top5": sum(1 for r in sub if r["hybrid_rank"] and r["hybrid_rank"] <= 5),
                  "in_lexical_top5": sum(1 for r in sub if r["lexical_rank"] and r["lexical_rank"] <= 5)}
    json.dump({"summary": out, "rows": rows}, open(a.out, "w"), indent=1)
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
