#!/usr/bin/env python3
"""Long-message retrieval eval: fast variants, slow path, judge, pooling, labelling, metrics.

    run.py fast    --set S --socks A[,B,C] --out F [--variants ..] [--modes ..] [--tag T] [--fake FACTS]
    run.py slow    --set S --sock A --model sonnet|opus --out F [--workers N]
    run.py judge   --set S --fast F --slow F --model M --out F [--variant v] [--workers N]
    run.py judge-set --set S --cases JUDGE.jsonl --model M --out F [--workers N]
    run.py pool    --set S --fast F [--slow F ...] --out POOL
    run.py label   --set S --pool POOL --model opus --out LABELS [--workers N]
    run.py metrics --set S --fast F [F ...] [--slow F ...] [--judge F ...] [--tau a,b,..] [--out M.json]

A set is a JSONL file in the schema of SCHEMA.md. Output files are JSONL, one row per message and
run; ``metrics`` prints a Markdown table and writes the numbers as JSON.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from lmeval import metrics, slow, variants  # noqa: E402
from lmeval.garden import DaemonGarden, LexicalFake  # noqa: E402


def load(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def write(path: str, rows) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")


def gardens(args) -> list:
    if getattr(args, "fake", None):
        return [LexicalFake.from_file(args.fake)]
    socks = args.socks.split(",") if hasattr(args, "socks") else [args.sock]
    return [DaemonGarden(s, patched=not args.stock) for s in socks]


def cmd_fast(args) -> None:
    msgs = load(args.set)
    pool = gardens(args)
    rows = []
    for v in args.variants.split(","):
        modes = ["seq"] if v in ("v1_full", "v2_noquote") else args.modes.split(",")
        for mode in modes:
            for _ in range(args.warmup):
                variants.run(msgs[0], v, mode, pool)
            for m in msgs:
                r = variants.run(m, v, mode, pool)
                rows.append({"id": m["id"], "tag": args.tag, "variant": v, "mode": mode, "ms": round(r.ms, 2),
                             "searches": r.searches, "gate": r.gate, "queries": r.queries,
                             "facts": [{"fact_id": f.fact_id, "text": f.text, "score": f.score} for f in r.facts],
                             "per_query": r.per_query})
            print(f"{args.tag} {v} {mode}: {len(msgs)} done", file=sys.stderr, flush=True)
    write(args.out, rows)


def _parallel(fn, items, workers):
    with ThreadPoolExecutor(max_workers=workers) as ex:
        return list(ex.map(fn, items))


def cmd_slow(args) -> None:
    msgs = load(args.set)
    g = gardens(args)[0]
    done = {r["id"] for r in load(args.out)} if os.path.exists(args.out) else set()
    todo = [m for m in msgs if m["id"] not in done]
    with open(args.out, "a", encoding="utf-8") as fh:
        def one(m):
            r = slow.slow_path(m, g, args.model)
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            fh.flush()
            return r
        _parallel(one, todo, args.workers)


def cmd_judge(args) -> None:
    msgs = {m["id"]: m for m in load(args.set)}
    fast = {r["id"]: r for r in load(args.fast) if r["variant"] == args.variant and r["mode"] in ("batch", "seq")}
    slows = {r["id"]: r for r in load(args.slow)}
    done = {r["id"] for r in load(args.out)} if os.path.exists(args.out) else set()
    todo = [i for i in slows if i in fast and i in msgs and i not in done]
    with open(args.out, "a", encoding="utf-8") as fh:
        def one(i):
            m, f, s = msgs[i], fast[i], slows[i]
            gate_ok = f.get("gate") is None or args.tau is None or f["gate"] >= args.tau
            had = f["facts"][:5] if gate_ok else []
            had_ids = {x["fact_id"] for x in had}
            text = {c["fact_id"]: c["text"] for c in s["candidates"]}
            new = [{"fact_id": x, "text": text[x]} for x in s["selected"] if x not in had_ids]
            if not new:
                r = {"id": i, "model": args.model, "ok": True, "correct": False, "reason": "nothing new",
                     "ms": 0.0, "usage": {}, "error": "", "skipped": True}
            else:
                r = slow.judge(m, m.get("sent_answer") or "", had, new, args.model)
                r["skipped"] = False
            r.update({"slow_model": s["model"], "fast_variant": args.variant, "new": [x["fact_id"] for x in new]})
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            fh.flush()
        _parallel(one, todo, args.workers)


def cmd_judge_set(args) -> None:
    """The judge on cases whose reply, later facts and verdict are fixed (synthetic_set.py's judge.jsonl), so
    that models are compared on the same input."""
    msgs = {m["id"]: m for m in load(args.set)}
    done = {r["id"] for r in load(args.out)} if os.path.exists(args.out) else set()
    todo = [c for c in load(args.cases) if c["id"] not in done]
    with open(args.out, "a", encoding="utf-8") as fh:
        def one(c):
            r = slow.judge(msgs[c["message"]], c["reply"], c["fast"], c["new"], args.model)
            r.update({"id": c["id"], "case": c["case"], "due": c["due"]})
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            fh.flush()
        _parallel(one, todo, args.workers)


def cmd_pool(args) -> None:
    msgs = load(args.set)
    pool: dict[str, dict[str, str]] = {m["id"]: {} for m in msgs}
    for path in args.fast:
        for r in load(path):
            for f in r["facts"][:10]:
                pool[r["id"]].setdefault(f["fact_id"], f["text"])
    for path in args.slow or []:
        for r in load(path):
            for f in r["candidates"]:
                pool[r["id"]].setdefault(f["fact_id"], f["text"])
    write(args.out, [{"id": i, "candidates": [{"fact_id": k, "text": v} for k, v in sorted(c.items())]}
                     for i, c in pool.items()])


def cmd_label(args) -> None:
    msgs = {m["id"]: m for m in load(args.set)}
    pools = {r["id"]: r["candidates"] for r in load(args.pool)}
    done = {r["id"] for r in load(args.out)} if os.path.exists(args.out) else set()
    todo = [i for i in pools if i in msgs and i not in done]
    with open(args.out, "a", encoding="utf-8") as fh:
        def one(i):
            r = slow.label(msgs[i], pools[i], args.model)
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            fh.flush()
        _parallel(one, todo, args.workers)


def cmd_metrics(args) -> None:
    msgs = load(args.set)
    taus = [float(t) for t in args.tau.split(",")] if args.tau else []
    fast = [r for p in args.fast for r in load(p)]
    slows = [r for p in (args.slow or []) for r in load(p)]
    judges = [r for p in (args.judge or []) for r in load(p)]
    out = metrics.compute(msgs, fast, slows, [r for r in judges if "due" not in r], taus, args.deadline_ms, args.ref)
    out["questions"] = metrics.questions(msgs, slows)
    out["judge_set"] = metrics.judge_set([r for r in judges if "due" in r])
    print(metrics.markdown(out))
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(out, fh, ensure_ascii=False, indent=1)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fast")
    f.add_argument("--set", required=True)
    f.add_argument("--socks", default="/run/paseka/garden.sock")
    f.add_argument("--fake", help="facts JSONL: search the built-in lexical fake instead of a daemon")
    f.add_argument("--stock", action="store_true", help="daemon without the eval patch")
    f.add_argument("--variants", default=",".join(variants.VARIANTS))
    f.add_argument("--modes", default=",".join(variants.MODES))
    f.add_argument("--tag", default="run")
    f.add_argument("--warmup", type=int, default=2)
    f.add_argument("--out", required=True)
    s = sub.add_parser("slow")
    s.add_argument("--set", required=True)
    s.add_argument("--sock", default="/run/paseka/garden.sock")
    s.add_argument("--fake")
    s.add_argument("--stock", action="store_true")
    s.add_argument("--model", required=True)
    s.add_argument("--workers", type=int, default=3)
    s.add_argument("--out", required=True)
    j = sub.add_parser("judge")
    j.add_argument("--set", required=True)
    j.add_argument("--fast", required=True)
    j.add_argument("--slow", required=True)
    j.add_argument("--variant", default="v2_noquote")
    j.add_argument("--tau", type=float)
    j.add_argument("--model", required=True)
    j.add_argument("--workers", type=int, default=3)
    j.add_argument("--out", required=True)
    js = sub.add_parser("judge-set")
    js.add_argument("--set", required=True)
    js.add_argument("--cases", required=True)
    js.add_argument("--model", required=True)
    js.add_argument("--workers", type=int, default=3)
    js.add_argument("--out", required=True)
    p = sub.add_parser("pool")
    p.add_argument("--set", required=True)
    p.add_argument("--fast", nargs="+", required=True)
    p.add_argument("--slow", nargs="*")
    p.add_argument("--out", required=True)
    lb = sub.add_parser("label")
    lb.add_argument("--set", required=True)
    lb.add_argument("--pool", required=True)
    lb.add_argument("--model", default="opus")
    lb.add_argument("--workers", type=int, default=3)
    lb.add_argument("--out", required=True)
    mt = sub.add_parser("metrics")
    mt.add_argument("--set", required=True)
    mt.add_argument("--fast", nargs="*", default=[])
    mt.add_argument("--slow", nargs="*")
    mt.add_argument("--judge", nargs="*")
    mt.add_argument("--tau", default="")
    mt.add_argument("--deadline-ms", type=float, default=750.0)
    mt.add_argument("--ref", default="v2_noquote", help="fast variant the catch-up gain is measured against")
    mt.add_argument("--out")
    args = ap.parse_args()
    {"fast": cmd_fast, "slow": cmd_slow, "judge": cmd_judge, "judge-set": cmd_judge_set, "pool": cmd_pool, "label": cmd_label,
     "metrics": cmd_metrics}[args.cmd](args)


if __name__ == "__main__":
    main()
