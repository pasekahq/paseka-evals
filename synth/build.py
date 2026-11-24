"""Build garden-eval corpora (ru, en, mix) and gold files from the synthetic needles and filler.

usage: python3 -I build.py SYNTH_DIR OUT_DIR
"""
import glob
import json
import random
import sys
from pathlib import Path

S, OUT = Path(sys.argv[1]), Path(sys.argv[2])
rng = random.Random(20261124)
docs, qs = [], []
for f in sorted(glob.glob(str(S / "docs-*.jsonl"))):
    docs += [json.loads(l) for l in open(f, encoding="utf-8") if l.strip()]
for f in sorted(glob.glob(str(S / "questions-*.jsonl"))):
    qs += [json.loads(l) for l in open(f, encoding="utf-8") if l.strip()]
filler = [json.loads(l) for l in open(S / "filler.jsonl", encoding="utf-8")]
rng.shuffle(filler)
ids = {d["doc_id"] for d in docs}
bad = [q["qid"] for q in qs if any(g not in ids for g in q["gold"])]
if bad:
    print("gold ids missing for", bad, file=sys.stderr)
print(f"needles {len(docs)}, questions {len(qs)}, filler {len(filler)}", file=sys.stderr)


def path(d, lang):
    sub = "n" if not d["doc_id"].startswith("f") else f"f/{d['doc_id'][-2:]}"
    return f"{sub}/{d['doc_id']}.{lang}.md"


def write(d, lang, root):
    p = root / path(d, lang)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"# {d['title_' + lang]}\n\n{d['date']} · {d['type']}\n\n{d['text_' + lang]}\n", encoding="utf-8")


corpus = OUT / "corpus"
for d in docs + filler:
    for lang in ("ru", "en"):
        write(d, lang, corpus)

by_id = {d["doc_id"]: d for d in docs}
sizes = (1000, 10000, 100000)
for name in ("ru", "en", "mix"):
    od = OUT / name
    od.mkdir(parents=True, exist_ok=True)

    def lang_of(d):
        return d["lang_orig"] if name == "mix" else name

    needle_paths = [path(d, lang_of(d)) for d in docs]
    for n in sizes:
        extra = [path(d, lang_of(d)) for d in filler[: max(0, n - len(docs))]]
        (od / f"files-{n}.txt").write_text("\n".join(needle_paths + extra) + "\n")
    with open(od / "gold.jsonl", "w", encoding="utf-8") as g:
        for q in qs:
            for ql in (("ru", "en") if name == "mix" else (name,)):
                gold = [path(by_id[i], lang_of(by_id[i])) for i in q["gold"] if i in by_id]
                cat = q["category"]
                if name == "mix" and gold:
                    same = all(by_id[i]["lang_orig"] == ql for i in q["gold"] if i in by_id)
                    cat = f"{cat}-{'same' if same else 'xlang'}"
                g.write(json.dumps({
                    "id": f"{q['qid']}-{ql}", "query": q[f"q_{ql}"], "category": f"{ql}-{cat}" if name == "mix" else cat,
                    "intent": "SYNTH", "expected_source": "garden" if gold else "none", "gold_paths": gold,
                    "gold_quotes": [], "request_time": "2026-11-24T12:00:00+00:00", "tz": "UTC",
                }, ensure_ascii=False) + "\n")
print("built", OUT, file=sys.stderr)
