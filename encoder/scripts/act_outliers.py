#!/usr/bin/env python
"""Outlier structure of Linear inputs in fp32 (why per-row int8 activations hurt where they do).
For each layer and Linear input (qkv = LN output, o = attention context, fi = LN output, fo = GELU output):
mean over rows of max|x|/rms(x); share of rows whose max-|x| channel is the single most frequent channel;
and the int8 per-row quantisation SNR (dB) of that input.
usage: act_outliers.py N   (N texts, every k-th of the corpus list)
"""
import json
import os
import sys
from collections import Counter

import numpy as np
import torch

sys.path.insert(0, os.path.dirname(__file__))
import quant_sim as qs  # noqa: E402

N = int(sys.argv[1]) if len(sys.argv) > 1 else 40
texts = qs.corpus_texts()
step = max(1, len(texts) // N)
sel = texts[::step][:N]
ids = qs.tokenize(qs.tokenizer(), [t["text"] for t in sel])
m = qs.Model()
rec = {}
orig = qs.Model.linear


def spy(self, x, li, name, group, cfg):
    if name != "k" and name != "v":  # q, k, v share the input
        key = f"{li}:{'qkv' if name == 'q' else name}"
        a = x.abs()
        rms = x.pow(2).mean(1).sqrt()
        xq, s = qs.quant_act(x, "row")
        err = (xq * s - x).pow(2).sum(1)
        snr = 10 * torch.log10(x.pow(2).sum(1) / err.clamp_min(1e-30))
        r = rec.setdefault(key, dict(ratio=[], argmax=[], snr=[], absmax=[]))
        r["ratio"] += (a.amax(1) / rms).tolist()
        r["argmax"] += a.argmax(1).tolist()
        r["snr"] += snr.tolist()
        r["absmax"].append(float(a.max()))
    return orig(self, x, li, name, group, cfg)


qs.Model.linear = spy
for x in ids:
    m.forward(x, {})
out = {}
for key, r in rec.items():
    c = Counter(r["argmax"]).most_common(1)[0]
    out[key] = dict(max_over_rms=float(np.mean(r["ratio"])), top_channel=int(c[0]),
                    top_channel_share=c[1] / len(r["argmax"]), snr_db_mean=float(np.mean(r["snr"])),
                    snr_db_p5=float(np.percentile(r["snr"], 5)), absmax=max(r["absmax"]))
json.dump(out, open(f"{qs.OUT}/act_outliers.json", "w"), indent=1)
print("| layer | input | max/rms | top channel (share of rows) | per-row int8 SNR mean / p5 dB | max abs |")
print("|---|---|---|---|---|---|")
for key, v in out.items():
    li, nm = key.split(":")
    print(f"| {li} | {nm} | {v['max_over_rms']:.1f} | {v['top_channel']} ({v['top_channel_share']:.0%}) | "
          f"{v['snr_db_mean']:.1f} / {v['snr_db_p5']:.1f} | {v['absmax']:.1f} |")
