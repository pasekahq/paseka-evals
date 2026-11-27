"""E18: daemon RSS per operation, phases isolated, on the static musl ulei-garden with the
counting allocator of the throwaway E18 patch (ULEI_MEMSTAT=1: live heap bytes in stderr).

usage: phases.py --ci DIR --bin DIR --e5 FILE --texts JSONL --work DIR --out DIR --label L [--plan full|short]

Samples every 5 s (OUT/samples.jsonl): t, phase, daemon /proc sample, helper pid. Phase marks in
OUT/phases.jsonl with op counts; /proc/PID/smaps at each phase end in OUT/smaps-<phase>.txt.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path

if "--ci" in sys.argv:
    sys.path.insert(0, sys.argv[sys.argv.index("--ci") + 1])
import garden_e2e as S  # noqa: E402
import garden_e2e_lib as C  # noqa: E402

PHASE = {"name": "start"}


class Sampler(threading.Thread):
    def __init__(self, d, out):
        super().__init__(daemon=True)
        self.d, self.f, self.stop_ = d, open(out, "a", encoding="utf-8"), threading.Event()

    def run(self):
        while not self.stop_.is_set():
            pid = self.d.proc.pid if self.d.alive() else None
            row = {"t": time.time(), "phase": PHASE["name"], "pid": pid, "daemon": C.safe_sample(pid),
                   "helper_pid": self.d.helper_pid()}
            self.f.write(json.dumps(row) + "\n")
            self.f.flush()
            self.stop_.wait(5)


def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ("ci", "bin", "e5", "texts", "work", "out"):
        ap.add_argument("--" + k, type=Path, required=True)
    ap.add_argument("--label", required=True)
    ap.add_argument("--plan", default="full")
    ap.add_argument("--len", type=int, default=600)
    ap.add_argument("--fill", type=int, default=3000)
    ap.add_argument("--settle", type=int, default=300)
    a = ap.parse_args()
    a.other, a.bge, a.fixtures, a.runner, a.seed = a.e5, None, a.work, "machine", 20261127
    a.passages_1s, a.no_reference = 0, True
    ctx = S.Ctx(a)
    out = a.out
    out.mkdir(parents=True, exist_ok=True)
    os.environ["ULEI_MEMSTAT"] = "1"
    res = C.Result("e18-" + a.label)
    md = ctx.model_dir("e18")
    d = S.new_daemon(ctx, "e18", md, {"verify_interval": 86400})
    d.start()
    smp = Sampler(d, out / "samples.jsonl")
    smp.start()
    marks = open(out / "phases.jsonl", "a", encoding="utf-8")
    rows = iter(ctx.passages)
    n_fill = a.fill

    def mark(name, **kw):
        row = {"t": time.time(), "end_of": PHASE["name"], "next": name, **kw}
        try:
            shutil.copyfile(f"/proc/{d.proc.pid}/smaps", out / f"smaps-{PHASE['name']}.txt")
            row["facts_vectors"] = S.counts(d.root)
        except OSError as e:
            row["err"] = str(e)
        marks.write(json.dumps(row) + "\n")
        marks.flush()
        PHASE["name"] = name
        print(time.strftime("%H:%M:%S"), "phase", name, kw, flush=True)

    mark("fill")
    S.fill(res, d, [next(rows) for _ in range(n_fill)])
    S.wait_indexed(d.root, 7200, d)
    mark("settle")
    time.sleep(a.settle)
    L = a.len

    def idle():
        time.sleep(L)
        return {}

    def queries(every):
        def f():
            load = S.Load(d, ctx.queries, every=every, seed=7)
            load.start()
            time.sleep(L)
            load.stop_.set()
            load.join()
            return {"queries": len(load.rows), "errors": sum(1 for x in load.rows if x["err"])}
        return f

    def nights():
        n, end = 0, time.time() + L
        while time.time() < end:
            C.night(d.sock)
            n += 1
            time.sleep(10)
        return {"nights": n}

    def proposes(per_night):
        def f():
            n, k, end = 0, 0, time.time() + L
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
        return f

    def kills():
        n, back, end = 0, [], time.time() + L
        while time.time() < end:
            hp = d.helper_pid()
            if hp:
                os.kill(hp, 9)
                n += 1
                time.sleep(2)
                # a query makes the supervisor bring the helper back if it waits for demand
                C.timed_search(d.sock, "search", "restart probe")
                back.append(d.wait_dense("ready", 90))
            time.sleep(45)
        return {"kills": n, "back": back}

    plan = [("idle", idle), ("q1", queries(1.0)), ("q5", queries(0.2)), ("nights", nights),
            ("p10", proposes(10)), ("p50", proposes(50)), ("kills", kills)]
    if a.plan == "short":
        plan = [("idle", idle), ("p10", proposes(10)), ("p50", proposes(50)), ("q5", queries(0.2))]
    elif a.plan == "nightsonly":
        plan = [("idle", idle), ("nights", nights), ("p50", proposes(50))]
    stats = {}
    for name, fn in plan:
        mark(name)
        stats[name] = fn()
        mark("gap", **stats[name])
        time.sleep(30)
    if a.plan == "full":
        # verification only: restart with a 30 s check interval
        d.stop()
        emb = C.embedder_keys(ctx.helper, md, load_timeout=120)
        C.write_config(d.root, emb, {"verify_interval": 30})
        d.start()
        PHASE["name"] = "vsettle"
        time.sleep(min(180, a.settle))
        mark("verify")
        time.sleep(L)
        mark("end")
    else:
        mark("end")
    smp.stop_.set()
    smp.join()
    d.stop()
    shutil.copyfile(d.root / "stderr-1.log", out / "stderr-1.log")
    if (d.root / "stderr-2.log").exists():
        shutil.copyfile(d.root / "stderr-2.log", out / "stderr-2.log")
    (out / "stats.json").write_text(json.dumps(stats, indent=1))
    print("done", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
