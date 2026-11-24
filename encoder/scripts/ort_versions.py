"""ORT 1.28.0 vs 1.32.0 on 100 texts. `prep` (main venv): tokenise -> npz. `run OUT.npz` (any venv): ORT int8, 1 thread.
`cmp A.npz B.npz` prints stats."""
import sys, os, json, glob, numpy as np
E = os.environ.get("ENCODER_WORK_DIR", "."); P = f"{E}/reports/vectors/ort_inputs.npz"
mode = sys.argv[1]
if mode == "prep":
    from transformers import AutoTokenizer
    tok = AutoTokenizer.from_pretrained(f"{E}/models/e5-small-fp32")
    syn = os.environ.get("SYNTH_DIR", "synth")
    docs = [json.loads(l) for f in sorted(glob.glob(f"{syn}/docs-*.jsonl")) for l in open(f, encoding="utf-8") if l.strip()]
    qs = [json.loads(l) for f in sorted(glob.glob(f"{syn}/questions-*.jsonl")) for l in open(f, encoding="utf-8") if l.strip()]
    short = [("passage: " + d["text_" + l]) for d in docs[::6] for l in ("ru", "en")][:25] + [("query: " + q["q_" + l]) for q in qs[::8] for l in ("ru", "en")][:45]
    longs = []
    for t in ("long256", "long384", "long512"):  # from the long set: re-derive from ids saved in json is not possible; rebuild by concatenation
        pass
    import random; rng = random.Random(7)
    for k in range(30):
        l = ("ru", "en")[k % 2]; parts = []
        for d in rng.sample(docs, len(docs)):
            parts.append(d["text_" + l])
            if k % 3 == 0 and len(parts) >= 3 or k % 3 == 1 and len(parts) >= 5 or k % 3 == 2 and len(parts) >= 8: break
        longs.append("passage: " + "\n\n".join(parts))
    arr = {}
    for i, t in enumerate(short + longs):
        arr[f"ids{i:03d}"] = np.array(tok(t, truncation=True, max_length=512)["input_ids"], dtype=np.int64)
    np.savez(P, **arr); print(len(arr), "texts; lengths", sorted(len(v) for v in arr.values())[::10])
elif mode == "run":
    import onnxruntime as ort
    so = ort.SessionOptions(); so.intra_op_num_threads = 1; so.inter_op_num_threads = 1
    s = ort.InferenceSession(f"{E}/models-onnx/e5-small/onnx/model_quantized.onnx", so, providers=["CPUExecutionProvider"])
    d = np.load(P); out = {"version": np.array(ort.__version__)}
    for k in sorted(d.files):
        ids = d[k][None]; h = s.run(None, {"input_ids": ids, "attention_mask": np.ones_like(ids), "token_type_ids": np.zeros_like(ids)})[0][0]
        out["h" + k] = h.astype("float32")
        v = h.mean(0); out["p" + k] = (v / np.linalg.norm(v)).astype("float32")
    np.savez(sys.argv[2], **out); print(ort.__version__, "ok")
elif mode == "cmp":
    a, b = np.load(sys.argv[2]), np.load(sys.argv[3])
    ks = [k for k in a.files if k.startswith("pids")]
    cos = np.array([float(a[k] @ b[k]) for k in ks]); pm = max(float(np.abs(a[k] - b[k]).max()) for k in ks)
    hm = max(float(np.abs(a["h" + k[1:]] - b["h" + k[1:]]).max()) for k in ks)
    print(f"{a['version']} vs {b['version']}: n={len(ks)} min cos {cos.min():.8f} mean {cos.mean():.8f} max|dpooled| {pm:.3e} max|dhidden| {hm:.3e} identical {int(sum(np.array_equal(a[k], b[k]) for k in ks))}")
