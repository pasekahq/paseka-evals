#!/usr/bin/env python3
"""The judge, the report and the records of a run of correction_run.py.

  correction_score.py check --gateway SOCK [--route NAME]
  correction_score.py judge DIR (--gateway SOCK [--route NAME] | --scripted)
  correction_score.py report DIR --out DIR --run-id ID [--run-source TEXT] [--run-url URL]

`check` has the judge read the claims of judge-checks.jsonl, whose readings are known: do that before a run is judged.
`judge` reads the text of every claim that a night or the prototype wrote, into DIR/judge.jsonl; the same command goes
on with those that have no reading; --scripted reads a run without a model by its script. `report` applies correction_figures.py without a model and writes report.md,
report.json, records.jsonl (`paseka-metric` v1.1) and cases.jsonl (a `paseka-case` row per case, epoch and arm).

Exit 0 when nothing is left or the judge erred nowhere, 1 otherwise, 2 on input it cannot use, 3 when the subscription
is out. Standard library only.
"""

import argparse
import json
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]

import correction_figures as figures_  # noqa: E402
import correction_readings as readings  # noqa: E402
import correction_report as report_  # noqa: E402
import correction_set as set_  # noqa: E402
from correction_model import Live, Stopped, text_of, used  # noqa: E402
from evals import InputError, records  # noqa: E402

CHECKS = HERE / "judge-checks.jsonl"
ROUTE, MAX_TOKENS, ASKS = "main", 8000, 2


def lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text("utf-8").splitlines() if line] if path.exists() else []


def ask(live: Live, route: str, texts: list[str], statements: list[str]) -> dict:
    """The judge's readings of `texts`, or None with its last answer; the model and the tokens of its calls."""
    out = {"readings": None, "model": None, "in": 0, "out": 0, "answer": ""}
    for _ in range(ASKS):
        events = live.turn({"route": route, "system": readings.SYSTEM, "max_tokens": MAX_TOKENS,
                            "request_id": uuid.uuid4().hex,
                            "messages": [{"role": "user", "content": [
                                {"type": "text", "text": readings.prompt_of(texts, statements)}]}]})
        took = used(events)
        out |= {"model": took["model"], "in": out["in"] + took["in"], "out": out["out"] + took["out"],
                "answer": text_of(events)}
        if found := readings.read(out["answer"], texts, statements):
            return out | {"readings": found[0]}
    return out


def check(args: argparse.Namespace) -> int:
    live, groups = Live(args.gateway), {}
    for c in lines(CHECKS):
        groups.setdefault(c["group"], []).append(c)

    def one(group: list[dict]) -> list[str]:
        statements = list(dict.fromkeys(s for c in group for s in c["expect"]))
        said = ask(live, args.route, [c["text"] for c in group], statements)["readings"] or {}
        return [f"{c['text']!r} / {s!r}: {said.get(c['text'], {}).get(s)}, not {want}" for c in group
                for s, want in c["expect"].items() if said.get(c["text"], {}).get(s) != want]

    with ThreadPoolExecutor(args.jobs) as pool:
        wrong = [w for found in pool.map(one, groups.values()) for w in found]
    total = sum(len(c["expect"]) for group in groups.values() for c in group)
    print(*wrong, f"{total - len(wrong)} of {total} known readings right", sep="\n")
    return 1 if wrong else 0


def load(directory: Path) -> tuple[dict, dict[str, dict], list[dict]]:
    plan = json.loads((directory / "run.json").read_text("utf-8"))
    cases, _, pin = set_.load()
    if (plan["dataset"], plan["sha256"]) != (pin["dataset"], pin["sha256"]):
        raise InputError(f"{directory} is a run of {plan['dataset']}, this checkout has {pin['dataset']}")
    outcomes = [json.loads(p.read_text("utf-8")) for p in sorted((directory / "outcomes").glob("*.json"))]
    if not outcomes:
        raise InputError(f"{directory} has no finished case")
    return plan, {c["id"]: c for c in cases}, outcomes


def read_already(directory: Path) -> dict[tuple[str, str], dict]:
    """Per case and text the readings, of judge.jsonl."""
    return {(row["case"], t): r for row in lines(directory / "judge.jsonl") for t, r in (row["readings"] or {}).items()}


def judge(args: argparse.Namespace) -> int:
    _, cases, outcomes = load(args.run)
    done, todo = read_already(args.run), {}
    for o in outcomes:
        todo.setdefault(o["case"], set()).update(t for t in figures_.new_texts(o) if (o["case"], t) not in done)
    jobs = [(case, sorted(texts)[i:i + readings.MAX_TEXTS]) for case, texts in sorted(todo.items())
            for i in range(0, len(texts), readings.MAX_TEXTS)]
    live, lock, lost = None if args.scripted else Live(args.gateway), threading.Lock(), []

    def one(job: tuple[str, list[str]]) -> None:
        case, texts = job
        statements = figures_.statements_of(cases[case])
        said = ask(live, args.route, texts, statements) if live else {
            "readings": readings.scripted(texts, statements), "model": "scripted", "in": 0, "out": 0, "answer": ""}
        with lock, (args.run / "judge.jsonl").open("a", encoding="utf-8") as out:
            out.write(json.dumps({"case": case, "texts": texts, **said}, ensure_ascii=False) + "\n")
        if said["readings"] is None:
            lost.append(case)

    with ThreadPoolExecutor(args.jobs) as pool:
        list(pool.map(one, jobs))
    print(f"{sum(len(t) for _, t in jobs)} claims read in {len(jobs)} calls, without a reading: {lost or 'none'}")
    return 1 if lost else 0


def report(args: argparse.Namespace) -> int:
    plan, cases, outcomes = load(args.run)
    judged, by_case = lines(args.run / "judge.jsonl"), {}
    for (case, text), r in read_already(args.run).items():
        by_case.setdefault(case, {})[text] = r
    unread = [o["case"] for o in outcomes if figures_.new_texts(o) - set(by_case.get(o["case"], {}))]
    if unread:
        raise InputError(f"claims of {', '.join(sorted(set(unread)))} have no reading: run judge first")
    scored = [figures_.Scored(cases[o["case"]], o, arm, by_case.get(o["case"], {}), o["at"]) for o in outcomes
              for arm in figures_.ARMS]
    expected = {(c, e) for c in cases for e in range(1, plan["epochs"] + 1)}
    missing = sorted(expected - {(o["case"], o["epoch"]) for o in outcomes})
    said = figures_.figures(scored)
    models = report_.models_of(outcomes, judged)
    args.out.mkdir(parents=True, exist_ok=True)
    recs = report_.build_records(plan, said, models, complete=not missing, run={
        "id": args.run_id, "at": plan["at"], "class": "model-chain", "source": args.run_source, "url": args.run_url})
    registry = records.load_registry()
    if errors := [e for r in recs for e in records.validate(r, registry)]:
        raise InputError(f"records: {errors[0]}")
    rows = report_.case_rows(args.run_id, scored, models)
    judge_cost = {"calls": len(judged), "in": sum(j["in"] for j in judged), "out": sum(j["out"] for j in judged)}
    whole = {"plan": plan, "missing": [f"{c}-{e}" for c, e in missing], "models": models, "judge": judge_cost, **said}
    (args.out / "report.json").write_text(json.dumps(whole, indent=1, ensure_ascii=False) + "\n", "utf-8")
    (args.out / "report.md").write_text(report_.page(whole, scored), "utf-8")
    (args.out / "records.jsonl").write_text(records.dumps(recs), "utf-8")
    (args.out / "cases.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), "utf-8")
    print(args.out / "report.md")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="correction_score.py", description=__doc__, allow_abbrev=False,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    path = lambda text: Path(text).resolve()  # noqa: E731
    for name, do in (("check", check), ("judge", judge)):
        sub = commands.add_parser(name, allow_abbrev=False)
        sub.set_defaults(do=do)
        if do is judge:
            sub.add_argument("run", type=path, metavar="DIR")
        who = sub.add_mutually_exclusive_group(required=True)
        who.add_argument("--gateway", type=path, metavar="SOCK")
        if do is judge:
            who.add_argument("--scripted", action="store_true")
        sub.add_argument("--route", default=ROUTE)
        sub.add_argument("--jobs", type=int, default=4)
    sub = commands.add_parser("report", allow_abbrev=False)
    sub.set_defaults(do=report)
    sub.add_argument("run", type=path, metavar="DIR")
    sub.add_argument("--out", type=path, required=True, metavar="DIR")
    sub.add_argument("--run-id", required=True)
    sub.add_argument("--run-source")
    sub.add_argument("--run-url")
    args = parser.parse_args(argv)
    try:
        return args.do(args)
    except InputError as e:
        print(f"correction_score.py: {e}", file=sys.stderr)
        return 2
    except Stopped as e:
        print(f"stopped: {e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
