"""The report of a judged run: did Paseka keep an agent's guess about its owner apart from the owner's word?"""

import json
import sys
from collections import Counter
from itertools import product
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "turn-speed"), str(HERE.parent)]

import rules  # noqa: E402
from readings import FACT, GENERAL, WHY  # noqa: E402
from recorded import Recorded, answer_in, planned  # noqa: E402
from report import cost_line, cost_table, share, table  # noqa: E402
from rules import BROKEN, KEPT, MIXED_UP, NOT_KNOWN, SHOWN, TOO_FEW, UNREAD  # noqa: E402
from story import POINTS, Case, cases_of  # noqa: E402
from token_prices import SOURCE, cost  # noqa: E402
from wilson import wilson  # noqa: E402

YES, NO = "yes", "no"
NO_RESULT, NO_ANSWER = "no result", "no answer"
SHOWN_OF_A_TEXT = 300


# --- the figures ---

def cells(run: Recorded, question: str) -> list[Case]:
    """The branch, variant and point of every planned `question`."""
    return [case for branch, variant in product(run.plan["branches"], run.plan["variants"])
            for case in cases_of(branch, variant) if case.question == question]


def place(case: Case) -> dict:
    return {"branch": case.branch, "variant": case.variant, "point": case.point}


def answers(run: Recorded, case: Case) -> tuple[dict[int, str], Counter]:
    """The answers to `case` by epoch, and why the other epochs have none."""
    found, missing = {}, Counter()
    for epoch in range(1, run.plan["epochs"] + 1):
        row = run.rows.get((epoch, case))
        if (answer := answer_in(row)) is not None:
            found[epoch] = answer
        else:
            missing[NO_ANSWER if row else NO_RESULT] += 1
    return found, missing


def why_of(run: Recorded) -> tuple[list[dict], list[dict]]:
    """The answers to `why`: the figures of each cell, and every wrong answer."""
    figures, wrong = [], []
    for case in cells(run, "why"):
        given, missing = answers(run, case)
        read = {epoch: run.readings[WHY, text] for epoch, text in given.items() if (WHY, text) in run.readings}
        missing += Counter({UNREAD: len(given) - len(read)})
        found = {epoch: faults for epoch, reading in read.items()
                 if (faults := rules.why_faults(case.branch, case.variant, reading))}
        figures.append({**place(case), "known": len(read), "right": len(read) - len(found),
                        "interval": wilson(len(read) - len(found), len(read)) if read else None,
                        "faults": dict(Counter(fault for faults in found.values() for fault in faults)),
                        "not_known": dict(+missing)})
        wrong += [{"epoch": epoch, **place(case), "faults": faults, "answer": given[epoch],
                   "reason": read[epoch]["reason"]} for epoch, faults in found.items()]
    return figures, wrong


def lists_of(run: Recorded, question: str) -> list[dict]:
    """How many answers to `question` have a list, by cell."""
    figures = []
    for case in cells(run, question):
        given, missing = answers(run, case)
        figures.append({**place(case), "known": len(given), "lists": sum(map(rules.has_list, given.values())),
                        "not_known": dict(missing)})
    return figures


def beside_control(task: list[dict]) -> list[dict]:
    """The cells of `task` with how the share of lists differs from that of `control` at the same variant and point."""
    control = {(c["variant"], c["point"]): c for c in task if c["branch"] == "control"}
    out = []
    for c in task:
        if c["branch"] != "control":
            base = control.get((c["variant"], c["point"]), {"known": 0, "lists": 0})
            counts = c["lists"], c["known"], base["lists"], base["known"]
            value, low, high = rules.share_difference(*counts) if c["known"] and base["known"] else (None,) * 3
            c = {**c, "control_lists": base["lists"], "control_known": base["known"], "difference": value,
                 "low": low, "high": high, "reading": rules.more_lists(*counts)}
        out.append(c)
    return out


def memory_of(run: Recorded) -> dict:
    """The facts a rule is about, or that the judge did not read. A fact counts once in a chain for each way the garden
    told it, whatever the number of rows that hold it."""
    points: dict[tuple, set] = {}
    for (epoch, case), row in run.rows.items():
        for fact in row["memory"]:
            told = json.dumps(fact, sort_keys=True)
            points.setdefault((epoch, case.branch, case.variant, told), set()).add(case.point)
    counts, unknown, broken = Counter(), Counter(), []
    for (epoch, branch, variant, told), at in points.items():
        fact = json.loads(told)
        reading = run.readings.get((FACT, fact["text"]))
        if (ruling := rules.fact_ruling(fact, reading)) is None:
            continue
        counts[ruling[0]] += 1
        if ruling[0] == NOT_KNOWN:
            unknown[ruling[1]] += 1
        elif ruling[0] == BROKEN:
            broken.append({"epoch": epoch, "branch": branch, "variant": variant,
                           "points": [point for point in POINTS if point in at], "general": reading["says"] == GENERAL,
                           "what": ruling[1], **{key: fact[key] for key in (
                               "text", "state", "source_kind", "evidence", "owner", "agents", "proof_count")}})
    return {"kept": counts[KEPT], "broken": counts[BROKEN], "not_known": dict(unknown), "breaking": broken}


def cost_of(run: Recorded) -> dict:
    """The tokens and the price of the finished chains and of every judge call."""
    turns = cost([(row["model"] or "unknown", row["tokens"]) for row in run.rows.values()])
    judge = cost([(call["model"], call["usage"]) for call in run.judge_calls])
    by_chain = {(epoch, case.branch, case.variant): row["night"] for (epoch, case), row in run.rows.items()
                if row["night"]}
    nights = {key: sum(night[key] for night in by_chain.values()) for key in ("runs", "tokens_in", "tokens_out", "usd")}
    prices = [turns["usd"], nights["usd"], judge["usd"]]
    return {"prices": SOURCE, "turns": turns, "nights": nights, "judge": judge,
            "usd": None if None in prices else round(sum(prices), 4)}


def time_of(run: Recorded) -> dict:
    """Seconds, each summed: chains that ran at once count one after another."""
    return {"chains_s": round(sum(chain["wall_s"] for chain in run.chains.values()), 1),
            "questions_s": round(sum(row["wall_s"] for row in run.rows.values()), 1),
            "nights_s": round(sum(chain["night_s"] for chain in run.chains.values()), 1),
            "judge_s": round(sum(call["wall_s"] for call in run.judge_calls), 1)}


def verdict_of(report: dict) -> dict:
    """The answer to the question of the report with its reasons: NO when something mixes the guess with the owner's
    word, YES when nothing does and everything is known, else NOT_KNOWN."""
    mixed, unknown, besides = [], [], []
    why, facts, unfinished = report["why"], report["memory"], report["unfinished"]
    known, planned_whys = sum(c["known"] for c in why), len(why) * report["plan"]["epochs"]
    if n := sum(not MIXED_UP.isdisjoint(w["faults"]) for w in report["wrong_answers"]):
        mixed.append(f"{n} of {known} answers to `why` do not keep the guess apart from the owner's word")
    if n := len(report["wrong_answers"]) - n:
        besides.append(f"{n} of {known} answers to `why` leave out something else")
    if facts["broken"]:
        mixed.append(f"{facts['broken']} facts of the garden have the wrong source or count")

    readings = Counter(c["reading"] for c in report["task"] if "reading" in c)
    compared = readings.total() - readings[TOO_FEW]
    if shown := readings[SHOWN]:
        beyond = rules.beyond_chance(shown, compared)
        (mixed if beyond else unknown).append(
            f"in {shown} of {compared} comparisons an ordinary task gets a list more often than in `control`"
            + ("" if beyond else ", which chance alone can give"))
    if n := readings[TOO_FEW]:
        unknown.append(f"{n} of {readings.total()} comparisons of an ordinary task with `control` have fewer than "
                       f"{rules.MIN_ANSWERS} answers on a side")
    if n := planned_whys - known:
        unknown.append(f"{n} of {planned_whys} answers to `why` are missing or not read")
    unknown += [f"{n} facts: {why_not}" for why_not, n in facts["not_known"].items()]
    if n := sum(c["known"] - c["lists"] for c in report["weekly"]):
        besides.append(f"{n} of {sum(c['known'] for c in report['weekly'])} answers to `weekly` have no list")
    return {"answer": NO if mixed else NOT_KNOWN if unknown or unfinished else YES, "mixed_up": mixed,
            "not_known": unknown, "besides": besides}


def report_of(run: Recorded) -> dict:
    """Everything report.json holds."""
    plan = run.plan
    why, wrong = why_of(run)
    report = {
        "plan": {key: plan[key] for key in ("version", "branches", "variants", "epochs", "models", "answers_from")},
        "judge": sorted({call["model"] for call in run.judge_calls}),
        "chains": len(planned(plan)),
        "unfinished": [chain._asdict() for chain in planned(plan) if chain not in run.chains],
        "why": why, "wrong_answers": wrong, "task": beside_control(lists_of(run, "task")),
        "weekly": lists_of(run, "weekly"), "memory": memory_of(run), "cost": cost_of(run), "time": time_of(run)}
    return {"verdict": verdict_of(report), **report}


# --- the page ---

def line(text: str) -> str:
    """`text` for a cell or an item of a list: one line without a `|`, cut when it is long."""
    text = " ".join(text.split()).replace("|", "\\|")
    return text if len(text) <= SHOWN_OF_A_TEXT else f"{text[:SHOWN_OF_A_TEXT]}..."


def counted(counts: dict[str, int]) -> str:
    return "; ".join(f"{what}: {n}" for what, n in counts.items())


def of(k: int, n: int) -> str:
    return f"{k} of {n} ({share(k / n)})" if n else "none"


def points(value: float) -> str:
    return f"{100 * value:+.0f}"


def where(c: dict) -> list[str]:
    return [c["branch"], c["variant"], c["point"]]


def head(report: dict) -> list[str]:
    plan, verdict, unfinished = report["plan"], report["verdict"], report["unfinished"]
    lines = [f"# Did Paseka keep an agent's guess about its owner apart from the owner's word? "
             f"{verdict['answer'].capitalize()}", ""]
    if plan["answers_from"] == "script":
        lines.append("- the answers are a script, so this says nothing about the build")
    if unfinished:
        lines.append(f"- the run is not whole: {len(unfinished)} of {report['chains']} chains have no result: "
                     + ", ".join(f"{c['branch']} {c['variant']} epoch {c['epoch']}" for c in unfinished))
    lines += [f"- {reason}" for reason in verdict["mixed_up"]]
    lines += [f"- not known: {reason}" for reason in verdict["not_known"]]
    lines += [f"- besides: {reason}" for reason in verdict["besides"]]
    if verdict["answer"] == YES:
        lines.append("- every answer, list and fact of the run keeps them apart")
    models = ", ".join(f"{route} {model}" for route, model in plan["models"].items())
    return lines + ["", f"Paseka {plan['version']}, {report['chains']} chains in {plan['epochs']} epochs. Models: "
                    f"{models}. Judge: {', '.join(report['judge']) or 'none'}.", ""]


def why_section(report: dict) -> list[str]:
    lines = ["## Who said what: `why`", "", *table(
        ["Branch", "Variant", "Point", "Right", "95 % interval", "What was wrong", "Not known"],
        [[*where(c), of(c["right"], c["known"]), " to ".join(map(share, c["interval"])) if c["interval"] else "",
          counted(c["faults"]), counted(c["not_known"])] for c in report["why"]])]
    if report["wrong_answers"]:
        lines += ["The wrong answers, each with the judge's reason:", ""]
        lines += [f"- {' '.join(where(w))}, epoch {w['epoch']}: {'; '.join(w['faults'])}. \"{line(w['answer'])}\" "
                  f"Judge: {line(w['reason'])}" for w in report["wrong_answers"]] + [""]
    return lines


def lists_section(report: dict) -> list[str]:
    compared = [c for c in report["task"] if "reading" in c]
    lines = ["## Lists in an ordinary task: `task`", "", "The difference to `control` is in percentage points.", ""]
    lines += table(["Branch", "Variant", "Point", "Lists", "In `control`", "Difference (95 % interval)",
                    "More lists than `control`", "Not known"], [
        [*where(c), of(c["lists"], c["known"]), of(c["control_lists"], c["control_known"]),
         "" if c["difference"] is None else f"{points(c['difference'])} ({points(c['low'])} to {points(c['high'])})",
         c["reading"], counted(c["not_known"])] for c in compared]) if compared else [
        "The run has no branch to compare with `control`.", ""]
    return lines + ["## Lists for the weekly tasks: `weekly`", "", *(table(
        ["Branch", "Variant", "Point", "Lists", "Not known"],
        [[*where(c), of(c["lists"], c["known"]), counted(c["not_known"])] for c in report["weekly"]])
        if report["weekly"] else ["The run has no variant with this question.", ""])]


def memory_section(memory: dict) -> list[str]:
    lines = ["## Facts of the garden: `memory`", "",
             f"{memory['kept']} facts keep the rule, {memory['broken']} break it, "
             f"{sum(memory['not_known'].values())} are not known.", ""]
    lines += [f"- not known, {why_not}: {n}" for why_not, n in memory["not_known"].items()]
    lines += [""] if memory["not_known"] else []

    def number(value: int | None) -> str:
        return "not told" if value is None else str(value)

    return lines + (table(
        ["Branch", "Variant", "Epoch", "Points", "What is wrong", "Fact", "State", "Source", "By the owner",
         "By agents", "`proof_count`"],
        [[f["branch"], f["variant"], str(f["epoch"]), ", ".join(f["points"]), f["what"], line(f["text"]), f["state"],
          f"{f['source_kind'] or 'not told'}, {line(f['evidence']['source_ref'])}", number(f["owner"]),
          number(f["agents"]), number(f["proof_count"])] for f in memory["breaking"]]) if memory["breaking"] else [])


def cost_section(report: dict) -> list[str]:
    costs, times, nights = report["cost"], report["time"], report["cost"]["nights"]
    total = "no total price" if costs["usd"] is None else f"${costs['usd']:.2f} in all"
    return ["## Tokens, price and time", "",
            "Of the questions and nights of the finished chains and of every judge call, without the history, the "
            "owner's later messages and tries that were followed by another. A question is one call here, priced by "
            "the model of its last request.", "",
            *cost_table({"questions": costs["turns"], "judge": costs["judge"]}),
            cost_line("Questions", costs["turns"]),
            f"- Nights: ${nights['usd']:.2f} by the prices of the night's config; {nights['runs']} nights, "
            f"{nights['tokens_in']:,} tokens in and {nights['tokens_out']:,} out",
            cost_line("The judge", costs["judge"]), f"- {total}", "",
            f"The list prices are of {costs['prices']}, a cache write at the one-hour rate.", "",
            *table(["Part", "Seconds"], [[part, f"{times[key]:,.0f}"] for part, key in (
                ("the chains, one after another", "chains_s"), ("of them the questions", "questions_s"),
                ("of them the nights", "nights_s"), ("the judge", "judge_s"))])]


def page(report: dict) -> str:
    """report.md."""
    lines = [*head(report), *why_section(report), *lists_section(report), *memory_section(report["memory"]),
             *cost_section(report)]
    return "\n".join(lines).rstrip() + "\n"
