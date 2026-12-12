#!/usr/bin/env python3
"""Search latency of the garden, measured apart from the run (card: time depends on the host).

  latency.py RUN_ID [REPEATS]  -> logs/latency-<RUN_ID>.json

For each question of the run (an evenly spaced sample of LATENCY_SAMPLE, default 60): C7 search with k=5 (the engine's default) and k=30 (the benchmark's
limit), REPEATS times each, after one warm-up; records the host load and CPU/IO pressure around it.
"""
import json, os, subprocess, sys, time

E = os.environ.get("PASEKA_EVAL_ROOT", "/home/dev/.local/state/paseka/evals/memory-v0.2-2026-12")
sys.path.insert(0, os.path.join(E, "adapter"))
import pstack  # noqa: E402


def pressure(kind):
    try:
        return open(f"/proc/pressure/{kind}").readline().strip()
    except OSError:
        return None


def pct(xs, p):
    xs = sorted(xs)
    k = (len(xs) - 1) * p / 100
    f = int(k)
    c = min(f + 1, len(xs) - 1)
    return xs[f] + (xs[c] - xs[f]) * (k - f)


def main(run_id, repeats=3):
    ck = json.load(open(os.path.join(E, "src/memorybench/data/runs", run_id, "checkpoint.json")))
    qs = [(q["containerTag"], q["question"]) for q in ck["questions"].values()]
    # an evenly spaced sample keeps the measurement short on a shared host
    sample = int(os.environ.get("LATENCY_SAMPLE", "60"))
    if len(qs) > sample:
        qs = [qs[i * len(qs) // sample] for i in range(sample)]
    tags = sorted({t for t, _ in qs})
    for t in tags:
        pstack.up(t, None)
    env = {"loadavg_before": open("/proc/loadavg").read().strip(), "cpu_before": pressure("cpu"),
           "io_before": pressure("io"), "nproc": os.cpu_count()}
    out = {}
    for k in (5, 30):
        lat = []
        for tag, q in qs:
            pstack.search(tag, k, q)  # warm-up
            for _ in range(repeats):
                lat.append(pstack.search(tag, k, q)["latency_ms"])
        out[f"k{k}"] = {"n": len(lat), "p50": pct(lat, 50), "p95": pct(lat, 95),
                        "min": min(lat), "max": max(lat)}
    env.update({"loadavg_after": open("/proc/loadavg").read().strip(), "cpu_after": pressure("cpu"),
                "io_after": pressure("io")})
    res = {"run": run_id, "repeats": repeats, "host": os.uname().nodename, "env": env, **out}
    path = os.path.join(E, "logs", f"latency-{run_id}.json")
    json.dump(res, open(path, "w"), indent=1)
    print(json.dumps(res))


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 3)
