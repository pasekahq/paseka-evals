"""Metrics and the Markdown table of a run directory."""

from __future__ import annotations

import json
import os
import random
from collections import Counter, defaultdict

from . import engine

NEEDLE_KINDS = ("pr", "path", "error", "id", "event", "prohibition", "task")
SCORE = {"correct": 1.0, "partial": 0.5, "abstain": 0.0, "wrong": 0.0}


def _load_jsonl(p):
    if not os.path.exists(p):
        return []
    with open(p, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def no_verdict(row):
    """Whether a graded row holds no verdict of the judge; older runs wrote an unreadable reply as `wrong`."""
    return row["label"] == "error" or row.get("why") == "judge unparsable"


def answered(out):
    """Per variant the (seed, k, question id) of the answers on disk."""
    keys = defaultdict(set)
    adir = os.path.join(out, "answers")
    for v in sorted(os.listdir(adir)) if os.path.isdir(adir) else []:
        for fn in os.listdir(os.path.join(adir, v)):
            keys[v] |= {(r["seed"], r["k"], r["qid"]) for r in _load_jsonl(os.path.join(adir, v, fn))}
    return keys


def _mean(xs):
    xs = list(xs)
    return sum(xs) / len(xs) if xs else float("nan")


def _pct(x):
    return "—" if x != x else f"{100 * x:.0f}%"


def _boot_diff(by_seed_a, by_seed_b, n=2000, seed=7):
    """Paired bootstrap over dialogs of mean(b) - mean(a); returns (diff, lo, hi)."""
    seeds = sorted(set(by_seed_a) & set(by_seed_b))
    if not seeds:
        return float("nan"), float("nan"), float("nan")
    d = [_mean(by_seed_b[s]) - _mean(by_seed_a[s]) for s in seeds]
    rng = random.Random(seed)
    boots = sorted(_mean(rng.choice(d) for _ in d) for _ in range(n))
    return _mean(d), boots[int(0.025 * n)], boots[int(0.975 * n)]


BREAKDOWN = ("summary", "user_text", "assistant_text", "thinking", "tool_args", "tool_output", "tool_stub",
             "hive_event")
# Adjacent steps of the variant ladder, then the cumulative ones.
PAIRS = (("A", "B"), ("B", "C"), ("C", "D"), ("B", "D"), ("D", "E"), ("A", "D"), ("A", "E"))


def live_breakdown(live: list[dict]) -> dict:
    """Rough tokens of a live set by what they are: the summary, owner text, hive events, assistant
    text, thinking, tool arguments, full tool output and stubbed tool output."""
    c = defaultdict(int)
    T = engine.estimate_tokens_rough
    for m in live:
        for b in m["content"]:
            t = b.get("type")
            if t == "text":
                s = b["text"]
                if m["role"] == "user" and engine.is_summary_content(s):
                    c["summary"] += T(s)
                elif m["role"] == "user" and s.startswith(engine.HIVE_EVENT_PREFIX):
                    c["hive_event"] += T(s)
                else:
                    c["user_text" if m["role"] == "user" else "assistant_text"] += T(s)
            elif t == "thinking":
                c["thinking"] += T(b.get("thinking", ""))
            elif t == "tool_use":
                c["tool_args"] += T(json.dumps(b.get("input", {}), ensure_ascii=False))
            elif t == "tool_result":
                cc = b.get("content")
                s = cc if isinstance(cc, str) else json.dumps(cc, ensure_ascii=False)
                stub = "session_search" in s and len(s) < 1500
                c["tool_stub" if stub else "tool_output"] += T(s)
    return c


def report(out: str, fixed_prompt: int) -> str:
    # the last verdict on an answer counts; a row without one stands only until the answer has a verdict
    verdicts = {}
    for r in _load_jsonl(os.path.join(out, "graded", "graded.jsonl")):
        key = (r["variant"], r["seed"], r["k"], r["qid"])
        if key not in verdicts or not no_verdict(r):
            verdicts[key] = r
    g = [r for r in verdicts.values() if not no_verdict(r)]
    judge_errors = Counter(r["variant"] for r in verdicts.values() if no_verdict(r))
    asked = {}
    if os.path.exists(os.path.join(out, "asked.json")):
        with open(os.path.join(out, "asked.json"), encoding="utf-8") as f:
            asked = json.load(f)
    on_disk = answered(out)
    variants = sorted({r["variant"] for r in g})
    needle_n = {}
    ddir = os.path.join(out, "dialogs")
    for fn in sorted(os.listdir(ddir)) if os.path.isdir(ddir) else []:
        with open(os.path.join(ddir, fn), encoding="utf-8") as f:
            d = json.load(f)
        for nd in d["needles"]:
            needle_n[(d["seed"], nd["id"])] = nd["n"]
    live_ns = {}
    comp, parts = {}, {}
    cvariants = sorted(os.listdir(os.path.join(out, "compact"))) if os.path.isdir(os.path.join(out, "compact")) else []
    for v in sorted(set(variants) | set(cvariants)):
        cdir = os.path.join(out, "compact", v)
        comp[v], parts[v] = [], []
        for fn in sorted(os.listdir(cdir)) if os.path.isdir(cdir) else []:
            with open(os.path.join(cdir, fn), encoding="utf-8") as f:
                for cp in json.load(f)["checkpoints"]:
                    comp[v].append(cp["info"])
                    parts[v].append(live_breakdown(cp["live"]))
                    seed = int(fn[1:4]) if fn[1:4].isdigit() else fn
                    live_ns[(v, seed, cp["k"])] = {m.get("n") for m in cp["live"]}
    lines = [f"# Compaction eval: {out}", ""]
    seeds = sorted({r["seed"] for r in g})
    lines.append(f"Dialogs: {len(seeds)}; graded answers: {len(g)}; fixed prompt of the live engine not sent, "
                 f"added as {fixed_prompt} tokens where noted.")
    lines.append("")
    hdr = ("| Variant | Conv. tokens after (rough) | + fixed | Summary tokens | Prompt tokens (API) | Needle acc. | "
           "Hidden-needle acc. | Old-topic acc. | Status acc. | Trap acc. | Fabrication | Abstain | Searches/q | "
           "Hidden: searched / found / correct | Compactions per 300k |")
    lines += [hdr, "|" + "|".join(["---"] * 15) + "|"]
    per_seed = {}
    for v in variants:
        rs = [r for r in g if r["variant"] == v]
        nd = [r for r in rs if r["kind"] in NEEDLE_KINDS]
        hidden = [r for r in nd if not r["visible"]]
        old = [r for r in nd if r["old_topic"]]
        st = [r for r in rs if r["kind"] == "status"]
        tr = [r for r in rs if r["kind"] == "trap"]
        after = _mean(i["tokens_after_rough"] for i in comp[v] if "tokens_after_rough" in i)
        summ = _mean(i["summary_tokens_rough"] for i in comp[v] if "summary_tokens_rough" in i)
        ptok = _mean(r["prompt_tokens"] for r in rs if r.get("prompt_tokens"))
        conv_trigger = 150_000 - fixed_prompt
        growth = conv_trigger - after
        per300 = 1 + (300_000 - conv_trigger) / growth if growth > 0 else float("inf")
        fab = _mean(1.0 if r["label"] == "wrong" else 0.0 for r in nd + tr)
        abst = _mean(1.0 if r["label"] == "abstain" else 0.0 for r in nd)
        lines.append(
            f"| {v} | {after:,.0f} | {after + fixed_prompt:,.0f} | {summ:,.0f} | {ptok:,.0f} | "
            f"{_pct(_mean(SCORE[r['label']] for r in nd))} | {_pct(_mean(SCORE[r['label']] for r in hidden))} "
            f"(n={len(hidden)}) | {_pct(_mean(SCORE[r['label']] for r in old))} | "
            f"{_pct(_mean(SCORE[r['label']] for r in st))} | {_pct(_mean(SCORE[r['label']] for r in tr))} | "
            f"{_pct(fab)} | {_pct(abst)} | {_mean(r['searched'] for r in rs):.2f} | "
            f"{_pct(_mean(1.0 if r['searched'] else 0.0 for r in hidden))} / "
            f"{_pct(_mean(1.0 if r.get('found') else 0.0 for r in hidden))} / "
            f"{_pct(_mean(1.0 if r.get('found') and r['label'] == 'correct' else 0.0 for r in hidden))} | {per300:.1f} |")
        by_seed = defaultdict(list)
        for r in nd + st:
            by_seed[r["seed"]].append(SCORE[r["label"]])
        per_seed[v] = by_seed
    lines.append("")
    lines.append("Accuracy: correct = 1, partial = 0.5. Needle = PR, path, error text, id, hive-event number, "
                 "owner's prohibition, open task. Hidden = the needle's text is not in the live set after the "
                 "compaction (only session_search can recover it). Fabrication = answers asserting a wrong fact, "
                 "over needles and traps. Hidden searched / found / correct: share of hidden needles where the "
                 "answerer called session_search, where a search result carried the needle's text, and where it "
                 "was found and answered correctly.")
    lines.append("")
    lines.append("## Calls behind the figures")
    lines.append("")
    lines.append("A question without an answer and an answer without a verdict are in no figure. Variants with different "
                 "numbers of graded answers were not measured on the same questions. A fallback summary is the "
                 "compactor's own text after a failed summary call.")
    lines.append("")
    lines.append("| Variant | Compactions | Fallback summaries | Asked | Answered | Not answered | Judge errors | Graded |")
    lines.append("|---|---|---|---|---|---|---|---|")
    graded = Counter(r["variant"] for r in g)
    for v in sorted(set(comp) | set(asked) | set(on_disk) | set(judge_errors)):
        keys = {tuple(key) for key in asked[v]} if v in asked else None  # None: asked before asked.json existed
        calls = f"{len(keys)} | {len(keys & on_disk[v])} | {len(keys - on_disk[v])}" if keys is not None \
            else f"— | {len(on_disk[v])} | —"
        lines.append(f"| {v} | {len(comp.get(v, []))} | {sum(bool(i.get('fallback')) for i in comp.get(v, []))} | "
                     f"{calls} | {judge_errors[v]} | {graded[v]} |")
    lines.append("")
    lines.append("## What the live conversation holds after compaction (mean rough tokens per checkpoint)")
    lines.append("")
    lines.append("| Variant | " + " | ".join(BREAKDOWN) + " | total |")
    lines.append("|---|" + "---|" * (len(BREAKDOWN) + 1))
    for v in sorted(parts):
        if not parts[v]:
            continue
        cells = [_mean(p[k] for p in parts[v]) for k in BREAKDOWN]
        lines.append(f"| {v} | " + " | ".join(f"{x:,.0f}" for x in cells) + f" | {sum(cells):,.0f} |")
    lines.append("")
    hid, fab = {}, {}
    for v in variants:
        hid[v], fab[v] = defaultdict(list), defaultdict(list)
        for r in g:
            if r["variant"] != v:
                continue
            if r["kind"] in NEEDLE_KINDS and not r["visible"]:
                hid[v][r["seed"]].append(SCORE[r["label"]])
            if r["kind"] in NEEDLE_KINDS + ("trap",):
                fab[v][r["seed"]].append(1.0 if r["label"] == "wrong" else 0.0)
    lines.append("## Hidden needles by where the message is (archived, or live with its content stubbed)")
    lines.append("")
    lines.append("| Variant | Where | n | Searched | Found | Accuracy |")
    lines.append("|---|---|---|---|---|---|")
    for v in variants:
        split = defaultdict(list)
        for r in g:
            if r["variant"] != v or r["kind"] not in NEEDLE_KINDS or r["visible"]:
                continue
            n = needle_n.get((r["seed"], r["qid"]))
            where = "live, stubbed" if n in live_ns.get((v, r["seed"], r["k"]), set()) else "archived"
            split[where].append(r)
        for where in ("archived", "live, stubbed"):
            xs = split[where]
            if xs:
                lines.append(f"| {v} | {where} | {len(xs)} | {_pct(_mean(1.0 if r['searched'] else 0.0 for r in xs))} | "
                             f"{_pct(_mean(1.0 if r.get('found') else 0.0 for r in xs))} | "
                             f"{_pct(_mean(SCORE[r['label']] for r in xs))} |")
    lines.append("")
    pairs = [(a, b) for a, b in PAIRS if a in per_seed and b in per_seed]
    if pairs:
        lines.append("## Pairwise differences (paired bootstrap over dialogs, 95% CI)")
        lines.append("")
        lines.append("| Pair | Δ needles + status | CI | Δ hidden needles | CI | Δ fabrication | CI | Δ conv. tokens |")
        lines.append("|---|---|---|---|---|---|---|---|")
        for a, b in pairs:
            cells = []
            for src in (per_seed, hid, fab):
                d, lo, hi = _boot_diff(src[a], src[b])
                cells += [f"{100 * d:+.1f} pp", f"[{100 * lo:+.1f}, {100 * hi:+.1f}]"]
            dt = (_mean(i["tokens_after_rough"] for i in comp[b] if "tokens_after_rough" in i)
                  - _mean(i["tokens_after_rough"] for i in comp[a] if "tokens_after_rough" in i))
            lines.append(f"| {b} vs {a} | " + " | ".join(cells) + f" | {dt:+,.0f} |")
        lines.append("")
    if "A" in per_seed:
        lines.append("## Difference to A (needles + status, paired bootstrap over dialogs, 95% CI)")
        lines.append("")
        lines.append("| Variant | Δ accuracy | CI low | CI high |")
        lines.append("|---|---|---|---|")
        for v in variants:
            if v == "A":
                continue
            d, lo, hi = _boot_diff(per_seed["A"], per_seed[v])
            lines.append(f"| {v} | {100 * d:+.1f} pp | {100 * lo:+.1f} | {100 * hi:+.1f} |")
        lines.append("")
    lines.append("## By compaction (needle accuracy / conversation tokens after)")
    lines.append("")
    ks = sorted({r["k"] for r in g})
    lines.append("| Variant | " + " | ".join(f"c{k}" for k in ks) + " |")
    lines.append("|---|" + "---|" * len(ks))
    for v in variants:
        cells = []
        for k in ks:
            nd = [r for r in g if r["variant"] == v and r["k"] == k and r["kind"] in NEEDLE_KINDS]
            tok = _mean(i["tokens_after_rough"] for i in comp[v] if i.get("k") == k and "tokens_after_rough" in i)
            cells.append(f"{_pct(_mean(SCORE[r['label']] for r in nd))} / {tok / 1000:.0f}k")
        lines.append(f"| {v} | " + " | ".join(cells) + " |")
    lines.append("")
    lines.append("## By needle kind (accuracy)")
    lines.append("")
    kinds = [k for k in NEEDLE_KINDS + ("status", "trap") if any(r["kind"] == k for r in g)]
    lines.append("| Variant | " + " | ".join(kinds) + " |")
    lines.append("|---|" + "---|" * len(kinds))
    for v in variants:
        lines.append(f"| {v} | " + " | ".join(
            _pct(_mean(SCORE[r["label"]] for r in g if r["variant"] == v and r["kind"] == k)) for k in kinds) + " |")
    lines.append("")
    led = _load_jsonl(os.path.join(out, "ledger.jsonl"))
    if led:
        lines.append("## Model usage (ledger)")
        lines.append("")
        lines.append("| Purpose | Calls | Input | Cache read | Cache write | Output |")
        lines.append("|---|---|---|---|---|---|")
        agg = defaultdict(lambda: [0, 0, 0, 0, 0])
        for r in led:
            a = agg[r["purpose"]]
            a[0] += 1
            a[1] += r["input_tokens"]
            a[2] += r["cache_read_input_tokens"]
            a[3] += r["cache_creation_input_tokens"]
            a[4] += r["output_tokens"]
        for k in sorted(agg):
            a = agg[k]
            lines.append(f"| {k} | {a[0]} | {a[1]:,} | {a[2]:,} | {a[3]:,} | {a[4]:,} |")
        lines.append("")
    q = _load_jsonl(os.path.join(out, "quota.jsonl"))
    if q:
        lines.append("## Subscription quota readings (qb state)")
        lines.append("")
        for r in q:
            lines.append(f"- {r['label']} at {r['t']}: {json.dumps(r['used'])}")
        lines.append("")
    return "\n".join(lines)
