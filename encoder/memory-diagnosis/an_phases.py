"""Per-phase slopes of daemon RSS/anon and live heap (counting allocator) from a phases.py run.
usage: an_phases.py OUTDIR [OUTDIR...]"""
import json
import re
import sys
from pathlib import Path


def slope(xs, ys):
    n = len(xs)
    if n < 3:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    den = sum((x - mx) ** 2 for x in xs) or 1.0
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den


for out in map(Path, sys.argv[1:]):
    marks = [json.loads(l) for l in open(out / "phases.jsonl")]
    samples = [json.loads(l) for l in open(out / "samples.jsonl")]
    mem = []
    hist = []
    for f in sorted(out.glob("stderr-*.log")):
        for l in open(f, errors="replace"):
            m = re.match(r"memstat (\d+) live=(-?\d+) n=(-?\d+)", l)
            if m:
                mem.append((int(m[1]) / 1000, int(m[2]), int(m[3])))
            elif l.startswith("memhist "):
                p = l.split()
                hist.append((int(p[1]) / 1000, {int(k): int(v) for k, v in (x.split(":") for x in p[2:])}))
    print(f"== {out}")
    print(f"{'phase':8} {'min':>5} {'ops':>22} {'dRSS kB':>8} {'dAnon kB':>8} {'dLive kB':>8} {'anon B/op':>9} {'live B/op':>9} {'anon kB/h':>9} {'live kB/h':>9} {'liveN/op':>8}")
    for a, b in zip(marks, marks[1:]):
        name = a["next"]
        if name in ("gap", "end"):
            continue
        t0, t1 = a["t"], b["t"]
        ops = {k: v for k, v in b.items() if k in ("queries", "proposes", "nights", "kills")}
        s = [x for x in samples if t0 <= x["t"] <= t1 and x["daemon"]]
        m = [x for x in mem if t0 <= x[0] <= t1]
        if len(s) < 3:
            continue
        ts = [x["t"] for x in s]
        an = [x["daemon"]["anon_kb"] for x in s]
        rs = [x["daemon"]["rss_kb"] for x in s]
        sa, sr = slope(ts, an), slope(ts, rs)
        sl = slope([x[0] for x in m], [x[1] / 1024 for x in m]) if len(m) > 2 else None
        sn = slope([x[0] for x in m], [x[2] for x in m]) if len(m) > 2 else None
        dur = t1 - t0
        nops = ops.get("proposes") or ops.get("queries") or ops.get("kills") or ops.get("nights") or 0
        if name == "verify":
            nops = dur / 30
        fmt = lambda v: f"{v:9.0f}" if v is not None else f"{'-':>9}"
        print(f"{name:8} {dur/60:5.1f} {json.dumps(ops)[:22]:>22} {sr*dur:8.0f} {sa*dur:8.0f} "
              f"{(sl*dur if sl is not None else float('nan')):8.0f} "
              f"{fmt(sa*dur*1024/nops if nops else None)} {fmt(sl*dur*1024/nops if nops and sl is not None else None)} "
              f"{sa*3600:9.0f} {fmt(sl*3600 if sl is not None else None)} "
              f"{(sn*dur/nops if nops and sn is not None else float('nan')):8.2f}")
    # histogram buckets that grew most between the first and last memhist of the p10..p50 span
    span = [m for m in marks if m["next"] in ("p10", "p50") or m.get("end_of") == "p50"]
    if hist and span:
        t0 = min(m["t"] for m in marks if m["next"] == "p10") if any(m["next"] == "p10" for m in marks) else None
        t1 = max(m["t"] for m in marks if m.get("end_of") == "p50") if any(m.get("end_of") == "p50" for m in marks) else None
        if t0 and t1:
            h0 = min(hist, key=lambda h: abs(h[0] - t0))[1]
            h1 = min(hist, key=lambda h: abs(h[0] - t1))[1]
            grow = sorted(((h1.get(k, 0) - h0.get(k, 0), k) for k in set(h0) | set(h1)), reverse=True)[:8]
            lab = lambda k: f"{(k-1)*16+1}-{k*16}B" if k <= 512 else f"2^{k-601}..2^{k-600}B"
            print("live allocations grown over p10+p50 (count, size class):", [(n, lab(k)) for n, k in grow])


def near(rows, t, key):
    """mean of values within 20 s before t (rows: (t, value))."""
    v = [y for x, y in rows if t - 20 <= x <= t]
    return sum(v) / len(v) if v else None


for out in map(Path, sys.argv[1:]):
    marks = [json.loads(l) for l in open(out / "phases.jsonl")]
    samples = [json.loads(l) for l in open(out / "samples.jsonl")]
    an = [(x["t"], x["daemon"]["anon_kb"]) for x in samples if x["daemon"]]
    mem, hist = [], []
    for f in sorted(out.glob("stderr-*.log")):
        for l in open(f, errors="replace"):
            m = re.match(r"memstat (\d+) live=(-?\d+) n=(-?\d+)", l)
            if m:
                mem.append((int(m[1]) / 1000, int(m[2]), int(m[3])))
            elif l.startswith("memhist "):
                p = l.split()
                hist.append((int(p[1]) / 1000, {int(k): int(v) for k, v in (x.split(":") for x in p[2:])}))
    print(f"-- endpoint deltas {out} (start mark -> end mark, after indexing for p*)")
    for a, b in zip(marks, marks[1:]):
        name = a["next"]
        if name in ("gap", "end", "settle", "vsettle"):
            continue
        ops = {k: v for k, v in b.items() if k in ("queries", "proposes", "nights", "kills")}
        nops = ops.get("proposes") or ops.get("queries") or ops.get("kills") or ops.get("nights") or 0
        if name == "verify":
            nops = round((b["t"] - a["t"]) / 30)
        a0, a1 = near(an, a["t"] + 1, 0), near(an, b["t"] + 1, 0)
        l0 = near([(x[0], x[1]) for x in mem], a["t"] + 11, 0)
        l1 = near([(x[0], x[1]) for x in mem], b["t"] + 11, 0)
        n0 = near([(x[0], x[2]) for x in mem], a["t"] + 11, 0)
        n1 = near([(x[0], x[2]) for x in mem], b["t"] + 11, 0)
        if None in (a0, a1):
            continue
        da = (a1 - a0) * 1024
        dl = (l1 - l0) if None not in (l0, l1) else None
        dn = (n1 - n0) if None not in (n0, n1) else None
        per = lambda v: f"{v / nops:8.0f}" if nops and v is not None else "       -"
        print(f"{name:8} ops={nops:5} dAnon={da/1024:7.0f} kB dLive={(dl or 0)/1024:7.0f} kB  anon B/op {per(da)}  live B/op {per(dl)}  live allocs/op {per(dn)}")
    if hist:
        def at(t):
            return min(hist, key=lambda h: abs(h[0] - t))
        ps = [(a, b) for a, b in zip(marks, marks[1:]) if a["next"] in ("p10", "p50")]
        for a, b in ps:
            (ta, h0), (tb, h1) = at(a["t"]), at(b["t"] + 30)
            grow = sorted(((h1.get(k, 0) - h0.get(k, 0), k) for k in set(h0) | set(h1)), key=lambda x: -abs(x[0]))[:6]
            lab = lambda k: f"{(k-1)*16+1}-{k*16}B" if k <= 512 else f"2^{k-601}..2^{k-600}B"
            print(f"   {a['next']} live-allocation count change by size class (hist {tb-ta:.0f}s apart, {b.get('proposes')} proposes):",
                  ", ".join(f"{n:+d} x {lab(k)}" for n, k in grow))
