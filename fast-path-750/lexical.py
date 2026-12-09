#!/usr/bin/env python3
"""FTS-only top 50 of each message from a daemon started with the embedder off (the lexical side
of the hybrid alone), for re-weighting the fusion offline.  usage: lexical.py SET SOCK OUT"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "long-messages"))
from lmeval.garden import DaemonGarden  # noqa: E402

g = DaemonGarden(sys.argv[2], patched=True, private=True)
with open(sys.argv[3], "w", encoding="utf-8") as fh:
    for x in open(sys.argv[1], encoding="utf-8"):
        m = json.loads(x)
        t0 = time.perf_counter()
        r = g.search(m["text"], 50)
        fh.write(json.dumps({"id": m["id"], "lexical": [[f.fact_id, round(f.score, 5)] for f in r.facts],
                             "ms": round((time.perf_counter() - t0) * 1000, 2)}) + "\n")
