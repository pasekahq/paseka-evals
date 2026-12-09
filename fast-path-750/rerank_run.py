#!/usr/bin/env python3
"""Stage 3 on the eval server: cross-encoder scores of each message's hybrid top N (from the raw
retrieval) and the reranker's wall time at several depths, ONNX Runtime on ``--threads`` threads
(pin the process with taskset to the cores under test).

    rerank_run.py --set S --raw RAW --snap garden.sqlite3 --model-dir DIR --name mini
                  --out RR.jsonl [--depth 50] [--time-depths 10,20,30] [--q-max 0] [--threads 3]
                  [--onnx model_int8.onnx]

Output per message: ``scores`` {fact_id: logit} over the top ``depth`` and ``ms`` {depth: wall
ms of scoring the top ``depth`` alone} for each timed depth."""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from fp import rerank, store  # noqa: E402


def load(path):
    with open(path, encoding="utf-8") as fh:
        return [json.loads(x) for x in fh if x.strip()]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", required=True)
    ap.add_argument("--raw", required=True)
    ap.add_argument("--snap", required=True)
    ap.add_argument("--model-dir", required=True)
    ap.add_argument("--name", required=True)
    ap.add_argument("--onnx", default="model_int8.onnx")
    ap.add_argument("--depth", type=int, default=50)
    ap.add_argument("--time-depths", default="10,20,30")
    ap.add_argument("--q-max", type=int, default=0)
    ap.add_argument("--threads", type=int, default=3)
    ap.add_argument("--max-len", type=int, default=512)
    ap.add_argument("--ids", help="only these message ids (file)")
    ap.add_argument("--cand", help="JSONL {id, facts}: score these candidates instead of the hybrid top (no timing)")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    msgs = {m["id"]: m for m in load(a.set)}
    raw = load(a.raw)
    only = {x.strip() for x in open(a.ids)} if a.ids else None
    snap = store.Snapshot(a.snap)
    ce = rerank.CrossEncoder(a.model_dir, a.onnx, threads=a.threads, max_len=a.max_len, q_max=a.q_max or None)
    depths = [int(x) for x in a.time_depths.split(",") if x]
    cand = {}
    if a.cand:
        cand = {r["id"]: r["facts"] for r in load(a.cand)}
        depths = []
    done = {r["id"] for r in load(a.out)} if os.path.exists(a.out) else set()
    # warm-up
    first = raw[0]
    ce.score(msgs[first["id"]]["text"], [snap.facts[f].text for f, _ in first["hybrid"][:10] if f in snap.facts])
    with open(a.out, "a", encoding="utf-8") as fh:
        for r in raw:
            if r["id"] in done or r["id"] not in msgs or (only and r["id"] not in only):
                continue
            q = msgs[r["id"]]["text"]
            ids = [f for f, _ in r["hybrid"][:a.depth] if f in snap.facts]
            if cand:
                ids = [f for f in cand.get(r["id"], []) if f in snap.facts]
            texts = [snap.facts[f].text for f in ids]
            ms = {}
            for d in depths:
                _, ms[d] = ce.score(q, texts[:d])
            s, ms_full = ce.score(q, texts)
            ms[a.depth] = ms_full
            fh.write(json.dumps({"id": r["id"], "model": a.name, "q_max": a.q_max,
                                 "scores": {f: round(float(x), 4) for f, x in zip(ids, s)},
                                 "ms": {str(k): round(v, 1) for k, v in ms.items()}}) + "\n")
            fh.flush()


if __name__ == "__main__":
    main()
