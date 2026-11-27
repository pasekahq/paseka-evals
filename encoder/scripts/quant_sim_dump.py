#!/usr/bin/env python
"""E3 check (ADR-0071): dump the Python simulation of a quantisation scheme (default `full-Ag64`
of quant_sim.py, imported unchanged) on the golden cases, in the golden dump format, and check
the engine weight file written by `ulei-garden-embed convert` against the simulation's own
quantisation of the same checkpoint.

usage:
  quant_sim_dump.py dump GOLDEN_DIR OUT_DIR [SCHEME]   # emb, layer_NN, pooled per case + manifest.json
                                                        # (SIM_LN64=1: LayerNorm in f64 like the engine)
  quant_sim_dump.py compare DIR_A DIR_B                 # per-tensor max abs diff and pooled cosine, A vs B
  quant_sim_dump.py weights UIW_FILE                    # int8 weights, scales and token table vs quant_sim
  quant_sim_dump.py linears GOLDEN_DIR OUT_DIR CASE[,CASE] [SCHEME]
                                                        # input and output of every Linear of the scheme
"""
import json
import os
import struct
import sys

import numpy as np
import torch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import quant_sim as qs  # noqa: E402  (e5-small; argv has no --model)


def ln64(x, wb):
    """LayerNorm as ulei-infer's ops::layer_norm: mean and biased variance in f64, the
    normalised value cast to f32, then gamma and beta in f32."""
    x64 = x.double()
    mean = x64.mean(1, keepdim=True)
    var = ((x64 - mean) ** 2).mean(1, keepdim=True)
    inv = 1.0 / torch.sqrt(var + float(np.float32(qs.EPS)))
    return ((x64 - mean) * inv).float() * wb[0] + wb[1]


def dump(golden, out, scheme="full-Ag64"):
    if os.environ.get("SIM_LN64"):  # perturbation probe: LayerNorm in the engine's arithmetic
        qs.Model.ln = staticmethod(ln64)
    man = json.load(open(f"{golden}/manifest.json"))
    m = qs.Model()
    cfg = qs.CONFIGS[scheme]
    os.makedirs(out, exist_ok=True)
    cases = []
    for c in man["cases"]:
        ids = torch.tensor(c["input_ids"], dtype=torch.long)
        p, hs = m.forward(ids, cfg, keep_layers=True)
        d = f"{out}/{c['id']}"
        os.makedirs(d, exist_ok=True)
        tensors = {}
        for i, h in enumerate(hs):
            name = "emb" if i == 0 else f"layer_{i - 1:02d}"
            h.numpy().astype("<f4").tofile(f"{d}/{name}.f32")
            tensors[name] = {"file": f"{c['id']}/{name}.f32", "shape": list(h.shape)}
        p.numpy().astype("<f4").tofile(f"{d}/pooled.f32")
        tensors["pooled"] = {"file": f"{c['id']}/pooled.f32", "shape": [p.shape[0]]}
        cases.append(dict(c, tensors=tensors))
        print(c["id"], len(c["input_ids"]), flush=True)
    res = dict(man, cases=cases, scheme=scheme, ln="f64 (engine)" if os.environ.get("SIM_LN64") else "torch f32", source="quant_sim.py (simulated integer arithmetic)",
               torch=torch.__version__)
    json.dump(res, open(f"{out}/manifest.json", "w"), indent=1, ensure_ascii=False)


def read_uiw(path):
    f = open(path, "rb")
    pre = f.read(24)
    assert pre[:8] == b"ULEIINFW", pre[:8]
    n = struct.unpack("<Q", pre[16:24])[0]
    header = json.loads(f.read(n))
    start = -(-(24 + n) // 64) * 64
    dt = {"f32": "<f4", "i8": "i1", "u32": "<u4"}
    mm = np.memmap(path, dtype=np.uint8, mode="r")
    out = {}
    for t in header["tensors"]:
        cnt = int(np.prod(t["shape"]))
        width = np.dtype(dt[t["dtype"]]).itemsize
        off = start + t["offset"]
        out[t["name"]] = np.frombuffer(mm[off: off + cnt * width].tobytes(), dt[t["dtype"]]).reshape(t["shape"])
    return header["meta"], out


def weights(path):
    meta, t = read_uiw(path)
    print(json.dumps({k: v for k, v in meta.items() if k != "config"}))
    m = qs.Model()
    names = {"q": "attention.self.query", "k": "attention.self.key", "v": "attention.self.value",
             "o": "attention.output.dense", "fi": "intermediate.dense", "fo": "output.dense"}
    res = dict(linear_int8_mismatch=0, linear_scale_mismatch=0, linear_values=0)
    for li in range(qs.NL):
        for short, long in names.items():
            wq_t, sw = m.wquant(li, short, "chan")
            want_q = wq_t.t().numpy().astype(np.int8)
            got_q = t[f"encoder.layer.{li}.{long}.weight"]
            res["linear_int8_mismatch"] += int((want_q != got_q).sum())
            res["linear_values"] += want_q.size
            got_s = t[f"encoder.layer.{li}.{long}.scale"]
            res["linear_scale_mismatch"] += int((sw.numpy().view(np.uint32) != got_s.view(np.uint32)).sum())
    word = m.word
    q, s = qs.quant_sym(word, word.abs().amax(1, keepdim=True))
    row = t["embeddings.word_embeddings.row_of_id"].astype(np.int64)
    rows = t["embeddings.word_embeddings.weight"][row]
    scales = t["embeddings.word_embeddings.scale"][row]
    res["table_int8_mismatch"] = int((q.numpy().astype(np.int8) != rows).sum())
    res["table_scale_mismatch"] = int((s.reshape(-1).numpy().view(np.uint32) != scales.view(np.uint32)).sum())
    res["table_values"] = int(q.numel())
    order = np.argsort(row)
    res["row_order_first_ids"] = order[:10].tolist()
    print(json.dumps(res))


def linears(golden, out, cases, scheme="full-Ag64"):
    """Records x and y of every Linear call of the simulated forward pass (teacher forcing per Linear)."""
    man = json.load(open(f"{golden}/manifest.json"))
    m = qs.Model()
    cfg = qs.CONFIGS[scheme]
    names = {"q": "attention.self.query", "k": "attention.self.key", "v": "attention.self.value",
             "o": "attention.output.dense", "fi": "intermediate.dense", "fo": "output.dense"}
    orig = qs.Model.linear
    rec = []

    def hook(self, x, li, name, group, cfg):
        y = orig(self, x, li, name, group, cfg)
        rec.append((li, name, x.clone(), y.clone()))
        return y

    qs.Model.linear = hook
    entries = []
    for c in man["cases"]:
        if c["id"] not in cases.split(","):
            continue
        rec.clear()
        m.forward(torch.tensor(c["input_ids"], dtype=torch.long), cfg)
        os.makedirs(f"{out}/{c['id']}", exist_ok=True)
        for li, name, x, y in rec:
            base = f"{c['id']}/L{li:02d}-{name}"
            x.numpy().astype("<f4").tofile(f"{out}/{base}.x.f32")
            y.numpy().astype("<f4").tofile(f"{out}/{base}.y.f32")
            entries.append(dict(case=c["id"], layer=li, linear=f"encoder.layer.{li}.{names[name]}",
                                x=f"{base}.x.f32", y=f"{base}.y.f32", x_shape=list(x.shape), y_shape=list(y.shape)))
    json.dump(dict(scheme=scheme, linears=entries), open(f"{out}/linears.json", "w"), indent=1)
    print(len(entries), "linear calls")


def compare(a, b):
    ma, mb = json.load(open(f"{a}/manifest.json")), json.load(open(f"{b}/manifest.json"))
    worst, wcos = 0.0, 1.0
    for ca, cb in zip(ma["cases"], mb["cases"]):
        assert ca["id"] == cb["id"]
        diffs = []
        for name in [k for k in ca["tensors"] if k != "pooled"]:
            x = np.fromfile(f"{a}/{ca['tensors'][name]['file']}", "<f4")
            y = np.fromfile(f"{b}/{cb['tensors'][name]['file']}", "<f4")
            diffs.append(float(np.abs(x - y).max()))
        pa = np.fromfile(f"{a}/{ca['tensors']['pooled']['file']}", "<f4").astype(np.float64)
        pb = np.fromfile(f"{b}/{cb['tensors']['pooled']['file']}", "<f4").astype(np.float64)
        cos = float(pa @ pb / np.linalg.norm(pa) / np.linalg.norm(pb))
        worst, wcos = max(worst, max(diffs)), min(wcos, cos)
        print(f"{ca['id']:<18} {len(ca['input_ids']):>4} " + " ".join(f"{d:8.1e}" for d in diffs) + f" {1 - cos:9.2e}")
    print(f"worst tensor max abs diff {worst:.3e}, worst pooled cosine {wcos:.9f}")


if __name__ == "__main__":
    if sys.argv[1] == "dump":
        dump(*sys.argv[2:])
    elif sys.argv[1] == "compare":
        compare(*sys.argv[2:])
    elif sys.argv[1] == "linears":
        linears(*sys.argv[2:])
    elif sys.argv[1] == "weights":
        weights(sys.argv[2])
