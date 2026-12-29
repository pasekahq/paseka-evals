#!/usr/bin/env python3
"""Soak of the garden daemon `paseka-garden serve` with its encoder helper (stdlib only).

usage:
  soak.py run --ci DIR --bin DIR --e5 FILE --texts JSONL --work DIR --out DIR [options]
  soak.py summarize --out DIR          recompute OUT/soak.json from the files of a run

--ci     the product repository's ci/ directory (garden_e2e.py, garden_e2e_lib.py, garden_run.py,
         inbox_load.py); the soak uses its daemon, store and corpus helpers, so it follows the
         product at the commit under test (also from the environment variable PASEKA_CI)
--bin    paseka-garden and paseka-garden-embed (the static musl release binaries of that commit)
--e5     the converted e5-small weight file; --texts the synthetic texts (JSON strings with a
         `passage: ` / `query: ` prefix) the corpus is built from, deterministically

The schedule (all durations take s, m, h or d suffixes; fractions are of --duration):
  --duration 24h       load time; the end-of-run checks come after it
  --initial-facts 3000 seeded and indexed before the load starts
  --query-every 5s     one query, search and pointers in turn, short, medium and long texts
  --fact-every 60s     one new fact (propose; the night every --night-every turns it into a fact)
  --no-facts A:B       no new facts between fractions A and B (queries go on); default none
  --kill-every 30m     kill -9 of the helper, +-1/3 jitter, from --kills-from (default 0.5: the
                       first half has no kills, the helper's longevity phase); 0 = never
  --verify-every 1h    the daemon's content check of the weight file (garden.schedule.verify_interval)
  --judge-every 1h     a round of the scripted judge over C7 reconcile_take / reconcile_done, with
                       --judge-batch items and the fixed verdict mix --judge-mix; every
                       --judge-undo-every-th applied change is undone; 0 = off
  --sample-every 60s   daemon and helper /proc samples, health, store counts, CPU steal
  --warmup 2h          excluded from the memory slopes
  --stop-file PATH     touching it ends the load like SIGTERM

Stopping: SIGTERM, SIGINT or the stop file end the load at once; the end-of-run checks then run
(the night, waiting for the index up to --final-timeout, the reference bytes, the store's
integrity) and the summary is written from the data so far, its duration-dependent limits
scaled to the real duration. A second signal skips what is left of the end-of-run checks.

Every row is on disk as it happens: OUT/queries.csv (one per query), samples.jsonl,
kills.jsonl, judge.jsonl; OUT/hw/ holds the machine record. See soakstats.py for the summary.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import random
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import soakstats  # noqa: E402

JUDGE = "soak-scripted-judge/v1"
RELATIONS = ("compatible", "duplicate", "supersedes", "contradiction")
EXPECT = {  # what reconcile_done may answer for each verdict (C7 ReconcileApplied)
    "duplicate": {"merged", "not_applied", "stale"},
    "supersedes": {"superseded", "contradiction", "not_applied", "stale"},
    "contradiction": {"contradiction", "not_applied", "stale"},
}


class Abort(Exception):
    """A second stop signal: skip what is left of the end-of-run checks."""


# ----------------------------------------------------------------------------- arguments


def seconds(s: str) -> float:
    m = re.fullmatch(r"\s*([0-9]*\.?[0-9]+)\s*([smhd]?)\s*", str(s))
    if not m:
        raise argparse.ArgumentTypeError(f"not a duration: {s!r}")
    return float(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]


def span(s: str) -> tuple[float, float] | None:
    if s in ("", "none", "off"):
        return None
    a, _, b = s.partition(":")
    lo, hi = float(a), float(b)
    if not 0 <= lo < hi <= 1:
        raise argparse.ArgumentTypeError(f"not a window of fractions A:B with 0 <= A < B <= 1: {s!r}")
    return lo, hi


def mix(s: str) -> list[str]:
    out: list[str] = []
    for part in s.split(","):
        k, _, n = part.partition("=")
        if k.strip() not in RELATIONS:
            raise argparse.ArgumentTypeError(f"unknown relation {k!r} (one of {RELATIONS})")
        out += [k.strip()] * int(n)
    if not out:
        raise argparse.ArgumentTypeError("empty mix")
    return out


def parse(argv: list[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("summarize")
    s.add_argument("--out", type=Path, required=True)
    r = sub.add_parser("run")
    r.add_argument("--ci", type=Path, default=os.environ.get("PASEKA_CI"))
    for k in ("bin", "e5", "texts", "work", "out"):
        r.add_argument("--" + k, type=Path, required=True)
    r.add_argument("--seed", type=int, default=20261127)
    r.add_argument("--duration", type=seconds, default=seconds("24h"))
    r.add_argument("--initial-facts", type=int, default=3000)
    r.add_argument("--query-every", type=seconds, default=5.0)
    r.add_argument("--fact-every", type=seconds, default=60.0)
    r.add_argument("--night-every", type=seconds, default=600.0)
    r.add_argument("--no-facts", type=span, default=None)
    r.add_argument("--kill-every", type=seconds, default=1800.0)
    r.add_argument("--kills-from", type=float, default=0.5)
    r.add_argument("--recovery-timeout", type=seconds, default=90.0)
    r.add_argument("--verify-every", type=seconds, default=3600.0)
    r.add_argument("--judge-every", type=seconds, default=3600.0)
    r.add_argument("--judge-batch", type=int, default=10)
    r.add_argument("--judge-mix", type=mix, default=mix("compatible=4,duplicate=2,supersedes=2,contradiction=2"))
    r.add_argument("--judge-undo-every", type=int, default=4)
    r.add_argument("--sample-every", type=seconds, default=60.0)
    r.add_argument("--warmup", type=seconds, default=7200.0)
    r.add_argument("--settle", type=seconds, default=600.0,
                   help="skipped at the start of the no-facts phase in its slope")
    r.add_argument("--bucket", type=seconds, default=3600.0, help="latency table bucket")
    r.add_argument("--drift-limit", type=float, default=1.5, help="p95 last third / first third")
    r.add_argument("--mem-kb-per-h", type=float, default=soakstats.DEFAULT_MEM_KB_PER_H)
    r.add_argument("--index-timeout", type=seconds, default=7200.0)
    r.add_argument("--final-timeout", type=seconds, default=3600.0)
    r.add_argument("--stop-file", type=Path)
    r.add_argument("--no-reference", action="store_true", help="skip the byte check of every vector")
    a = ap.parse_args(argv)
    if a.cmd == "run" and not a.ci:
        ap.error("--ci (or PASEKA_CI) is required: the product repository's ci/ directory")
    return a


# ----------------------------------------------------------------------------- the machine


def sh(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError) as e:
        return f"unavailable: {e}\n"


def record_hw(d: Path, when: str) -> None:
    """The machine as found: CPU, memory, kernel, virtualisation and the CPU counters (steal)
    at the start and the end. No host name (uname without -n)."""
    d.mkdir(parents=True, exist_ok=True)
    if when == "start":
        (d / "lscpu.txt").write_text(sh(["lscpu"]))
        (d / "machine.txt").write_text(
            "uname: " + sh(["uname", "-srmv"]) + "nproc: " + sh(["nproc"]) + "virt: " + sh(["systemd-detect-virt"])
            + "python: " + sys.version.split()[0] + "\n\n" + sh(["free", "-m"]) + "\n" + sh(["swapon", "--show"])
            + "\n" + read("/etc/os-release") + "\ncgroup controllers: " + read("/sys/fs/cgroup/cgroup.controllers"))
    for name, src in (("meminfo", "/proc/meminfo"), ("proc_stat", "/proc/stat"), ("loadavg", "/proc/loadavg"),
                      ("uptime", "/proc/uptime"), ("vmstat", "/proc/vmstat")):
        (d / f"{name}-{when}.txt").write_text(read(src))


def read(p: str) -> str:
    try:
        return Path(p).read_text()
    except OSError:
        return ""


class Cpu:
    """Busy and steal shares of all CPUs between two samples, from /proc/stat."""

    def __init__(self):
        self.prev = self.now()

    @staticmethod
    def now() -> list[int] | None:
        for line in read("/proc/stat").splitlines():
            if line.startswith("cpu "):
                return [int(x) for x in line.split()[1:]]
        return None

    def sample(self) -> dict:
        cur = self.now()
        prev, self.prev = self.prev, cur
        if not cur or not prev:
            return {}
        d = [b - a for a, b in zip(prev, cur)]
        total = sum(d[:8]) or 1
        idle = d[3] + d[4]
        return {"steal_pct": round(100 * d[7] / total, 4), "busy_pct": round(100 * (total - idle) / total, 3),
                "iowait_pct": round(100 * d[4] / total, 3)}


def status_kb(pid: int) -> dict:
    out = {}
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        k, _, v = line.partition(":")
        if k in ("VmRSS", "RssAnon", "RssFile", "RssShmem", "VmData", "VmSwap"):
            out[k] = int(v.split()[0])
    return out


def smaps_heap(pid: int) -> tuple[int, int]:
    """Rss of the [heap] mapping (brk) and of the anonymous mappings without a name (mmap'd
    allocations), in kB."""
    heap = anon = 0
    name = None
    for line in Path(f"/proc/{pid}/smaps").read_text().splitlines():
        first = line.split(None, 5)
        if first and re.fullmatch(r"[0-9a-f]+-[0-9a-f]+", first[0]):
            name = first[5].strip() if len(first) > 5 else ""
        elif line.startswith("Rss:"):
            kb = int(line.split()[1])
            if name == "[heap]":
                heap += kb
            elif name == "":
                anon += kb
    return heap, anon


def mem_sample(C, pid: int | None) -> dict | None:
    """The lib's /proc sample with the breakdown that tells data from the rest: RssAnon,
    RssFile, the heap and the anonymous mappings."""
    base = C.safe_sample(pid)
    if base is None:
        return None
    try:
        st = status_kb(pid)
        heap, anon = smaps_heap(pid)
    except (OSError, ValueError):
        return base
    base.update({"rss_anon_kb": st.get("RssAnon"), "rss_file_kb": st.get("RssFile"),
                 "rss_shmem_kb": st.get("RssShmem"), "vm_data_kb": st.get("VmData"),
                 "heap_kb": heap, "anon_mmap_kb": anon})
    return base


def pid_gone(pid: int) -> bool:
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return fields[0] in ("Z", "X")
    except (OSError, IndexError):
        return True


# ----------------------------------------------------------------------------- store (read only)


def store_counts(db: Path) -> dict:
    """Counts read on the live store in a short read-only transaction (WAL: the daemon's writer
    is not blocked)."""
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10) as c:
        one = lambda sql: c.execute(sql).fetchone()[0]  # noqa: E731
        out = {"facts_versions": one("SELECT count(*) FROM facts"),
               "facts_current": one("SELECT count(*) FROM facts WHERE superseded_at IS NULL"),
               "vectors": one("SELECT count(*) FROM fact_vectors"),
               # the rows of the daemon's resident matrix: current facts the night's judge let in
               "matrix_rows": one("SELECT count(*) FROM fact_vectors v JOIN facts f ON f.seq = v.fact "
                                  "WHERE f.superseded_at IS NULL AND f.sensitivity != 'secret' AND NOT EXISTS "
                                  "(SELECT 1 FROM reconcile_queue q WHERE q.fact = f.id)")}
        try:
            out["judgements"] = one("SELECT count(*) FROM reconcile_judgement")
        except sqlite3.Error:
            pass
        checks = c.execute("SELECT passed_at, failed_at FROM model_checks").fetchall()
    return out, [list(x) for x in checks]


def ro(db: Path, sql: str, *args) -> list[tuple]:
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10) as c:
        return c.execute(sql, args).fetchall()


# ----------------------------------------------------------------------------- the load


class QueryLog:
    """queries.csv: one row per query, flushed at once and fsynced every minute, so a run that
    is cut keeps every row up to the cut."""

    FIELDS = ["t", "t_rel", "kind", "bucket", "ms", "ok", "lexical_only", "phase", "error"]

    def __init__(self, path: Path):
        new = not path.exists()
        self.f = open(path, "a", encoding="utf-8", newline="")
        self.w = csv.writer(self.f)
        if new:
            self.w.writerow(self.FIELDS)
        self.lock = threading.Lock()
        self.synced = time.monotonic()

    def row(self, *values) -> None:
        with self.lock:
            self.w.writerow(values)
            self.f.flush()
            if time.monotonic() - self.synced > 60:
                os.fsync(self.f.fileno())
                self.synced = time.monotonic()

    def close(self) -> None:
        with self.lock:
            self.f.flush()
            os.fsync(self.f.fileno())
            self.f.close()


class Load(threading.Thread):
    def __init__(self, C, sock: str, queries: list[dict], every: float, seed: int, log: QueryLog, rel, phase):
        super().__init__(daemon=True, name="load")
        self.C, self.sock, self.qs, self.every, self.r = C, sock, queries, every, random.Random(seed)
        self.log, self.rel, self.phase = log, rel, phase
        self.stop_ = threading.Event()

    def run(self) -> None:
        n = 0
        ops = ("search", "pointers")
        while not self.stop_.is_set():
            qy = self.r.choice(self.qs)
            op = ops[n % 2]
            t = time.time()
            t_rel = self.rel()
            ans, sec, err = self.C.timed_search(self.sock, op, qy["text"])
            self.log.row(round(t, 3), round(t_rel, 3), op, qy["tokens_class"], round(sec * 1000, 3),
                         0 if err else 1, 1 if ans and ans.get("lexical_only") else 0, self.phase(t_rel),
                         (err or "")[:200])
            n += 1
            self.stop_.wait(self.every)


class Jsonl:
    def __init__(self, path: Path):
        self.f = open(path, "a", encoding="utf-8")

    def write(self, row: dict) -> None:
        self.f.write(json.dumps(row, ensure_ascii=False) + "\n")
        self.f.flush()
        os.fsync(self.f.fileno())

    def close(self) -> None:
        self.f.close()


# ----------------------------------------------------------------------------- steps


def propose(C, sock: str, p: dict, counts: dict) -> str:
    """One propose, classified: `seeded`, `secret` (refused by the edge's secret screen,
    reason secret_value: expected for a few synthetic texts, ADR-0055), `other` or `errors`."""
    try:
        ans = C.propose(sock, p["entity"], p["text"])
    except (C.Failure, OSError) as e:
        counts["errors"] += 1
        counts.setdefault("error_samples", []).append(str(e)[:200])
        return "errors"
    if ans.get("status") == "seeded":
        k = "seeded"
    elif ans.get("status") == "rejected" and ans.get("reason") == "secret_value":
        k = "secret"
    else:
        k = "other"
        counts.setdefault("other_samples", []).append({"i": p["i"], "status": ans.get("status"),
                                                       "reason": ans.get("reason")})
    counts[k] += 1
    return k


def measure_recovery(C, d, probe: str, timeout: float) -> dict:
    """kill -9 of the helper, then the real time to dense answers: probe searches every 0.1 s
    until one is answered without `lexical_only` (C7 SearchResponse: the dense side answered)
    after the killed helper is gone. Also when `health` first said `down`, `ready` again, and
    when the new helper appeared. `health_first` is `health.dense` right after the kill: the
    state the old `wait_dense("ready")` check stopped at."""
    hp = d.helper_pid()
    ev: dict = {"old_pid": hp}
    if not hp:
        ev["error"] = "no helper running"
        return ev
    t0 = time.monotonic()
    try:
        os.kill(hp, 9)
    except ProcessLookupError:
        ev["error"] = "helper gone before the kill"
        return ev
    try:
        ev["health_first"] = d.health().get("dense")
    except (C.Failure, OSError) as e:
        ev["health_first"] = f"error: {e}"
    ev["legacy_wait_dense_s"] = time.monotonic() - t0 if ev["health_first"] == "ready" else None
    gone = down = ready = new = dense = first_lex = None
    lex = probes = errors = early = 0
    while time.monotonic() - t0 < timeout:
        el = time.monotonic() - t0
        if gone is None and pid_gone(hp):
            gone = el
        try:
            h = d.health().get("dense")
        except (C.Failure, OSError):
            h = None
        if h == "down" and down is None:
            down = el
        if h == "ready" and down is not None and ready is None:
            ready = el
        if ev["legacy_wait_dense_s"] is None and h == "ready":
            ev["legacy_wait_dense_s"] = el
        p = d.helper_pid()
        if p and p != hp and new is None:
            new, ev["new_pid"] = el, p
        started = time.monotonic() - t0
        ans, _, err = C.timed_search(d.sock, "search", probe)
        probes += 1
        if err:
            errors += 1
        elif ans.get("lexical_only"):
            lex += 1
            first_lex = first_lex if first_lex is not None else started
        elif gone is None:
            early += 1  # answered by the helper before the SIGKILL took effect
        else:
            dense = time.monotonic() - t0
            break
        time.sleep(0.1)
    ev.update({"old_gone_s": gone, "health_down_s": down, "health_ready_s": ready, "new_helper_s": new,
               "first_lexical_s": first_lex, "dense_answer_s": dense, "probes": probes,
               "lexical_answers": lex, "probe_errors": errors, "dense_before_gone": early})
    return ev


def undo(C, d, db: Path, cid: int, kind: str, second: bool) -> dict:
    """reconcile_undo of one change: its state is `undone`, and a merge or supersede wrote its
    retracted fact back as a current version; with `second`, the same undo again must be refused
    with invalid_request."""
    u: dict = {"change_id": cid, "applied": kind}
    try:
        ch = C.call(d.sock, "reconcile_undo", {"change_id": cid})[0]["change"]
        u["state"] = ch.get("state")
        ok = ch.get("state") == "undone" and ch.get("undone_at") is not None
        if kind in ("merged", "superseded"):
            restored = ch.get("restored")
            cur = ro(db, "SELECT count(*) FROM facts WHERE id = ? AND superseded_at IS NULL", restored) if restored else [(0,)]
            u["restored"] = restored
            u["restored_current"] = cur[0][0] == 1
            ok = ok and u["restored_current"]
        u["ok"] = ok
    except (C.Failure, OSError) as e:
        u.update({"ok": False, "error": str(e)[:300]})
    if second:
        try:
            C.call(d.sock, "reconcile_undo", {"change_id": cid})
            u["second_refused"] = False
        except C.Failure as e:
            u["second_refused"] = "invalid_request" in str(e)
    return u


def let_in(C, d, db: Path, timeout: float, stopped) -> dict:
    """Every seeded fact through the night's judge without a verdict: a fact waiting for it is hidden from every
    search and has no row in the resident matrix (paseka ADR-0096 section 1). First each needs its hints, which
    the worker makes after the vectors."""
    t = time.monotonic()
    judged = 0
    while True:
        judged += C.judge(d.sock)
        left = ro(db, "SELECT count(*) FROM reconcile_queue")[0][0]
        if not left or stopped() or not d.alive() or time.monotonic() - t > timeout:
            return {"judged": judged, "judge_waiting": left, "judged_s": round(time.monotonic() - t, 1)}
        time.sleep(2)


def judge_round(C, d, state: dict, a, db: Path) -> dict:
    """One round of the scripted judge over C7: reconcile_take, verdicts from the fixed mix,
    reconcile_done, then the checks (outcomes, review, idempotent re-send, undo of a sample,
    audit rows). The facts beyond the batch are let in without a verdict, so that searches see them."""
    row: dict = {}
    # The changes sampled in the previous round are undone now, a round later, as an owner or
    # agent would; an undo in the very second of its judgement hits a product edge case of its
    # own (see README, "Findings").
    undos = [undo(C, d, db, cid, kind, second=(i == 0)) for i, (cid, kind) in enumerate(state["pending"])]
    state["pending"] = []
    row["undos"] = undos
    taken = C.call(d.sock, "reconcile_take", {"limit": a.judge_batch})[0]["items"]
    row["items"] = len(taken)
    if not taken:
        return row
    items, rels = [], {}
    for it in taken:
        rel = a.judge_mix[state["n"] % len(a.judge_mix)]
        state["n"] += 1
        verdicts = [] if rel == "compatible" else [
            {"hint": it["hints"][0]["fact_id"], "relation": rel, "note": f"scripted soak verdict: {rel}"}]
        items.append({"fact_id": it["fact"]["fact_id"], "verdicts": verdicts})
        rels[rel] = rels.get(rel, 0) + 1
    done = C.call(d.sock, "reconcile_done", {"judge": JUDGE, "items": items,
                                            "stats": {"calls": 1, "tokens_in": 200 * len(items),
                                                      "tokens_out": 20 * len(items)}})[0]
    sent = sum(len(i["verdicts"]) for i in items)
    state["verdicts"] += sent
    applied: dict[str, int] = {}
    bad, changes = [], []
    for it in done["items"]:
        for o in it["outcomes"]:
            applied[o["applied"]] = applied.get(o["applied"], 0) + 1
            if o["applied"] not in EXPECT[o["relation"]]:
                bad.append(o)
            if o["applied"] in ("merged", "superseded", "contradiction"):
                if "change_id" not in o:
                    bad.append({"missing change_id": o})
                else:
                    changes.append((o["change_id"], o["applied"]))
    row.update({"relations": rels, "verdicts": sent, "applied": applied, "bad_outcomes": bad[:10]})
    listed = {c["change_id"] for c in C.call(d.sock, "reconcile_review", {"limit": 200})[0]["changes"]}
    row["not_in_review"] = [cid for cid, _ in changes if cid not in listed]
    # Idempotency: the first item again answers its stored outcomes.
    again = C.call(d.sock, "reconcile_done", {"judge": JUDGE, "items": [items[0]]})[0]
    row["resend_same"] = again["items"][0]["outcomes"] == done["items"][0]["outcomes"]
    for cid, kind in changes:
        state["applied"] += 1
        if a.judge_undo_every > 0 and state["applied"] % a.judge_undo_every == 0:
            state["pending"].append((cid, kind))
    row["audit_rows"] = ro(db, "SELECT count(*) FROM reconcile_judgement WHERE judge = ?", JUDGE)[0][0]
    row["verdicts_total"] = state["verdicts"]
    row["let_in"] = C.judge(d.sock)
    row["health"] = d.health().get("reconcile")
    return row


# ----------------------------------------------------------------------------- the run


class Stopper:
    def __init__(self, stop_file: Path | None):
        self.ev = threading.Event()
        self.reason: str | None = None
        self.stop_file = stop_file
        self.final = False
        self.skip_final = False

    def handler(self, signum, _frame) -> None:
        name = signal.Signals(signum).name
        if not self.ev.is_set():
            self.reason = name
            self.ev.set()
            print(f"soak: {name}: ending the load, then the end-of-run checks and the summary", flush=True)
        else:
            self.skip_final = True
            print(f"soak: {name} again: skipping what is left of the end-of-run checks", flush=True)
            if self.final:
                raise Abort(name)

    def poll(self) -> bool:
        if not self.ev.is_set() and self.stop_file and self.stop_file.exists():
            self.reason = "stop-file"
            self.ev.set()
        return self.ev.is_set()


def link_or_copy(src: Path, dst: Path) -> None:
    """The weight file into a model directory: a hard link when it can (the daemon and the
    soak never write it), else a copy."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    try:
        os.link(src, dst)
    except OSError:
        shutil.copyfile(src, dst)


def run(a: argparse.Namespace) -> int:
    sys.path.insert(0, str(a.ci.resolve()))
    import garden_e2e as S  # noqa: E402  (the product's e2e scenarios, read only)
    import garden_e2e_lib as C  # noqa: E402

    out = a.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    (out / "driver.pid").write_text(f"{os.getpid()}\n")
    stop = Stopper(a.stop_file.resolve() if a.stop_file else None)
    signal.signal(signal.SIGTERM, stop.handler)
    signal.signal(signal.SIGINT, stop.handler)
    mono0, wall0 = time.monotonic(), time.time()
    record_hw(out / "hw", "start")

    # The repo's scenario context, with the attributes only its other scenarios read.
    a.other, a.bge, a.fixtures, a.runner, a.passages_1s = a.e5, None, a.work, "machine", 0
    ctx = S.Ctx(a)
    md = ctx.work / "soak" / "model"
    link_or_copy(ctx.models[S.E5], md / "model.paseka-infer")
    link_or_copy(ctx.models[S.E5], ctx.work / f"sound-{S.E5}" / "model.paseka-infer")
    # setsid: a signal to the driver's process group does not reach the daemon.
    d = S.new_daemon(ctx, "soak", md, {"verify_interval": int(a.verify_every)}, prefix=["setsid"])
    db = d.root / "store" / "garden.sqlite3"
    D = a.duration
    cfg = {
        "duration_s": D, "initial_facts": a.initial_facts, "query_every_s": a.query_every,
        "fact_every_s": a.fact_every, "night_every_s": a.night_every, "no_facts": a.no_facts,
        "kill_every_s": a.kill_every, "kills_from": a.kills_from, "recovery_timeout_s": a.recovery_timeout,
        "verify_every_s": a.verify_every, "judge_every_s": a.judge_every, "judge_batch": a.judge_batch,
        "judge_mix": a.judge_mix, "judge_undo_every": a.judge_undo_every, "sample_every_s": a.sample_every,
        "warmup_s": a.warmup, "settle_s": a.settle, "bucket_s": a.bucket, "drift_limit": a.drift_limit,
        "mem_kb_per_h": a.mem_kb_per_h, "index_timeout_s": a.index_timeout, "final_timeout_s": a.final_timeout,
        "seed": a.seed, "no_reference": a.no_reference, "stop_file": str(a.stop_file) if a.stop_file else None,
        "binaries_sha256": {n: sha256(ctx.daemon.parent / n) for n in ("paseka-garden", "paseka-garden-embed")},
        "model_sha256": sha256(ctx.models[S.E5]),
    }
    meta = {"config": cfg, "wall_start": wall0, "argv": sys.argv[1:]}
    (out / "run.json").write_text(json.dumps(meta, indent=1))

    log = samples = kills_log = judge_log = load = None
    load_rel0 = None
    reason = None
    final: dict = {"checks": []}
    props = {"seeded": 0, "secret": 0, "other": 0, "errors": 0}
    try:
        d.start(ready_timeout=120)
        pid0 = d.proc.pid
        # Seeding (F9: refusals by the secret screen are counted apart, not failed).
        fill = {"rows": 0, "seeded": 0, "secret": 0, "other": 0, "errors": 0}
        t = time.monotonic()
        for p in ctx.passages[:a.initial_facts]:
            if stop.poll():
                break
            fill["rows"] += 1
            k = propose(C, d.sock, p, fill)
            if k == "secret":
                fill.setdefault("secret_rows", []).append(p["i"])
        fill["night"] = C.night(d.sock)
        fill["propose_s"] = round(time.monotonic() - t, 1)
        fill["indexed_s"] = None
        t = time.monotonic()
        while not stop.poll() and time.monotonic() - t < a.index_timeout and d.alive():
            f, v = S.counts(d.root)
            if f and v >= f:
                fill["indexed_s"] = round(time.monotonic() - t, 1)
                break
            stop.ev.wait(5)
        if fill["indexed_s"] is not None:
            fill.update(let_in(C, d, db, a.index_timeout, stop.poll))
        (out / "fill.json").write_text(json.dumps(fill, indent=1))

        # The load.
        load_rel0 = time.monotonic()
        meta["wall_load_start"] = time.time()
        (out / "run.json").write_text(json.dumps(meta, indent=1))
        rel = lambda: time.monotonic() - load_rel0  # noqa: E731
        kill_at = a.kills_from * D if a.kill_every > 0 else float("inf")

        def facts_on(t_rel: float) -> bool:
            return not (a.no_facts and a.no_facts[0] * D <= t_rel < a.no_facts[1] * D)

        def phase(t_rel: float) -> str:
            return ("kills" if t_rel >= kill_at else "no-kills") + ("" if facts_on(t_rel) else "+no-facts")

        log = QueryLog(out / "queries.csv")
        samples, kills_log, judge_log = Jsonl(out / "samples.jsonl"), Jsonl(out / "kills.jsonl"), Jsonl(out / "judge.jsonl")
        load = Load(C, d.sock, ctx.queries, a.query_every, a.seed + 1, log, rel, phase)
        r = random.Random(a.seed)
        rows = iter(ctx.passages[a.initial_facts:])
        probe = next(q["text"] for q in ctx.queries if q["tokens_class"] == "short")
        cpu = Cpu()
        jstate = {"n": 0, "applied": 0, "verdicts": 0, "pending": []}
        next_fact = next_sample = 0.0
        next_night = a.night_every
        next_kill = kill_at + r.uniform(0, a.kill_every) if a.kill_every > 0 else float("inf")
        next_judge = a.judge_every if a.judge_every > 0 else float("inf")
        added = 0
        if not stop.poll():
            load.start()
        while True:
            now = rel()
            if stop.poll():
                reason = stop.reason
                break
            if now >= D:
                reason = "timer"
                break
            if not d.alive():
                reason = "daemon exited"
                break
            if now >= next_fact:
                if facts_on(now):
                    p = next(rows, None)
                    if p:
                        propose(C, d.sock, p, props)
                        added += 1
                next_fact += a.fact_every
            if now >= next_night:
                try:
                    C.night(d.sock)
                    if a.judge_every <= 0:  # no judge rounds to let the new facts in
                        C.judge(d.sock)
                except (C.Failure, OSError) as e:
                    props["errors"] += 1
                    props.setdefault("error_samples", []).append(f"night: {e}"[:200])
                next_night += a.night_every
            if now >= next_kill:
                ev = {"t_rel": round(now, 3), "t": time.time()}
                try:
                    ev.update(measure_recovery(C, d, probe, a.recovery_timeout))
                except Exception as e:  # noqa: BLE001  (recorded, the soak goes on)
                    ev["error"] = repr(e)[:300]
                kills_log.write(ev)
                next_kill = rel() + r.uniform(2 / 3, 4 / 3) * a.kill_every
            if now >= next_judge:
                ev = {"t_rel": round(now, 3), "t": time.time()}
                try:
                    ev.update(judge_round(C, d, jstate, a, db))
                except Exception as e:  # noqa: BLE001
                    ev["error"] = repr(e)[:300]
                judge_log.write(ev)
                next_judge += a.judge_every
            if now >= next_sample:
                row = {"t_rel": round(now, 3), "t": time.time(), "phase": phase(now),
                       "daemon_pid": d.proc.pid if d.alive() else None, "daemon": mem_sample(C, d.proc.pid),
                       "helper_pid": d.helper_pid(), "mem_available_kb": C.meminfo().get("MemAvailable"),
                       "cpu": cpu.sample(), "added": added,
                       "proposes": {k: props[k] for k in ("seeded", "secret", "other", "errors")}}
                row["helper"] = mem_sample(C, row["helper_pid"])
                try:
                    row["health"] = d.health()
                    row["store"], row["checks"] = store_counts(db)
                except (C.Failure, OSError, sqlite3.Error) as e:
                    row["error"] = str(e)[:300]
                samples.write(row)
                next_sample += a.sample_every
            stop.ev.wait(0.5)
        load_s = rel()
        load.stop_.set()
        if load.is_alive():
            load.join(30)
        print(f"soak: load ended after {round(load_s / 3600, 3)} h ({reason})", flush=True)
        (out / "stop.json").write_text(json.dumps({
            "reason": reason, "load_seconds": load_s, "wall_end": time.time(), "daemon_alive": d.alive(),
            "daemon_starts": d.starts, "daemon_pid_same": d.alive() and d.proc.pid == pid0,
            "proposes": props, "facts_added": added}, indent=1))

        # End of run: the night, the index, then the daemon's stop and the byte check.
        stop.final = True
        if not stop.skip_final and d.alive():
            C.night(d.sock)
            t = time.monotonic()
            final["indexed_after_s"] = None
            while time.monotonic() - t < a.final_timeout and d.alive() and not stop.skip_final:
                f, v = S.counts(d.root)
                if f and v >= f:
                    final["indexed_after_s"] = round(time.monotonic() - t, 1)
                    break
                time.sleep(5)
            if a.judge_every > 0:
                final["judge_audit_rows"] = ro(db, "SELECT count(*) FROM reconcile_judgement WHERE judge = ?", JUDGE)[0][0]
            dims = ro(db, "SELECT DISTINCT dim FROM fact_vectors")
            final["dim"] = dims[0][0] if len(dims) == 1 else None
        final["daemon_alive_before_stop"] = d.alive()
        d.stop()
        final["daemon_exit"] = d.proc.returncode if d.proc else None
        if not stop.skip_final and not a.no_reference:
            res = C.Result("soak-final")
            final["reference"] = S.reference_check(res, ctx, d.root, S.E5)
            final["checks"] += res.checks
    except Abort as e:
        final["aborted"] = f"second {e}"
    except Exception as e:  # noqa: BLE001  (a harness failure is a failed run, with its reason)
        final.setdefault("checks", []).append({"name": "soak ran to the end", "pass": False, "value": repr(e)[:500],
                                               "limit": "no exception", "informational": False})
        if not (out / "stop.json").exists():
            (out / "stop.json").write_text(json.dumps({
                "reason": f"exception: {e!r}"[:300], "load_seconds": (time.monotonic() - load_rel0) if load_rel0 else 0.0,
                "wall_end": time.time(), "daemon_alive": d.alive(), "daemon_starts": d.starts}, indent=1))
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        signal.signal(signal.SIGINT, signal.SIG_DFL)
        if load and load.is_alive():
            load.stop_.set()
            load.join(30)
        d.stop()
        for f in (log, samples, kills_log, judge_log):
            if f:
                f.close()
        try:
            (out / "daemon-stderr.log").write_text(d.stderr())
        except OSError:
            pass
        record_hw(out / "hw", "end")
    stopj = soakstats.load_json(out / "stop.json") or {}
    stopj["driver_s_total"] = round(time.monotonic() - mono0, 1)
    (out / "stop.json").write_text(json.dumps(stopj, indent=1))
    (out / "final.json").write_text(json.dumps(final, indent=1, default=str))
    doc = soakstats.summarize(out)
    soakstats.print_summary(doc)
    return 0 if doc["pass"] else 1


def sha256(p: Path) -> str | None:
    import hashlib
    try:
        h = hashlib.sha256()
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def main(argv: list[str]) -> int:
    a = parse(argv)
    if a.cmd == "summarize":
        doc = soakstats.summarize(a.out)
        soakstats.print_summary(doc)
        return 0 if doc["pass"] else 1
    return run(a)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
