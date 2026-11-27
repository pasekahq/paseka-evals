#!/usr/bin/env python
"""Golden dumps per GOLDEN-FORMAT.md.  usage: dump_golden.py MODEL_DIR OUT_DIR MODEL_NAME POOLING
Deterministic: fixed case list, fp32, 1 thread, batch of 1."""
import glob, hashlib, json, os, sys
import numpy as np, torch, transformers
from transformers import AutoModel, AutoTokenizer

model_dir, out_dir, model_name, pooling = sys.argv[1:5]
assert pooling in ("mean", "cls")
torch.set_num_threads(1)
SYNTH = os.environ.get("SYNTH_DIR", "synth")
docs = {}
for f in sorted(glob.glob(f"{SYNTH}/docs-*.jsonl")):
    for l in open(f, encoding="utf-8"):
        if l.strip():
            d = json.loads(l); docs[d["doc_id"]] = d
qs = {}
for f in sorted(glob.glob(f"{SYNTH}/questions-*.jsonl")):
    for l in open(f, encoding="utf-8"):
        if l.strip():
            q = json.loads(l); qs[q["qid"]] = q
first = lambda pred: next(d for k, d in sorted(docs.items()) if pred(d))
en_mail = first(lambda d: d["type"] == "email" and d["lang_orig"] == "en")
ru_chat = first(lambda d: d["type"] == "chat" and d["lang_orig"] == "ru")
ru_note = first(lambda d: d["type"] == "note")
ru_cal = first(lambda d: d["type"] == "calendar")
ru_doc = first(lambda d: d["type"] == "doc")
# long passage: concatenate docs until well past 512 tokens
long_text = "\n\n".join(d["text_ru"] for _, d in sorted(docs.items())[:20])
long_en = "\n\n".join(d["text_en"] for _, d in sorted(docs.items())[:20])
qk = sorted(k for k, q in qs.items() if q["category"] != "none")
cases = [
    ("ru-word-q", "query", "аренда"),
    ("en-word-q", "query", "invoice"),
    ("ru-short-q", "query", qs[qk[0]]["q_ru"]),
    ("en-short-q", "query", qs[qk[0]]["q_en"]),
    ("ru-short-q2", "query", qs[qk[5]]["q_ru"]),
    ("en-short-q2", "query", qs[qk[5]]["q_en"]),
    ("ru-chat-p", "passage", ru_chat["text_ru"]),
    ("en-mail-p", "passage", en_mail["text_en"]),
    ("ru-note-p", "passage", ru_note["text_ru"]),
    ("en-cal-p", "passage", ru_cal["text_en"]),
    ("ru-doc-p", "passage", ru_doc["text_ru"]),
    ("ru-long-trunc-p", "passage", long_text),
    ("en-long-trunc-p", "passage", long_en),
    ("mixed-digits-q", "query", "Счёт №A-2041/7 от 03.11.2025: 1 299,50 € (Škoda, VAT 21%) -- paid? v2.0.1-beta; user@example.com"),
    ("emoji-rare-p", "passage", "Ура!!! 🎉🚗 Купили машину 😄 — «Škoda Octavia» ※ ǅ ß ñ 漢字 ﷽ ​ zero width ½ ™"),
    ("empty-p", "passage", ""),
]
tok = AutoTokenizer.from_pretrained(model_dir)
model = AutoModel.from_pretrained(model_dir, torch_dtype=torch.float32).eval()
os.makedirs(out_dir, exist_ok=True)
sha = hashlib.sha256(open(f"{model_dir}/model.safetensors", "rb").read()).hexdigest()
out_cases = []
for cid, kind, text in cases:
    pt = f"{kind[0] == 'q' and 'query' or 'passage'}: {text}"
    enc = tok(pt, truncation=True, max_length=512, return_tensors="pt")
    ids = enc["input_ids"]
    with torch.no_grad():
        o = model(**enc, output_hidden_states=True)
    hs = [h[0].numpy().astype("<f4") for h in o.hidden_states]
    assert len(hs) == model.config.num_hidden_layers + 1
    last = hs[-1]
    v = last.mean(0) if pooling == "mean" else last[0]
    pooled = (v / np.linalg.norm(v)).astype("<f4")
    os.makedirs(f"{out_dir}/{cid}", exist_ok=True)
    tens = {}
    names = ["emb"] + [f"layer_{i:02d}" for i in range(len(hs) - 1)]
    for n, a in list(zip(names, hs)) + [("pooled", pooled)]:
        np.ascontiguousarray(a).tofile(f"{out_dir}/{cid}/{n}.f32")
        tens[n] = {"file": f"{cid}/{n}.f32", "shape": list(a.shape)}
    out_cases.append({"id": cid, "kind": kind, "text": text, "prefixed_text": pt,
                      "input_ids": ids[0].tolist(), "tensors": tens})
    print(cid, ids.shape[1], flush=True)
assert any(len(c["input_ids"]) == 512 for c in out_cases), "no truncated case"
# self-check from disk
H = model.config.hidden_size
for c in (out_cases[2], out_cases[11]):
    T = len(c["input_ids"])
    l11 = np.fromfile(f"{out_dir}/{c['tensors']['layer_11']['file']}", "<f4").reshape(T, H)
    pl = np.fromfile(f"{out_dir}/{c['tensors']['pooled']['file']}", "<f4")
    assert pl.shape == (H,) and c["tensors"]["layer_11"]["shape"] == [T, H]
    ref = l11.mean(0) if pooling == "mean" else l11[0]
    ref = ref / np.linalg.norm(ref)
    assert np.abs(ref - pl).max() < 1e-6, c["id"]
manifest = {"format": 1, "model": model_name, "checkpoint_sha256": sha,
            "config": json.load(open(f"{model_dir}/config.json")), "pooling": pooling,
            "torch": torch.__version__, "transformers": transformers.__version__,
            "cases": out_cases}
tmp = f"{out_dir}/manifest.json.tmp"
json.dump(manifest, open(tmp, "w"), ensure_ascii=False, indent=1)
os.replace(tmp, f"{out_dir}/manifest.json")  # LAST
print("done", sha)
