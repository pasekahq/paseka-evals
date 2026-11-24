import json, sys
from pathlib import Path

d = Path(sys.argv[1])
cats = ["overlap-high", "overlap-mid", "overlap-low"]
print("| lang | records | recall@3 | MRR | " + " | ".join(f"{c} (n) r@3" for c in cats) + " | p50 ms | p95 ms | ingest s |")
print("|---|---|---|---|" + "---|" * len(cats) + "---|---|---|")
for lang in ("ru", "en"):
    for n in (1000, 10000, 100000):
        f = d / f"res-{lang}-{n}.json"
        if not f.exists():
            continue
        r = json.loads(f.read_text())
        lx = r["lexical"]
        pc = lx["per_category"]
        cells = [f"{pc[c]['recall@3']:.2f} ({pc[c]['n']})" if c in pc else "-" for c in cats]
        print(f"| {lang} | {n} | {lx['recall@3']:.3f} | {lx['mrr']:.3f} | " + " | ".join(cells)
              + f" | {lx['latency_ms']['p50']:.1f} | {lx['latency_ms']['p95']:.1f} | {r['build']['ingest_ms']/1000:.1f} |")
