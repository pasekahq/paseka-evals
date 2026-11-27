#!/usr/bin/env python
"""Embed the quant_sim texts (and optionally filler) with the published ORT int8 model, for comparison.
usage: ort_embed.py corpus | ort_embed.py filler N
"""
import json
import os
import sys

import numpy as np
import onnxruntime as ort

sys.path.insert(0, os.path.dirname(__file__))
from quant_sim import OUT, corpus_texts, doc_text, filler_records, tokenizer  # noqa: E402

so = ort.SessionOptions()
so.intra_op_num_threads = 1
so.inter_op_num_threads = 1
sess = ort.InferenceSession(os.path.join(os.environ.get("ENCODER_WORK_DIR", "."), "models-onnx/e5-small/onnx/model_quantized.onnx"),
                            so, providers=["CPUExecutionProvider"])
tok = tokenizer()


def emb(texts):
    out = np.zeros((len(texts), 384), np.float32)
    for i, t in enumerate(texts):
        ids = np.array([tok(t, truncation=True, max_length=512)["input_ids"]], np.int64)
        h = sess.run(None, {"input_ids": ids, "attention_mask": np.ones_like(ids), "token_type_ids": np.zeros_like(ids)})[0][0]
        p = h.mean(0)
        out[i] = p / np.linalg.norm(p)
    return out


if sys.argv[1] == "corpus":
    np.save(f"{OUT}/pooled-ORTint8.npy", emb([t["text"] for t in corpus_texts()]))
else:
    n = int(sys.argv[2])
    recs = filler_records(10000)[:n]
    np.save(f"{OUT}/filler10k-ORTint8.npy", emb(["passage: " + doc_text(d, d["lang_orig"]) for d in recs]))
print("ort", ort.__version__, "done")
