"""E4 inputs: token ids of the 16 golden cases and of a strided 100-text subset of texts.json."""
import json, os, sys
from transformers import AutoTokenizer

E = os.environ.get("ENCODER_WORK_DIR", ".")
tok = AutoTokenizer.from_pretrained(f"{E}/models/e5-small-fp32")
man = json.load(open(f"{E}/golden/e5-small/manifest.json"))
golden = [c["input_ids"] for c in man["cases"]]
texts = json.load(open(f"{E}/reports/quant-sim/texts.json"))
step = len(texts) / 100
subset = [texts[int(i * step)] for i in range(100)]
ids = [tok(t["text"], truncation=True, max_length=512)["input_ids"] for t in subset]
out = {"golden_ids": [c["id"] for c in man["cases"]], "golden": golden,
       "texts_ids": [t["id"] for t in subset], "texts": ids}
json.dump(out, open(f"{E}/e4/inputs.json", "w"))
lens = sorted(len(x) for x in ids)
print("texts", len(ids), "tokens", sum(lens), "min", lens[0], "median", lens[50], "max", lens[-1],
      "kinds", {k: sum(t["kind"] == k for t in subset) for k in ("query", "passage")},
      "langs", {k: sum(t["lang"] == k for t in subset) for k in ("ru", "en")})
