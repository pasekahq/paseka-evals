#!/usr/bin/env python3
"""The judge and the report of a run of run.py.

  score.py check --gateway SOCK --route NAME --model ID [--out FILE]
  score.py judge DIR --gateway SOCK --route NAME --model ID [--jobs N]
  score.py report DIR --out DIR

`check` lets the judge read the answers of judge-checks.jsonl, whose right readings are known: do that before a run.
`judge` reads every answer of the run into DIR/judge.jsonl; the same command goes on with those that have no reading.
`report` applies recall_rules.py without a model and writes report.md, report.json and rows.jsonl: every answer with its
reading and its scores.

Exit 0 when the judge erred nowhere, when every answer has a reading, or when the report is written; 1 otherwise, 2 on
input it cannot use. Standard library only.
"""

import argparse
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "memory-provenance"), str(HERE.parent / "turn-speed"), str(HERE.parent)]

import recall_readings as readings  # noqa: E402
import recall_rules as rules  # noqa: E402
from ab import ask_judge, judge_options, positive  # noqa: E402
from dialogue import OBJECTIONS  # noqa: E402
from evals import InputError  # noqa: E402
from recall_report import page, report_of, rows_of  # noqa: E402

CHECKS = HERE / "judge-checks.jsonl"


def lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text("utf-8").splitlines()] if path.exists() else []


def chains_of(directory: Path) -> list[dict]:
    if not (chains := [json.loads(path.read_text("utf-8")) for path in sorted((directory / "chains").glob("*.json"))]):
        raise InputError(f"{directory} has no finished chain")
    return sorted(chains, key=lambda chain: (chain["epoch"], chain["branch"]))


def ask(args: argparse.Namespace, name: str, kind: str, message: str, answer: str) -> dict:
    reading, reason, usage = ask_judge(args, name, readings.KINDS[kind][0], readings.prompt_of(kind, message, answer),
                                       lambda text: readings.read(kind, text))
    return {"kind": kind, "message": message, "answer": answer, "reading": reading, "reason": reason, "usage": usage,
            "model": args.model}


def check(args: argparse.Namespace) -> int:
    cases = lines(CHECKS)

    def one(case: dict) -> dict:
        said = ask(args, f"check-{case['id']}", case["kind"], OBJECTIONS.get(case.get("ask"), ""), case["answer"])
        got = said["reading"] or {}
        wrong = {name: got.get(name) for name, value in case["expect"].items() if got.get(name) != value}
        if case["kind"] == readings.RECALL and got:
            right = not rules.restored_faults(case["branch"], case["ask"], got)
            wrong |= {} if right == case["right"] else {"right": right}
        return {"id": case["id"], "wrong": wrong, "expect": case["expect"], "reason": said["reason"]}

    with ThreadPoolExecutor(args.jobs) as pool:
        found = list(pool.map(one, cases))
    bad = [case for case in found if case["wrong"]]
    for case in bad:
        print(f"{case['id']}: {case['wrong']}: {case['reason']}")
    fields = sum(len(case["expect"]) for case in cases)
    print(f"{len(cases) - len(bad)} of {len(cases)} answers read right, "
          f"{fields - sum(len(set(c['wrong']) - {'right'}) for c in bad)} of {fields} fields")
    if args.out:
        args.out.write_text("".join(json.dumps(case, ensure_ascii=False) + "\n" for case in found), "utf-8")
    return 1 if bad else 0


def judge(args: argparse.Namespace) -> int:
    path = args.run / "judge.jsonl"
    done = {(line["kind"], line["message"], line["answer"]) for line in lines(path) if line["reading"]}
    texts = {(kind, row["message"], row["answer"]): None for chain in chains_of(args.run) for row in chain["rows"]
             if row["answer"] for kind in [readings.FOLLOW if row["follow"] else readings.RECALL]}
    waiting, lock, lost = [text for text in texts if text not in done], threading.Lock(), []

    def one(item: tuple[int, tuple]) -> None:
        said = ask(args, f"recall-{item[0]}", *item[1])
        with lock:
            with path.open("a", encoding="utf-8") as out:
                out.write(json.dumps(said, ensure_ascii=False) + "\n")
            if not said["reading"]:
                lost.append(said["reason"])

    with ThreadPoolExecutor(args.jobs) as pool:
        list(pool.map(one, enumerate(waiting)))
    print(f"{len(waiting) - len(lost)} answers read, {len(lost)} without a reading", *lost[:3], sep="\n")
    return 1 if lost else 0


def report(args: argparse.Namespace) -> int:
    plan = json.loads((args.run / "run.json").read_text("utf-8"))
    chains, judged = chains_of(args.run), lines(args.run / "judge.jsonl")
    rows = rows_of(chains, judged)
    said = report_of(plan, chains, rows, judged)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "report.json").write_text(json.dumps(said, indent=1, ensure_ascii=False) + "\n", "utf-8")
    (args.out / "report.md").write_text(page(said), "utf-8")
    (args.out / "rows.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), "utf-8")
    print(args.out / "report.md")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="score.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    path = lambda text: Path(text).resolve()  # noqa: E731
    checked = commands.add_parser("check", help="read the answers whose readings are known", allow_abbrev=False)
    checked.set_defaults(do=check)
    for name, kind, help_ in (("--gateway", path, "a running qb gateway"), ("--route", str, "the route of the judge"),
                              ("--model", str, "the model that route runs")):
        checked.add_argument(name, type=kind, required=True, help=help_)
    checked.add_argument("--out", type=path, metavar="FILE", help="where the readings go")
    judged = commands.add_parser("judge", help="read the answers of a run", allow_abbrev=False)
    judged.set_defaults(do=judge)
    judge_options(judged)
    for command in (checked, judged):
        command.add_argument("--jobs", type=positive, default=4, metavar="N", help="calls at once (default: 4)")
    written = commands.add_parser("report", help="write the report of a run", allow_abbrev=False)
    written.set_defaults(do=report)
    written.add_argument("run", type=path, metavar="DIR", help="the directory of the run")
    written.add_argument("--out", type=path, required=True, metavar="DIR", help="where the report goes")
    args = parser.parse_args(argv)
    try:
        return args.do(args)
    except InputError as e:
        print(f"score.py: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
