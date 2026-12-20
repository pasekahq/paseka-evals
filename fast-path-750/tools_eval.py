#!/usr/bin/env python3
"""Tool retrieval (#670): can the fast path pick the tools a turn needs from the catalogue by
the message alone? One document per tool (name, description, argument names and descriptions);
dense e5 (the garden's helper), lexical BM25 (lmeval's fake) and their RRF.

    tools_eval.py --catalogue tools.json --set TURNS.jsonl --helper BIN --model-dir DIR --out M.json

TURNS: one JSON object per owner message: ``id``, ``text``, ``tools`` (the non-core tools the
assistant called in that turn, the gold). The catalogue is the engine's ``tools`` array (name,
description, input_schema)."""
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

from fp import embed  # noqa: E402
from lmeval.garden import LexicalFake  # noqa: E402

CORE = {"terminal", "read_file", "write_file", "patch", "search_files", "memory"}


def doc(t: dict) -> str:
    props = (t.get("input_schema") or t.get("parameters") or {}).get("properties", {}) or {}
    args = "; ".join(f"{k}: {(v or {}).get('description', '')[:150]}" for k, v in props.items())
    name = t["name"].split("__")[-1].replace("_", " ")
    return f"{name}. {t.get('description', '')[:1200]} Arguments: {args}"


def rrf(lists, k=5):
    s = {}
    for lst in lists:
        for i, x in enumerate(lst):
            s[x] = s.get(x, 0) + 1 / (k + i + 1)
    return [x for x, _ in sorted(s.items(), key=lambda kv: -kv[1])]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--catalogue", required=True)
    ap.add_argument("--set", required=True)
    ap.add_argument("--helper", required=True)
    ap.add_argument("--model-dir", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    tools = [t for t in json.load(open(a.catalogue, encoding="utf-8")) if t["name"] not in CORE]
    names = [t["name"] for t in tools]
    sizes = {t["name"]: len(json.dumps(t, ensure_ascii=False)) for t in json.load(open(a.catalogue, encoding="utf-8"))}
    h = embed.Helper(a.helper, a.model_dir)
    dv = h.passages([doc(t) for t in tools])
    lex = LexicalFake([{"fact_id": n, "text": doc(t)} for n, t in zip(names, tools)])
    turns = [json.loads(x) for x in open(a.set, encoding="utf-8") if x.strip()]
    ks = (1, 3, 5, 10)
    res = {m: {f"any@{k}": [] for k in ks} | {f"all@{k}": [] for k in ks} | {"ms": []}
           for m in ("dense", "lexical", "hybrid")}
    tops = []
    for t in turns:
        gold = set(t["tools"]) & set(names)
        if not gold:
            continue
        t0 = time.perf_counter()
        qv = h.queries([t["text"][:2000]])[0]
        sims = dv @ qv
        dense = [names[i] for i in np.argsort(-sims)]
        dms = (time.perf_counter() - t0) * 1000
        t1 = time.perf_counter()
        lexical = [f.fact_id for f in lex.search(t["text"], 20).facts]
        lms = (time.perf_counter() - t1) * 1000
        hybrid = rrf([dense[:20], lexical])
        tops.append({"id": t["id"], "gold": sorted(gold), "top_cos": float(sims.max()),
                     "dense": dense[:10], "lexical": lexical[:10], "hybrid": hybrid[:10]})
        for m, lst, ms in (("dense", dense, dms), ("lexical", lexical, lms), ("hybrid", hybrid, dms + lms)):
            for k in ks:
                res[m][f"any@{k}"].append(1.0 if gold & set(lst[:k]) else 0.0)
                res[m][f"all@{k}"].append(1.0 if gold <= set(lst[:k]) else 0.0)
            res[m]["ms"].append(ms)
    out = {"n": len(tops), "catalogue_tools": len(sizes), "catalogue_chars": sum(sizes.values()),
           "core_chars": sum(v for n, v in sizes.items() if n in CORE)}
    for m, d in res.items():
        out[m] = {k: (sum(v) / len(v) if v else None) for k, v in d.items() if k != "ms"}
        ms = sorted(d["ms"])
        out[m]["p50_ms"] = ms[len(ms) // 2] if ms else None
        out[m]["p95_ms"] = ms[int(len(ms) * 0.95)] if ms else None
    # what a turn would carry with core + top-k hints, in characters of tool schemas
    for k in (3, 5, 10):
        carried = [out["core_chars"] + sum(sizes[n] for n in r["hybrid"][:k]) for r in tops]
        out[f"chars_core_plus_top{k}"] = sum(carried) / len(carried) if carried else None
    json.dump({"metrics": out, "per_turn": tops}, open(a.out, "w"), ensure_ascii=False, indent=1)
    print(json.dumps(out, indent=1))
    h.close()


if __name__ == "__main__":
    main()
