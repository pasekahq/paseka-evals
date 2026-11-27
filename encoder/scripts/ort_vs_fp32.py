"""Task 2: pooled vectors fp32 (torch) vs ORT int8 for all synthetic texts. Saves vectors + reports/ort_vs_fp32.json"""
import glob, json, os, re, sys, random, numpy as np, torch, onnxruntime as ort
from transformers import AutoModel, AutoTokenizer
torch.set_num_threads(1)
E = os.environ.get("ENCODER_WORK_DIR", "."); SYN = os.environ.get("SYNTH_DIR", "synth")
V = f"{E}/reports/vectors"; os.makedirs(V, exist_ok=True)
rd = lambda p: [json.loads(l) for f in sorted(glob.glob(f"{SYN}/{p}-*.jsonl")) for l in open(f, encoding="utf-8") if l.strip()]
docs, qs = rd("docs"), rd("questions")
items = [(f"{d['doc_id']}.{l}", "passage", d[f"text_{l}"]) for d in docs for l in ("ru", "en")] + \
        [(f"{q['qid']}.{l}", "query", q[f"q_{l}"]) for q in qs for l in ("ru", "en")]
LONG = "--long" in sys.argv
tok = AutoTokenizer.from_pretrained(f"{E}/models/e5-small-fp32")
if LONG:  # passages of ~256/384/512 tokens: concatenated docs, 16 ru + 16 en + 16 mixed per bucket
    rng = random.Random(20261124); items = []
    ntk = lambda t: len(tok("passage: " + t)["input_ids"])
    for target in (256, 384, 512):
        for lang in ("ru", "en", "mix"):
            for j in range(16):
                order = rng.sample(docs, len(docs)); parts = []
                for k, d in enumerate(order):
                    l = lang if lang != "mix" else ("ru", "en")[(k + j) % 2]
                    parts.append(d[f"text_{l}"])
                    if ntk("\n\n".join(parts)) >= target: break
                items.append((f"long{target}-{lang}-{j:02d}", "passage", "\n\n".join(parts)))
model = AutoModel.from_pretrained(f"{E}/models/e5-small-fp32").eval()
so = ort.SessionOptions(); so.intra_op_num_threads = 1; so.inter_op_num_threads = 1
sess = ort.InferenceSession(f"{E}/models-onnx/e5-small/onnx/model_quantized.onnx", so, providers=["CPUExecutionProvider"])
need = {i.name for i in sess.get_inputs()}
def norm(v): return (v / np.linalg.norm(v)).astype("float32")
A, B, rows = [], [], []
for n, (id_, kind, text) in enumerate(items):
    maxlen = int(id_[4:7]) if LONG else 512  # long buckets are truncated to exactly 256/384/512 tokens
    enc = tok(f"{kind}: {text}", truncation=True, max_length=maxlen, return_tensors="pt")
    with torch.no_grad(): h = model(**enc).last_hidden_state[0].numpy()
    feed = {"input_ids": enc["input_ids"].numpy(), "attention_mask": enc["attention_mask"].numpy()}
    if "token_type_ids" in need: feed["token_type_ids"] = np.zeros_like(feed["input_ids"])
    g = sess.run(["last_hidden_state"], feed)[0][0]
    A.append(norm(h.mean(0))); B.append(norm(g.mean(0)))
    letters = [c for c in text if c.isalpha()]
    cyr = sum("Ѐ" <= c <= "ӿ" for c in letters) / max(1, len(letters))
    rows.append({"id": id_, "kind": kind, "ntok": int(enc["input_ids"].shape[1]), "cyr": cyr})
    if n % 100 == 0: print(n, len(items), flush=True)
A, B = np.stack(A), np.stack(B)
cos = (A * B).sum(1)
for r, c in zip(rows, cos): r["cos"] = float(c)
ids = [r["id"] for r in rows]
if LONG:
    json.dump(rows, open(f"{E}/reports/ort_vs_fp32_long.json", "w")); print("long min cos", cos.min(), "mean", cos.mean()); sys.exit()
np.save(f"{V}/fp32_all.npy", A); np.save(f"{V}/ort_int8_all.npy", B)
json.dump(ids, open(f"{V}/ids_all.json", "w"))
json.dump(rows, open(f"{E}/reports/ort_vs_fp32.json", "w"))
print("min cos", cos.min(), "mean", cos.mean())
