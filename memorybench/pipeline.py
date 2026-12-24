#!/usr/bin/env python3
"""The rest of the card's run after the first LoCoMo dialogue, detached from the head's session.

1. Waits for run locomo-conv26 to end, with the quota watchdog on.
2. Reads the seven-day utilisation of the gateway login named by QB_LOGIN (via `qb state`),
   projects the rest (LongMemEval oracle 30 ~ 0.25 of conv-26, conv-41 ~ 1.05 of it) and cuts
   conv-41's questions if the projection passes +10% of the start.
3. Runs LongMemEval oracle 30 (knowledge-update 15 + temporal-reasoning 15), then LoCoMo conv-41.
4. Watchdog: when the seven-day utilisation reaches START + 0.09 it kills the runs and the
   nights and writes logs/STOPPED (hard stop before +10%).
5. Dumps prompts, computes metrics, measures latency, snapshots every container's garden.
"""
import json, math, os, shutil, subprocess, sys, threading, time

E = os.environ.get("PASEKA_EVAL_ROOT", os.path.expanduser("~/.local/state/paseka/evals/memory-v0.2-2026-12"))
MB = os.path.join(E, "src", "memorybench")
LOG = os.path.join(E, "logs", "pipeline.log")
START = float(os.environ.get("QUOTA_START", "0.37"))
STOP_AT = START + 0.09
stopped = threading.Event()


def log(*a):
    line = time.strftime("%FT%TZ ", time.gmtime()) + " ".join(str(x) for x in a)
    with open(LOG, "a") as f:
        f.write(line + "\n")


def quota():
    out = subprocess.run(["qb", "--bearer-file", os.path.expanduser("~/.config/qb/credentials/qbd-bearer"),
                          "state"], capture_output=True, text=True).stdout
    with open(os.path.join(E, "logs", "quota.jsonl"), "a") as f:
        f.write(out.strip() + "\n")
    d = json.loads(out)
    for l in d["logins"]:
        if l["login"] == os.environ["QB_LOGIN"]:
            for w in l["windows"]:
                if w["name"] == "seven_day":
                    return w["used"]
    raise RuntimeError("no seven_day window")


def kill_all():
    subprocess.run(["pkill", "-f", "src/index.ts run -p paseka"])
    subprocess.run(["pkill", "-f", f"paseka-engine night --config {E}/containers/"])


def watchdog():
    while not stopped.is_set():
        try:
            u = quota()
            if u >= STOP_AT:
                log(f"WATCHDOG: seven_day {u} >= {STOP_AT:.2f}: hard stop")
                open(os.path.join(E, "logs", "STOPPED"), "w").write(f"{time.time()} seven_day={u}\n")
                kill_all()
                stopped.set()
                return
        except Exception as e:  # noqa: BLE001
            log("watchdog error", e)
        time.sleep(30)


def running(run_id):
    pat = f"run -p paseka .* -r {run_id}( |$)"
    return subprocess.run(["pgrep", "-f", "--", pat], capture_output=True).returncode == 0


def run(run_id, bench, sel, *extra):
    if stopped.is_set():
        log("skip", run_id, "(stopped)")
        return
    log("start", run_id, bench, sel, *extra)
    p = subprocess.run([os.path.join(E, "adapter", "run.sh"), run_id, bench, sel,
                        "--concurrency-answer", "3", "--concurrency-evaluate", "3", *extra])
    log("end", run_id, "exit", p.returncode, "seven_day", quota())


def main():
    threading.Thread(target=watchdog, daemon=True).start()
    log("pipeline start; START", START, "STOP_AT", STOP_AT)
    while running("locomo-conv26") and not stopped.is_set():
        time.sleep(20)
    u26 = quota()
    delta = max(u26 - START, 0.0)
    log("after conv-26: seven_day", u26, "delta", round(delta, 4))
    # projection of the rest, with a 0.01 margin for the readout's resolution and the head's own use
    room = 0.10 - 0.01 - delta - 0.25 * delta
    n41 = 193
    if delta > 0 and 1.05 * delta > room:
        n41 = max(0, min(193, math.floor(193 * room / (1.05 * delta))))
    log("projection: total", round(delta * 2.3, 4), "conv-41 questions", n41)
    sel41 = os.path.join(E, "selection", "locomo-conv-41.txt")
    if n41 < 193:
        ids = open(sel41).read().split()[:n41]
        sel41 = os.path.join(E, "selection", f"locomo-conv-41-first{n41}.txt")
        open(sel41, "w").write("\n".join(ids) + "\n")
    run("lme-oracle30", "longmemeval", os.path.join(E, "selection", "lme-oracle-30.txt"),
        "--concurrency-ingest", "3", "--concurrency-indexing", "3")
    if n41 > 0:
        run("locomo-conv41", "locomo", sel41)
    stopped.set()
    log("runs done; final seven_day", quota())
    env = dict(os.environ, LONGMEMEVAL_FILE="longmemeval_oracle.json")
    bun = os.path.join(E, "src", "tools", "node_modules", ".bin", "bun")
    runs = [r for r in ("locomo-conv26", "lme-oracle30", "locomo-conv41")
            if os.path.exists(os.path.join(MB, "data", "runs", r, "checkpoint.json"))]
    for r in runs:
        subprocess.run([bun, "run", "scripts/dump-prompts.ts", r], cwd=MB, env=env,
                       stdout=open(LOG, "a"), stderr=subprocess.STDOUT)
    with open(os.path.join(E, "metrics.json"), "w") as f:
        subprocess.run([sys.executable, "-I", os.path.join(E, "adapter", "analyze.py"), *runs], stdout=f)
    log("metrics written")
    for r in runs:
        subprocess.run([sys.executable, "-I", os.path.join(E, "adapter", "latency.py"), r, "3"],
                       stdout=open(LOG, "a"), stderr=subprocess.STDOUT)
    log("latency done")
    # snapshots: stop each stack, then copy its stores
    snap = os.path.join(E, "snapshots")
    os.makedirs(snap, exist_ok=True)
    sys.path.insert(0, os.path.join(E, "adapter"))
    import pstack
    for tag in sorted(os.listdir(os.path.join(E, "containers"))):
        if tag == "smoke":
            continue
        pstack.down(tag)
        d = os.path.join(E, "containers", tag)
        dst = os.path.join(snap, tag)
        os.makedirs(dst, exist_ok=True)
        for name in sorted(os.listdir(d)):
            if name.startswith(("garden.sqlite3", "memory.archive")) or name in (
                    "items.jsonl", "paseka.toml", "core.md", "search-latency.jsonl"):
                shutil.copy2(os.path.join(d, name), dst)
        if os.path.isdir(os.path.join(d, "night")):
            shutil.copytree(os.path.join(d, "night"), os.path.join(dst, "night"), dirs_exist_ok=True)
    log("snapshots done; pipeline end")


if __name__ == "__main__":
    main()
