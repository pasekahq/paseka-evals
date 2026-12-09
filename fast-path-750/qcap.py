#!/usr/bin/env python3
"""Query length cap for the dense side: the e5 vector of the message's first N characters, its
embed time and the dense top 50 over the snapshot. usage:
    qcap.py --set S --snap garden.sqlite3 --helper BIN --model-dir DIR --caps 300,600,1200 --out Q.jsonl"""
import argparse
import json
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from fp import embed, store  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--set", required=True)
ap.add_argument("--snap", required=True)
ap.add_argument("--helper", required=True)
ap.add_argument("--model-dir", required=True)
ap.add_argument("--caps", default="300,600,1200")
ap.add_argument("--out", required=True)
a = ap.parse_args()
snap = store.Snapshot(a.snap)
ids, mat = snap.matrix()
h = embed.Helper(a.helper, a.model_dir)
caps = [int(x) for x in a.caps.split(",")]
h.queries(["warm up"])
with open(a.out, "w") as fh:
    for x in open(a.set, encoding="utf-8"):
        m = json.loads(x)
        row = {"id": m["id"]}
        for c in caps + [4000]:
            t = time.perf_counter()
            v = h.queries([m["text"][:c]])[0]
            ms = (time.perf_counter() - t) * 1000
            s = mat @ v
            top = np.argsort(-s)[:50]
            row[str(c)] = {"ms": round(ms, 1), "dense": [ids[i] for i in top], "top_cos": float(s[top[0]])}
        fh.write(json.dumps(row) + "\n")
h.close()
