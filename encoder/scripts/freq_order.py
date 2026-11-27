#!/usr/bin/env python
"""Token-table row order for the engine weight file (ADR-0071 section 2).

Counts token ids of the generic public ru+en sample of Experiment B (`table_paging.py`, order
`freqW`: MIRACL ru-docs-3 + en-docs-3, each text as `passage: ` + text, truncation 512) and
writes the row order: row r of the table holds token id order[r], ids by descending count,
ties (including every unseen id) by ascending id. Same order as `perm_from(cW)` there.

usage: freq_order.py OUT_PREFIX     -> OUT_PREFIX.u32 (vocab_size little-endian u32), OUT_PREFIX.json
"""
import hashlib
import json
import os
import sys

import numpy as np
from tokenizers import Tokenizer

HOME = os.environ.get("ENCODER_WORK_DIR", ".")
MODEL = f"{HOME}/models/e5-small-fp32"
PUB = f"{HOME}/reports/quant-sim/public"
SOURCES = [f"{PUB}/ru-docs-3.jsonl", f"{PUB}/en-docs-3.jsonl"]


def main(out):
    vocab = json.load(open(f"{MODEL}/config.json"))["vocab_size"]
    tok = Tokenizer.from_file(f"{MODEL}/tokenizer.json")
    tok.enable_truncation(512)
    texts = []
    for p in SOURCES:
        texts += ["passage: " + json.loads(l)["text"] for l in open(p, encoding="utf-8") if l.strip()]
    c = np.zeros(vocab, np.int64)
    for i in range(0, len(texts), 2000):
        for e in tok.encode_batch(texts[i:i + 2000]):
            np.add.at(c, np.asarray(e.ids, dtype=np.int64), 1)
    order = np.argsort(-c, kind="stable").astype("<u4")
    assert sorted(order.tolist()) == list(range(vocab))
    raw = order.tobytes()
    open(f"{out}.u32", "wb").write(raw)
    meta = dict(
        what="token-table row order: row r holds token id order[r]; descending count, ties by id",
        vocab_size=vocab, texts=len(texts), tokens=int(c.sum()), distinct=int((c > 0).sum()),
        sources={p.rsplit('/', 1)[1]: hashlib.sha256(open(p, 'rb').read()).hexdigest() for p in SOURCES},
        tokenizer_sha256=hashlib.sha256(open(f"{MODEL}/tokenizer.json", "rb").read()).hexdigest(),
        order_sha256=hashlib.sha256(raw).hexdigest(),
        first_ids=order[:20].tolist(),
    )
    json.dump(meta, open(f"{out}.json", "w"), indent=1)
    print(json.dumps(meta))


if __name__ == "__main__":
    main(sys.argv[1])
