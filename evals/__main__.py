"""Command line of the eval runner. Exit 0 done, 1 a `gate` threshold failed, 2 usage or input error."""

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from evals import InputError, collect, thresholds
from evals.profiles import PROFILES

REPORT_KIND = "paseka-evals-profile-report"
REPORT_VERSION = 1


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
    return parser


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
    try:
        Path(args.out).write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", "utf-8")
    except OSError as e:
        raise InputError(f"cannot write {args.out}: {e.strerror}") from e
    failed = [r for r in rows if r["mode"] == "gate" and r["outcome"] == "fail"]
    for r in rows:
        label = f"[{r['label']}]" if r["label"] is not None else ""
        print(f"{r['outcome']:7} {r['mode']:6} {r['metric']}{label} {r['observed']} {r['op']} {r['value']}")
    print(f"report {args.out}: profile {profile.name}, {len(failed)} gate threshold(s) failed")
    return 1 if failed else 0


def main(argv: list[str]) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as e:
        return e.code
    try:
        return run_profile(args)
    except InputError as e:
        print(f"paseka-evals: error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
