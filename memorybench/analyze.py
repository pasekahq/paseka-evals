#!/usr/bin/env python3
"""Metrics of the Paseka MemoryBench runs, without any LLM call.

  analyze.py RUN_ID [RUN_ID...]  > metrics.json
  analyze.py --records OUT.jsonl --meta RUN_META.json [--index SNAPSHOT_INDEX.json [--input-stage S3]]
             [--producer-commit SHA] RUN_ID [RUN_ID...]

Per run: accuracy by question type (judge verdicts), retrieval hit@N / recall@N against the
benchmark's own evidence annotations (LoCoMo `evidence` dia_ids; LongMemEval turns with
`has_answer`), garden search latency (C7 search round trip measured by the provider), context
tokens per question (MemoryBench's count of the formatted context in the answer prompt), and the
night gardener's model tokens per container.

With `--records` it writes the run's own figures as `paseka-metric` v1 records (paseka ADR-0180
section 6) instead: `answer.accuracy` (per run, the union of a dataset's runs, per question type
and without LoCoMo's adversarial type), `false_premise.honest_share` (LoCoMo's adversarial
questions judged correct) and `cost.tokens_in` of the answer prompts. The free figures of the
snapshots (retrieval, latency, context, the garden, error attribution) are `figures.py`'s.
RUN_META is the run's metadata file (`runs/<run>.json`). A record's `output_snapshot` is the snapshot of
SNAPSHOT_INDEX its figure is measured on (S5 for the verdicts, S4 for the answer prompts' tokens), its
`input_snapshot` the index's snapshot of `--input-stage`, the stage the run read (S3 for an answer rerun), null
without it (a chain from the sources). `--records` refuses a run with a question that was not answered and judged.
"""
import glob, json, os, re, statistics, sys
from collections import defaultdict

# `python3 -I` leaves the script's own directory off sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from snapshots import refuse_unfinished  # noqa: E402

E = os.environ.get("PASEKA_EVAL_ROOT", os.path.expanduser("~/.local/state/paseka/evals/memory-v0.2-2026-12"))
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


FALSE_PREMISE = {"locomo": "adversarial"}


def run_records(rows: list[dict], meta: dict, index: dict | None, producer_commit: str | None,
                input_stage: str | None = None) -> list[dict]:
    """Records of per-question rows {run, type, score, prompt_tokens} of one or more runs; `input_stage` the
    stage of `index` the run read."""
    snaps = {s["kind"]: s["name"] for s in (index or {}).get("snapshots", [])}
    input_snapshot = None
    if input_stage is not None:
        found = [s["name"] for s in (index or {}).get("snapshots", []) if s["stage"] == input_stage]
        if len(found) != 1:
            raise SystemExit(f"--input-stage {input_stage}: the index has {len(found)} snapshots of that stage, not one")
        input_snapshot = found[0]
    run = {k: meta["run"].get(k) for k in ("id", "at", "class", "source", "url")}
    subject = {"release": meta["subject"]["release"], "commit": meta["subject"]["commit"]}
    models = {k: meta["models"][k] for k in ("night", "answer", "judge")}
    producer = {"name": "paseka-evals memorybench/analyze.py", "commit": producer_commit}
    out = []

    def add(metric, value, unit, n, ds, subset, stage, kind, slice_=None, setting=None):
        out.append({"kind": "paseka-metric", "version": 1, "metric": metric,
                    "value": round(value, 6) if isinstance(value, float) else value, "unit": unit, "n": n,
                    "dataset": {"id": ds, "sha256": meta["datasets"][ds]["sha256"], "subset": subset,
                                "origin": "public"},
                    "slice": slice_ or {}, "setting": setting or {}, "stage": stage, "subject": subject,
                    "models": models, "input_snapshot": input_snapshot, "output_snapshot": snaps.get(kind),
                    "run": run, "producer": producer,
                    "status": "measured"})

    by_ds = defaultdict(lambda: defaultdict(list))
    for r in rows:
        rm = meta["runs"][r["run"]]
        by_ds[rm["dataset"]][rm["subset"]].append(r)
    setting = {"k": meta["search_setting"]["k"]}
    for ds, subsets in by_ds.items():
        groups = list(subsets.items())
        if len(subsets) > 1:
            groups.append(("+".join(sorted(subsets)), [r for rs in subsets.values() for r in rs]))
        fp = FALSE_PREMISE.get(meta["datasets"][ds]["format"])
        for subset, rs in groups:
            judged = [r for r in rs if r["score"] is not None]
            types = sorted({r["type"] for r in judged})
            slices = [({}, judged)] + [({"category": t}, [r for r in judged if r["type"] == t]) for t in types]
            if fp in types and len(types) > 1:
                slices.append(({"excluding": fp}, [r for r in judged if r["type"] != fp]))
            for sl, sr in slices:
                if sr:
                    add("answer.accuracy", sum(1 for r in sr if r["score"] == 1) / len(sr), "share", len(sr),
                        ds, subset, "judge", "bench-verdicts", sl, setting)
            fps = [r for r in judged if r["type"] == fp]
            if fps:
                add("false_premise.honest_share", sum(1 for r in fps if r["score"] == 1) / len(fps), "share",
                    len(fps), ds, subset, "answer", "bench-verdicts", {"category": fp}, setting)
            answered = [r for r in rs if r["prompt_tokens"] is not None]
            if answered:
                add("cost.tokens_in", sum(r["prompt_tokens"] for r in answered), "tokens", len(answered), ds,
                    subset, "answer", "bench-answers", {"stage": "answer"}, setting)
    return out


def question_rows(run_id: str) -> list[dict]:
    ck = json.load(open(os.path.join(MB, "data/runs", run_id, "checkpoint.json")))
    refuse_unfinished(run_id, ck["questions"])
    rows = []
    for q in ck["questions"].values():
        e, a = q["phases"].get("evaluate", {}), q["phases"].get("answer", {})
        rows.append({"run": run_id, "type": q["questionType"],
                     "score": e.get("score") if e.get("status") == "completed" else None,
                     "prompt_tokens": a.get("promptTokens") if a.get("status") == "completed" else None})
    return rows


def main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="analyze.py")
    ap.add_argument("runs", nargs="+")
    ap.add_argument("--records")
    ap.add_argument("--meta")
    ap.add_argument("--index")
    ap.add_argument("--producer-commit")
    ap.add_argument("--input-stage", choices=["S0", "S1", "S2", "S3", "S4", "S5"])
    a = ap.parse_args(argv)
    if a.records:
        if not a.meta:
            ap.error("--records needs --meta")
        meta = json.load(open(a.meta))
        index = json.load(open(a.index)) if a.index else None
        if a.input_stage and index is None:
            ap.error("--input-stage needs --index")
        recs = run_records([r for run in a.runs for r in question_rows(run)], meta, index, a.producer_commit,
                           a.input_stage)
        with open(a.records, "w") as f:
            for r in recs:
                f.write(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n")
        print(f"{len(recs)} records to {a.records}")
        return 0
    loc, lme = locomo_evidence(), lme_evidence()
    print(json.dumps([analyze(r, loc, lme) for r in a.runs], indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
