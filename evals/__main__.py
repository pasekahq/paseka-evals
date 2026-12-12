"""Command line of the eval runner. Exit 0 done, 1 a `gate` threshold failed, 2 usage or input error."""

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from evals import REPORT_KIND, REPORT_VERSION, InputError, collect, records, release, thresholds
from evals.profiles import PROFILES


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="paseka-evals", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    profile = commands.add_parser("profile", help="collect the measurements of one profile run")
    profile.add_argument("profile", choices=list(PROFILES))
    profile.add_argument(
        "--input", action="append", default=[], metavar="LABEL=PATH",
        help="a measurement file and its dataset label; repeatable",
    )
    profile.add_argument("--thresholds", required=True, metavar="PATH")
    profile.add_argument("--out", required=True, metavar="PATH")
    profile.add_argument(
        "--records", metavar="PATH",
        help="also write the report's figures as paseka-metric v1 records (JSON Lines)",
    )
    profile.add_argument(
        "--dataset", action="append", default=[], metavar="LABEL=ORIGIN[:SHA256]",
        help="origin (public or synthetic) and sha256 of an input label's dataset; needed for --records",
    )
    profile.add_argument("--subject-release", metavar="TAG", help="the release measured, for --records")
    profile.add_argument("--subject-commit", metavar="SHA", help="the commit measured, for --records")
    profile.add_argument("--run-id", metavar="ID", help="run id of the records (default profile-<name>-<time>)")
    profile.add_argument("--run-source", metavar="TEXT", help="what ran it, e.g. a CI job, for --records")
    profile.add_argument("--run-url", metavar="URL", help="link to the run, for --records")
    profile.add_argument("--producer-commit", metavar="SHA", help="the paseka-evals commit, for --records")
    table = commands.add_parser(
        "table", help="the release metrics file and its Markdown table against the previous release",
    )
    table.add_argument("--release", required=True, metavar="TAG", help="the tag of this release")
    table.add_argument(
        "--report", action="append", default=[], metavar="PATH",
        help="a profile report of this release, at most one per profile; repeatable",
    )
    table.add_argument("--previous", metavar="PATH", help="the release metrics file of the previous release")
    table.add_argument("--out-metrics", required=True, metavar="PATH")
    table.add_argument("--out-md", required=True, metavar="PATH")
    recs = commands.add_parser("records", help="paseka-metric v1 records")
    recs_commands = recs.add_subparsers(dest="records_command", required=True)
    validate = recs_commands.add_parser("validate", help="check record files against the format and the registry")
    validate.add_argument("files", nargs="+", metavar="FILE")
    validate.add_argument("--registry", default=str(records.REGISTRY), metavar="PATH")
    judge = recs_commands.add_parser(
        "judge-eval", help="records of a judge-eval result (paseka ci/judge_eval.py --out)",
    )
    judge.add_argument("result", metavar="JUDGE_EVAL_JSON")
    judge.add_argument("--bank", required=True, metavar="PATH",
                       help="the case bank the result was scored on (ci/reconcile_eval/judge-eval.jsonl)")
    judge.add_argument("--out", required=True, metavar="PATH")
    judge.add_argument("--run-id", required=True, metavar="ID")
    judge.add_argument("--run-at", required=True, metavar="UTC", help="YYYY-MM-DDTHH:MM:SSZ")
    judge.add_argument("--run-class", default="model-stage", choices=records.CLASSES)
    judge.add_argument("--run-source", metavar="TEXT")
    judge.add_argument("--run-url", metavar="URL")
    judge.add_argument("--subject-release", metavar="TAG")
    judge.add_argument("--subject-commit", metavar="SHA")
    judge.add_argument("--subset", metavar="TEXT", help="e.g. 'first 25' for a --limit run")
    judge.add_argument("--producer-commit", metavar="SHA")
    return parser


def _write(path: str, text: str) -> None:
    try:
        Path(path).write_text(text, "utf-8")
    except OSError as e:
        raise InputError(f"cannot write {path}: {e.strerror}") from e


def _json(obj) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False) + "\n"


def run_profile(args: argparse.Namespace) -> int:
    profile = PROFILES[args.profile]
    inputs = [collect.read_input(spec) for spec in args.input]
    entries, thresholds_file = thresholds.load(args.thresholds)
    metrics = collect.build_metrics(profile, inputs)
    rows = thresholds.evaluate(entries, metrics)
    datasets = dict(records.parse_dataset(spec) for spec in args.dataset)
    for value, name in ((args.subject_commit, "--subject-commit"), (args.producer_commit, "--producer-commit")):
        if value is not None and not records.COMMIT.fullmatch(value):
            raise InputError(f"{name} {value!r} is not a commit sha")
    report = {
        "kind": REPORT_KIND,
        "version": REPORT_VERSION,
        "profile": profile.name,
        "run_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "inputs": [inp.record() for inp in inputs],
        "thresholds_file": thresholds_file,
        "metrics": metrics,
        "thresholds": rows,
    }
    recs = None
    if args.records is not None:
        run = {"id": args.run_id or f"profile-{profile.name}-{report['run_at']}", "at": report["run_at"],
               "class": "ci", "source": args.run_source or f"paseka-evals profile {profile.name}",
               "url": args.run_url}
        producer = {"name": f"paseka-evals profile {profile.name}", "commit": args.producer_commit}
        subject = {"release": args.subject_release, "commit": args.subject_commit}
        recs = records.from_report(report, datasets, run, producer, subject)
        registry = records.load_registry()
        bad = [e for r in recs for e in records.validate(r, registry)]
        if bad:
            raise InputError(f"records: {bad[0]}")
    _write(args.out, _json(report))
    if recs is not None:
        _write(args.records, records.dumps(recs))
        print(f"records {args.records}: {len(recs)}")
    failed = [r for r in rows if r["mode"] == "gate" and r["outcome"] == "fail"]
    for r in rows:
        label = f"[{r['label']}]" if r["label"] is not None else ""
        print(f"{r['outcome']:7} {r['mode']:6} {r['metric']}{label} {r['observed']} {r['op']} {r['value']}")
    print(f"report {args.out}: profile {profile.name}, {len(failed)} gate threshold(s) failed")
    return 1 if failed else 0


def run_table(args: argparse.Namespace) -> int:
    tag = release.check_tag(args.release, "--release")
    reports = [release.read_report(path) for path in args.report]
    previous = release.read_previous(args.previous) if args.previous is not None else None
    current = release.build(tag, reports, previous)
    text = release.markdown(current, previous)
    _write(args.out_metrics, _json(current))
    _write(args.out_md, text)
    carried = [n for n, e in current["profiles"].items() if e["release"] != tag]
    print(f"release metrics {args.out_metrics}: {tag}, profiles {list(current['profiles'])}, carried {carried}")
    print(f"table {args.out_md}")
    return 0


def run_validate(args: argparse.Namespace) -> int:
    registry = records.load_registry(args.registry)
    errors = records.validate_files(args.files, registry)
    for e in errors:
        print(e, file=sys.stderr)
    count = sum(len(records.read_jsonl(f)) for f in args.files)
    print(f"{count} record(s) in {len(args.files)} file(s), {len(errors)} error(s)")
    return 2 if errors else 0


def run_judge_eval(args: argparse.Namespace) -> int:
    _, result = collect.read_json(args.result, "judge-eval")
    try:
        bank = hashlib.sha256(Path(args.bank).read_bytes()).hexdigest()
    except OSError as e:
        raise InputError(f"cannot read {args.bank}: {e.strerror}") from e
    if not isinstance(result, dict) or result.get("error"):
        raise InputError(f"{args.result}: not a finished judge-eval result")
    # a replayed run measures the mechanics, not the model (ADR-0125 section 7.4)
    status = "harness-only" if args.run_class == "replay" else "measured"
    run = {"id": args.run_id, "at": args.run_at, "class": args.run_class,
           "source": args.run_source or "paseka judge-eval", "url": args.run_url}
    producer = {"name": "paseka-evals records judge-eval", "commit": args.producer_commit}
    subject = {"release": args.subject_release, "commit": args.subject_commit}
    recs = records.from_judge_eval(result, bank, run, producer, subject, args.subset, status)
    registry = records.load_registry()
    bad = [e for r in recs for e in records.validate(r, registry)]
    if bad:
        raise InputError(f"records: {bad[0]}")
    _write(args.out, records.dumps(recs))
    print(f"records {args.out}: {len(recs)}")
    return 0


def run_records(args: argparse.Namespace) -> int:
    if args.records_command == "judge-eval":
        return run_judge_eval(args)
    return run_validate(args)


COMMANDS = {"profile": run_profile, "table": run_table, "records": run_records}


def main(argv: list[str]) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as e:
        return e.code
    try:
        return COMMANDS[args.command](args)
    except InputError as e:
        print(f"paseka-evals: error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
