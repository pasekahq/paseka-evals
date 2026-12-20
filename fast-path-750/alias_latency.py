#!/usr/bin/env python3
"""Latency of the entity step alone: alias-dictionary match plus the card (cosine order with the
query vector the hybrid computes anyway), per message. usage:
    alias_latency.py --sets A.jsonl,B.jsonl --snap garden.sqlite3 --raw A.raw,B.raw --exclude-names F --out L.json"""
import argparse
import json
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from fp import aliases, store  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--sets", required=True)
ap.add_argument("--raw", required=True)
ap.add_argument("--snap", required=True)
ap.add_argument("--exclude-names", required=True)
ap.add_argument("--out", required=True)
a = ap.parse_args()
snap = store.Snapshot(a.snap)
ids, mat = snap.matrix()
vecs = {f: mat[i] for i, f in enumerate(ids)}
t0 = time.perf_counter()
ai = aliases.AliasIndex(snap, aliases.Morph(), exclude={x.strip() for x in open(a.exclude_names) if x.strip()})
build_ms = (time.perf_counter() - t0) * 1000
qv = {}
for p in a.raw.split(","):
    for x in open(p):
        r = json.loads(x)
        qv[r["id"]] = np.array(r["qvec"], dtype="f4")
ms = []
for p in a.sets.split(","):
    for x in open(p):
        m = json.loads(x)
        t = time.perf_counter()
        hits = ai.match(m["text"])
        for g in ai.groups(hits):
            aliases.card(snap, g, 10, qv.get(m["id"]), vecs)
        ms.append((time.perf_counter() - t) * 1000)
ms.sort()
out = {"n": len(ms), "index_build_ms": round(build_ms), "aliases": len(ai.key2ent) + len(ai.exact2ent),
       "p50_ms": ms[len(ms) // 2], "p95_ms": ms[int(len(ms) * 0.95)], "max_ms": ms[-1]}
json.dump(out, open(a.out, "w"), indent=1)
print(out)
