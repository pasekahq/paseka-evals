"""Metrics of a run against a labelled set.

On "garden" messages (at least one needed fact):
- ``hit@3``: share of messages with a needed fact in the top 3. The same metric as the
  answer recall@3 of the short-question gold set (a question counts when one of its gold
  answers is in the top 3).
- ``crit@5``: mean share of a message's critical facts in the top 5.
- ``need@5``: mean share of a message's needed facts in the top 5.
- ``false_empty``: share the threshold silenced.
On "empty" messages (the garden holds nothing on the topic):
- ``junk``: share of messages that still got a fact into the top 5.
Latency over all messages: p50, p95 and the share within the deadline (750 ms by default).
Facts a message's label marks ``self`` (written down from that very message) are dropped from
every result before scoring.
"""

from __future__ import annotations

from collections import defaultdict


def pct(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    i = min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))
    return s[i]


def mean(xs) -> float | None:
    xs = list(xs)
    return sum(xs) / len(xs) if xs else None


def _ids(row_facts, ignore) -> list[str]:
    return [f["fact_id"] if isinstance(f, dict) else f for f in row_facts if
            (f["fact_id"] if isinstance(f, dict) else f) not in ignore]


def quality(msgs: dict, rows: list[dict], tau: float | None) -> dict:
    g = [r for r in rows if msgs[r["id"]].get("kind") == "garden" and msgs[r["id"]].get("needed")]
    e = [r for r in rows if msgs[r["id"]].get("kind") == "empty"]

    def res(r):
        if tau is not None and r.get("gate") is not None and r["gate"] < tau:
            return []
        return _ids(r["facts"], set(msgs[r["id"]].get("self", [])))

    out = {"n_garden": len(g), "n_empty": len(e)}
    if g:
        out["hit@3"] = mean(1.0 if set(res(r)[:3]) & set(msgs[r["id"]]["needed"]) else 0.0 for r in g)
        out["crit@5"] = mean(len(set(res(r)[:5]) & set(msgs[r["id"]]["critical"])) / len(msgs[r["id"]]["critical"])
                             for r in g if msgs[r["id"]].get("critical"))
        out["need@5"] = mean(len(set(res(r)[:5]) & set(msgs[r["id"]]["needed"])) / len(msgs[r["id"]]["needed"])
                             for r in g)
        out["false_empty"] = mean(0.0 if res(r) else 1.0 for r in g)
    if e:
        out["junk"] = mean(1.0 if res(r)[:5] else 0.0 for r in e)
    return out


def latency(rows: list[dict], deadline: float) -> dict:
    ms = [r["ms"] for r in rows]
    return {"p50_ms": pct(ms, 0.5), "p95_ms": pct(ms, 0.95),
            "within_deadline": mean(1.0 if x <= deadline else 0.0 for x in ms),
            "searches": mean(r["searches"] for r in rows)}


def compute(msg_list, fast, slows, judges, taus, deadline=750.0, ref_variant="v2_noquote") -> dict:
    msgs = {m["id"]: m for m in msg_list}
    fast = [r for r in fast if r["id"] in msgs]
    groups = defaultdict(list)
    for r in fast:
        groups[(r.get("tag", ""), r["variant"], r["mode"])].append(r)
    out: dict = {"fast": [], "slow": [], "judge": [], "taus": taus, "deadline_ms": deadline}
    for (tag, v, mode), rows in sorted(groups.items()):
        row = {"tag": tag, "variant": v, "mode": mode, **latency(rows, deadline), "q": {}}
        row["q"]["none"] = quality(msgs, rows, None)
        for t in taus:
            row["q"][str(t)] = quality(msgs, rows, t)
        out["fast"].append(row)

    # The reference fast result for the catch-up gain: the first tag's ``ref_variant``.
    ref_rows = {}
    for (tag, v, mode), rows in sorted(groups.items()):
        if v == ref_variant and not ref_rows:
            ref_rows = {r["id"]: r for r in rows}
    ref_tau = taus[0] if taus else None

    def fast_top5(i):
        r = ref_rows.get(i)
        if not r or (ref_tau is not None and r.get("gate") is not None and r["gate"] < ref_tau):
            return set()
        return set(_ids(r["facts"], set(msgs[i].get("self", [])))[:5])

    by_model = defaultdict(list)
    for r in slows:
        if r["id"] in msgs:
            by_model[r["model"]].append(r)
    for model, rows in sorted(by_model.items()):
        g = [r for r in rows if msgs[r["id"]].get("kind") == "garden" and msgs[r["id"]].get("critical")]
        e = [r for r in rows if msgs[r["id"]].get("kind") == "empty"]
        tok_in = [sum(r["usage"].get(k, 0) for k in ("input_tokens", "cache_read_input_tokens",
                                                   "cache_creation_input_tokens")) for r in rows]
        tok_out = [r["usage"].get("output_tokens", 0) for r in rows]
        sec = [r["ms_total"] / 1000 for r in rows]
        out["slow"].append({
            "model": model, "n": len(rows), "failed": sum(1 for r in rows if not r["ok"]),
            "crit_selected": mean(len(set(r["selected"]) & set(msgs[r["id"]]["critical"])) /
                                  len(msgs[r["id"]]["critical"]) for r in g),
            "crit_in_candidates": mean(len({c["fact_id"] for c in r["candidates"]} & set(msgs[r["id"]]["critical"])) /
                                       len(msgs[r["id"]]["critical"]) for r in g),
            "gain": mean(1.0 if (set(r["selected"]) & set(msgs[r["id"]]["critical"])) - fast_top5(r["id"]) else 0.0
                         for r in g),
            "ref": f"{ref_variant}" + (f" tau {ref_tau}" if ref_tau is not None else ""),
            "junk_empty": mean(1.0 if r["selected"] else 0.0 for r in e),
            "tokens_in": mean(tok_in), "tokens_out": mean(tok_out),
            "sec_p50": pct(sec, 0.5), "sec_p95": pct(sec, 0.95),
        })

    jg = defaultdict(list)
    for r in judges:
        if r["id"] in msgs:
            jg[(r["model"], r.get("slow_model", ""), r.get("fast_variant", ""))].append(r)
    for (model, smodel, fv), judged in sorted(jg.items()):
        rows = [r for r in judged if r["ok"]]  # a failed call is no verdict: left out and counted
        warranted = lambda r: bool(set(r.get("new", [])) & set(msgs[r["id"]].get("critical", [])))  # noqa: E731
        yes = [r for r in rows if r["correct"]]
        false = [r for r in yes if not warranted(r)]
        need = [r for r in rows if warranted(r)]
        out["judge"].append({
            "model": model, "slow_model": smodel, "fast_variant": fv, "n": len(rows), "failed": len(judged) - len(rows),
            "corrections": len(yes), "false_corrections": len(false),
            "false_share_of_messages": len(false) / len(rows) if rows else None,
            "warranted": len(need), "caught": sum(1 for r in need if r["correct"]),
            "judge_calls": sum(1 for r in judged if not r.get("skipped")),
        })
    return out


def questions(msg_list: list[dict], slows: list[dict]) -> list[dict]:
    """Per slow-path model, over the messages that name their ``questions``: the share of questions one of whose
    gold facts the slow path selected and had among its candidates, the share of selected facts that are gold,
    and ``junk``, the share of messages without an answer in the store that still got a fact. A failed row
    counts as nothing selected."""
    msgs = {m["id"]: m for m in msg_list if m.get("questions")}
    by_model = defaultdict(list)
    for r in slows:
        if r["id"] in msgs:
            by_model[r["model"]].append(r)
    out = []
    for model, rows in sorted(by_model.items()):
        sel, cand, cats, picked, right = [], [], defaultdict(list), 0, 0
        for r in rows:
            m = msgs[r["id"]]
            if m["kind"] != "garden":
                continue
            chosen, had = set(r["selected"]), {c["fact_id"] for c in r["candidates"]}
            picked += len(chosen)
            right += len(chosen & set(m["needed"]))
            for q in m["questions"]:
                hit = 1.0 if chosen & set(q["gold"]) else 0.0
                sel.append(hit)
                cand.append(1.0 if had & set(q["gold"]) else 0.0)
                cats[q["category"]].append(hit)
        out.append({"model": model, "n": len(sel), "failed": sum(1 for r in rows if not r["ok"]),
                    "selected": mean(sel), "in_candidates": mean(cand),
                    "selected_of_candidates": sum(sel) / sum(cand) if sum(cand) else None,
                    "selected_precision": right / picked if picked else None,
                    "by_category": {k: mean(v) for k, v in sorted(cats.items())},
                    "junk_empty": mean(1.0 if r["selected"] else 0.0 for r in rows
                                       if msgs[r["id"]]["kind"] == "empty")})
    return out


def judge_set(rows: list[dict]) -> list[dict]:
    """Per judge model over cases with a fixed verdict: accuracy, corrections caught of those due, false
    corrections of those not due, and the accuracy per case. A failed call is left out and counted."""
    by_model = defaultdict(list)
    for r in rows:
        by_model[r["model"]].append(r)
    out = []
    for model, rs in sorted(by_model.items()):
        ok = [r for r in rs if r["ok"]]
        cases = defaultdict(list)
        for r in ok:
            cases[r["case"]].append(1.0 if r["correct"] == r["due"] else 0.0)
        out.append({"model": model, "n": len(ok), "failed": len(rs) - len(ok),
                    "accuracy": mean(1.0 if r["correct"] == r["due"] else 0.0 for r in ok),
                    "caught": mean(1.0 if r["correct"] else 0.0 for r in ok if r["due"]),
                    "false": mean(1.0 if r["correct"] else 0.0 for r in ok if not r["due"]),
                    "by_case": {k: mean(v) for k, v in sorted(cases.items())}})
    return out


def _f(x, nd=2):
    if x is None:
        return "–"
    if isinstance(x, float):
        return f"{x:.{nd}f}"
    return str(x)


def markdown(out: dict) -> str:
    lines = []
    taus = [str(t) for t in out["taus"]]
    head = "| tag | variant | mode | hit@3 | crit@5 | need@5 | junk (empty) |"
    for t in taus:
        head += f" hit@3 τ{t} | crit@5 τ{t} | junk τ{t} | silenced τ{t} |"
    head += " p50 ms | p95 ms | ≤ deadline | searches |"
    lines.append(head)
    lines.append("|" + "|".join(["---"] * (head.count("|") - 1)) + "|")
    for r in out["fast"]:
        q = r["q"]["none"]
        s = f"| {r['tag']} | {r['variant']} | {r['mode']} | {_f(q.get('hit@3'))} | {_f(q.get('crit@5'))} | " \
            f"{_f(q.get('need@5'))} | {_f(q.get('junk'))} |"
        for t in taus:
            qt = r["q"][t]
            s += f" {_f(qt.get('hit@3'))} | {_f(qt.get('crit@5'))} | {_f(qt.get('junk'))} | {_f(qt.get('false_empty'))} |"
        s += f" {_f(r['p50_ms'], 0)} | {_f(r['p95_ms'], 0)} | {_f(r['within_deadline'])} | {_f(r['searches'], 1)} |"
        lines.append(s)
    if out["slow"]:
        lines += ["", "| slow path | n | failed | crit selected | crit in candidates | gain vs fast | junk (empty) |"
                  " tokens in | tokens out | s p50 | s p95 |", "|---|---|---|---|---|---|---|---|---|---|---|"]
        for r in out["slow"]:
            lines.append(f"| {r['model']} | {r['n']} | {r['failed']} | {_f(r['crit_selected'])} | "
                         f"{_f(r['crit_in_candidates'])} | {_f(r['gain'])} ({r['ref']}) | {_f(r['junk_empty'])} | "
                         f"{_f(r['tokens_in'], 0)} | {_f(r['tokens_out'], 0)} | {_f(r['sec_p50'], 1)} | {_f(r['sec_p95'], 1)} |")
    if out["judge"]:
        lines += ["", "| judge | after slow | fast variant | n | failed | judge calls | corrections | false | false / messages |"
                  " warranted | caught |", "|---|---|---|---|---|---|---|---|---|---|---|"]
        for r in out["judge"]:
            lines.append(f"| {r['model']} | {r['slow_model']} | {r['fast_variant']} | {r['n']} | {r['failed']} | {r['judge_calls']} | "
                         f"{r['corrections']} | {r['false_corrections']} | {_f(r['false_share_of_messages'])} | "
                         f"{r['warranted']} | {r['caught']} |")
    if out.get("questions"):
        lines += ["", "| slow path, questions | n | failed messages | selected | in candidates | selected facts that are"
                  " gold | junk (empty) |", "|---|---|---|---|---|---|---|"]
        for r in out["questions"]:
            lines.append(f"| {r['model']} | {r['n']} | {r['failed']} | {_f(r['selected'])} | {_f(r['in_candidates'])} | "
                         f"{_f(r['selected_precision'])} | {_f(r['junk_empty'])} |")
    if out.get("judge_set"):
        lines += ["", "| judge, fixed cases | n | failed | accuracy | due caught | false corrections |",
                  "|---|---|---|---|---|---|"]
        for r in out["judge_set"]:
            lines.append(f"| {r['model']} | {r['n']} | {r['failed']} | {_f(r['accuracy'])} | {_f(r['caught'])} | "
                         f"{_f(r['false'])} |")
    return "\n".join(lines)
