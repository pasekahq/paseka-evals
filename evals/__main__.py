"""Command line of the eval runner. Exit 0 done, 1 a `gate` threshold failed, 2 usage or input error."""

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from evals import REPORT_KIND, REPORT_VERSION, InputError, collect, release, thresholds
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
    _write(args.out, _json(report))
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


COMMANDS = {"profile": run_profile, "table": run_table}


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
