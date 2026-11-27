#!/usr/bin/env python
"""Addendum tables for reports/e3-quant-sim.md: e5-small long inputs (reports/quant-sim/long/) and the
bge-m3 sample (reports/quant-sim/bge-m3/sample/). Writes reports/quant-sim/addendum.{json,md}.
usage: quant_addendum.py
"""
import json
import os

import numpy as np

R = os.path.join(os.environ.get("ENCODER_WORK_DIR", "."), "reports/quant-sim")
res, md = {}, []


def st(x):
    return dict(n=int(len(x)), min=float(x.min()), p5=float(np.percentile(x, 5)), median=float(np.median(x)),
                n_lt_0999=int((x < 0.999).sum()), n_lt_0998=int((x < 0.998).sum()))


def cos_table(d, cfgs, groups, title):
    texts = json.load(open(f"{d}/texts.json"))
    ref = np.load(f"{d}/pooled-fp32.npy")
    out = {}
    md.append(f"\n{title}\n")
    md.append("| config | subset | n | min | p5 | median | #<0.999 | #<0.998 |")
    md.append("|---|---|---|---|---|---|---|---|")
    for c in cfgs:
        if not os.path.exists(f"{d}/pooled-{c}.npy"):
            continue
        cos = (np.load(f"{d}/pooled-{c}.npy") * ref).sum(1)
        np.save(f"{d}/cos-{c}.npy", cos)
        out[c] = {}
        for g, f in groups.items():
            m = np.array([f(t) for t in texts])
            s = st(cos[m])
            out[c][g] = s
            md.append(f"| {c} | {g} | {s['n']} | {s['min']:.5f} | {s['p5']:.5f} | {s['median']:.5f} | "
                      f"{s['n_lt_0999']} | {s['n_lt_0998']} |")
    return out


def layer_table(d, cfgs, title, nl):
    md.append(f"\n{title}\n")
    md.append("| config | subset | E | " + " | ".join(f"L{i}" for i in range(nl)) + " |")
    md.append("|---|---|" + "---|" * (nl + 1))
    texts = json.load(open(f"{d}/texts.json"))
    long_ = np.array([t["id"].startswith("long") for t in texts])
    out = {}
    for c in cfgs:
        if not os.path.exists(f"{d}/layerr-{c}.npy"):
            continue
        le = np.load(f"{d}/layerr-{c}.npy")
        out[c] = {}
        subsets = [("all", np.ones(len(texts), bool))] + ([("512 tok", long_)] if not long_.all() else [])
        for g, m in subsets:
            v = le[m].mean(0)
            out[c][g] = v.tolist()
            md.append(f"| {c} | {g} | " + " | ".join(f"{x:.4f}" for x in v) + " |")
    return out


# ---------------------------------------------------------------- e5-small long inputs
d = f"{R}/long"
if os.path.exists(f"{d}/pooled-fp32.npy"):
    g = {}
    for b in (256, 384, 512):
        g[f"{b} tok"] = (lambda b: lambda t: t["ntok"] == b)(b)
    for b in (256, 384, 512):
        for lang in ("ru", "en", "mix"):
            g[f"{b} {lang}"] = (lambda b, lang: lambda t: t["ntok"] == b and t["lang"] == lang)(b, lang)
    g["all 144"] = lambda t: True
    res["e5_long"] = cos_table(d, ["full", "full-Ag64", "full-Ag32", "ORTint8"], g,
                               "#### e5-small, inputs of exactly 256 / 384 / 512 tokens: pooled cosine vs fp32 (48 texts per bucket)")
    res["e5_long_layers"] = layer_table(d, ["full", "full-Ag64", "full-Ag32"],
                                        "#### e5-small long inputs: relative error per layer, mean over texts", 12)

# ---------------------------------------------------------------- bge-m3 sample
d = f"{R}/bge-m3/sample"
if os.path.exists(f"{d}/pooled-fp32.npy"):
    g = {"all": lambda t: True,
         "synthetic (≤203 tok)": lambda t: not t["id"].startswith("long"),
         "queries": lambda t: t["kind"] == "query",
         "docs": lambda t: t["kind"] == "passage" and not t["id"].startswith("long"),
         "512 tok": lambda t: t["id"].startswith("long")}
    cfgs = ["W", "Wg64", "T", "full", "full-Ag64", "full-Ag32", "full-Ag16", "full-Ag64-A32v", "full-Ag64-Wg64",
            "full-Ag32-Wg32", "ORTint8"]
    res["bge_sample"] = cos_table(d, cfgs, g, "#### bge-m3: CLS cosine vs PyTorch fp32")
    res["bge_layers"] = layer_table(d, ["W", "Wg64", "T", "full", "full-Ag64", "full-Ag32", "full-Ag16", "full-Ag64-A32v",
                                        "full-Ag64-Wg64", "full-Ag32-Wg32"],
                                    "#### bge-m3: relative error ‖h_q − h‖_F/‖h‖_F of the hidden state after embeddings (E) "
                                    "and each layer, mean over texts", 24)

json.dump(res, open(f"{R}/addendum.json", "w"), indent=1)
open(f"{R}/addendum.md", "w").write("\n".join(md) + "\n")
print("\n".join(md))
