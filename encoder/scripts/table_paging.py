#!/usr/bin/env python
"""Experiment B: pages of an mmapped int8 token table touched by real token streams.

Table = vocab rows of R bytes (R=384 e5-small, R=1024 bge-m3), assumed to start page aligned,
4 KiB pages. A row r touches pages floor(r*R/4096) .. floor(((r+1)*R-1)/4096).
Orders: 'orig' = checkpoint row order; 'freqA' = rows sorted by descending count in held-out half A
of the same corpus (measured on half B); 'freqW' = rows sorted by count in a generic sample
(MIRACL ru+en docs-3 shard prefixes), disjoint from every measured corpus.
usage: table_paging.py   (writes reports/quant-sim/paging.json)
"""
import json
import os
import random
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
from quant_sim import OUT, MODEL, corpus_texts, doc_text, filler_records  # noqa: E402

from tokenizers import Tokenizer  # noqa: E402

PAGE = 4096
V = 250037
tok = Tokenizer.from_file(f"{MODEL}/tokenizer.json")
tok.enable_truncation(512)


def ids_of(texts):
    out = []
    B = 2000
    for i in range(0, len(texts), B):
        out += [e.ids for e in tok.encode_batch(texts[i:i + B])]
    return out


def counts(id_lists):
    c = np.zeros(V, np.int64)
    for l in id_lists:
        np.add.at(c, np.asarray(l, dtype=np.int64), 1)
    return c


def perm_from(c):  # new position of each token id: by descending count, stable on id
    order = np.argsort(-c, kind="stable")
    pos = np.empty(V, np.int64)
    pos[order] = np.arange(V)
    return pos


def pages(c, R, pos=None):
    rows = np.nonzero(c)[0]
    p = rows if pos is None else pos[rows]
    first, last = (p * R) // PAGE, ((p + 1) * R - 1) // PAGE
    s = set(first.tolist()) | set(last.tolist())
    # page -> occurrences (row counted on its first page; rows spanning two pages need both)
    occ = {}
    for r, f, l in zip(rows, first, last):
        for pg in {int(f), int(l)}:
            occ[pg] = occ.get(pg, 0) + int(c[r])
    return len(s), occ


def coverage(c, R, pos=None):
    """pages needed (most-used first) so that the rows on them cover 90/99/99.9 % of occurrences."""
    rows = np.nonzero(c)[0]
    p = rows if pos is None else pos[rows]
    pg = (p * R) // PAGE  # attribute each row to its first page (R divides or nearly divides 4096)
    occ = np.bincount(pg, weights=c[rows])
    occ = np.sort(occ[occ > 0])[::-1]
    cum = np.cumsum(occ) / occ.sum()
    return {f"{q}": int(np.searchsorted(cum, q) + 1) for q in (0.9, 0.99, 0.999)}


def jsonl(path, field="text"):
    return [json.loads(l)[field] for l in open(path, encoding="utf-8") if l.strip()]


def main():
    rng = random.Random(1)
    synth = [t["text"] for t in corpus_texts()]
    fill = filler_records(100000)
    ftexts = ["passage: " + doc_text(d, d["lang_orig"]) for d in fill]
    pub = OUT + "/public"
    wiki = ["passage: " + t for t in jsonl(f"{pub}/ru-docs-0.jsonl") + jsonl(f"{pub}/en-docs-0.jsonl")]
    generic = ["passage: " + t for t in jsonl(f"{pub}/ru-docs-3.jsonl") + jsonl(f"{pub}/en-docs-3.jsonl")]
    cW = counts(ids_of(generic))
    posW = perm_from(cW)
    corpora = {
        "synth (288 passages + 376 queries)": synth,
        "synth + 1k filler": synth + ftexts[:1000],
        "synth + 10k filler": synth + ftexts[:10000],
        "synth + 100k filler": synth + ftexts,
        "MIRACL ru+en wiki sample": wiki,
        "all above (synth+100k+wiki)": synth + ftexts + wiki,
    }
    res = {"generic_sample": dict(texts=len(generic), bytes=sum(len(t.encode()) for t in generic),
                                  distinct=int((cW > 0).sum()), tokens=int(cW.sum()))}
    for name, texts in corpora.items():
        ids = ids_of(texts)
        c = counts(ids)
        idx = list(range(len(texts)))
        rng.shuffle(idx)
        A, B = idx[: len(idx) // 2], idx[len(idx) // 2:]
        cA, cB = counts([ids[i] for i in A]), counts([ids[i] for i in B])
        posA = perm_from(cA)
        r = dict(texts=len(texts), bytes=sum(len(t.encode()) for t in texts), tokens=int(c.sum()),
                 distinct=int((c > 0).sum()), distinct_B=int((cB > 0).sum()),
                 B_unseen_in_A=int(((cB > 0) & (cA == 0)).sum()),
                 B_occ_unseen_in_A=float(cB[(cA == 0)].sum() / cB.sum()))
        for R in (384, 1024):
            tot = -(-V * R // PAGE)
            r[f"R{R}"] = dict(
                table_pages=tot,
                full_orig_pages=pages(c, R)[0],
                B_orig_pages=pages(cB, R)[0],
                B_freqA_pages=pages(cB, R, posA)[0],
                B_freqW_pages=pages(cB, R, posW)[0],
                B_cov_orig=coverage(cB, R), B_cov_freqA=coverage(cB, R, posA), B_cov_freqW=coverage(cB, R, posW),
            )
        res[name] = r
        print(name, json.dumps(r), flush=True)
    json.dump(res, open(f"{OUT}/paging.json", "w"), indent=1, ensure_ascii=False)


def vocab_check():
    import itertools
    a = json.load(open(f"{MODEL}/tokenizer.json"))["model"]["vocab"]
    b = json.load(open(os.path.join(os.environ.get("ENCODER_WORK_DIR", "."), "models-onnx/bge-m3/tokenizer.json")))["model"]["vocab"]
    n = min(len(a), len(b))
    same = sum(1 for i in range(n) if a[i][0] == b[i][0])
    diff = [(i, a[i][0], b[i][0]) for i in range(n) if a[i][0] != b[i][0]][:10]
    res = dict(e5_vocab=len(a), bge_vocab=len(b), same_piece_same_id=same, compared=n, first_diffs=diff,
               e5_tail=[p for p, _ in a[n:n + 40]][:40])
    print(json.dumps(res, ensure_ascii=False))
    json.dump(res, open(f"{OUT}/vocab_check.json", "w"), indent=1, ensure_ascii=False)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "vocab":
        vocab_check()
    else:
        main()
