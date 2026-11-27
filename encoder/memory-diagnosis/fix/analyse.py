"""usage: analyse.py RAWDIR   (RAWDIR/{base,fix}-{1,2}/ from vm-run.sh). Prints the tables as markdown."""
import json, statistics as st, sys
from pathlib import Path
R = Path(sys.argv[1])
runs = sorted(p.name for p in R.iterdir() if p.is_dir() and (p / "phases.jsonl").exists())
def load(n):
    d = R / n
    return ([json.loads(l) for l in open(d / "phases.jsonl")], [json.loads(l) for l in open(d / "samples.jsonl")], d)
def near(rows, t, key):
    v = [x["daemon"][key] for x in rows if t - 20 <= x["t"] <= t and x["daemon"]]
    return sum(v) / len(v) if v else None
def pct(v, p):
    v = sorted(v); k = (len(v) - 1) * p / 100; f = int(k); c = min(f + 1, len(v) - 1)
    return v[f] + (v[c] - v[f]) * (k - f)
res = {}
print("### fact-adding phase (50 proposes per minute + night), per repetition")
print("| run | rep | facts added | proposes | dAnon kB | dRSS kB | anon B/fact | RSS B/fact |")
print("|---|---|---|---|---|---|---|---|")
for n in runs:
    marks, samples, d = load(n)
    for a, b in zip(marks, marks[1:]):
        if not a["next"].startswith("p50r"): continue
        t0, t1 = a["t"], b["t"] + 1
        f0, f1 = a["facts_vectors"][0], b["facts_vectors"][0]
        df = f1 - f0
        da = (near(samples, t1, "anon_kb") - near(samples, t0, "anon_kb"))
        dr = (near(samples, t1, "rss_kb") - near(samples, t0, "rss_kb"))
        label = n.rsplit("-", 1)[0]
        res.setdefault(label, []).append((da * 1024 / df, dr * 1024 / df))
        print(f"| {n} | {a['next']} | {df} | {b.get('proposes')} | {da:.0f} | {dr:.0f} | {da*1024/df:.0f} | {dr*1024/df:.0f} |")
print()
print("| build | n | anon B/fact mean | min-max | sd | RSS B/fact mean | min-max | sd |")
print("|---|---|---|---|---|---|---|---|")
for k, v in res.items():
    a = [x[0] for x in v]; r = [x[1] for x in v]
    sd = lambda x: st.stdev(x) if len(x) > 1 else 0
    print(f"| {k} | {len(v)} | {st.mean(a):.0f} | {min(a):.0f}-{max(a):.0f} | {sd(a):.0f} | {st.mean(r):.0f} | {min(r):.0f}-{max(r):.0f} | {sd(r):.0f} |")
print()
print("### startup on the pre-filled store (3 restarts per run; 20 s after ready / 30 s after the first query)")
print("| run | facts | continuous after fill: RSS / anon kB | restart: before 1st query RSS / anon | after 1st query RSS / anon / HWM kB |")
print("|---|---|---|---|---|")
su = {}
for n in runs:
    marks, samples, d = load(n)
    s = json.load(open(d / "startup.json"))
    facts = [m for m in marks if m["next"] == "settle"][0]["facts_vectors"][0]
    c = s[0]
    for r in s[1:]:
        su.setdefault(n.rsplit("-", 1)[0], []).append((r["rss_kb"], r["anon_kb"], r["hwm_kb"], r["before_first_query"]["rss_kb"], r["before_first_query"]["anon_kb"]))
        print(f"| {n} {r['tag']} | {facts} | {c['rss_kb']} / {c['anon_kb']} | {r['before_first_query']['rss_kb']} / {r['before_first_query']['anon_kb']} | {r['rss_kb']} / {r['anon_kb']} / {r['hwm_kb']} |")
print()
for k, v in su.items():
    print(f"- {k}: after-query RSS kB mean {st.mean(x[0] for x in v):.0f} (min {min(x[0] for x in v)} max {max(x[0] for x in v)}), anon mean {st.mean(x[1] for x in v):.0f}, HWM mean {st.mean(x[2] for x in v):.0f}; before-query RSS mean {st.mean(x[3] for x in v):.0f}")
print()
print("### search latency (300 queries, k=10, one every 0.2 s)")
print("| run | set | n | errors | lexical_only | p50 ms | p95 ms | p99 ms |")
print("|---|---|---|---|---|---|---|---|")
ids = {}
for n in runs:
    for tag in ("qA", "qB"):
        q = json.load(open(R / n / f"queries-{tag}.json"))
        ms = [x["ms"] for x in q if not x["err"]]
        ids[(n, tag)] = {x["q"]: x["ids"] for x in q}
        print(f"| {n} | {tag} | {len(q)} | {sum(1 for x in q if x['err'])} | {sum(x['lexical_only'] for x in q)} | {pct(ms,50):.1f} | {pct(ms,95):.1f} | {pct(ms,99):.1f} |")
print()
print("### identical results")
for tag in ("qA", "qB"):
    ref = ids[(runs[0], tag)]
    for n in runs[1:]:
        o = ids[(n, tag)]
        diff = [k for k in ref if ref[k] != o.get(k)]
        print(f"- {tag}: {runs[0]} vs {n}: {len(ref)-len(diff)}/{len(ref)} queries with identical ordered top-10 ids" + (f"; differ: {diff[:5]}" if diff else ""))
