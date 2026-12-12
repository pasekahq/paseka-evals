#!/usr/bin/env python3
"""Metrics of the Paseka MemoryBench runs, without any LLM call.

  analyze.py RUN_ID [RUN_ID...]  > metrics.json

Per run: accuracy by question type (judge verdicts), retrieval hit@N / recall@N against the
benchmark's own evidence annotations (LoCoMo `evidence` dia_ids; LongMemEval turns with
`has_answer`), garden search latency (C7 search round trip measured by the provider), context
tokens per question (MemoryBench's count of the formatted context in the answer prompt), and the
night gardener's model tokens per container.
"""
import glob, json, os, re, statistics, sys
from collections import defaultdict

E = os.environ.get("PASEKA_EVAL_ROOT", "/home/dev/.local/state/paseka/evals/memory-v0.2-2026-12")
MB = os.path.join(E, "src", "memorybench")
NS = (1, 3, 5, 10, 30)


def pct(xs, p):
    xs = sorted(xs)
    if not xs:
        return None
    k = (len(xs) - 1) * p / 100
    f = int(k)
    c = min(f + 1, len(xs) - 1)
    return xs[f] + (xs[c] - xs[f]) * (k - f)


def locomo_evidence():
    d = json.load(open(os.path.join(MB, "data/benchmarks/locomo/locomo10.json")))
    ev = {}
    for c in d:
        for i, qa in enumerate(c["qa"]):
            ids = set()
            for e in qa.get("evidence", []):
                ids.update(re.findall(r"D\d+:\d+", e))
            ev[f"{c['sample_id']}-q{i}"] = ids
    return ev


def lme_evidence():
    p = os.path.join(MB, "data/benchmarks/longmemeval/longmemeval_oracle/longmemeval_oracle.json")
    if not os.path.exists(p):
        return {}
    ev = {}
    for it in json.load(open(p)):
        ids = set()
        for si, sess in enumerate(it["haystack_sessions"]):
            for ti, turn in enumerate(sess):
                if turn.get("has_answer"):
                    ids.add(f"{it['question_id']}-session-{si}/m{ti + 1}")
        ev[it["question_id"]] = ids
    return ev


def item_key(item, bench):
    if not item:
        return None
    if bench == "locomo":
        return item.split("/")[-1]  # D3:5
    return item


def night_tokens(tag):
    tin = tout = 0
    calls = facts = 0
    for f in glob.glob(os.path.join(E, "containers", tag, "night", "runs", "*.jsonl")):
        for line in open(f):
            o = json.loads(line)
            if o.get("type") == "total":
                tin += o.get("tokens_in", 0)
                tout += o.get("tokens_out", 0)
                calls += o.get("calls", 0)
                facts += o.get("accepted", 0)
    return {"tokens_in": tin, "tokens_out": tout, "calls": calls, "accepted_facts": facts}


def analyze(run_id, ev_loc, ev_lme):
    ck = json.load(open(os.path.join(MB, "data/runs", run_id, "checkpoint.json")))
    bench = ck["benchmark"]
    ev = ev_loc if bench == "locomo" else ev_lme
    by_type = defaultdict(lambda: {"n": 0, "correct": 0})
    hits = defaultdict(lambda: defaultdict(list))  # type -> N -> [0/1]
    recall = defaultdict(lambda: defaultdict(list))
    lat, ctx, ctx_chars, ans_tokens = [], [], [], []
    tags = set()
    per_q = []
    for qid, q in ck["questions"].items():
        t = q["questionType"]
        tags.add(q["containerTag"])
        ph = q["phases"]
        sres = ph.get("search", {})
        rf = sres.get("resultFile")
        results = []
        if rf and os.path.exists(os.path.join(MB, rf) if not os.path.isabs(rf) else rf):
            results = json.load(open(os.path.join(MB, rf) if not os.path.isabs(rf) else rf))["results"]
        if results:
            lat.append(results[0].get("_latency_ms"))
        items = [item_key(r.get("_item"), bench) for r in results]
        gold = ev.get(qid, set())
        searched = sres.get("status") == "completed"
        if gold and searched:
            for n in NS:
                top = set(i for i in items[:n] if i)
                hits[t][n].append(1 if top & gold else 0)
                recall[t][n].append(len(top & gold) / len(gold))
        a = ph.get("answer", {})
        if a.get("status") == "completed":
            ctx.append(a.get("contextTokens", 0))
            ans_tokens.append(a.get("promptTokens", 0))
        e = ph.get("evaluate", {})
        if e.get("status") == "completed":
            by_type[t]["n"] += 1
            by_type[t]["correct"] += 1 if e.get("score") == 1 else 0
        per_q.append({"id": qid, "type": t, "score": e.get("score"), "n_results": len(results),
                      "hit@5": (1 if set(items[:5]) & gold else 0) if gold else None,
                      "hit@30": (1 if set(items[:30]) & gold else 0) if gold else None})
    lat = [x for x in lat if x is not None]
    out = {
        "run": run_id, "benchmark": bench, "questions": len(ck["questions"]),
        "judge": ck.get("judge"), "answering_model": ck.get("answeringModel"),
        "accuracy": {t: {**v, "acc": round(v["correct"] / v["n"], 4) if v["n"] else None}
                     for t, v in sorted(by_type.items())},
        "hit": {t: {f"@{n}": round(sum(v[n]) / len(v[n]), 4) for n in NS if v[n]} | {"n": len(v[1])}
                for t, v in sorted(hits.items())},
        "recall": {t: {f"@{n}": round(sum(v[n]) / len(v[n]), 4) for n in NS if v[n]}
                   for t, v in sorted(recall.items())},
        "search_latency_ms": {"n": len(lat), "p50": pct(lat, 50), "p95": pct(lat, 95),
                              "mean": statistics.mean(lat) if lat else None},
        "context_tokens": {"n": len(ctx), "mean": statistics.mean(ctx) if ctx else None,
                           "p50": pct(ctx, 50), "p95": pct(ctx, 95),
                           "answer_prompt_mean": statistics.mean(ans_tokens) if ans_tokens else None},
        "night": {tag: night_tokens(tag) for tag in sorted(tags)},
        "per_question": per_q,
    }
    tot = {"n": 0, "correct": 0}
    tot_ex = {"n": 0, "correct": 0}
    for t, v in by_type.items():
        tot["n"] += v["n"]; tot["correct"] += v["correct"]
        if t != "adversarial":
            tot_ex["n"] += v["n"]; tot_ex["correct"] += v["correct"]
    out["accuracy_all"] = {**tot, "acc": round(tot["correct"] / tot["n"], 4) if tot["n"] else None}
    out["accuracy_excl_adversarial"] = {**tot_ex, "acc": round(tot_ex["correct"] / tot_ex["n"], 4) if tot_ex["n"] else None}
    allh = defaultdict(list)
    for t, v in hits.items():
        if t == "adversarial":
            continue
        for n in NS:
            allh[n] += v[n]
    out["hit_excl_adversarial"] = {f"@{n}": round(sum(allh[n]) / len(allh[n]), 4) for n in NS if allh[n]}
    return out


if __name__ == "__main__":
    loc, lme = locomo_evidence(), lme_evidence()
    print(json.dumps([analyze(r, loc, lme) for r in sys.argv[1:]], indent=1, ensure_ascii=False))
