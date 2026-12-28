#!/usr/bin/env python3
"""The `paseka-metric` records and `paseka-case` rows of a finished run, one pair of files per side.

  publish.py DIR --run-id ID --run-at UTC --out OUT [--run-source TEXT] [--run-url URL]

DIR is the directory of a run of ab.py. Writes records-a.jsonl, records-b.jsonl, cases-a.jsonl and cases-b.jsonl to OUT:
of the sub-eval turn-speed.ab for a run on a gateway, of turn-speed.scripted for one on a script (README.md).

Exit 0 when the four files are written, 2 without writing any on input it cannot use or an invalid record or row.
Standard library only.
"""

import argparse
import hashlib
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]

from ab import read_plan  # noqa: E402
from evals import InputError, cases, records, registries  # noqa: E402
from report import TARGET_S, report_of  # noqa: E402
from scenarios import SCENARIOS  # noqa: E402
from token_prices import cost  # noqa: E402
from turn_figures import RESULT, SIDES, Run, lines_of, read_run, sort_row  # noqa: E402

EVAL, STAGE, MAIN = "turn-speed", "turn", "main"
DATASET = "paseka-synthetic-turn-speed"
PRODUCER = {"name": "paseka-evals turn-speed/publish.py", "commit": None}
# `answers_from` of run.json: the sub-eval and the class of the run
SUBEVALS = {"script": ("turn-speed.scripted", "ci"), "gateway": ("turn-speed.ab", "model-chain")}
# A release tag of paseka, and git describe --long, as a build names itself
TAG = re.compile(r"v\d+\.\d+\.\d+(-[0-9A-Za-z.]+)?")
DESCRIBED = re.compile(r"(.+)-(\d+)-g([0-9a-f]{7,40})")


def subject_of(version: str) -> dict:
    """The release and commit of a build. Only a build of exactly a release tag is of a release."""
    m = DESCRIBED.fullmatch(version)
    tag, ahead, commit = m.groups() if m else (version, "0", None)
    return {"release": tag if ahead == "0" and TAG.fullmatch(tag) else None, "commit": commit}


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

def build_records(report: dict, run: Run, side: str, *, subeval: dict, registry: records.Registry,
                  fields: dict) -> list[dict]:
    """The v1.1 records of one side: the metrics `subeval` lists, without those the run has no figure for. `fields` are
    those of `records.record` that all of them share."""
    planned, out = report["turns"][side]["planned"], []
    for metric in subeval["metrics"]:
        for value, n, slice_ in FIGURES[metric](report, run, side):
            if value is None:
                continue
            rec = records.record(metric, value, unit=registry.get(metric)["unit"], n=n, stage=STAGE, slice_=slice_,
                                 subject=subject_of(run.sides[side]["version"]), producer=dict(PRODUCER),
                                 status="measured" if n == planned else "partial", **fields)
            rec.update(version=records.V11, eval=EVAL, subeval=subeval["id"], n_total=planned, epochs=run.epochs,
                       scorer=dict(subeval["scorer"]))
            if errors := records.validate(rec, registry):
                raise InputError(f"side {side}: {metric}: {errors[0]}")
            out.append(rec)
    return out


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


def usage_of(requests: list[dict]) -> dict | None:
    """The tokens of a turn as a case row has them, None when no request counted any."""
    c = cost([(q["model"], q) for q in requests])
    if c["calls"] == c["calls_without_tokens"]:
        return None
    return {"in": c["input_tokens"], "out": c["output_tokens"], "cache_r": c["cache_read_tokens"],
            "cache_w": c["cache_write_tokens"]}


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
    plan, run = read_plan(args.run), read_run(args.run)
    source = plan.get("answers_from")
    if source not in SUBEVALS:
        raise InputError(f"{args.run / 'run.json'}: answers_from {source!r} is none of {', '.join(SUBEVALS)}")
    if unknown := [case for case in run.cases if case not in SCENARIOS]:
        raise InputError(f"{args.run / 'run.json'}: no scenario {', '.join(unknown)} in this checkout")
    if source == "gateway" and MAIN not in run.models:
        raise InputError(f"{args.run / 'run.json'}: no model of route {MAIN}")
    subeval_id, run_class = SUBEVALS[source]
    model = run.models[MAIN] if source == "gateway" else None
    registry = records.load_registry()
    [subeval] = [u for e in registries.load(metrics=registry).evals for u in e.get("subeval", [])
                 if u["id"] == subeval_id]
    dataset = {"id": DATASET, "sha256": hashlib.sha256((HERE / "scenarios.py").read_bytes()).hexdigest(),
               "subset": None if set(run.cases) == set(SCENARIOS) else "+".join(run.cases), "origin": "synthetic"}
    setting = {"turn_timeout_s": run.turn_timeout_s, **({"model": model} if model else {"answers": "script"})}
    report, recorded, files = report_of(run, None), rows_of(args.run, run), {}
    for side in SIDES:
        run_id = f"{args.run_id}-{side}"
        files[f"records-{side}.jsonl"] = build_records(
            report, run, side, subeval=subeval, registry=registry, fields={
                "dataset": dataset, "setting": setting, "models": {STAGE: model} if model else {},
                "run": {"id": run_id, "at": args.run_at, "class": run_class, "source": args.run_source,
                        "url": args.run_url}})
        files[f"cases-{side}.jsonl"] = case_rows(run, side, recorded, run_id=run_id, subeval=subeval_id, model=model)
    args.out.mkdir(parents=True, exist_ok=True)
    for name, lines in files.items():
        (args.out / name).write_text(records.dumps(lines), "utf-8")
        print(f"{args.out / name}: {len(lines)} lines")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="publish.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("run", type=Path, metavar="DIR", help="the directory of the run")
    parser.add_argument("--run-id", required=True, help="the id of the run; the sides add -a and -b")
    parser.add_argument("--run-at", required=True, metavar="UTC", help="YYYY-MM-DDTHH:MM:SSZ")
    parser.add_argument("--run-source", metavar="TEXT")
    parser.add_argument("--run-url", metavar="URL")
    parser.add_argument("--out", type=Path, required=True, metavar="OUT")
    try:
        publish(parser.parse_args(argv))
    except InputError as e:
        print(f"publish.py: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
