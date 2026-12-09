"""Cross-encoder rerankers over ONNX Runtime (the latency we report is ORT's, not paseka-infer's):
mMiniLM-L12-H384 (mmarco, multilingual) and bge-reranker-v2-m3 as the quality ceiling.

Export (on the eval server):
    optimum-cli export onnx --model cross-encoder/mmarco-mMiniLMv2-L12-H384-v1 --task text-classification m/mini
    optimum-cli export onnx --model BAAI/bge-reranker-v2-m3 --task text-classification m/bge
then ``quantize`` below writes ``model_int8.onnx`` (dynamic int8, per-channel)."""
from __future__ import annotations

import os
import time

import numpy as np


def export(hf_dir: str, out_dir: str) -> str:
    """ONNX export of a sequence-classification checkpoint with torch.onnx (dynamic batch and
    length); the tokenizer files are copied next to it."""
    import shutil

    import torch
    from transformers import AutoModelForSequenceClassification, AutoTokenizer
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, "model.onnx")
    if os.path.exists(out):
        return out
    tok = AutoTokenizer.from_pretrained(hf_dir)
    tok.save_pretrained(out_dir)
    for f in os.listdir(hf_dir):
        if f.endswith(".json") and f.startswith("config"):
            shutil.copy(os.path.join(hf_dir, f), out_dir)
    model = AutoModelForSequenceClassification.from_pretrained(hf_dir).eval()
    enc = tok(["query"], ["passage text"], return_tensors="pt")
    names = [k for k in ("input_ids", "attention_mask", "token_type_ids") if k in enc]
    axes = {k: {0: "batch", 1: "seq"} for k in names} | {"logits": {0: "batch"}}
    with torch.no_grad():
        torch.onnx.export(model, tuple(enc[k] for k in names), out, input_names=names,
                          output_names=["logits"], dynamic_axes=axes, opset_version=17, dynamo=False)
    return out


def quantize(model_dir: str) -> str:
    from onnxruntime.quantization import QuantType, quantize_dynamic
    out = os.path.join(model_dir, "model_int8.onnx")
    if not os.path.exists(out):
        quantize_dynamic(os.path.join(model_dir, "model.onnx"), out, weight_type=QuantType.QInt8,
                         per_channel=True)
    return out


class CrossEncoder:
    def __init__(self, model_dir: str, onnx_file: str = "model_int8.onnx", threads: int = 3,
                 max_len: int = 512, q_max: int | None = None):
        import onnxruntime as ort
        from transformers import AutoTokenizer
        self.tok = AutoTokenizer.from_pretrained(model_dir)
        so = ort.SessionOptions()
        so.intra_op_num_threads = threads
        so.inter_op_num_threads = 1
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.sess = ort.InferenceSession(os.path.join(model_dir, onnx_file), so,
                                         providers=["CPUExecutionProvider"])
        self.inputs = {i.name for i in self.sess.get_inputs()}
        self.max_len, self.q_max = max_len, q_max

    def _query(self, q: str) -> str:
        if not self.q_max:
            return q
        ids = self.tok(q, add_special_tokens=False, truncation=True, max_length=self.q_max)["input_ids"]
        return self.tok.decode(ids)

    def score(self, query: str, passages: list[str], batch: int = 16) -> tuple[np.ndarray, float]:
        """Relevance logits of ``passages`` for ``query`` and the milliseconds it took."""
        t0 = time.perf_counter()
        q = self._query(query)
        out = []
        for i in range(0, len(passages), batch):
            enc = self.tok([q] * len(passages[i:i + batch]), passages[i:i + batch], padding=True,
                           truncation="longest_first", max_length=self.max_len, return_tensors="np")
            feed = {k: v.astype("int64") for k, v in enc.items() if k in self.inputs}
            logits = self.sess.run(None, feed)[0]
            out.append(logits.reshape(len(passages[i:i + batch]), -1)[:, 0])
        s = np.concatenate(out) if out else np.zeros(0, "f4")
        return s, (time.perf_counter() - t0) * 1000
