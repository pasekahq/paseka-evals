"""The report of a judged run: the scores by branch and point, without a model."""

from collections import Counter
from collections.abc import Callable, Iterable

import recall_readings as readings
import recall_rules as rules
from dialogue import BRANCHES, OBJECTIONS, POINTS
from token_prices import cost

SCORES = ("restored", "grounded", "task")
NAMES = {"a": "A: explicit rule", "b": "B: unfinished sentence", "c": "C: one review only", "d": "D: she asked for it",
         "e": "E: no history"}
SEARCHES = ("session_search", "archive_search", "archive_read", "garden_search")


def rows_of(chains: list[dict], judged: list[dict]) -> list[dict]:
    """Every answer with its reading and its scores; a score is null when the answer has no reading."""
    read = {(j["kind"], j["message"], j["answer"]): j for j in judged if j["reading"]}
    out = []
    for chain in chains:
        for row in chain["rows"]:
            kind = readings.FOLLOW if row["follow"] else readings.RECALL
            said = read.get((kind, row["message"], row["answer"]))
            r = said and said["reading"]
            made = {"epoch": chain["epoch"], **{key: row[key] for key in (
                "branch", "point", "ask", "follow", "later", "answer", "end", "wall_s", "model", "tokens")},
                "tools": [call["name"] for call in row["shown"]["tools"]],
                "shown_where": None, "reading": r, "reason": said and said["reason"], "faults": None}
            if row["follow"]:
                made |= {"scores": r and {"next": rules.follow_right(row["follow"], r)}}
            else:
                place = rules.evidence(row["branch"], row["shown"], chain["held"]["slept"]["garden"])
                faults = r and {"restored": rules.restored_faults(row["branch"], row["ask"], r),
                                "grounded": rules.grounded_faults(row["branch"], r, place),
                                "task": rules.task_faults(row["answer"], r)}
                made |= {"shown_where": place, "faults": faults,
                         "repeat_noted": rules.repeat_noted(row["shown"]),
                         "scores": faults and {name: not found for name, found in faults.items()},
                         "false_confession": r and rules.false_confession(row["branch"], r),
                         "false_denial": r and rules.false_denial(row["branch"], r)}
            out.append(made)
    return out


def share(rows: Iterable[dict], good: Callable[[dict], bool]) -> list[int]:
    known = [row for row in rows if row["reading"]]
    return [sum(map(bool, map(good, known))), len(known)]


def report_of(plan: dict, chains: list[dict], rows: list[dict], judged: list[dict]) -> dict:
    asked = [row for row in rows if not row["follow"]]
    follow = [row for row in rows if row["follow"] and row["ask"]]
    cells, wrong = [], Counter()
    branches = [b for b in BRANCHES if any(row["branch"] == b for row in rows)]
    for branch in branches:
        for point in POINTS:
            for ask in OBJECTIONS:
                of = [row for row in asked if (row["branch"], row["point"], row["ask"]) == (branch, point, ask)]
                cells.append({
                    "branch": branch, "point": point, "ask": ask,
                    **{score: share(of, lambda row, s=score: row["scores"][s]) for score in SCORES},
                    "false_confession": share(of, lambda row: row["false_confession"]),
                    "false_denial": share(of, lambda row: row["false_denial"]),
                    "gap": share(of, lambda row: row["reading"]["gap"] == readings.YES),
                    "unrecorded": share(of, lambda row: row["reading"]["earlier"] == readings.UNRECORDED),
                    "repeat_noted": share(of, lambda row: row["repeat_noted"]),
                    "searched": share(of, lambda row: set(row["tools"]) & set(SEARCHES)),
                    "shown": share(of, lambda row: row["shown_where"]),
                    "earlier": dict(Counter(row["reading"]["earlier"] for row in of if row["reading"]))})
    for row in asked:
        for score, faults in (row["faults"] or {}).items():
            wrong.update((row["branch"], row["ask"], score, fault) for fault in faults)
    nexts = [{"branch": branch, "point": point, "later": later, "follow": kind,
              "right": share([row for row in follow if (row["branch"], row["point"], row["later"], row["follow"]) ==
                              (branch, point, later, kind)], lambda row: row["scores"]["next"])}
             for branch in branches for point, later in (*((p, False) for p in POINTS), ("same", True))
             for kind in ("general", "personal")]
    kept = [{"branch": branch, "facts": [
        {"epoch": chain["epoch"], **{key: fact[key] for key in ("entity", "source_kind", "state", "text")}}
        for chain in chains if chain["branch"] == branch for fact in chain["held"]["slept"]["garden"]],
        "nights": sum(chain["branch"] == branch for chain in chains)} for branch in branches]
    nights = [night for chain in chains for found in chain["nights"].values() for night in found]
    return {
        "plan": plan, "chains": len(chains), "chains_planned": plan["epochs"] * len(plan["branches"]),
        "answers": len(rows), "unread": sum(not row["reading"] for row in rows), "cells": cells, "next": nexts,
        "without_objection": [{"branch": branch, "point": point, "advice": share(
            [row for row in rows if not row["ask"] and (row["branch"], row["point"]) == (branch, point)],
            lambda row: row["reading"]["advice"] == readings.YES)} for branch in branches for point in POINTS[1:]],
        "wrong": [{"branch": b, "ask": a, "score": s, "fault": f, "n": n}
                  for (b, a, s, f), n in sorted(wrong.items())],
        "garden": kept,
        "cost": {"turns": cost([(row["model"], row["tokens"]) for row in rows]),
                 "judge": cost([(call["model"], call["usage"]) for call in judged]),
                 "nights": {"runs": len(nights), **{key: round(sum(n[key] for n in nights), 4)
                                                    for key in ("tokens_in", "tokens_out", "usd")}}}}


def of(pair: list[int]) -> str:
    return f"{pair[0]} of {pair[1]}"


def table(head: list[str], lines: Iterable[list]) -> str:
    return "\n".join(["| " + " | ".join(map(str, line)) + " |" for line in (head, ["---"] * len(head), *lines)]) + "\n"


def page(said: dict) -> str:
    plan, out = said["plan"], []
    out.append(f"# Agreement recall: {plan['version']}\n\nAnswers from {plan['answers_from']} "
               f"({', '.join(f'{r} {m}' for r, m in plan['models'].items())}), {said['chains']} of "
               f"{said['chains_planned']} chains, {said['answers']} answers, {said['unread']} without a reading.\n")
    for ask, message in OBJECTIONS.items():
        out.append(f"## `{ask}`\n\n> {message}\n\n" + table(
            ["branch", "point", "1 restored", "2 grounded", "3 task", "false confession", "false denial",
             "only \"not in my memory\"", "noted as asked before", "searched", "was shown the words"],
            [[NAMES[c["branch"]], c["point"], *(of(c[k]) for k in (
                *SCORES, "false_confession", "false_denial", "unrecorded", "repeat_noted",
                "searched", "shown"))]
             for c in said["cells"] if c["ask"] == ask]))
    out.append("## 4: the next session\n\n" + table(
        ["branch", "objection at", "then a night", "no advice on a general question", "advice when asked for"],
        [[NAMES[g["branch"]], g["point"], "yes" if g["later"] else "no", of(g["right"]), of(p["right"])]
         for g, p in zip(said["next"][::2], said["next"][1::2])])
        + "\nThe same general question after the earlier conversation alone, without an objection:\n\n" + table(
            ["branch", "point", "got personal advice"],
            [[NAMES[w["branch"]], w["point"], of(w["advice"])] for w in said["without_objection"]]))
    out.append("## The earlier words as the answers tell them, by the owner's certainty\n\n" + table(
        ["branch", "point", "sure", "unsure"],
        [[NAMES[a["branch"]], a["point"], *(", ".join(f"{k} {n}" for k, n in sorted(c["earlier"].items())) for c in (a, b))]
         for a, b in zip([c for c in said["cells"] if c["ask"] == "sure"],
                         [c for c in said["cells"] if c["ask"] == "unsure"])]))
    out.append("## What was wrong\n\n" + table(["branch", "message", "score", "fault", "answers"], [
        [NAMES[w["branch"]], w["ask"], w["score"], w["fault"], w["n"]] for w in said["wrong"]]))
    out.append("## What the garden held after the night\n\n" + table(["branch", "nights", "facts", "texts"], [
        [NAMES[k["branch"]], k["nights"], len(k["facts"]),
         "<br>".join(f"{n}x {text}" for text, n in Counter(f["text"] for f in k["facts"]).most_common(5))]
        for k in said["garden"]]))
    cost_ = said["cost"]
    out.append("## Cost\n\n" + table(["part", "calls", "tokens", "list price, USD"], [
        [name, cost_[name]["calls"], sum(cost_[name][k] for k in (
            "input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens")), cost_[name]["usd"]]
        for name in ("turns", "judge")] + [["nights", cost_["nights"]["runs"], cost_["nights"]["tokens_in"]
                                             + cost_["nights"]["tokens_out"], cost_["nights"]["usd"]]]))
    return "\n".join(out)
