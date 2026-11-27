"""E18 fix verification: one run of one build (phases.py's Sampler/marks/propose loop reused).

usage: fixrun.py --ci DIR --bin DIR --e5 FILE --texts JSONL --work DIR --out DIR --label L [--len 300] [--reps 2]

Steps: fill 3000 facts + index, settle; 3 daemon restarts on the pre-filled store (startup RSS);
query set A (300 fixed queries, ids and ms recorded); REPS x propose+night (50 per night, as phases.py p50);
query set B (same queries); stop. Samples every 5 s as in phases.py.
"""
from __future__ import annotations

import json
import random
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # e18/phases.py
import phases as P  # noqa: E402  (puts --ci on sys.path, imports garden_e2e as S and the lib as C)

S, C = P.S, P.C


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser()
    for k in ("ci", "bin", "e5", "texts", "work", "out"):
        ap.add_argument("--" + k, type=Path, required=True)
    ap.add_argument("--label", required=True)
    ap.add_argument("--len", type=int, default=300)
    ap.add_argument("--reps", type=int, default=2)
    ap.add_argument("--fill", type=int, default=3000)
    ap.add_argument("--settle", type=int, default=60)
    ap.add_argument("--restarts", type=int, default=3)
    a = ap.parse_args()
    a.other, a.bge, a.fixtures, a.runner, a.seed = a.e5, None, a.work, "machine", 20261127
    a.passages_1s, a.no_reference = 0, True
    ctx = S.Ctx(a)
    out = a.out
    out.mkdir(parents=True, exist_ok=True)
    md = ctx.model_dir("e18")
    d = S.new_daemon(ctx, "e18", md, {"verify_interval": 86400})
    d.start()
    smp = P.Sampler(d, out / "samples.jsonl")
    smp.start()
    marks = open(out / "phases.jsonl", "a", encoding="utf-8")
    rows = iter(ctx.passages)

    def mark(name, **kw):
        row = {"t": time.time(), "end_of": P.PHASE["name"], "next": name, **kw}
        try:
            row["facts_vectors"] = S.counts(d.root)
        except OSError as e:
            row["err"] = str(e)
        marks.write(json.dumps(row) + "\n")
        marks.flush()
        P.PHASE["name"] = name
        print(time.strftime("%H:%M:%S"), "phase", name, kw, flush=True)

    mark("fill")
    res = C.Result("fix-" + a.label)
    S.fill(res, d, [next(rows) for _ in range(a.fill)])
    S.wait_indexed(d.root, 7200, d)
    mark("settle")
    time.sleep(a.settle)

    def snap(tag):
        s = [C.safe_sample(d.proc.pid) for _ in range(1)]
        return {"tag": tag, **(s[0] or {})}

    startups = [dict(snap("continuous-after-fill"))]
    for i in range(a.restarts):
        d.stop()
        mark(f"restart{i + 1}")
        t0 = d.start()
        ready = d.wait_dense("ready", 180)
        time.sleep(20)
        cold = snap(f"restart{i + 1}-before-first-query")
        C.timed_search(d.sock, "search", ctx.queries[0]["text"], k=10)  # makes sure the matrix is loaded
        time.sleep(30)
        sm = []
        for _ in range(3):
            sm.append(snap(f"restart{i + 1}"))
            time.sleep(5)
        startups.append({"tag": f"restart{i + 1}", "start_s": t0, "dense_ready_s": ready, "before_first_query": cold, "samples": sm,
                         "rss_kb": sm[-1].get("rss_kb"), "anon_kb": sm[-1].get("anon_kb"), "hwm_kb": sm[-1].get("hwm_kb")})
    (out / "startup.json").write_text(json.dumps(startups, indent=1))

    qs = random.Random(11).sample(ctx.queries, min(300, len(ctx.queries)))

    def queryset(tag):
        mark(tag)
        rec = []
        for qy in qs:
            ans, sec, err = C.timed_search(d.sock, "search", qy["text"], k=10)
            rec.append({"q": qy["i"], "ms": sec * 1000, "err": err,
                        "ids": [f["fact_id"] for f in (ans or {}).get("facts", [])],
                        "lexical_only": bool(ans and ans.get("lexical_only"))})
            time.sleep(0.2)
        (out / f"queries-{tag}.json").write_text(json.dumps(rec))
        return {"queries": len(rec), "errors": sum(1 for r in rec if r["err"]),
                "p50": C.pct([r["ms"] for r in rec if not r["err"]], 50),
                "p95": C.pct([r["ms"] for r in rec if not r["err"]], 95)}

    stats = {"qA": queryset("qA")}
    mark("gap", **stats["qA"])
    time.sleep(30)

    def proposes(per_night):
        n, k, end = 0, 0, time.time() + a.len
        while time.time() < end:
            t0 = time.time()
            for _ in range(per_night):
                p = next(rows)
                C.propose(d.sock, p["entity"], p["text"])
                n += 1
            C.night(d.sock)
            k += 1
            time.sleep(max(0.0, 60 - (time.time() - t0)))
        S.wait_indexed(d.root, 900, d)
        return {"proposes": n, "nights": k}

    for r in range(a.reps):
        name = f"p50r{r + 1}"
        mark(name)
        stats[name] = proposes(50)
        mark("gap", **stats[name])
        time.sleep(30)
    stats["qB"] = queryset("qB")
    mark("end", **stats["qB"])
    smp.stop_.set()
    smp.join()
    d.stop()
    for f in d.root.glob("stderr-*.log"):
        shutil.copyfile(f, out / f.name)
    (out / "stats.json").write_text(json.dumps(stats, indent=1))
    print("done", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
