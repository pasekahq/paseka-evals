"""Build garden-eval corpora from MIRACL dev (one language): gold passages of N sampled queries
plus random distractors, nested slices by file lists. Streams the corpus; stdlib only.

usage: python3 -I prep_miracl.py LANG OUT_DIR [N_QUERIES] [MAX_DOCS]
"""
import gzip, hashlib, io, json, random, re, sys, urllib.request
from pathlib import Path

LANG, OUT = sys.argv[1], Path(sys.argv[2])
NQ = int(sys.argv[3]) if len(sys.argv) > 3 else 300
MAX = int(sys.argv[4]) if len(sys.argv) > 4 else 100_000
SIZES = [s for s in (1_000, 10_000, 100_000) if s <= MAX]
HF = "https://huggingface.co/datasets/miracl"
rng = random.Random(20261124)


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "eval-prep"})
    return urllib.request.urlopen(req, timeout=120)


def tsv(url):
    return [l.rstrip("\n").split("\t") for l in io.TextIOWrapper(get(url), "utf-8") if l.strip()]


base = f"{HF}/miracl/resolve/main/miracl-v1.0-{LANG}"
topics = {r[0]: r[1] for r in tsv(f"{base}/topics/topics.miracl-v1.0-{LANG}-dev.tsv")}
pos = {}
for qid, _, doc, rel in tsv(f"{base}/qrels/qrels.miracl-v1.0-{LANG}-dev.tsv"):
    if rel == "1":
        pos.setdefault(qid, set()).add(doc)
qids = sorted(q for q in pos if q in topics)
qids = sorted(rng.sample(qids, min(NQ, len(qids))))
gold_ids = set().union(*(pos[q] for q in qids))
print(f"{LANG}: {len(qids)} queries, {len(gold_ids)} gold passages", file=sys.stderr)

tree = json.load(get(f"https://huggingface.co/api/datasets/miracl/miracl-corpus/tree/main/miracl-corpus-v1.0-{LANG}"))
shards = sorted((x["path"] for x in tree if x["path"].endswith(".jsonl.gz")),
                key=lambda p: int(re.search(r"docs-(\d+)", p).group(1)))
gold, res, seen = {}, [], 0
need = MAX - len(gold_ids)
for sh in shards:
    with gzip.open(get(f"{HF}/miracl-corpus/resolve/main/{sh}"), "rt", encoding="utf-8") as f:
        for line in f:
            d = json.loads(line)
            if d["docid"] in gold_ids:
                gold[d["docid"]] = d
                continue
            seen += 1
            if len(res) < need:
                res.append(d)
            else:
                j = rng.randrange(seen)
                if j < need:
                    res[j] = d
    print(f"  {sh}: seen {seen}, gold {len(gold)}/{len(gold_ids)}", file=sys.stderr)

missing = gold_ids - gold.keys()
if missing:
    print(f"  WARNING: {len(missing)} gold passages not found", file=sys.stderr)


def path_of(docid):
    h = hashlib.sha1(docid.encode()).hexdigest()
    return f"{h[:2]}/{h}.md"


corpus = OUT / LANG / "corpus"
for d in list(gold.values()) + res:
    p = corpus / path_of(d["docid"])
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"# {d['title']}\n\n{d['text']}\n", encoding="utf-8")

rng.shuffle(res)
gold_paths = sorted(path_of(i) for i in gold)
for size in SIZES:
    files = gold_paths + sorted(path_of(d["docid"]) for d in res[: max(0, size - len(gold_paths))])
    (OUT / LANG / f"files-{size}.txt").write_text("\n".join(files) + "\n")

WORD = re.compile(r"\w+", re.U)


def stems(text, n=5):
    return {w.lower()[:n] for w in WORD.findall(text) if len(w) >= 3}


with open(OUT / LANG / "gold.jsonl", "w", encoding="utf-8") as g:
    for q in qids:
        docs = [gold[i] for i in pos[q] if i in gold]
        if not docs:
            continue
        qs = stems(topics[q])
        best = max(len(qs & stems(d["title"] + " " + d["text"])) / max(1, len(qs)) for d in docs)
        cat = "overlap-high" if best >= 0.67 else "overlap-mid" if best >= 0.34 else "overlap-low"
        g.write(json.dumps({
            "id": f"miracl-{LANG}-{q}", "query": topics[q], "category": cat, "intent": "MIRACL",
            "expected_source": "garden", "gold_paths": sorted(path_of(d["docid"]) for d in docs),
            "gold_quotes": [], "request_time": "2026-01-15T09:00:00+00:00", "tz": "UTC",
        }, ensure_ascii=False) + "\n")
print(f"{LANG}: done, corpus {len(gold) + len(res)} files", file=sys.stderr)
