"""The soak's summary, computed only from the files the driver writes as it goes (stdlib only).

``soak.py`` calls ``summarize(OUT)`` at the end of a run, also one ended early by SIGTERM,
SIGINT or the stop file; ``soak.py summarize --out OUT`` recomputes it from the files after a
driver that could not finish (SIGKILL, a reboot). Every duration comes from ``t_rel``, seconds
on the driver's monotonic clock since the load started, never from the wall clock, so a step of
the system clock does not change it.

Files of OUT read here:
  run.json            the configuration and the planned schedule
  stop.json           why and when the load ended (absent after a SIGKILL of the driver)
  fill.json           the seeding step
  queries.csv         one row per query of the load
  samples.jsonl       one row per sample (daemon, helper, store, CPU steal)
  kills.jsonl         one row per helper kill with its recovery measurement
  judge.jsonl         one row per round of the scripted judge
  final.json          the end-of-run checks (absent when the run was aborted before them)
  daemon-stderr.log   the daemon's stderr
"""

from __future__ import annotations

import csv
import json
import math
import time
from pathlib import Path

# The first soak's memory criterion: at most 2 MiB of growth, beyond the data, over its 22 h
# window. Scaled to the window a run really had, as a rate.
DEFAULT_MEM_KB_PER_H = 2048 / 22


# ----------------------------------------------------------------------------- small helpers


def pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, int(round(p / 100 * (len(s) - 1))))]


def slope(xs: list[float], ys: list[float]) -> float:
    """Least-squares slope of ys over xs (0 with fewer than two points)."""
    n = len(xs)
    if n < 2:
        return 0.0
    mx, my = sum(xs) / n, sum(ys) / n
    den = sum((x - mx) ** 2 for x in xs) or 1.0
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den


def rnd(x, nd: int = 2):
    return None if x is None else round(x, nd)


def jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except ValueError:  # a torn last line of a killed driver
            continue
    return rows


def load_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def queries(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    with open(path, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            try:
                out.append({"t_rel": float(r["t_rel"]), "kind": r["kind"], "bucket": r["bucket"],
                            "ms": float(r["ms"]), "ok": r["ok"] == "1", "lexical_only": r["lexical_only"] == "1",
                            "phase": r.get("phase", "")})
            except (KeyError, ValueError, TypeError):
                continue  # a torn last line
    return out


class Checks:
    def __init__(self):
        self.rows: list[dict] = []

    def add(self, name: str, ok: bool, value=None, limit=None, *, scaled: str | None = None,
            informational: bool = False) -> bool:
        """One check. ``scaled`` says how its limit or count follows the run's real duration
        (so a shortened run is not compared with a full one); ``informational`` checks are
        recorded but do not decide the run."""
        row = {"name": name, "pass": bool(ok), "value": value, "limit": limit, "informational": informational}
        if scaled:
            row["scaled"] = scaled
        self.rows.append(row)
        return ok


# ----------------------------------------------------------------------------- parts


def latency(rows: list[dict], load_s: float, bucket_s: float, drift_limit: float, ck: Checks) -> dict:
    ok = [r for r in rows if r["ok"]]
    dense = [r for r in ok if not r["lexical_only"]]
    kinds = sorted({r["kind"] for r in rows})

    def stats(sel: list[dict]) -> dict:
        ms = [r["ms"] for r in sel]
        return {"n": len(ms), "p50": rnd(pct(ms, 50)), "p95": rnd(pct(ms, 95)), "p99": rnd(pct(ms, 99)),
                "max": rnd(max(ms, default=None))}

    hourly = []
    nb = max(1, math.ceil(load_s / bucket_s)) if load_s > 0 else 0
    for b in range(nb):
        lo, hi = b * bucket_s, (b + 1) * bucket_s
        sel = [r for r in rows if lo <= r["t_rel"] < hi]
        row = {"bucket": b, "from_s": round(lo), "to_s": round(min(hi, load_s)),
               "errors": sum(not r["ok"] for r in sel), "lexical_only": sum(r["lexical_only"] for r in sel)}
        for k in kinds:
            row[k] = stats([r for r in sel if r["kind"] == k and r["ok"] and not r["lexical_only"]])
        hourly.append(row)

    third = load_s / 3
    drift = {}
    for k in kinds:
        first = [r["ms"] for r in dense if r["kind"] == k and r["t_rel"] < third]
        last = [r["ms"] for r in dense if r["kind"] == k and r["t_rel"] >= 2 * third]
        d = {"first_third": {"n": len(first), "p50": rnd(pct(first, 50)), "p95": rnd(pct(first, 95)),
                             "p99": rnd(pct(first, 99))},
             "last_third": {"n": len(last), "p50": rnd(pct(last, 50)), "p95": rnd(pct(last, 95)),
                            "p99": rnd(pct(last, 99))}}
        if first and last and pct(first, 95):
            d["p95_ratio"] = rnd(pct(last, 95) / pct(first, 95), 3)
            d["p50_ratio"] = rnd(pct(last, 50) / pct(first, 50), 3) if pct(first, 50) else None
        drift[k] = d

    errs = [r for r in rows if not r["ok"]]
    ck.add("every query answered", not errs, len(errs), 0)
    s95 = pct([r["ms"] for r in dense if r["kind"] == "search"], 95)
    ck.add("search p95 over the run (dense answers)", s95 is not None and s95 <= 150, rnd(s95), 150)
    for k in kinds:
        d = drift[k]
        enough = d["first_third"]["n"] >= 30 and d["last_third"]["n"] >= 30
        ratio = d.get("p95_ratio")
        ck.add(f"{k} p95 drift, last third / first third of the run", enough and ratio is not None
               and ratio <= drift_limit, ratio, drift_limit,
               scaled=f"thirds of the real load time ({round(load_s / 3600, 2)} h)",
               informational=not enough)
    return {"overall": {k: stats([r for r in dense if r["kind"] == k]) for k in kinds},
            "by_bucket_class": {f"{k}/{c}": stats([r for r in dense if r["kind"] == k and r["bucket"] == c])
                                for k in kinds for c in sorted({r["bucket"] for r in rows})},
            "queries": len(rows), "errors": len(errs), "lexical_only": sum(r["lexical_only"] for r in rows),
            "bucket_seconds": bucket_s, "hourly": hourly, "drift": drift}


def window(samples: list[dict], lo: float, hi: float, who: str) -> list[dict]:
    return [s for s in samples if lo <= s["t_rel"] <= hi and s.get(who)]


def mem_part(sel: list[dict], who: str, keys: tuple[str, ...]) -> dict:
    ts = [s["t_rel"] for s in sel]
    out = {"samples": len(sel), "hours": rnd((ts[-1] - ts[0]) / 3600 if len(ts) > 1 else 0, 3)}
    for k in keys:
        ys = [s[who].get(k) for s in sel]
        if any(y is None for y in ys) or not ys:
            continue
        out[k] = {"first": ys[0], "last": ys[-1], "min": min(ys), "max": max(ys),
                  "slope_kb_per_h": rnd(slope(ts, ys) * 3600)}
    return out


def memory(run: dict, samples: list[dict], load_s: float, kills: list[dict], ck: Checks) -> dict:
    cfg = run["config"]
    rate = cfg.get("mem_kb_per_h") or DEFAULT_MEM_KB_PER_H
    dim = (load_json(Path(run["out"]) / "final.json") or {}).get("dim") or cfg.get("dim") or 384
    row_kb = dim * 4 / 1024
    warm = min(cfg["warmup_s"], 0.1 * cfg["duration_s"]) if cfg["warmup_s"] >= cfg["duration_s"] / 2 else cfg["warmup_s"]
    out: dict = {"limit_kb_per_h": rnd(rate, 1), "warmup_s": warm, "matrix_row_kb": rnd(row_kb, 3)}
    dkeys = ("rss_kb", "dirty_kb", "anon_kb", "rss_anon_kb", "rss_file_kb", "heap_kb", "anon_mmap_kb",
             "vm_data_kb", "hwm_kb")

    # Daemon over the window after warm-up.
    win = window(samples, warm, load_s, "daemon")
    d = mem_part(win, "daemon", dkeys)
    if len(win) >= 10:
        ts = [s["t_rel"] for s in win]
        hours = (ts[-1] - ts[0]) / 3600
        facts = [s.get("store", {}).get("facts_versions") for s in win]
        # a run from before `matrix_rows` was sampled: every vector had its row
        vecs = [s.get("store", {}).get("matrix_rows", s.get("store", {}).get("vectors")) for s in win]
        if None not in vecs and None not in facts:
            vslope = slope(ts, vecs) * 3600
            d["facts_versions"] = {"first": facts[0], "last": facts[-1], "slope_per_h": rnd(slope(ts, facts) * 3600)}
            d["matrix_rows"] = {"first": vecs[0], "last": vecs[-1], "slope_per_h": rnd(vslope)}
            for key in ("rss_kb", "rss_anon_kb", "dirty_kb"):
                if key not in d:
                    continue
                grow = d[key]["slope_kb_per_h"] * hours
                data = (vecs[-1] - vecs[0]) * row_kb
                d[key]["growth_kb"] = round(grow)
                d[key]["explained_by_matrix_kb"] = round(data)
                d[key]["residual_kb"] = round(grow - data)
                d[key]["residual_kb_per_h"] = rnd((grow - data) / hours if hours else None)
                d[key]["kb_per_vector_added"] = rnd(d[key]["slope_kb_per_h"] / vslope if vslope > 0.5 else None, 3)
            for key in ("rss_kb", "dirty_kb"):
                if key in d:
                    lim = rate * hours
                    ck.add(f"daemon {key} growth beyond the matrix rows over the window after warm-up",
                           d[key]["residual_kb"] <= lim, d[key]["residual_kb"], round(lim),
                           scaled=f"{round(rate, 1)} kB/h x {round(hours, 2)} h window")
        for key in ("fds", "threads"):
            vals = [s["daemon"][key] for s in win]
            ck.add(f"daemon {key} flat (max - min)", max(vals) - min(vals) <= 2, [min(vals), max(vals)], 2)
    else:
        ck.add("enough daemon samples after warm-up for the memory slope", False, len(win), 10,
               scaled="needs 10 samples after the warm-up", informational=True)
    out["daemon"] = d

    # Daemon in the phase without new facts.
    nf = cfg.get("no_facts")
    if nf:
        lo, hi = nf[0] * cfg["duration_s"] + cfg["settle_s"], min(nf[1] * cfg["duration_s"], load_s)
        sel = window(samples, lo, hi, "daemon")
        q = mem_part(sel, "daemon", dkeys)
        q["from_s"], q["to_s"] = round(lo), round(hi)
        if len(sel) >= 10:
            vecs = [s.get("store", {}).get("matrix_rows", s.get("store", {}).get("vectors")) or 0 for s in sel]
            q["vectors_added"] = vecs[-1] - vecs[0]
            for key in ("rss_kb", "rss_anon_kb"):
                if key in q:
                    ck.add(f"daemon {key} slope with queries and no new facts", q[key]["slope_kb_per_h"] <= rate,
                           q[key]["slope_kb_per_h"], rnd(rate, 1),
                           scaled=f"rate limit, over the {q['hours']} h of the no-facts phase the run had")
        else:
            ck.add("enough samples in the no-facts phase", False, len(sel), 10, informational=True,
                   scaled="the phase was shorter than 10 samples (run stopped early?)")
        out["daemon_no_facts"] = q

    # Helper: dirty memory everywhere, and its one life over the phase without kills.
    allh = [s for s in samples if s.get("helper")]
    hd = [s["helper"]["dirty_kb"] for s in allh]
    ck.add("helper dirty <= 60 MB at every sample", max(hd, default=0) <= 60_000, max(hd, default=None), 60_000)
    kill_from = cfg["kills_from"] * cfg["duration_s"] if cfg["kill_every_s"] > 0 else float("inf")
    lo, hi = warm, min(kill_from, load_s)
    sel = window(samples, lo, hi, "helper")
    h = mem_part(sel, "helper", ("rss_kb", "dirty_kb", "anon_kb", "rss_anon_kb", "rss_file_kb", "heap_kb", "hwm_kb"))
    h["from_s"], h["to_s"] = round(lo), round(hi) if hi != float("inf") else None
    pids = sorted({s["helper_pid"] for s in sel if s.get("helper_pid")})
    h["lives"] = len(pids)
    if len(sel) >= 10:
        hours = (sel[-1]["t_rel"] - sel[0]["t_rel"]) / 3600
        ck.add("helper one life through the phase without kills", len(pids) == 1, len(pids), 1)
        for key in ("dirty_kb", "rss_anon_kb"):
            if key in h:
                grow = h[key]["slope_kb_per_h"] * hours
                h[key]["growth_kb"] = round(grow)
                ck.add(f"helper {key} growth over the phase without kills", grow <= rate * hours, round(grow),
                       round(rate * hours), scaled=f"{round(rate, 1)} kB/h x {round(hours, 2)} h without kills")
    else:
        ck.add("enough helper samples in the phase without kills", False, len(sel), 10, informational=True,
               scaled="the phase without kills was shorter than 10 samples")
    out["helper_no_kills"] = h
    out["helper_kills_phase"] = mem_part(window(samples, max(warm, kill_from), load_s, "helper"), "helper",
                                         ("rss_kb", "dirty_kb", "rss_anon_kb"))
    killed = {k.get("old_pid") for k in kills} | {k.get("new_pid") for k in kills}
    seen = [s.get("helper_pid") for s in allh]
    first = seen[0] if seen else None
    unexplained = sorted({p for p in seen if p and p != first and p not in killed})
    out["helper_pids_without_a_kill"] = unexplained
    ck.add("no helper restart without a kill (sampled pids)", not unexplained, len(unexplained), 0)
    return out


def recovery(kills: list[dict], timeout: float, ck: Checks) -> dict:
    done = [k for k in kills if not k.get("error")]
    t = [k.get("dense_answer_s") for k in done]
    got = [x for x in t if x is not None]
    first_states: dict[str, int] = {}
    for k in done:
        first_states[str(k.get("health_first"))] = first_states.get(str(k.get("health_first")), 0) + 1
    ck.add(f"dense answers again within {int(timeout)} s after every helper kill (kill -> first query "
           "answered with dense vectors)", len(got) == len(done), [rnd(x, 2) for x in t], timeout)
    ck.add("every recovery measured a real outage (a lexical-only answer seen before the dense one)",
           all((k.get("lexical_answers") or 0) > 0 for k in done if k.get("dense_answer_s") is not None),
           [k.get("lexical_answers") for k in done], "> 0 each")
    errs = [k for k in kills if k.get("error")]
    ck.add("every planned kill found a helper to kill", not errs, [k["error"] for k in errs][:5], 0)
    return {"kills": len(kills), "measured": len(done), "dense_answer_s": {
        "p50": rnd(pct(got, 50)), "max": rnd(max(got, default=None)), "min": rnd(min(got, default=None))},
        "health_ready_again_s": {"p50": rnd(pct([k["health_ready_s"] for k in done if k.get("health_ready_s") is not None], 50))},
        "new_helper_s": {"p50": rnd(pct([k["new_helper_s"] for k in done if k.get("new_helper_s") is not None], 50))},
        "health_dense_right_after_kill": first_states,
        "legacy_wait_dense_s": [rnd(k.get("legacy_wait_dense_s"), 2) for k in done]}


def judge(rounds: list[dict], run: dict, final: dict | None, full: bool, ck: Checks) -> dict:
    if not run["config"].get("judge_every_s"):
        return {"enabled": False}
    errs = [r for r in rounds if r.get("error")]
    items = sum(r.get("items", 0) for r in rounds)
    verdicts = sum(r.get("verdicts", 0) for r in rounds)
    applied: dict[str, int] = {}
    for r in rounds:
        for k, v in (r.get("applied") or {}).items():
            applied[k] = applied.get(k, 0) + v
    bad = [b for r in rounds for b in r.get("bad_outcomes", [])]
    missing = [m for r in rounds for m in r.get("not_in_review", [])]
    undos = [u for r in rounds for u in r.get("undos", [])]
    ck.add("judge rounds without errors", not errs, [r["error"] for r in errs][:5], 0)
    ck.add("judge exercised (at least one verdict applied)", sum(applied.get(k, 0) for k in
           ("merged", "superseded", "contradiction")) > 0, applied, "> 0",
           informational=not full and not items,
           scaled="a shortened run may end before a round finds a hinted fact")
    ck.add("every judge outcome valid for its verdict", not bad, bad[:5], 0)
    audit = (final or {}).get("judge_audit_rows")
    if audit is None and rounds:
        audit = rounds[-1].get("audit_rows")
    ck.add("an audit row per verdict sent (reconcile_judgement)", audit == verdicts, {"rows": audit, "verdicts": verdicts},
           "equal")
    ck.add("every applied change listed by reconcile_review", not missing, missing[:5], 0)
    ck.add("re-sent reconcile_done changes nothing (same outcomes)", all(r.get("resend_same", True) for r in rounds),
           [r.get("resend_same") for r in rounds if "resend_same" in r], "all true")
    ck.add("sampled undos reverse their change (state undone, restored version current)",
           bool(undos) and all(u.get("ok") for u in undos), [u for u in undos if not u.get("ok")][:5] or len(undos),
           "all ok, >= 1", informational=not undos, scaled="needs enough applied changes for one sampled undo")
    ck.add("a second undo of the same change is refused (invalid_request)",
           all(u.get("second_refused") for u in undos if "second_refused" in u),
           [u.get("second_refused") for u in undos if "second_refused" in u], "all true",
           informational=not undos)
    return {"enabled": True, "rounds": len(rounds), "items": items, "verdicts": verdicts, "applied": applied,
            "undos": len(undos), "audit_rows": audit,
            "health_reconcile_last": next((r["health"] for r in reversed(rounds) if r.get("health")), None)}


def steal(samples: list[dict]) -> dict:
    st = [s["cpu"]["steal_pct"] for s in samples if s.get("cpu") and s["cpu"].get("steal_pct") is not None]
    busy = [s["cpu"]["busy_pct"] for s in samples if s.get("cpu") and s["cpu"].get("busy_pct") is not None]
    return {"samples": len(st), "steal_pct_mean": rnd(sum(st) / len(st), 4) if st else None,
            "steal_pct_max": rnd(max(st, default=None), 4), "steal_pct_p95": rnd(pct(st, 95), 4),
            "busy_pct_mean": rnd(sum(busy) / len(busy), 3) if busy else None}


# ----------------------------------------------------------------------------- the summary


def summarize(out: Path) -> dict:
    out = Path(out)
    run = load_json(out / "run.json")
    if run is None:
        raise SystemExit(f"no run.json in {out}")
    run["out"] = str(out)
    cfg = run["config"]
    stop = load_json(out / "stop.json")
    fill = load_json(out / "fill.json")
    final = load_json(out / "final.json")
    rows = queries(out / "queries.csv")
    samples = jsonl(out / "samples.jsonl")
    kills = jsonl(out / "kills.jsonl")
    rounds = jsonl(out / "judge.jsonl")
    last_rel = max([r["t_rel"] for r in rows] + [s["t_rel"] for s in samples] + [0.0])
    load_s = stop["load_seconds"] if stop else last_rel
    ck = Checks()
    planned = cfg["duration_s"]
    full = (stop or {}).get("reason") == "timer" or load_s >= 0.99 * planned

    # Seeding: rejections by the secret screen are expected and counted apart (F9).
    if fill:
        ck.add(f"{fill['rows']} seed proposes: seeded, or refused by the secret screen (reason secret_value)",
               fill["other"] == 0 and fill["errors"] == 0, {"seeded": fill["seeded"], "secret_screen": fill["secret"],
                                                            "other": fill["other"], "errors": fill["errors"]},
               "other 0, errors 0")
        ck.add("every seeded record accepted by the night", fill["night"].get("accepted", 0) == fill["seeded"],
               {"accepted": fill["night"].get("accepted", 0), "seeded": fill["seeded"]}, "equal")
        ck.add("initial index complete", fill.get("indexed_s") is not None, fill.get("indexed_s"),
               cfg["index_timeout_s"])
        if "judge_waiting" in fill:  # not in the files of an older run
            ck.add("no seeded fact waits for the judge, hidden from search", fill["judge_waiting"] == 0,
                   {k: fill[k] for k in ("judged", "judge_waiting", "judged_s")}, "0 waiting")
    last = samples[-1] if samples else {}
    props = last.get("proposes") or {}
    ck.add("soak proposes: seeded, or refused by the secret screen", props.get("other", 0) == 0 and props.get("errors", 0) == 0,
           props, "other 0, errors 0")

    # Daemon life.
    pids = sorted({s.get("daemon_pid") for s in samples if s.get("daemon_pid")})
    alive = stop.get("daemon_alive") if stop else None
    ck.add("daemon never exited or restarted", alive is not False and len(pids) <= 1
           and (stop or {}).get("daemon_starts", 1) == 1, {"alive_at_end": alive, "pids": len(pids),
                                                         "starts": (stop or {}).get("daemon_starts")}, "one life")
    unpub = [s.get("health", {}).get("unpublished_misses") for s in samples if s.get("health")]
    failed = [s.get("health", {}).get("failed_proposes") for s in samples if s.get("health")]
    ck.add("no failed propose reported by health", max([x or 0 for x in failed], default=0) == 0,
           max([x or 0 for x in failed], default=0), 0)

    lat = latency(rows, load_s, cfg["bucket_s"], cfg["drift_limit"], ck)
    rec = recovery(kills, cfg["recovery_timeout_s"], ck)
    mem = memory(run, samples, load_s, kills, ck)

    # Content checks of the weight file, scaled to the real load time.
    passed = sorted({s["checks"][0][0] for s in samples if s.get("checks") and s["checks"][0][0]})
    gaps = [b - a for a, b in zip(passed, passed[1:])]
    every = cfg["verify_every_s"]
    tol = max(60, every / 12)
    need = max(0, int(load_s // every) - 1)
    ck.add("content check passed on schedule", bool(passed) and max(gaps, default=0) <= every + tol
           and len(passed) >= need, {"passes": len(passed), "max_gap": max(gaps, default=None)},
           {"passes_at_least": need, "max_gap": round(every + tol)},
           scaled=f"passes needed = floor({round(load_s)} s of load / {every} s) - 1")
    stderr = (out / "daemon-stderr.log").read_text(errors="replace") if (out / "daemon-stderr.log").exists() else ""
    n_nov = stderr.count("garden: embedder: check:")
    ck.add("no check without a verdict", n_nov == 0, n_nov, 0)
    downs = stderr.count("garden: embedder: down:")
    backs = stderr.count("garden: embedder: back")
    measured_kills = len([k for k in kills if not k.get("error")])
    ck.add("helper falls seen by the daemon = kills (no other fall)", downs == measured_kills and backs == measured_kills,
           {"down_lines": downs, "back_lines": backs, "kills": measured_kills}, "equal",
           informational=not stderr)

    # Counts against what the real duration allows.
    kill_s = max(0.0, load_s - cfg["kills_from"] * planned) if cfg["kill_every_s"] > 0 else 0.0
    nf = cfg.get("no_facts")
    nofact_s = max(0.0, min(load_s, nf[1] * planned) - nf[0] * planned) if nf else 0.0
    exp = {"queries": load_s / cfg["query_every_s"], "kills": kill_s / cfg["kill_every_s"] if cfg["kill_every_s"] else 0,
           "facts_added": (load_s - nofact_s) / cfg["fact_every_s"] if cfg["fact_every_s"] else 0}
    got = {"queries": len(rows), "kills": len(kills), "facts_added": props.get("seeded", 0) + props.get("secret", 0)}
    for k in exp:
        e = exp[k]
        # Queries take time of their own; a kill every N s on average with +-1/3 jitter.
        lo = 0.6 * e if k != "queries" else 0.7 * e
        ck.add(f"{k} count fits the real duration", got[k] >= math.floor(lo) and (k == "queries" or got[k] <= math.ceil(1.6 * e) + 1),
               got[k], {"expected": round(e, 1), "at_least": math.floor(lo)},
               scaled=f"expected from {round(load_s)} s of load", informational=e < 3)

    jd = judge(rounds, run, final, full, ck)
    for c in (final or {}).get("checks", []):
        ck.rows.append(c)
    no_reference = cfg.get("no_reference", "--no-reference" in run.get("argv", []))
    # a second stop signal skips them (`aborted` when it came during them); --no-reference leaves them out
    skipped = ("aborted: " + final["aborted"] if (final or {}).get("aborted")
               else "absent (run ended before them)" if not final or "reference" not in final and not no_reference
               else None)
    ck.add("end-of-run checks ran (reference bytes, integrity)", skipped is None,
           skipped or ("off (--no-reference)" if "reference" not in final else "present"), "present")

    doc = {
        "scenario": "soak",
        "pass": bool(ck.rows) and all(c["pass"] or c["informational"] for c in ck.rows),
        "summarized_at": time.time(),
        "duration": {
            "planned_s": planned, "load_s": round(load_s, 1), "load_h": round(load_s / 3600, 3),
            "full_run": full, "stopped_by": (stop or {}).get("reason", "unknown (no stop.json: driver killed?)"),
            "wall_start": run.get("wall_start"), "wall_load_start": run.get("wall_load_start"),
            "wall_end": (stop or {}).get("wall_end"),
            "driver_s_total": (stop or {}).get("driver_s_total"),
            "note": "seconds from the driver's monotonic clock; wall times are for orientation only",
        },
        "checks": ck.rows,
        "latency": lat,
        "recovery": rec,
        "memory": mem,
        "judge": jd,
        "cpu": steal(samples),
        "counts": {"got": got, "expected": {k: round(v, 1) for k, v in exp.items()}},
        "fill": fill,
        "final": {k: v for k, v in (final or {}).items() if k != "checks"},
        "max_unpublished_misses": max([x or 0 for x in unpub], default=0),
        "config": cfg,
    }
    (out / "soak.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False))
    return doc


def print_summary(doc: dict) -> None:
    d = doc["duration"]
    print(f"soak: {'PASS' if doc['pass'] else 'FAIL'}; load {d['load_h']} h of {round(d['planned_s'] / 3600, 3)} h "
          f"planned, stopped by {d['stopped_by']}", flush=True)
    for c in doc["checks"]:
        tag = "PASS" if c["pass"] else ("INFO" if c["informational"] else "FAIL")
        sc = f" [scaled: {c['scaled']}]" if c.get("scaled") else ""
        print(f"[soak] {tag} {c['name']}: {c['value']} (limit {c['limit']}){sc}", flush=True)
