#!/usr/bin/env python
"""E3 quantisation simulation (ADR-0071 sections 2-3) for BERT/XLM-R encoders:
multilingual-e5-small (default) and bge-m3 (`--model bge-m3`).

Own forward pass from model.safetensors with switchable int8 simulation that reproduces integer
arithmetic exactly: round half away from zero, clamp [-127,127], products of integer-valued
operands accumulated exactly (partial sums < 2^24 in fp32 -> exact; K=1536 split in two halves
summed in fp64 = int32 semantics), then dequantised acc * s_x[row] * s_w[col] + bias in fp32.

usage (prefix any command with `--model bge-m3` to use bge-m3; outputs then go to reports/quant-sim/bge-m3/):
  quant_sim.py verify [N]                     # own fp32 vs transformers.AutoModel (e5: all corpus texts; bge: N=20 sample texts)
  quant_sim.py long CONFIG[,CONFIG] [N]       # N texts per (bucket 256/384/512, lang ru/en/mix) [16] -> OUT/long/
  quant_sim.py sample CONFIG[,CONFIG] [NSYN]  # bge-m3 sample: 2*NSYN docs + 2*NSYN questions [30] + 12 x 512-token texts -> OUT/sample/
                                              # (QS_BLOCK_FP32=1: block GEMM in fp32, used for the bge-m3 runs)
  quant_sim.py ort SET                        # published model_quantized.onnx on the texts of SET (long|sample)
  quant_sim.py corpus                         # all configs on synthetic docs+questions
  quant_sim.py filler N CONFIG[,CONFIG] OUT   # embed N filler records (lang_orig) per config
  quant_sim.py timing N [CONFIGS]             # time configs (default fp32,full) on N filler records
"""
import glob
import json
import math
import os
import sys
import time

import numpy as np
import torch
from safetensors.torch import load_file

torch.set_num_threads(int(os.environ.get("QS_THREADS", "2")))
torch.set_grad_enabled(False)
HOME = os.environ.get("ENCODER_WORK_DIR", ".")
SYNTH = os.environ.get("SYNTH_DIR", "synth")
# Per-model specs; sizes, eps and position offset are read from config.json.
SPECS = {
    "e5-small": dict(path=f"{HOME}/models/e5-small-fp32", pool="mean", prefix_q="query: ", prefix_p="passage: ",
                     onnx=f"{HOME}/models-onnx/e5-small/onnx/model_quantized.onnx",
                     out=f"{HOME}/reports/quant-sim"),
    "bge-m3": dict(path=f"{HOME}/models/bge-m3-fp32", pool="cls", prefix_q="", prefix_p="",
                   onnx=f"{HOME}/models-onnx/bge-m3/onnx/model_quantized.onnx",
                   out=f"{HOME}/reports/quant-sim/bge-m3"),
}
MODEL_NAME = "e5-small"
if len(sys.argv) > 2 and sys.argv[1] == "--model":
    MODEL_NAME = sys.argv[2]
    del sys.argv[1:3]
SPEC = SPECS[MODEL_NAME]
MODEL = SPEC["path"]
OUT = SPEC["out"]
_CFG = json.load(open(f"{MODEL}/config.json"))
NL, H, NH = _CFG["num_hidden_layers"], _CFG["hidden_size"], _CFG["num_attention_heads"]
HD = H // NH
EPS = _CFG["layer_norm_eps"]
# XLM-R (RobertaEmbeddings): position ids start at padding_idx + 1; BERT: at 0
POS_OFFSET = _CFG["pad_token_id"] + 1 if _CFG["model_type"] in ("xlm-roberta", "roberta") else 0

# ---------------------------------------------------------------- configurations
# w: None | "chan" | "tensor"     a: None | "row" | "seq" | "clip999" | "clip99"
# t: None | "row"                 skip_groups: groups kept fp32 (W and A)   skip_layers: layers kept fp32
GROUPS = ("qk", "vo", "ffn_in", "ffn_out")
FULL = dict(w="chan", a="row", t="row")
CONFIGS = {
    "fp32": dict(),
    "T": dict(t="row"),
    "W": dict(w="chan"),
    "W+T": dict(w="chan", t="row"),
    "W+A": dict(w="chan", a="row"),
    "full": dict(FULL),
    "full-Wtensor": dict(FULL, w="tensor"),
    "full-Aseq": dict(FULL, a="seq"),
    "full-Aclip999": dict(FULL, a="clip999"),
    "full-Aclip99": dict(FULL, a="clip99"),
    "full-fp32qk": dict(FULL, skip_groups=("qk",)),
    "full-fp32vo": dict(FULL, skip_groups=("vo",)),
    "full-fp32ffn_in": dict(FULL, skip_groups=("ffn_in",)),
    "full-fp32ffn_out": dict(FULL, skip_groups=("ffn_out",)),
    "full-fp32L0": dict(FULL, skip_layers=(0,)),
    "full-fp32L11": dict(FULL, skip_layers=(11,)),
    # W8 everywhere, but activations of FFN-out kept fp32 (W8A32 for that one Linear)
    "full-A32ffn_out": dict(FULL, a32_groups=("ffn_out",)),
    # follow-up probes (run 2)
    "full-fp32v": dict(FULL, skip_names=("v",)),
    "full-fp32o": dict(FULL, skip_names=("o",)),
    "full-A32vo": dict(FULL, a32_groups=("vo",)),
    "full-Ag64": dict(FULL, a="g64"),
    "full-Ag32": dict(FULL, a="g32"),
    # addendum (block-size decision, bge-m3)
    "full-Ag16": dict(FULL, a="g16"),
    "full-Ag64-A32v": dict(FULL, a="g64", a32_names=("v",)),  # B=64 everywhere, V weights int8 but V input fp32
    # weights with one scale per (output channel, block of B input channels) as well (ggml Q8_0-like)
    "Wg64": dict(w="g64"),
    "full-Ag64-Wg64": dict(FULL, w="g64", a="g64"),
    "full-Ag32-Wg32": dict(FULL, w="g32", a="g32"),
}


def rnd(x):  # round half away from zero, like Rust f32::round
    return torch.sign(x) * torch.floor(x.abs() + 0.5)


def quant_sym(x, absmax):
    s = absmax / 127.0
    s = torch.where(s == 0, torch.ones_like(s), s)
    return torch.clamp(rnd(x / s), -127, 127), s


def quant_act(x, mode):
    a = x.abs()
    if mode == "row":
        m = a.amax(1, keepdim=True)
    elif mode == "seq":
        m = a.amax().reshape(1, 1).expand(x.shape[0], 1)
    elif mode == "clip999":
        m = torch.quantile(a, 0.999, dim=1, keepdim=True)
    elif mode == "clip99":
        m = torch.quantile(a, 0.99, dim=1, keepdim=True)
    else:
        raise ValueError(mode)
    return quant_sym(x, m)


def int_matmul(xq, wq_t):
    """xq [T,K], wq_t [K,N], both integer-valued fp32; exact int32-semantics accumulation."""
    K = xq.shape[1]
    if K * 127 * 127 < 2 ** 24:
        return (xq @ wq_t).double()
    acc = torch.zeros(xq.shape[0], wq_t.shape[1], dtype=torch.float64)
    step = (2 ** 24) // (127 * 127)
    for k0 in range(0, K, step):
        acc += (xq[:, k0:k0 + step] @ wq_t[k0:k0 + step]).double()
    assert acc.abs().max() < 2 ** 31
    return acc


class Model:
    def __init__(self, path=MODEL, sd=None):
        if sd is None:
            if os.path.exists(f"{path}/model.safetensors"):
                sd = load_file(f"{path}/model.safetensors")
            else:
                sd = torch.load(f"{path}/pytorch_model.bin", map_location="cpu", weights_only=True, mmap=True)
        sd = {k[len("roberta."):] if k.startswith("roberta.") else k: v for k, v in sd.items()}
        self.sd = sd
        self.word = sd["embeddings.word_embeddings.weight"]
        self.pos = sd["embeddings.position_embeddings.weight"]
        self.tt = sd["embeddings.token_type_embeddings.weight"][0]
        self.eln = (sd["embeddings.LayerNorm.weight"], sd["embeddings.LayerNorm.bias"])
        self.layers = []
        for i in range(NL):
            p = f"encoder.layer.{i}."
            g = lambda n: sd[p + n]
            L = {
                "q": (g("attention.self.query.weight"), g("attention.self.query.bias")),
                "k": (g("attention.self.key.weight"), g("attention.self.key.bias")),
                "v": (g("attention.self.value.weight"), g("attention.self.value.bias")),
                "o": (g("attention.output.dense.weight"), g("attention.output.dense.bias")),
                "fi": (g("intermediate.dense.weight"), g("intermediate.dense.bias")),
                "fo": (g("output.dense.weight"), g("output.dense.bias")),
                "ln1": (g("attention.output.LayerNorm.weight"), g("attention.output.LayerNorm.bias")),
                "ln2": (g("output.LayerNorm.weight"), g("output.LayerNorm.bias")),
            }
            self.layers.append(L)
        self._wq = {}

    def wquant(self, li, name, mode):
        key = (li, name, mode)
        if key not in self._wq:
            W = self.layers[li][name][0]
            if mode.startswith("g"):  # per output channel and per block of G input channels
                G = int(mode[1:])
                N, K = W.shape
                wb = W.view(N, K // G, G)
                wq, s = quant_sym(wb, wb.abs().amax(2, keepdim=True))  # s [N, nb, 1]
                self._wq[key] = (wq.reshape(N, K).t().contiguous(), s[:, :, 0].t().contiguous())  # sw [nb, N]
                return self._wq[key]
            if mode == "chan":
                m = W.abs().amax(1, keepdim=True)
            else:
                m = W.abs().amax().reshape(1, 1).expand(W.shape[0], 1)
            wq, s = quant_sym(W, m)
            # (integer-valued weights transposed [K,N] kept as fp32 for speed, scale [N])
            self._wq[key] = (wq.t().contiguous(), s.reshape(-1))
        return self._wq[key]

    def linear(self, x, li, name, group, cfg):
        W, b = self.layers[li][name]
        on = (li not in cfg.get("skip_layers", ())) and (group not in cfg.get("skip_groups", ())) \
            and (name not in cfg.get("skip_names", ()))
        wmode = cfg.get("w") if on else None
        amode = cfg.get("a") if on and group not in cfg.get("a32_groups", ()) \
            and name not in cfg.get("a32_names", ()) else None
        if wmode is None and amode is None:
            return x @ W.t() + b
        if amode is None:
            wq_t, sw = self.wquant(li, name, wmode)
            if sw.dim() == 2:  # block weight scales [nb, N]
                sw = sw.repeat_interleave(wq_t.shape[0] // sw.shape[0], 0)
            return x @ (wq_t * sw) + b
        if amode.startswith("g"):  # per row, per block of G input channels: one scale per block
            G = int(amode[1:])
            T, K = x.shape
            assert K % G == 0, (K, G)  # no partial last block for any Linear of e5-small / bge-m3
            nb = K // G
            xb = x.view(T, nb, G)
            xq, sx = quant_sym(xb, xb.abs().amax(2, keepdim=True))  # sx [T, nb, 1]
            wq_t, sw = self.wquant(li, name, wmode)
            if sw.dim() == 2:  # weights also per block: acc = sum_b s_x[t,b] s_w[b,n] int_partial_b (fp32 GEMM)
                assert sw.shape[0] == nb
                return ((xq * sx).reshape(T, K) @ (wq_t * sw.repeat_interleave(G, 0))) + b
            # sum_b s_x[t,b] * (int32 partial sum of block b): computed as one fp64 GEMM of s_x[t,b]*q[t,k]
            # (product of two fp32 numbers is exact in fp64) with the integer weights. Equal to the per-block
            # int32 accumulation up to fp64 rounding (checked against the explicit per-block loop: QS_BLOCK_LOOP=1).
            if os.environ.get("QS_BLOCK_LOOP"):
                N = wq_t.shape[1]
                acc = torch.zeros(T, N, dtype=torch.float64)
                for g in range(nb):
                    acc += (xq[:, g] @ wq_t[g * G:(g + 1) * G]).double() * sx[:, g].double()
            elif os.environ.get("QS_BLOCK_FP32"):  # fp32 GEMM of dequantised activations (used for bge-m3: speed)
                acc = ((xq * sx).reshape(T, K) @ wq_t).double()
            else:
                acc = (xq.double() * sx.double()).reshape(T, K) @ wq_t.double()
            return (acc * sw.double()).float() + b
        xq, sx = quant_act(x, amode)
        if wmode is None:  # A only (not used in the configs, kept for completeness)
            return (xq * sx) @ W.t() + b
        wq_t, sw = self.wquant(li, name, wmode)
        acc = int_matmul(xq, wq_t)
        return (acc * sx.double() * sw.double()).float() + b

    @staticmethod
    def ln(x, wb):
        return torch.nn.functional.layer_norm(x, (H,), wb[0], wb[1], eps=EPS)

    def embed(self, ids, cfg):
        rows = self.word[ids]
        if cfg.get("t") == "row":
            q, s = quant_sym(rows, rows.abs().amax(1, keepdim=True))
            rows = q * s
        x = rows + self.pos[POS_OFFSET: POS_OFFSET + len(ids)] + self.tt
        return self.ln(x, self.eln)

    def forward(self, ids, cfg, keep_layers=False):
        """ids: LongTensor [T] (one text, no padding). Returns pooled L2-normalised [H] (+ layers)."""
        x = self.embed(ids, cfg)
        hs = [x] if keep_layers else None
        T = x.shape[0]
        for li, L in enumerate(self.layers):
            q = self.linear(x, li, "q", "qk", cfg)
            k = self.linear(x, li, "k", "qk", cfg)
            v = self.linear(x, li, "v", "vo", cfg)
            q = q.view(T, NH, HD).transpose(0, 1)
            k = k.view(T, NH, HD).transpose(0, 1)
            v = v.view(T, NH, HD).transpose(0, 1)
            sc = (q @ k.transpose(1, 2)) / math.sqrt(HD)
            ctx = (torch.softmax(sc, -1) @ v).transpose(0, 1).reshape(T, H)
            x = self.ln(self.linear(ctx, li, "o", "vo", cfg) + x, L["ln1"])
            f = torch.nn.functional.gelu(self.linear(x, li, "fi", "ffn_in", cfg))
            x = self.ln(self.linear(f, li, "fo", "ffn_out", cfg) + x, L["ln2"])
            if keep_layers:
                hs.append(x)
        p = x[0] if SPEC["pool"] == "cls" else x.mean(0)
        p = p / p.norm()
        return (p, hs) if keep_layers else p


# ---------------------------------------------------------------- data
def load_synth():
    docs, qs = [], []
    for f in sorted(glob.glob(f"{SYNTH}/docs-*.jsonl")):
        docs += [json.loads(l) for l in open(f, encoding="utf-8") if l.strip()]
    for f in sorted(glob.glob(f"{SYNTH}/questions-*.jsonl")):
        qs += [json.loads(l) for l in open(f, encoding="utf-8") if l.strip()]
    return docs, qs


def doc_text(d, lang):  # the garden-eval corpus file body (build.py)
    return f"# {d['title_' + lang]}\n\n{d['date']} · {d['type']}\n\n{d['text_' + lang]}\n"


def corpus_texts():
    """List of dicts: id, kind, lang, text (prefixed)."""
    docs, qs = load_synth()
    out = []
    for d in docs:
        for lang in ("ru", "en"):
            out.append(dict(id=f"{d['doc_id']}.{lang}", kind="passage", lang=lang,
                            text="passage: " + doc_text(d, lang)))
    for q in qs:
        for lang in ("ru", "en"):
            out.append(dict(id=f"{q['qid']}-{lang}", kind="query", lang=lang, text="query: " + q[f"q_{lang}"]))
    return out


def tokenizer():
    from transformers import AutoTokenizer
    return AutoTokenizer.from_pretrained(MODEL)


def tokenize(tok, texts):
    return [torch.tensor(tok(t, truncation=True, max_length=512)["input_ids"], dtype=torch.long) for t in texts]


def long_texts(n_per=16, targets=(256, 384, 512), langs=("ru", "en", "mix"), margin=0):
    """Concatenated synthetic docs of exactly `target` tokens (after truncation), like ort_vs_fp32.py --long.
    margin=0 reproduces ort_vs_fp32.py's texts exactly (e5, `passage: ` prefix); use a margin when no prefix is used."""
    import random
    docs, _ = load_synth()
    tok = tokenizer()
    rng = random.Random(20261124)
    ntk = lambda t: len(tok("passage: " + t)["input_ids"])
    out = []
    for target in targets:
        for lang in langs:
            for j in range(n_per):
                order = rng.sample(docs, len(docs))
                parts = []
                for k, d in enumerate(order):
                    l = lang if lang != "mix" else ("ru", "en")[(k + j) % 2]
                    parts.append(d[f"text_{l}"])
                    if ntk("\n\n".join(parts)) >= target + margin:
                        break
                out.append(dict(id=f"long{target}-{lang}-{j:02d}", kind="passage", lang=lang, maxlen=target,
                                text=SPEC["prefix_p"] + "\n\n".join(parts)))
    return out


def sample_texts(nsyn=30):
    """bge-m3 sample: nsyn docs + nsyn questions in ru and en (no prefixes) + 12 texts of exactly 512 tokens."""
    import random
    docs, qs = load_synth()
    rng = random.Random(7)
    out = []
    for d in rng.sample(docs, nsyn):
        for lang in ("ru", "en"):
            out.append(dict(id=f"{d['doc_id']}.{lang}", kind="passage", lang=lang, maxlen=512,
                            text=SPEC["prefix_p"] + doc_text(d, lang)))
    for q in rng.sample(qs, nsyn):
        for lang in ("ru", "en"):
            out.append(dict(id=f"{q['qid']}-{lang}", kind="query", lang=lang, maxlen=512,
                            text=SPEC["prefix_q"] + q[f"q_{lang}"]))
    return out + long_texts(4, (512,), margin=8)


def tokenize_set(tok, texts):
    ids = [torch.tensor(tok(t["text"], truncation=True, max_length=t["maxlen"])["input_ids"], dtype=torch.long)
           for t in texts]
    for t, x in zip(texts, ids):
        if t["id"].startswith("long"):
            assert len(x) == t["maxlen"], (t["id"], len(x))
    return ids


def run_set(texts, names, outdir):
    """All configs on a text set; writes texts.json, pooled-<cfg>.npy, layerr-<cfg>.npy, cos-<cfg>.npy into outdir."""
    tok = tokenizer()
    ids = tokenize_set(tok, texts)
    os.makedirs(outdir, exist_ok=True)
    json.dump([dict(t, ntok=len(x)) for t, x in zip(texts, ids)], open(f"{outdir}/texts.json", "w"), ensure_ascii=False)
    m = Model()
    N = len(ids)
    pooled = {c: np.zeros((N, H), np.float32) for c in names}
    lerr = {c: np.zeros((N, NL + 1), np.float32) for c in names}
    t0 = time.time()
    for n, i in enumerate(sorted(range(N), key=lambda i: len(ids[i]))):
        p0, h0 = m.forward(ids[i], {}, keep_layers=True)
        for c in names:
            p, hs = (p0, h0) if c == "fp32" else m.forward(ids[i], CONFIGS[c], keep_layers=True)
            pooled[c][i] = p.numpy()
            lerr[c][i] = [float((a - b).norm() / b.norm()) for a, b in zip(hs, h0)]
        if n % 10 == 0:
            print(f"{n}/{N} T={len(ids[i])} {time.time() - t0:.0f}s", flush=True)
    ref = None
    if os.path.exists(f"{outdir}/pooled-fp32.npy") and "fp32" not in names:
        ref = np.load(f"{outdir}/pooled-fp32.npy")
    for c in names:
        np.save(f"{outdir}/pooled-{c}.npy", pooled[c])
        np.save(f"{outdir}/layerr-{c}.npy", lerr[c])
    ref = pooled["fp32"] if "fp32" in names else ref
    if ref is not None:
        for c in names:
            cos = (pooled[c] * ref).sum(1)
            np.save(f"{outdir}/cos-{c}.npy", cos)
            print(f"{c}: min {cos.min():.5f} median {np.median(cos):.5f}", flush=True)
    print(f"done {time.time() - t0:.0f}s", flush=True)


def cmd_ort(setname):
    import onnxruntime as ort
    outdir = f"{OUT}/{setname}"
    texts = json.load(open(f"{outdir}/texts.json"))
    so = ort.SessionOptions()
    so.intra_op_num_threads = int(os.environ.get("QS_THREADS", "2"))
    so.inter_op_num_threads = 1
    sess = ort.InferenceSession(SPEC["onnx"], so, providers=["CPUExecutionProvider"])
    need = {i.name for i in sess.get_inputs()}
    outs = [o.name for o in sess.get_outputs()]
    print("inputs", sorted(need), "outputs", outs, flush=True)
    tok = tokenizer()
    ids = tokenize_set(tok, texts)
    P = np.zeros((len(ids), H), np.float32)
    t0 = time.time()
    for i, x in enumerate(ids):
        a = x.numpy()[None].astype(np.int64)
        feed = {"input_ids": a, "attention_mask": np.ones_like(a), "token_type_ids": np.zeros_like(a)}
        h = sess.run(["last_hidden_state"], {k: v for k, v in feed.items() if k in need})[0][0]
        p = h[0] if SPEC["pool"] == "cls" else h.mean(0)
        P[i] = p / np.linalg.norm(p)
    np.save(f"{outdir}/pooled-ORTint8.npy", P)
    ref = np.load(f"{outdir}/pooled-fp32.npy")
    cos = (P * ref).sum(1)
    np.save(f"{outdir}/cos-ORTint8.npy", cos)
    print(f"ORTint8: min {cos.min():.5f} median {np.median(cos):.5f} ({time.time() - t0:.0f}s, ort {ort.__version__})")


# ---------------------------------------------------------------- commands
def cmd_verify(n=None):
    from transformers import AutoModel
    if MODEL_NAME == "e5-small":
        texts = corpus_texts()
        tok = tokenizer()
        ids = tokenize(tok, [t["text"] for t in texts])
    else:  # 16 sample texts + 4 of 512 tokens
        st = sample_texts()
        texts = st[:: max(1, 120 // 16)][:16] + st[-4:]
        texts = texts[:n] if n else texts
        ids = tokenize_set(tokenizer(), texts)
    ref = AutoModel.from_pretrained(MODEL, torch_dtype=torch.float32, attn_implementation="eager").eval()
    m = Model(sd=ref.state_dict())
    cos, maxdiff = [], []
    for i, x in enumerate(ids):
        o = ref(input_ids=x[None], attention_mask=torch.ones_like(x)[None], output_hidden_states=True)
        lh = o.last_hidden_state[0]
        hp = lh[0] if SPEC["pool"] == "cls" else lh.mean(0)
        hp = hp / hp.norm()
        p, hs = m.forward(x, {}, keep_layers=True)
        cos.append(float(p @ hp))
        maxdiff.append(max(float((a - b[0]).abs().max()) for a, b in zip(hs, o.hidden_states)))
    cos, maxdiff = np.array(cos), np.array(maxdiff)
    res = dict(model=MODEL_NAME, n=len(cos), ntok_max=max(len(x) for x in ids), cos_min=float(cos.min()),
               cos_mean=float(cos.mean()), layer_maxabs_max=float(maxdiff.max()),
               layer_maxabs_median=float(np.median(maxdiff)))
    print(json.dumps(res))
    os.makedirs(OUT, exist_ok=True)
    json.dump(res, open(f"{OUT}/verify.json", "w"), indent=1)


def cmd_corpus(names=None):
    names = names or list(CONFIGS)
    texts = corpus_texts()
    tok = tokenizer()
    ids = tokenize(tok, [t["text"] for t in texts])
    m = Model()
    os.makedirs(OUT, exist_ok=True)
    json.dump([dict(t, ntok=len(x)) for t, x in zip(texts, ids)], open(f"{OUT}/texts.json", "w"),
              ensure_ascii=False)
    N = len(ids)
    pooled = {c: np.zeros((N, H), np.float32) for c in names}
    lerr = {c: np.zeros((N, NL + 1), np.float32) for c in names}
    order = sorted(range(N), key=lambda i: len(ids[i]))
    t0 = time.time()
    for n, i in enumerate(order):
        p0, h0 = m.forward(ids[i], {}, keep_layers=True)
        for c in names:
            if c == "fp32":
                p, hs = p0, h0
            else:
                p, hs = m.forward(ids[i], CONFIGS[c], keep_layers=True)
            pooled[c][i] = p.numpy()
            lerr[c][i] = [float((a - b).norm() / b.norm()) for a, b in zip(hs, h0)]
        if n % 50 == 0:
            print(f"{n}/{N} T={len(ids[i])} {time.time() - t0:.0f}s", flush=True)
    for c in names:
        np.save(f"{OUT}/pooled-{c}.npy", pooled[c])
        np.save(f"{OUT}/layerr-{c}.npy", lerr[c])
    print(f"done {time.time() - t0:.0f}s")


def filler_records(n):
    path = f"{OUT}/filler-{n}.jsonl"
    if not os.path.exists(path):
        os.system(f"python3 -I {SYNTH}/filler.py {SYNTH}/world.json {n} {path} 7")
    return [json.loads(l) for l in open(path, encoding="utf-8")]


def cmd_filler(n, names, out):
    recs = filler_records(n)
    tok = tokenizer()
    texts = ["passage: " + doc_text(d, d["lang_orig"]) for d in recs]
    ids = tokenize(tok, texts)
    m = Model()
    for c in names:
        t0 = time.time()
        P = np.zeros((len(ids), H), np.float32)
        for i, x in enumerate(ids):
            P[i] = m.forward(x, CONFIGS[c]).numpy()
            if i % 1000 == 0:
                print(c, i, f"{time.time() - t0:.0f}s", flush=True)
        np.save(f"{out}-{c}.npy", P)
        print(c, "done", f"{time.time() - t0:.0f}s", flush=True)


def cmd_timing(n, names=("fp32", "full")):
    recs = filler_records(10000)[:n]
    tok = tokenizer()
    ids = tokenize(tok, ["passage: " + doc_text(d, d["lang_orig"]) for d in recs])
    print("mean tokens", np.mean([len(x) for x in ids]))
    m = Model()
    for c in names:
        t0 = time.time()
        for x in ids:
            m.forward(x, CONFIGS[c])
        print(c, f"{time.time() - t0:.1f}s for {n}")


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "verify":
        cmd_verify(int(sys.argv[2]) if len(sys.argv) > 2 else None)
    elif cmd == "long":
        n = int(sys.argv[3]) if len(sys.argv) > 3 else 16
        run_set(long_texts(n, margin=0 if SPEC["prefix_p"] else 8), sys.argv[2].split(","), f"{OUT}/long")
    elif cmd == "sample":
        run_set(sample_texts(int(sys.argv[3]) if len(sys.argv) > 3 else 30), sys.argv[2].split(","), f"{OUT}/sample")
    elif cmd == "ort":
        cmd_ort(sys.argv[2])
    elif cmd == "corpus":
        cmd_corpus(sys.argv[2].split(",") if len(sys.argv) > 2 else None)
    elif cmd == "filler":
        cmd_filler(int(sys.argv[2]), sys.argv[3].split(","), sys.argv[4])
    elif cmd == "timing":
        cmd_timing(int(sys.argv[2]), *([sys.argv[3].split(",")] if len(sys.argv) > 3 else []))
