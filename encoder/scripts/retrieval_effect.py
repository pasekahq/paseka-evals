"""Task 3 + report. Dense dot-product retrieval, fp32 vs ORT int8. Writes reports/e0-baseline.md"""
import glob, json, os, subprocess, hashlib, platform, numpy as np
E = os.environ.get("ENCODER_WORK_DIR", "."); SYN = os.environ.get("SYNTH_DIR", "synth"); V = f"{E}/reports/vectors"
rd = lambda p: [json.loads(l) for f in sorted(glob.glob(f"{SYN}/{p}-*.jsonl")) for l in open(f, encoding="utf-8") if l.strip()]
docs, qs = rd("docs"), rd("questions")
ids = json.load(open(f"{V}/ids_all.json")); A = np.load(f"{V}/fp32_all.npy"); B = np.load(f"{V}/ort_int8_all.npy")
idx = {k: i for i, k in enumerate(ids)}
rows = json.load(open(f"{E}/reports/ort_vs_fp32.json"))
# save fp32 split arrays
did = [d["doc_id"] for d in docs]; qid = [q["qid"] for q in qs]
for nm, M in (("fp32", A), ("ort_int8", B)):
    for l in ("ru", "en"):
        np.save(f"{V}/{nm}_docs_{l}.npy", M[[idx[f"{d}.{l}"] for d in did]])
        np.save(f"{V}/{nm}_questions_{l}.npy", M[[idx[f"{q}.{l}"] for q in qid]])
json.dump({"doc_ids": did, "question_ids": qid, "question_category": [q["category"] for q in qs],
           "question_gold": [q["gold"] for q in qs], "doc_lang_orig": [d["lang_orig"] for d in docs]}, open(f"{V}/meta.json", "w"), ensure_ascii=False)
orig = {d["doc_id"]: d["lang_orig"] for d in docs}
def doc_matrix(M, cfg):  # rows follow did
    return np.stack([M[idx[f"{d}.{(orig[d] if cfg == 'mix' else cfg)}"]] for d in did])
units = []  # (cfg, qid, lang, cat, same/xlang, gold idx)
for cfg, langs in (("mix", ("ru", "en")), ("ru", ("ru",)), ("en", ("en",))):
    for q in qs:
        if q["category"] == "none" or not q["gold"]: continue
        for l in langs:
            same = "same" if all(orig[g] == l for g in q["gold"]) else "xlang"
            units.append((cfg, q["qid"], l, q["category"], same, [did.index(g) for g in q["gold"]]))
def ranks(M, cfg):
    D = doc_matrix(M, cfg); out = {}
    for (c, qid_, l, cat, same, gold) in units:
        if c != cfg: continue
        s = D @ M[idx[f"{qid_}.{l}"]]; order = np.argsort(-s, kind="stable")
        pos = [int(np.where(order == g)[0][0]) + 1 for g in gold]
        out[(cfg, qid_, l)] = (min(pos), tuple(order[:3]))
    return out
R = {(nm, cfg): ranks(M, cfg) for nm, M in (("fp32", A), ("int8", B)) for cfg in ("mix", "ru", "en")}
def met(rs):
    r = np.array(rs, float); return [(r <= 1).mean() * 100, (r <= 3).mean() * 100, (r <= 10).mean() * 100, (1 / r).mean()]
def fmt(m): return f"{m[0]:.1f} | {m[1]:.1f} | {m[2]:.1f} | {m[3]:.3f}"
L = []
def table(title, keyf, cfg):
    L.append(f"\n**{title}**\n\n| group | n | fp32 R@1 | R@3 | R@10 | MRR | int8 R@1 | R@3 | R@10 | MRR |\n|---|---|---|---|---|---|---|---|---|---|")
    groups = {}
    for u in units:
        if u[0] == cfg: groups.setdefault(keyf(u), []).append(u)
    for k in sorted(groups) + ["ALL"]:
        us = groups[k] if k != "ALL" else [u for u in units if u[0] == cfg]
        ks = [(u[0], u[1], u[2]) for u in us]
        L.append(f"| {k} | {len(us)} | {fmt(met([R[('fp32', cfg)][x][0] for x in ks]))} | {fmt(met([R[('int8', cfg)][x][0] for x in ks]))} |")
for cfg, title in (("mix", "mix corpus (docs in original language; questions ru and en)"), ("ru", "ru corpus, ru questions"), ("en", "en corpus, en questions")):
    L.append(f"\n### {title}")
    table("overall / by category", lambda u: u[3], cfg)
    if cfg == "mix": table("same-language vs cross-language", lambda u: u[4], cfg); table("by question language", lambda u: u[2], cfg)
# differences & bootstrap
rng = np.random.default_rng(20261124); BOOT = 2000
dif = []
for cfg in ("mix", "ru", "en"):
    ks = [(u[0], u[1], u[2]) for u in units if u[0] == cfg]
    d3 = sum(R[("fp32", cfg)][k][1] != R[("int8", cfg)][k][1] and set(R[("fp32", cfg)][k][1]) != set(R[("int8", cfg)][k][1]) for k in ks)
    top1 = sum(R[("fp32", cfg)][k][1][0] != R[("int8", cfg)][k][1][0] for k in ks)
    byq = {}
    for k in ks: byq.setdefault(k[1], []).append(k)
    qids = sorted(byq); n = len(ks)
    h = {nm: {q: np.array([[R[(nm, cfg)][k][0] <= 3, R[(nm, cfg)][k][0] <= 1, R[(nm, cfg)][k][0] <= 10] for k in byq[q]]).sum(0) for q in qids} for nm in ("fp32", "int8")}
    cnt = np.array([len(byq[q]) for q in qids])
    dm = np.stack([h["int8"][q] - h["fp32"][q] for q in qids])  # per question diff of hits (3 cols: r3, r1, r10)
    pt = dm.sum(0) / cnt.sum() * 100
    bs = []
    for _ in range(BOOT):
        s = rng.integers(0, len(qids), len(qids)); bs.append(dm[s].sum(0) / cnt[s].sum() * 100)
    bs = np.array(bs); lo, hi = np.percentile(bs, [2.5, 97.5], axis=0)
    dif.append((cfg, n, len(qids), d3, top1, pt, lo, hi))
L.append("\n### Top-3 differences and paired bootstrap (int8 minus fp32, points; 2000 resamples, clustered by question id so ru/en versions of one question stay together)\n")
L.append("| corpus | units | qids | units with top-3 set differing | units with top-1 differing | dR@3 (pt) [95% CI] | dR@1 (pt) [95% CI] | dR@10 (pt) [95% CI] |\n|---|---|---|---|---|---|---|---|")
for cfg, n, nq, d3, t1, pt, lo, hi in dif:
    c = lambda i: f"{pt[i]:+.2f} [{lo[i]:+.2f}, {hi[i]:+.2f}]"
    L.append(f"| {cfg} | {n} | {nq} | {d3} | {t1} | {c(0)} | {c(1)} | {c(2)} |")
retr = "\n".join(L)
# ---- task 2 tables
cos = np.array([r["cos"] for r in rows])
def stats(x): return f"{len(x)} | {x.min():.5f} | {np.percentile(x,1):.5f} | {np.percentile(x,5):.5f} | {np.median(x):.5f} | {x.mean():.5f}"
T = ["| group | n | min | p1 | p5 | median | mean |\n|---|---|---|---|---|---|---|"]
def add(name, mask):
    if mask.sum() == 0: return
    T.append(f"| {name} | {stats(cos[mask])} |")
kind = np.array([r["kind"] for r in rows]); cyr = np.array([r["cyr"] for r in rows]); nt = np.array([r["ntok"] for r in rows])
add("ALL", np.ones(len(rows), bool)); add("query", kind == "query"); add("passage", kind == "passage")
add("English (Cyrillic share < 0.2)", cyr < .2); add("mixed (0.2 to 0.8)", (cyr >= .2) & (cyr < .8)); add("Russian (>= 0.8)", cyr >= .8)
for lo_, hi_ in ((0, 16), (17, 32), (33, 64), (65, 128), (129, 256), (257, 513)): add(f"tokens {lo_}-{hi_ if hi_ < 513 else 512}", (nt >= lo_) & (nt <= hi_))
worst = sorted(rows, key=lambda r: r["cos"])[:10]
W = "| id | kind | tokens | Cyrillic share | cosine |\n|---|---|---|---|---|\n" + "\n".join(f"| {r['id']} | {r['kind']} | {r['ntok']} | {r['cyr']:.2f} | {r['cos']:.5f} |" for r in worst)
ins = json.load(open(f"{E}/reports/onnx_inspect.json"))
sh = lambda p: hashlib.sha256(open(p, "rb").read()).hexdigest()
lscpu = subprocess.run(["lscpu"], capture_output=True, text=True).stdout
model = [l.split(":", 1)[1].strip() for l in lscpu.splitlines() if l.startswith("Model name")][0]
flags = [l.split(":", 1)[1].split() for l in lscpu.splitlines() if l.startswith("Flags")][0]
fl = [f for f in flags if f.startswith("avx") or f in ("fma", "f16c", "vnni")]
ram = [l for l in open("/proc/meminfo") if l.startswith("MemTotal")][0].split()[1]
import torch, transformers, onnxruntime, onnx
nmix = sum(1 for u in units if u[0] == "mix")
nq_gold = len({u[1] for u in units}); nq_none = sum(q["category"] == "none" for q in qs)
mixdif = dif[0]; width = mixdif[7][0] - mixdif[6][0]
ops = ins["ops"]; mb = ins["bytes_by_dtype"]
md = f"""# E0 baseline: multilingual-e5-small, ORT int8 vs PyTorch fp32 (ADR-0071)

Generated by `scripts/ort_vs_fp32.py`, `scripts/onnx_inspect.py`, `scripts/retrieval_effect.py`. Synthetic corpus only. No timings reported (shared host).

## Host and versions
- CPU: {model}; SIMD flags: {' '.join(fl)}; vCPU {os.cpu_count()}, RAM {int(ram)/1048576:.1f} GiB (shared host)
- python {platform.python_version()}, torch {torch.__version__}, transformers {transformers.__version__}, onnxruntime {onnxruntime.__version__}, onnx {onnx.__version__}, numpy {np.__version__}
- fp32 `model.safetensors` sha256 `{sh(E + '/models/e5-small-fp32/model.safetensors')}`
- int8 `model_quantized.onnx` sha256 `{sh(E + '/models-onnx/e5-small/onnx/model_quantized.onnx')}`
- Setup: torch 1 thread, batch 1, no padding, truncation 512, HF tokenizer for both engines; ORT 1 intra-op thread, inputs input_ids, attention_mask, token_type_ids (zeros; the graph requires it); mean pooling over last_hidden_state, L2 norm.
- Texts: {len(docs)} docs x {{ru,en}} as `passage: ` ({sum(r['kind']=='passage' for r in rows)}), {len(qs)} questions x {{ru,en}} as `query: ` ({sum(r['kind']=='query' for r in rows)}); total {len(rows)}. No document exceeds 512 tokens unless the table says so (max tokens {nt.max()}).

## Task 2: cosine(fp32, ORT int8) of pooled vectors

{chr(10).join(T)}

10 worst texts:

{W}

### How the int8 model is quantised (onnx graph, opset {ins['opset']}, {ins['n_nodes']} nodes)
- Dynamic quantisation (onnxruntime `quantize_dynamic` style): {ins['n_dql']} `DynamicQuantizeLinear` (activations quantised per tensor to uint8 at run time, one per shared input of Q/K/V etc.), {ins['n_matmulinteger']} `MatMulInteger` (all linear layers: Q, K, V, attention output, FFN in/out, 6 per layer x 12), no `QLinear*` ops.
- Weights of the linears: int8, per-channel (zero-point vectors of length 384 or 1536 = output channels, per-channel scale in the Mul after MatMulInteger), all weight zero points are 0 (symmetric). Activation zero point is the dynamic uint8 one.
- Not quantised (float32): the {ops['MatMul']} attention `MatMul` (QK^T and attn x V), Softmax, Erf-GELU, all LayerNorm arithmetic (ReduceMean/Pow/Sqrt/Div), biases, residual adds.
- Embedding tables are quantised: word (250037 x 384), position (512 x 384) and token-type (2 x 384) tables are stored uint8, per-tensor scale and zero point (word table scale 0.01055, zp 127). The graph does `Gather` on the uint8 table, then `DequantizeLinear` ({ops['DequantizeLinear']} nodes), so lookups are int8-table-then-float. Word table = 96,014,208 bytes (91.6 MiB).
- Initializer bytes by dtype: UINT8 {mb['UINT8']:,} ({ins['count_by_dtype']['UINT8']} tensors: the 3 embedding tables + their zero points / activation zero points), INT8 {mb['INT8']:,} ({ins['count_by_dtype']['INT8']} tensors: 72 weights + 72 zero-point vectors), FLOAT {mb['FLOAT']:,} ({ins['count_by_dtype']['FLOAT']} tensors: scales, biases, LayerNorm).
- Op census: {json.dumps(ops)}

## Task 3: dense-only retrieval, fp32 vs ORT int8

Questions with category `none` ({nq_none} of {len(qs)}) are excluded; {nq_gold} questions with gold remain. Dot product of normalised vectors over all {len(docs)} needle docs (no filler). Metrics are success rates (a hit if ANY gold doc is within top-k; some questions have two gold docs), in percent; MRR uses the best-ranked gold doc. `mix` follows build.py: each doc in its original language, each question asked in ru and in en; `same` = every gold doc is in the question language, `xlang` otherwise. One question unit in `mix` = {100/nmix:.3f} points of recall.
{retr}

## Conclusion
1. Per-text cosine ORT int8 vs fp32 has mean {cos.mean():.4f}, p5 {np.percentile(cos,5):.4f}, p1 {np.percentile(cos,1):.4f}, min {cos.min():.4f}; this is the noise floor of today's engine (dynamic per-tensor activations + uint8 embedding tables).
2. A realistic acceptance for an int8 Rust engine vs fp32 is cosine >= {np.floor(np.percentile(cos,5)*1000)/1000:.3f} at p5 and >= {np.floor(cos.min()*1000)/1000:.3f} at min, mean >= {np.floor(cos.mean()*1000)/1000:.3f}; it should be judged against the ORT-vs-fp32 distribution above rather than 0.99999 (that bound is for fp32 golden only).
3. Buckets (query/passage, ru/en, token length) differ by under 0.0003 in mean cosine, so one global threshold suffices; the set has no text over 183 tokens, so long-text (up to 512) drift of int8 is NOT covered here; the 512-token golden cases cover fp32 only.
4. Recall effect of this int8 noise: dR@3 (mix) = {mixdif[5][0]:+.2f} pt, 95% CI [{mixdif[6][0]:+.2f}, {mixdif[7][0]:+.2f}], interval width {width:.2f} pt; {mixdif[3]} of {mixdif[1]} units change their top-3 set.
5. One question unit is {100/nmix:.2f} points ({nmix} units, {nq_gold} independent qids = {100/nq_gold:.2f} pt per qid) and the paired-CI width is {width:.1f} pt, so a "recall within +-0.5 points" claim is {'measurable' if width <= 1.0 else 'NOT measurable'} on this set (needs CI half-width well below 0.5 pt, i.e. far more questions).
"""
open(f"{E}/reports/e0-baseline.md", "w").write(md)
open(f"{V}/README.md", "w").write(f"""# Vectors (e5-small, normalised pooled, 384-d, float32, row order = meta.json)
Produced by scripts/ort_vs_fp32.py and retrieval_effect.py. Texts embedded with `passage: ` / `query: ` prefixes, truncation 512, torch fp32, 1 thread.
- `meta.json`: `doc_ids` ({len(did)}, row order of docs files), `question_ids` ({len(qid)}, incl. {nq_none} category `none`), `question_category`, `question_gold` (doc_ids), `doc_lang_orig`.
- `fp32_docs_ru.npy`, `fp32_docs_en.npy` [{len(did)},384]: rows follow `doc_ids`; ru/en version of each doc as passage.
- `fp32_questions_ru.npy`, `fp32_questions_en.npy` [{len(qid)},384]: rows follow `question_ids`.
- `ort_int8_*` same layout for the ORT int8 model (`model_quantized.onnx`).
- `fp32_all.npy`, `ort_int8_all.npy` [{len(ids)},384] with `ids_all.json` (ids like `e001-1.ru`, `e001-q1.en`): everything in one matrix.
- Order of files in the synthetic dir: docs-a, docs-b, docs-c; questions-a, -b, -c, each in file order.
""")
print(md[:200]); print(retr)
