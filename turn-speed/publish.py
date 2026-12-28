#!/usr/bin/env python3
"""The `paseka-metric` records and `paseka-case` rows of a finished run, one pair of files per side.

  publish.py DIR --run-id ID --run-at UTC --out OUT [--run-source TEXT] [--run-url URL]

DIR is the directory of a run of ab.py. Writes records-a.jsonl, records-b.jsonl, cases-a.jsonl and cases-b.jsonl to OUT:
of the sub-eval turn-speed.ab for a run on a gateway, of turn-speed.scripted for one on a script (README.md).

Exit 0 when the four files are written, 2 without writing any on input it cannot use or an invalid record or row.
Standard library only.
"""

import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]

from ab import read_plan  # noqa: E402
from evals import InputError, cases  # noqa: E402
from publishing import (  # noqa: E402
    STAGE, Figure, build_records, command, dataset_of, fields_of, source_of, usage_of, write)
from report import TARGET_S, report_of  # noqa: E402
from scenarios import SCENARIOS  # noqa: E402
from turn_figures import RESULT, SIDES, Run, lines_of, read_run, sort_row  # noqa: E402

DATASET = "paseka-synthetic-turn-speed"
# `answers_from` of run.json: the sub-eval and the class of the run
SUBEVALS = {"script": ("turn-speed.scripted", "ci"), "gateway": ("turn-speed.ab", "model-chain")}


# --- the figures: metric id -> (report, run, side) -> its values, each with the turns behind it and its slice ---

def turns_in(report: dict, side: str) -> int:
    return report["turns"][side]["results"]


def under_target(report: dict, run: Run, side: str) -> list[tuple]:
    return [(report["speed"][side]["under_target"], turns_in(report, side), {})]


def turn_ms(report: dict, run: Run, side: str) -> list[tuple]:
    return [(at and round(1000 * at["s"]), turns_in(report, side), {"percentile": percentile})
            for percentile, at in ((50, report["speed"][side]["median"]), (90, report["speed"][side]["p90"]))]


def passed_share(report: dict, run: Run, side: str) -> list[tuple]:
    results = run.of_side(side)
    return [(round(sum(r.passed for r in results) / len(results), 4) if results else None, len(results), {})]


def false_claims(report: dict, run: Run, side: str) -> list[tuple]:
    n = turns_in(report, side)
    return [(sum(report["false_claims"][side].values()) if n else None, n, {})]


def added_ms(report: dict, run: Run, side: str) -> list[tuple]:
    added = report["added_time"]["all"][side]
    return [(added and round(1000 * added["added_s"]),
             sum(r.work is not None and not r.timed_out for r in run.of_side(side)), {})]


def spent(*kinds: str):
    def figure(report: dict, run: Run, side: str) -> list[tuple]:
        c = report["cost"][side]
        known = c["calls"] > c["calls_without_tokens"] and all(c[kind] is not None for kind in kinds)
        return [(sum(c[kind] for kind in kinds) if known else None,
                 sum(r.work is not None for r in run.of_side(side)), {"stage": STAGE})]
    return figure


FIGURES = {
    f"speed.under_share@{TARGET_S}": under_target,
    "speed.turn_ms": turn_ms,
    "speed.turn_added_ms": added_ms,
    "turn.passed_share": passed_share,
    "turn.false_claims": false_claims,
    "cost.tokens_in": spent("input_tokens", "cache_read_tokens", "cache_write_tokens"),
    "cost.tokens_out": spent("output_tokens"),
    "cost.usd_api_equiv": spent("usd"),
}


# --- the files ---

def figures_of(report: dict, run: Run, side: str, metrics: list[str]) -> list[Figure]:
    """The figures of `metrics` for one side."""
    planned = report["turns"][side]["planned"]
    return [Figure(metric, value, n, planned, slice_)
            for metric in metrics for value, n, slice_ in FIGURES[metric](report, run, side)]


def rows_of(directory: Path, run: Run) -> dict[tuple[str, str, int], dict]:
    """The recorded row of each side, case and epoch: the result, or else the last try."""
    rows = {}

    def take(line: dict) -> None:
        key = (line["side"], line["case"], line["epoch"])
        if key not in run.results or sort_row(line["row"]) == RESULT:
            rows[key] = line["row"]

    lines_of(directory / "turns.jsonl", take)
    return rows


def why(row: dict | None) -> str | None:
    """Why a turn did not pass, None for one that did."""
    if row is None:
        return "no turn was recorded"
    ended = [] if row["end"] == "answer" else [f"{row['end']}: {row['error']}"]
    return "; ".join(ended + [f"{c['name']} ({c['kind']}): {c['detail']}" for c in row["checks"]
                              if c["ok"] is False]) or None


def case_rows(run: Run, side: str, recorded: dict, *, run_id: str, subeval: str, model: str | None) -> list[dict]:
    """A row for every planned turn of one side. `model` is None for a run on a script, whose tokens are invented."""
    out = []
    for case in run.cases:
        for epoch in range(1, run.epochs + 1):
            key = (side, case, epoch)
            row, result = recorded.get(key), run.results.get(key)
            about = {"explanation": why(row), "model": model}
            if result is None:
                made = cases.row(run_id, subeval, case, "error", **about)
            else:
                made = cases.row(run_id, subeval, case, "pass" if result.passed else "fail", answer=result.answer,
                                 usage=usage_of(result.requests) if model else None, wall_s=round(result.time_s, 3),
                                 **about)
            out.append(made | {"epoch": epoch})
    return cases.checked(out)


def publish(args: argparse.Namespace) -> None:
    path, run = args.run / "run.json", read_run(args.run)
    source = source_of(path, read_plan(args.run), SUBEVALS)
    if unknown := [case for case in run.cases if case not in SCENARIOS]:
        raise InputError(f"{path}: no scenario {', '.join(unknown)} in this checkout")
    dataset = dataset_of(DATASET, HERE / "scenarios.py",
                         None if set(run.cases) == set(SCENARIOS) else "+".join(run.cases))
    report, recorded, files = report_of(run, None), rows_of(args.run, run), {}
    for side in SIDES:
        run_id = f"{args.run_id}-{side}"
        fields = fields_of(args, source, run_id=run_id, version=run.sides[side]["version"], dataset=dataset,
                           producer="turn-speed/publish.py", setting={"turn_timeout_s": run.turn_timeout_s})
        files[f"records-{side}.jsonl"] = build_records(
            figures_of(report, run, side, source.subeval["metrics"]), source, epochs=run.epochs, fields=fields,
            where=f"side {side}: ")
        files[f"cases-{side}.jsonl"] = case_rows(run, side, recorded, run_id=run_id, subeval=source.subeval["id"],
                                                 model=source.model)
    write(args.out, files)


def main(argv: list[str]) -> int:
    return command(argv, __doc__, publish, "the id of the run; the sides add -a and -b")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
