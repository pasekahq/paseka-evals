#!/usr/bin/env python3
"""Context compaction eval of the paseka engine: synthetic long dialogs, variants A-E of the
compactor, questions after each compaction, grading, the table (see compaction/README.md).

  python3 -I compaction/run.py all --out runs/r1            # everything, resumable (A-E, 20 dialogs)
  python3 -I compaction/run.py all --variants A,D --out runs/quick --dialogs 4   # a cheap check
  python3 -I compaction/run.py gen --dialogs 20 --out runs/r1
  python3 -I compaction/run.py compact --variants A,B,C,D,E --out runs/r1
  python3 -I compaction/run.py ask --out runs/r1
  python3 -I compaction/run.py judge --out runs/r1
  python3 -I compaction/run.py report --out runs/r1

Models go through an Anthropic-compatible endpoint on a subscription (``CEVAL_BASE_URL``,
``CEVAL_TOKEN_FILE``; default: the local qb gateway front). Every step skips work already on disk.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ceval import engine, gen, llm, metrics, qa  # noqa: E402

FIXED_PROMPT_TOKENS = 49_000  # system prompt + 84 tool descriptions of the live engine (h_566aed1b)
DEFAULT_MARKS = "101000,156000,211000,266000"


def jload(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def jdump(obj, p):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, p)


def qb_used():
    bearer = os.environ.get("CEVAL_QB_BEARER", os.path.expanduser("~/.config/qb/credentials/qbd-bearer"))
    try:
        out = subprocess.run(["qb", "--bearer-file", bearer, "state"], capture_output=True, text=True, timeout=20)
        st = json.loads(out.stdout)
        res = {}
        for lg in st.get("logins", []):
            for w in lg.get("windows", []):
                res[f"{lg['login']}:{w['name']}"] = w.get("used")
        return res
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def note_quota(out, label):
    rec = {"t": int(time.time()), "label": label, "used": qb_used()}
    with open(os.path.join(out, "quota.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")


def dialogs(out):
    d = os.path.join(out, "dialogs")
    return sorted(os.path.join(d, f) for f in os.listdir(d) if f.endswith(".json"))


# ---------------------------------------------------------------- steps

def cmd_gen(a):
    for i in range(a.dialogs):
        seed = a.seed0 + i
        p = os.path.join(a.out, "dialogs", f"d{seed:03d}.json")
        if os.path.exists(p):
            continue
        d = gen.build_dialog(seed, a.target_tokens)
        jdump(d, p)
        print(f"gen d{seed:03d}: {len(d['messages'])} messages, ~{d['tokens_rough']} tokens, {len(d['needles'])} needles")


def checkpoints_of(d, marks):
    """Message ids after which the compactions run: the first turn end at or past each mark of the
    original conversation's rough tokens."""
    pos = {m["n"]: i for i, m in enumerate(d["messages"])}
    cum, acc = {}, 0
    for m in d["messages"]:
        acc += engine.message_tokens_rough(m)
        cum[m["n"]] = acc
    out = []
    ends = [s["after_n"] for s in d["statuses"]]
    for mark in marks:
        n = next((e for e in ends if cum[e] >= mark and (not out or e > out[-1])), None)
        if n is not None:
            out.append(n)
    return out, pos


def compact_one(dpath, variant, out, marks, summary_model):
    d = jload(dpath)
    p = os.path.join(out, "compact", variant, os.path.basename(dpath))
    if os.path.exists(p):
        return p
    v = engine.VARIANTS[variant]
    comp = engine.Compressor(v, llm.summarizer(summary_model, purpose=f"summary-{variant}"))
    cps, pos = checkpoints_of(d, marks)
    live, last, res = [], 0, []
    for k, n in enumerate(cps):
        i = pos[n]
        live = live + copy.deepcopy(d["messages"][last:i + 1])
        last = i + 1
        before = engine.messages_tokens_rough(live)
        live, info = comp.compress(live)
        if "tokens_after_rough" not in info:
            info["tokens_after_rough"] = engine.messages_tokens_rough(live)
        info["k"] = k + 1
        info["upto_n"] = n
        info["live_before_rough"] = before
        res.append({"k": k + 1, "upto_n": n, "live": copy.deepcopy(live), "info": info})
        print(f"  {variant} {os.path.basename(dpath)} c{k + 1}: {before} -> {info.get('tokens_after_rough')} "
              f"(summary {info.get('summary_tokens_rough')}, stubbed {info.get('stubbed', 0)})", flush=True)
    jdump({"variant": variant, "seed": d["seed"], "checkpoints": res}, p)
    return p


@contextlib.contextmanager
def pool(workers):
    """A thread pool that, on any exception or Ctrl-C, drops the jobs not started yet instead of running them all."""
    ex = ThreadPoolExecutor(workers)
    try:
        yield ex
    except BaseException:
        ex.shutdown(cancel_futures=True)
        raise
    finally:
        ex.shutdown()


def each_done(ex, futs, what):
    """The futures as they finish, a failed one reported by `what(future)`. A refused login (`llm.SetupError`)
    fails every call: the jobs not started yet are dropped, the running ones still count, then it is raised."""
    seen = set()
    for f in as_completed(futs):
        seen.add(f)
        if isinstance(f.exception(), llm.SetupError):
            ex.shutdown(cancel_futures=True)  # as_completed never reports a job dropped here
            yield from (g for g in futs if g not in seen and not g.cancelled() and g.exception() is None)
            raise f.exception()
        if f.exception() is not None:
            print(what(f), repr(f.exception()), flush=True)
        yield f


def cmd_compact(a):
    llm.set_ledger(os.path.join(a.out, "ledger.jsonl"))
    note_quota(a.out, "compact-start")
    marks = [int(x) for x in a.marks.split(",")]
    jobs = [(dp, v) for dp in dialogs(a.out) for v in a.variants.split(",")]
    with pool(a.workers) as ex:
        futs = {ex.submit(compact_one, dp, v, a.out, marks, a.summary_model): (dp, v) for dp, v in jobs}
        for _ in each_done(ex, futs, lambda f: f"compact failed {futs[f]}"):
            pass
    note_quota(a.out, "compact-end")


_write_lock = threading.Lock()


def questions_of(d, cp, max_q):
    return qa.sample(qa.questions_at(d, cp["upto_n"]), cp["k"], max_q)


def answered(out, variant, seed):
    """The (k, question id) of the answers on disk."""
    p = os.path.join(out, "answers", variant, f"d{seed:03d}.jsonl")
    if not os.path.exists(p):
        return set()
    with open(p, encoding="utf-8") as f:
        return {(r["k"], r["qid"]) for r in map(json.loads, f)}


def ask_checkpoint(d, variant, cp, out, model, max_q=0):
    p = os.path.join(out, "answers", variant, f"d{d['seed']:03d}.jsonl")
    done = answered(out, variant, d["seed"])
    qs = [q for q in questions_of(d, cp, max_q) if (cp["k"], q["id"]) not in done]
    if not qs:
        return
    ix = qa.Index(d["messages"])
    v = engine.VARIANTS[variant]
    searchable = ix.searchable(cp["live"], live_stubs_searchable=v.stub_tail)
    live_text = "\n".join(qa.message_text(m) for m in cp["live"])
    summary_text = "\n".join(qa.message_text(m) for m in cp["live"] if engine.is_summary_content(qa.message_text(m))
                             or engine.P.MERGED_SUMMARY_DELIMITER in qa.message_text(m))
    api = qa.to_api(cp["live"])
    os.makedirs(os.path.dirname(p), exist_ok=True)
    for q in qs:
        s = qa.Search(ix, searchable)
        try:
            r = qa.answer(model, api, q["question"], s, needle=q["locate"])
        except llm.SetupError:
            raise
        except RuntimeError as e:
            print("answer failed", variant, d["seed"], cp["k"], q["id"], e, flush=True)
            continue
        rec = {"variant": variant, "seed": d["seed"], "k": cp["k"], "qid": q["id"], "kind": q["kind"],
               "old_topic": q["old_topic"], "visible": qa.visible(q, live_text, summary_text),
               "question": q["question"], "reference": q["answer"], "match": q["match"],
               "response": r["answer"], "calls": r["calls"], "prompt_tokens": r["prompt_tokens"],
               "capped": r.get("capped", False),
               "usage": r["usage"]}
        with _write_lock, open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def cmd_ask(a):
    llm.set_ledger(os.path.join(a.out, "ledger.jsonl"))
    note_quota(a.out, "ask-start")
    jobs = []
    for dp in dialogs(a.out):
        d = jload(dp)
        for v in (a.ask_variants or a.variants).split(","):
            cpath = os.path.join(a.out, "compact", v, os.path.basename(dp))
            if not os.path.exists(cpath):
                continue
            for cp in jload(cpath)["checkpoints"]:
                if a.max_k and cp["k"] > a.max_k:
                    continue
                jobs.append((d, v, cp))
    note_asked(a.out, jobs, a.max_questions)
    print(f"ask: {len(jobs)} checkpoints", flush=True)
    with pool(a.workers) as ex:
        futs = [ex.submit(ask_checkpoint, d, v, cp, a.out, a.answer_model, a.max_questions) for d, v, cp in jobs]
        for i, _ in enumerate(each_done(ex, futs, lambda f: "ask failed")):
            if (i + 1) % 10 == 0:
                print(f"ask: {i + 1}/{len(jobs)} checkpoints", flush=True)
    note_quota(a.out, "ask-end")


def note_asked(out, jobs, max_q):
    """Adds the questions of `jobs` to `asked.json`, per variant the [seed, k, question id] ever asked. Written before
    the calls, so the report also knows the questions a stopped run left without an answer. In a directory older than
    `asked.json` it starts from the answers on disk: what was lost outside `jobs` before is not known."""
    p = os.path.join(out, "asked.json")
    before = jload(p) if os.path.exists(p) else metrics.answered(out)
    asked = {v: {tuple(key) for key in keys} for v, keys in before.items()}
    for d, v, cp in jobs:
        asked.setdefault(v, set()).update((d["seed"], cp["k"], q["id"]) for q in questions_of(d, cp, max_q))
    jdump({v: sorted(keys) for v, keys in asked.items()}, p)


def cmd_judge(a):
    llm.set_ledger(os.path.join(a.out, "ledger.jsonl"))
    gdir = os.path.join(a.out, "graded")
    os.makedirs(gdir, exist_ok=True)
    gp = os.path.join(gdir, "graded.jsonl")
    done = set()
    if os.path.exists(gp):
        with open(gp, encoding="utf-8") as f:
            for line in f:
                r = json.loads(line)
                if not metrics.no_verdict(r):  # one the judge gave no verdict on is asked again
                    done.add((r["variant"], r["seed"], r["k"], r["qid"]))
    recs = []
    adir = os.path.join(a.out, "answers")
    for v in sorted(os.listdir(adir)) if os.path.isdir(adir) else []:
        for fn in sorted(os.listdir(os.path.join(adir, v))):
            with open(os.path.join(adir, v, fn), encoding="utf-8") as f:
                for line in f:
                    r = json.loads(line)
                    if (r["variant"], r["seed"], r["k"], r["qid"]) not in done:
                        recs.append(r)
    print(f"judge: {len(recs)} answers", flush=True)

    def one(r):
        q = {"kind": r["kind"], "question": r["question"], "answer": r["reference"], "match": r["match"]}
        try:
            g = qa.grade(q, r["response"], a.judge_model)
        except llm.SetupError:
            raise
        except Exception as e:  # noqa: BLE001  (counted in the report, asked again by the next run)
            g = {"label": "error", "how": "judge", "why": f"judge call failed: {e}"}
        out = {k: r[k] for k in ("variant", "seed", "k", "qid", "kind", "old_topic", "visible", "prompt_tokens",
                                 "capped")}
        out["searched"] = sum(1 for c in r["calls"] if c["name"] == "session_search")
        out["found"] = any(c.get("hit") for c in r["calls"])
        out["label"] = g["label"]
        out["how"] = g["how"]
        out["why"] = g.get("why", "")
        return out

    with pool(a.workers) as ex:
        for f in each_done(ex, [ex.submit(one, r) for r in recs], lambda f: "judge failed"):
            if f.exception() is None:
                with open(gp, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(f.result(), ensure_ascii=False) + "\n")


def cmd_report(a):
    md = metrics.report(a.out, FIXED_PROMPT_TOKENS)
    with open(os.path.join(a.out, "report.md"), "w", encoding="utf-8") as f:
        f.write(md)
    print(md)


def cmd_all(a):
    cmd_gen(a)
    cmd_compact(a)
    cmd_ask(a)
    cmd_judge(a)
    cmd_report(a)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["gen", "compact", "ask", "judge", "report", "all"])
    ap.add_argument("--out", required=True)
    ap.add_argument("--dialogs", type=int, default=20)
    ap.add_argument("--seed0", type=int, default=1)
    ap.add_argument("--target-tokens", type=int, default=290_000)
    ap.add_argument("--variants", default="A,B,C,D,E")
    ap.add_argument("--ask-variants", default="", help="variants to ask (default: --variants)")
    ap.add_argument("--marks", default=DEFAULT_MARKS)
    ap.add_argument("--workers", type=int, default=4)  # the shared gateway answers 529 above a few parallel turns
    ap.add_argument("--max-questions", type=int, default=8, help="questions per compaction (0 = all)")
    ap.add_argument("--max-k", type=int, default=0)
    ap.add_argument("--summary-model", default="sonnet")
    ap.add_argument("--answer-model", default="sonnet")
    ap.add_argument("--judge-model", default="sonnet")
    a = ap.parse_args()
    try:
        llm.check_setup()
        os.makedirs(a.out, exist_ok=True)
        {"gen": cmd_gen, "compact": cmd_compact, "ask": cmd_ask, "judge": cmd_judge, "report": cmd_report,
         "all": cmd_all}[a.cmd](a)
    except llm.SetupError as e:
        sys.exit(f"compaction: run stopped, no call can succeed: {e}")


if __name__ == "__main__":
    main()
