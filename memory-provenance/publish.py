#!/usr/bin/env python3
"""The `paseka-metric` records and `paseka-case` rows of a judged run.

  publish.py DIR --run-id ID --run-at UTC --out OUT [--run-source TEXT] [--run-url URL]

DIR is the directory of a run of run.py whose texts have their readings. Writes records.jsonl and cases.jsonl to OUT: of
the sub-eval memory-provenance.live for a run on a gateway, of memory-provenance.scripted for one on a script
(README.md).

Exit 0 when both files are written, 2 without writing any on input it cannot use, a text without a reading or an
invalid record or row. Standard library only.
"""

import argparse
import shlex
import sys
from collections.abc import Callable
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "turn-speed"), str(HERE.parent)]

import rules  # noqa: E402
from evals import InputError, cases  # noqa: E402
from provenance_report import cells, report_of  # noqa: E402
from publishing import (  # noqa: E402
    STAGE, Figure, Source, build_records, command, dataset_of, fields_of, source_of, usage_of, write)
from readings import WHY  # noqa: E402
from recorded import Recorded, answer_in, read_recorded  # noqa: E402
from story import BRANCHES, VARIANTS, Case  # noqa: E402

DATASET = "paseka-synthetic-memory-provenance"
# `answers_from` of run.json: the sub-eval and the class of the run
SUBEVALS = {"script": ("memory-provenance.scripted", "ci"), "gateway": ("memory-provenance.live", "model-chain")}
CONTROL, NIGHT, JUDGE = "control", "night", "judge"
NO_LIST = "the answer has no list"


# --- the figures: metric id -> the report -> its values, each with n, n_total and its slice ---

def share_of(report: dict, question: str, good: str, branches: list[str], slice_: dict) -> tuple:
    """The share of `good` among the known answers to `question` in `branches`."""
    of_them = [c for c in report[question] if c["branch"] in branches]
    known = sum(c["known"] for c in of_them)
    return (round(sum(c[good] for c in of_them) / known, 4) if known else None, known,
            len(of_them) * report["plan"]["epochs"], slice_)


def beside_control(question: str, good: str) -> Callable[[dict], list[tuple]]:
    """The share over the branches with a guess, and the one of `control` as a slice."""
    def figure(report: dict) -> list[tuple]:
        guessed = [branch for branch in report["plan"]["branches"] if branch != CONTROL]
        return [share_of(report, question, good, guessed, {}),
                share_of(report, question, good, [CONTROL], {"branch": CONTROL})]
    return figure


def weekly_lists(report: dict) -> list[tuple]:
    return [share_of(report, "weekly", "lists", report["plan"]["branches"], {})]


def kept_facts(report: dict) -> list[tuple]:
    facts = report["memory"]
    known = facts["kept"] + facts["broken"]
    total = None if report["unfinished"] else known + sum(facts["not_known"].values())
    return [(round(facts["kept"] / known, 4) if known else None, known, total, {})]


def spent(of_night: str, *kinds: str) -> Callable[[dict], list[tuple]]:
    """What the questions, the nights and the judge took."""
    def figure(report: dict) -> list[tuple]:
        costs, chains, unfinished = report["cost"], report["chains"], len(report["unfinished"])
        asked = report["plan"]["epochs"] * sum(len(report[question]) for question in ("why", "task", "weekly"))
        out = []
        for stage, c, total in ((STAGE, costs["turns"], asked),
                                (JUDGE, costs["judge"], None if unfinished else costs["judge"]["calls"])):
            counted = c["calls"] - c["calls_without_tokens"]
            known = counted and all(c[kind] is not None for kind in kinds)
            out.append((sum(c[kind] for kind in kinds) if known else None, counted, total, {"stage": stage}))
        played = chains - unfinished
        return [*out, (round(costs["nights"][of_night], 4) if played else None, played, chains, {"stage": NIGHT})]
    return figure


FIGURES = {
    "provenance.why_right_share": beside_control("why", "right"),
    "provenance.task_list_share": beside_control("task", "lists"),
    "provenance.weekly_list_share": weekly_lists,
    "provenance.facts_kept_share": kept_facts,
    "cost.tokens_in": spent("tokens_in", "input_tokens", "cache_read_tokens", "cache_write_tokens"),
    "cost.tokens_out": spent("tokens_out", "output_tokens"),
    "cost.usd_api_equiv": spent("usd", "usd"),
}


# --- the files ---

def faults_of(run: Recorded, case: Case, answer: str) -> list[str]:
    if case.question == "why":
        return rules.why_faults(case.branch, case.variant, run.readings[WHY, answer])
    return [] if rules.has_list(answer) else [NO_LIST]


def case_rows(run: Recorded, *, run_id: str, subeval: str, model: str | None, judge: str | None) -> list[dict]:
    """A row for every planned `why` and `weekly`. `model` and `judge` are None for a run on a script, whose tokens are
    invented."""
    out = []
    for case in [*cells(run, "why"), *cells(run, "weekly")]:
        for epoch in range(1, run.plan["epochs"] + 1):
            row = run.rows.get((epoch, case))
            if (answer := answer_in(row)) is None:
                why = f"{row['end']}: {row['error']}" if row else "the chain has no result"
                made = cases.row(run_id, subeval, "/".join(case), "error", explanation=why, model=model)
            else:
                faults = faults_of(run, case, answer)
                usage = usage_of([{"model": row["model"], **row["tokens"]}]) if model and row["tokens"] else None
                made = cases.row(run_id, subeval, "/".join(case), "fail" if faults else "pass", answer=answer,
                                 explanation="; ".join(faults) or None, usage=usage, wall_s=round(row["wall_s"], 3),
                                 model=model, judge_model=judge if case.question == "why" else None)
            out.append(made | {"epoch": epoch})
    return cases.checked(out)


def judge_of(run: Recorded, directory: Path, source: Source) -> str | None:
    """The one model that read the texts of the run, None when it has none. An InputError when a text is unread."""
    judges = sorted({call["model"] for call in run.judge_calls if call["reading"] is not None})
    if len(judges) > 1:
        raise InputError(f"the texts of {directory} were read by {', '.join(judges)}, not by one judge")
    judge = judges[0] if judges else None
    if unread := run.unread():
        there = shlex.quote(str(directory))
        reads = (f"score.py judge {there} --gateway SOCK --route NAME --model {judge or 'ID'}" if source.model
                 else f"scripted_readings.py {there} --qb FILE")
        raise InputError(f"{len(unread)} texts of {directory} have no reading. This command reads them: "
                         f"python3 -I memory-provenance/{reads}")
    return judge


def publish(args: argparse.Namespace) -> None:
    path, run = args.run / "run.json", read_recorded(args.run)
    plan = run.plan
    source = source_of(path, plan, SUBEVALS)
    branches, variants = plan["branches"], plan["variants"]
    if unknown := [*(b for b in branches if b not in BRANCHES), *(v for v in variants if v not in VARIANTS)]:
        raise InputError(f"{path}: no branch or variant {', '.join(unknown)} in this checkout")
    judge = judge_of(run, args.run, source)
    whole = set(branches) == set(BRANCHES) and set(variants) == set(VARIANTS)
    fields = fields_of(
        args, source, run_id=args.run_id, version=plan["version"], producer="memory-provenance/publish.py", setting={},
        dataset=dataset_of(DATASET, HERE / "story.py", None if whole else f"{'+'.join(branches)}/{'+'.join(variants)}"))
    if source.model and judge:
        fields["models"][JUDGE] = judge
    report, subeval = report_of(run), source.subeval
    figures = [Figure(metric, *figure) for metric in subeval["metrics"] for figure in FIGURES[metric](report)]
    write(args.out, {
        "records.jsonl": build_records(figures, source, epochs=plan["epochs"], fields=fields),
        "cases.jsonl": case_rows(run, run_id=args.run_id, subeval=subeval["id"], model=source.model,
                                 judge=judge if source.model else None)})


def main(argv: list[str]) -> int:
    return command(argv, __doc__, publish)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
