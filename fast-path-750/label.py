#!/usr/bin/env python3
"""Stage 2: candidate pools from the raw retrieval and LLM labels on them.

    label.py pool  --set S --raw RAW --snap garden.sqlite3 --out POOL.jsonl
    label.py label --set S --pool POOL --model sonnet|opus --out LABELS.jsonl [--workers 3] [--ids FILE]

The pool of a message: the whole hybrid top 50, the dense top 20, the top 3 of every rule chunk,
the top 5 of every matched person's card, minus facts observed at or after the message's
time (``at``: they did not exist yet; many restate the message itself); no LLM-generated candidates (unlike the 2026-12-07 set,
whose pool included the slow path's). Facts outside the pool count as not needed.
The labeller prompt is lmeval.slow.LABEL_PROMPT; calls go through ``claude -p`` (LMEVAL_CLAUDE
names the binary or wrapper: a subscription setup token, never an API key)."""
from __future__ import annotations

import argparse
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "long-messages"))

from fp import store  # noqa: E402
from lmeval import llm, slow  # noqa: E402
from lmeval.variants import engine_text  # noqa: E402

FACT_CHARS = 300


def load(path):
    with open(path, encoding="utf-8") as fh:
        return [json.loads(x) for x in fh if x.strip()]


def pool_ids(r: dict) -> list[str]:
    out: list[str] = []
    add = lambda xs: [out.append(x) for x in xs if x not in out]  # noqa: E731
    add([f for f, _ in r["hybrid"][:50]])
    add([f for f, _ in r["dense"][:20]])
    for c in r["chunks"]:
        add(c["facts"][:3])
    for p in r["people"]:
        add(p["card"][:5])
    return out


def cmd_pool(a):
    snap = store.Snapshot(a.snap)
    rows = load(a.raw)
    at = {m["id"]: m.get("at") for m in load(a.set)}
    with open(a.out, "w", encoding="utf-8") as fh:
        for r in rows:
            t = at.get(r["id"]) or float("inf")
            # only what could have been known when the message was sent: facts observed before it
            ids = [i for i in pool_ids(r) if i in snap.facts and snap.facts[i].observed_at < t]
            cands = [{"fact_id": i, "text": snap.facts[i].text[:FACT_CHARS]} for i in sorted(ids)]
            fh.write(json.dumps({"id": r["id"], "candidates": cands}, ensure_ascii=False) + "\n")


def cmd_label(a):
    msgs = {m["id"]: m for m in load(a.set)}
    pools = {r["id"]: r["candidates"] for r in load(a.pool)}
    only = None
    if a.ids:
        only = {x.strip() for x in open(a.ids) if x.strip()}
    done = {r["id"] for r in load(a.out) if r.get("ok")} if os.path.exists(a.out) else set()
    todo = [i for i in pools if i in msgs and i not in done and (only is None or i in only)]
    claude = os.environ.get("LMEVAL_CLAUDE", "claude")

    def one(i):
        m = msgs[i]
        c = llm.call(a.model, slow.LABEL_SYSTEM,
                     slow.LABEL_PROMPT.format(message=engine_text(m), facts=slow.fact_lines(pools[i], FACT_CHARS)),
                     claude=claude)
        data = c.data if c.ok and isinstance(c.data, dict) else {}
        known = {f["fact_id"] for f in pools[i]}
        pick = lambda key: [x for x in data.get(key, []) if x in known]  # noqa: E731
        needed, critical, self_ = pick("needed"), pick("critical"), pick("self")
        needed = [x for x in needed if x not in self_]
        critical = [x for x in critical if x in needed][:2]
        return {"id": i, "ok": c.ok, "needed": needed, "critical": critical, "self": self_,
                "topic": data.get("topic", ""), "pool": len(pools[i]), "model": a.model,
                "usage": c.usage, "ms": round(c.wall_ms, 1), "error": c.error}

    with open(a.out, "a", encoding="utf-8") as fh, ThreadPoolExecutor(a.workers) as ex:
        for r in ex.map(one, todo):
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            fh.flush()
            print(r["id"], r["ok"], len(r["needed"]), r["usage"].get("input_tokens"), r["error"][:80],
                  file=sys.stderr, flush=True)


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pool")
    p.add_argument("--set", required=True)
    p.add_argument("--raw", required=True)
    p.add_argument("--snap", required=True)
    p.add_argument("--out", required=True)
    lb = sub.add_parser("label")
    lb.add_argument("--set", required=True)
    lb.add_argument("--pool", required=True)
    lb.add_argument("--model", default="sonnet")
    lb.add_argument("--workers", type=int, default=3)
    lb.add_argument("--ids")
    lb.add_argument("--out", required=True)
    a = ap.parse_args()
    {"pool": cmd_pool, "label": cmd_label}[a.cmd](a)


if __name__ == "__main__":
    main()
