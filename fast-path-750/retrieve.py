#!/usr/bin/env python3
"""Stage 1 on the eval server: raw retrieval of a set against the patched garden daemon and the
snapshot, everything later stages need, one JSON line per message.

    retrieve.py --set S.jsonl --sock SOCK --snap garden.sqlite3 --helper BIN --model-dir DIR
                --out RAW.jsonl [--exclude-names FILE] [--cpus 0-2]

Per message (query = the message without its reply quote, as the engine sends it since #642):
  hybrid   daemon search_x, k=50: the fused top 50, its top dense cosine, the client wall time
  dense    e5 query vector (the helper, same model as the store) against all current facts: top 50
  chunks   the rule chunks of lmeval.textrules, search_x k=10 each (pool diversity only)
  people   alias-dictionary matches (fp.aliases) and each matched group's card (10 facts by cosine)
The query vector is saved so later stages do not embed again."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "long-messages"))

from fp import aliases, embed, store  # noqa: E402
from lmeval import textrules  # noqa: E402
from lmeval.garden import DaemonGarden  # noqa: E402


def load(path):
    with open(path, encoding="utf-8") as fh:
        return [json.loads(x) for x in fh if x.strip()]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", required=True)
    ap.add_argument("--sock", required=True)
    ap.add_argument("--snap", required=True)
    ap.add_argument("--helper", required=True)
    ap.add_argument("--model-dir", required=True)
    ap.add_argument("--exclude-names", help="file: entity names never matched (one per line)")
    ap.add_argument("--k", type=int, default=50)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    msgs = load(a.set)
    snap = store.Snapshot(a.snap)
    ids, mat = snap.matrix()
    vecs = {f: mat[i] for i, f in enumerate(ids)}
    morph = aliases.Morph()
    excl = set()
    if a.exclude_names:
        excl = {x.strip() for x in open(a.exclude_names, encoding="utf-8") if x.strip()}
    ai = aliases.AliasIndex(snap, morph, exclude=excl)
    helper = embed.Helper(a.helper, a.model_dir)
    g = DaemonGarden(a.sock, patched=True, private=True)
    for _ in range(3):
        g.search(msgs[0]["text"], a.k)
    done = set()
    if os.path.exists(a.out):
        done = {r["id"] for r in load(a.out)}
    with open(a.out, "a", encoding="utf-8") as fh:
        for m in msgs:
            if m["id"] in done:
                continue
            q = m["text"]
            t0 = time.perf_counter()
            r = g.search(q, a.k)
            wall = (time.perf_counter() - t0) * 1000
            qv = helper.queries([q[:4000]])[0]
            sims = mat @ qv
            top = np.argsort(-sims)[:a.k]
            chunks = [c.text for c in textrules.candidates(q, max_chunks=8)]
            ch = []
            for c in chunks:
                cr = g.search(c, 10)
                ch.append({"q": c, "facts": [f.fact_id for f in cr.facts]})
            hits = ai.match(q)
            groups = ai.groups(hits)
            people = []
            for grp in groups:
                people.append({"entities": grp, "strength": max(hits[e] for e in grp),
                               "facts": {e: len(snap.by_entity.get(e, [])) for e in grp},
                               "card": aliases.card(snap, grp, 10, qv, vecs)})
            row = {"id": m["id"], "query_chars": len(q),
                   "hybrid": [[f.fact_id, round(f.score, 5)] for f in r.facts],
                   "top_cosine": r.top_cosine, "ms": round(wall, 2), "timing_us": r.timing_us,
                   "dense": [[ids[i], round(float(sims[i]), 5)] for i in top],
                   "chunks": ch, "people": people,
                   "qvec": [round(float(x), 6) for x in qv]}
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            fh.flush()
    helper.close()


if __name__ == "__main__":
    main()
