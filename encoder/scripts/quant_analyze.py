#!/usr/bin/env python
"""Analysis of quant_sim.py outputs: fidelity tables, per-layer error, retrieval with bootstrap.
usage: quant_analyze.py   (reads reports/quant-sim/*, writes reports/quant-sim/analysis.json + prints markdown)
"""
import glob
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
from quant_sim import OUT, CONFIGS, load_synth, filler_records  # noqa: E402

texts = json.load(open(f"{OUT}/texts.json"))
idx = {t["id"]: i for i, t in enumerate(texts)}
ntok = np.array([t["ntok"] for t in texts])
kind = np.array([t["kind"] for t in texts])
names = [c for c in list(CONFIGS) + ["ORTint8"] if os.path.exists(f"{OUT}/pooled-{c}.npy")]
P = {c: np.load(f"{OUT}/pooled-{c}.npy") for c in names}
LE = {c: np.load(f"{OUT}/layerr-{c}.npy") for c in names if c != "ORTint8"}
ref = P["fp32"]
res = {"fidelity": {}, "layers": {}, "retrieval": {}}
md = []


def stats(x):
    return dict(min=float(x.min()), p1=float(np.percentile(x, 1)), p5=float(np.percentile(x, 5)),
                median=float(np.median(x)), mean=float(x.mean()), n_lt_0999=int((x < 0.999).sum()),
                n_lt_09999=int((x < 0.9999).sum()))


BUCKETS = [(1, 16), (17, 32), (33, 128), (129, 512)]
md.append("### Pooled cosine vs fp32 (all 664 texts)\n")
md.append("| config | min | p1 | p5 | median | mean | #<0.999 | #<0.9999 | min q | min p | " +
          " | ".join(f"min {a}-{b} tok" for a, b in BUCKETS) + " |")
md.append("|" + "---|" * (11 + len(BUCKETS)))
for c in names:
    cos = (P[c] * ref).sum(1)
    s = stats(cos)
    s["by_kind"] = {k: stats(cos[kind == k]) for k in ("query", "passage")}
    s["by_len"] = {}
    for a, b in BUCKETS:
        m = (ntok >= a) & (ntok <= b)
        s["by_len"][f"{a}-{b}"] = dict(stats(cos[m]), n=int(m.sum()))
    res["fidelity"][c] = s
    np.save(f"{OUT}/cos-{c}.npy", cos)
    md.append(f"| {c} | {s['min']:.5f} | {s['p1']:.5f} | {s['p5']:.5f} | {s['median']:.5f} | {s['mean']:.5f} | "
              f"{s['n_lt_0999']} | {s['n_lt_09999']} | {s['by_kind']['query']['min']:.5f} | "
              f"{s['by_kind']['passage']['min']:.5f} | " +
              " | ".join(f"{s['by_len'][f'{a}-{b}']['min']:.5f}" for a, b in BUCKETS) + " |")
md.append("\nlength buckets n: " + ", ".join(f"{k}: {v['n']}" for k, v in res["fidelity"]["fp32"]["by_len"].items()))

md.append("\n### Relative error ‖h_q − h_fp32‖/‖h_fp32‖ after embeddings (E) and each layer, mean over texts\n")
md.append("| config | E | " + " | ".join(f"L{i}" for i in range(12)) + " |")
md.append("|" + "---|" * 14)
for c in names:
    if c not in LE or c == "fp32":
        continue
    m = LE[c].mean(0)
    res["layers"][c] = m.tolist()
    md.append(f"| {c} | " + " | ".join(f"{v:.4f}" for v in m) + " |")

# ---------------------------------------------------------------- retrieval
docs, qs = load_synth()
by_id = {d["doc_id"]: d for d in docs}
doc_ids = [d["doc_id"] for d in docs]
didx = [idx[f"{d['doc_id']}.{d['lang_orig']}"] for d in docs]
Q = []
for q in qs:
    if not q["gold"]:
        continue
    for lang in ("ru", "en"):
        same = all(by_id[g]["lang_orig"] == lang for g in q["gold"])
        Q.append(dict(qid=q["qid"], lang=lang, cat=q["category"], same=same,
                      gold={doc_ids.index(g) for g in q["gold"]}, row=idx[f"{q['qid']}-{lang}"]))
qrow = np.array([q["row"] for q in Q])
clusters = np.array([q["qid"] for q in Q])  # deterministic (was hash(), salted per process)
n_none = sum(1 for q in qs if not q["gold"])


def ranks(qv, dv):
    S = qv @ dv.T
    order = np.argsort(-S, axis=1, kind="stable")
    rk = np.empty(len(Q), np.int64)
    for i, q in enumerate(Q):
        pos = np.nonzero(np.isin(order[i], list(q["gold"])))[0]
        rk[i] = pos[0] + 1
    return rk, order[:, :3]


def metrics(rk, mask=None):
    rk = rk if mask is None else rk[mask]
    return dict(n=int(len(rk)), r1=float((rk <= 1).mean() * 100), r3=float((rk <= 3).mean() * 100),
                r10=float((rk <= 10).mean() * 100), mrr=float((1 / rk).mean() * 100))


uq = np.unique(clusters)
cl_rows = {u: np.nonzero(clusters == u)[0] for u in uq}
rng = np.random.default_rng(0)
boot_draws = [rng.choice(uq, len(uq)) for _ in range(2000)]


def boot(hit_a, hit_b):
    d = []
    for draw in boot_draws:
        rows = np.concatenate([cl_rows[u] for u in draw])
        d.append((hit_a[rows].mean() - hit_b[rows].mean()) * 100)
    return [float(np.percentile(d, 2.5)), float(np.percentile(d, 97.5))]


FC = [c for c in ("fp32", "full", "full-Ag64", "ORTint8") if os.path.exists(f"{OUT}/filler10k-{c}.npy")]
fill_ok = "fp32" in FC and len(FC) > 1
pools = {"144 docs": {c: P[c][didx] for c in names}}
if fill_ok:
    F = {c: np.load(f"{OUT}/filler10k-{c}.npy") for c in FC}
    pools["144 docs + 10k filler"] = {c: np.vstack([P[c][didx], F[c]]) for c in F}
masks = {"all": None, "same-lang": np.array([q["same"] for q in Q]), "cross-lang": ~np.array([q["same"] for q in Q])}
for cat in ("exact", "morph", "paraphrase", "temporal"):
    masks[cat] = np.array([q["cat"] == cat for q in Q])
for lang in ("ru", "en"):
    masks[f"q-{lang}"] = np.array([q["lang"] == lang for q in Q])

md.append(f"\n### Retrieval (dense, dot product); {len(Q)} queries = {len(Q) // 2} answerable questions × ru/en "
          f"({n_none} 'none' questions excluded); docs indexed in their original language\n")
for pname, pool in pools.items():
    base_rk, base_top = ranks(ref[qrow], pool["fp32"])
    res["retrieval"][pname] = {}
    md.append(f"\n#### Pool: {pname}\n")
    md.append("| config | R@1 | R@3 | R@10 | MRR | ΔR@3 vs fp32 [95% CI, cluster bootstrap] | ΔMRR | #queries top-3 set ≠ fp32 | #queries rank of gold changed |")
    md.append("|---|---|---|---|---|---|---|---|---|")
    for c in pool:
        rk, top = ranks(P[c][qrow], pool[c])
        m = metrics(rk)
        diff3 = int(sum(set(a) != set(b) for a, b in zip(top, base_top)))
        chg = int((rk != base_rk).sum())
        ci = boot((rk <= 3).astype(float), (base_rk <= 3).astype(float))
        bm = metrics(base_rk)
        r = dict(m, top3_set_differs=diff3, gold_rank_changed=chg, d_r3_ci95=ci,
                 by={k: metrics(rk, v) for k, v in masks.items() if v is not None})
        res["retrieval"][pname][c] = r
        np.save(f"{OUT}/ranks-{pname.replace(' ', '_')}-{c}.npy", rk)
        md.append(f"| {c} | {m['r1']:.2f} | {m['r3']:.2f} | {m['r10']:.2f} | {m['mrr']:.2f} | "
                  f"{m['r3'] - bm['r3']:+.2f} [{ci[0]:+.2f}, {ci[1]:+.2f}] | {m['mrr'] - bm['mrr']:+.2f} | {diff3} | {chg} |")
    show = [c for c in ("fp32", "ORTint8", "W+T", "full", "full-fp32vo", "full-A32vo", "full-Ag64", "full-Ag32") if c in pool]
    md.append(f"\nBreakdown (R@3 / MRR) for {', '.join(show)}:\n")
    md.append("| subset | n | " + " | ".join(show) + " |")
    md.append("|---|---|" + "---|" * len(show))
    for k in masks:
        if masks[k] is None:
            continue
        cells = [f"{res['retrieval'][pname][c]['by'][k]['r3']:.1f} / {res['retrieval'][pname][c]['by'][k]['mrr']:.1f}" for c in show]
        md.append(f"| {k} | {res['retrieval'][pname]['fp32']['by'][k]['n']} | " + " | ".join(cells) + " |")

for fcfg in ("full", "full-Ag64", "ORTint8"):
    if fill_ok and fcfg in F:
        fc = (F[fcfg] * F["fp32"]).sum(1)
        res[f"filler_{fcfg}_cos"] = stats(fc)
        md.append(f"\nFiller 10k, {fcfg} vs fp32 pooled cosine: min {fc.min():.5f}, p1 {np.percentile(fc, 1):.5f}, "
                  f"median {np.median(fc):.5f}, #<0.999 {(fc < 0.999).sum()}")

json.dump(res, open(f"{OUT}/analysis.json", "w"), indent=1)
open(f"{OUT}/analysis.md", "w").write("\n".join(md) + "\n")
print("\n".join(md))
