"""Command line of the eval runner. Exit 0 done, 1 a `gate` threshold failed or the weekly ceiling is reached,
2 usage or input error."""

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from evals import (REPORT_KIND, REPORT_VERSION, InputError, cases, collect, live_cases, plan, privacy, problems,
                   records, registries, release, site, site_host, thresholds, usage, workflows)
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
    case = commands.add_parser("cases", help="paseka-case v1 rows, one per case and epoch of a run")
    case_commands = case.add_subparsers(dest="cases_command", required=True)
    build = case_commands.add_parser(
        "build", help="the rows of a MemoryBench snapshot set's S4 answers and S5 verdicts",
    )
    source = build.add_mutually_exclusive_group(required=True)
    source.add_argument("--pin", metavar="FILE", help="pin file of a published set, downloaded and checked")
    source.add_argument("--index", metavar="INDEX_JSON", help="index.json of a local set")
    build.add_argument("--assets", metavar="DIR", help="the assets of --index (default its directory)")
    build.add_argument("--base-url", metavar="URL",
                       help="release download host of --pin, default GitHub")
    build.add_argument("--attribution", required=True, metavar="PATH",
                       help="the run's attribution file (results/attribution/<set>.jsonl)")
    build.add_argument("--subeval", required=True, metavar="ID")
    build.add_argument("--out", required=True, metavar="PATH")
    score = case_commands.add_parser(
        "score-list-frame", help="the rows of an extraction run over the list-frame set, by the list-frame rule",
    )
    score.add_argument("facts", metavar="FACTS_JSON", help="an object of case id to its extracted fact strings")
    score.add_argument("--set", default=str(live_cases.LIST_FRAME), metavar="PATH")
    score.add_argument("--run", required=True, metavar="ID")
    score.add_argument("--out", required=True, metavar="PATH")
    case_validate = case_commands.add_parser("validate", help="check row files against the closed format")
    case_validate.add_argument("files", nargs="+", metavar="FILE")
    case_diff = case_commands.add_parser(
        "diff", help="JSON of two row files paired by (subeval, case, epoch): counters, and `changed`, the pairs whose "
                     "verdicts differ",
    )
    case_diff.add_argument("a", metavar="ROWS_A")
    case_diff.add_argument("b", metavar="ROWS_B")
    reg = commands.add_parser("registry", help="the scenario and eval registries")
    reg_commands = reg.add_subparsers(dest="registry_command", required=True)
    check = reg_commands.add_parser(
        "check", help="check scenarios.toml and evals.toml against each other and metrics.toml, "
                      "and count the records of each sub-eval",
    )
    check.add_argument("--scenarios", default=str(registries.SCENARIOS), metavar="PATH")
    check.add_argument("--evals", default=str(records.EVALS), metavar="PATH")
    check.add_argument("--metrics", default=str(records.REGISTRY), metavar="PATH")
    check.add_argument(
        "--records", action="append", metavar="FILE",
        help="a record file to map to sub-evals; repeatable (default results/metrics/*.jsonl)",
    )
    check.add_argument("--live-cases", default=str(live_cases.DIR), metavar="DIR",
                       help="the synthetic case sets of the live problems")
    prob = commands.add_parser("problems", help="the host's live problems and their public projection")
    prob_commands = prob.add_subparsers(dest="problems_command", required=True)
    prob_validate = prob_commands.add_parser("validate", help="check host problems.jsonl files")
    prob_validate.add_argument("files", nargs="+", metavar="FILE")
    proj = prob_commands.add_parser(
        "project", help="the public projection and the per-scenario aggregates of a host problems.jsonl",
    )
    proj.add_argument("problems", metavar="PROBLEMS_JSONL")
    proj.add_argument("--salt-file", required=True, metavar="PATH", help="the host's secret key of the opaque ids")
    proj.add_argument("--public", required=True, metavar="OUT_JSONL")
    proj.add_argument("--aggregates", required=True, metavar="OUT_JSON")
    proj.add_argument(
        "--cases", action="append", default=[], metavar="ROWS_JSONL",
        help="paseka-case rows giving the cases' verdicts, oldest first; repeatable",
    )
    priv = commands.add_parser("privacy", help="private data in the committed tree")
    priv_commands = priv.add_subparsers(dest="privacy_command", required=True)
    priv_check = priv_commands.add_parser(
        "check", help="problem projections and aggregates, private records of the committed files",
    )
    priv_check.add_argument("--root", default=str(records.ROOT), metavar="DIR", help="a git checkout")
    pln = commands.add_parser(
        "plan", help="the Markdown cost table of a manual expensive-evals run of runner sub-evals",
    )
    pln.add_argument("--subeval", action="append", default=[], required=True, metavar="ID",
                     help="a sub-eval to run; repeatable, in run order")
    pln.add_argument("--commands", metavar="PATH",
                     help="also write one '<sub-eval><TAB><command>' line per sub-eval")
    pln.add_argument("--scenarios", default=str(registries.SCENARIOS), metavar="PATH")
    pln.add_argument("--evals", default=str(records.EVALS), metavar="PATH")
    ceiling = commands.add_parser(
        "ceiling", help="exit 1 when the Claude subscription's seven-day utilisation is at or above the ceiling; "
                        "the OAuth token is read from CLAUDE_CODE_OAUTH_TOKEN",
    )
    ceiling.add_argument("--max", required=True, type=float, metavar="PERCENT",
                         help="the ceiling, a percentage of the weekly limit above 0 and at most 100")
    wf = commands.add_parser("workflows", help="the trigger policy of the GitHub workflows")
    wf_commands = wf.add_subparsers(dest="workflows_command", required=True)
    wf_check = wf_commands.add_parser(
        "check", help=f"a workflow reaching environment {workflows.ENVIRONMENT} or {workflows.TOKEN} "
                      f"starts only on workflow_dispatch",
    )
    wf_check.add_argument("--root", default=str(records.ROOT), metavar="DIR", help="a checkout")
    st = commands.add_parser("site", help="runs started from the site's button (paseka-site /evals/)")
    st_commands = st.add_subparsers(dest="site_command", required=True)
    st_route = st_commands.add_parser(
        "route", help="the launch of one site request as KEY=VALUE lines (for GITHUB_OUTPUT); exit 2 when the "
                      "sub-eval does not start from the site",
    )
    st_route.add_argument("--subeval", required=True, metavar="ID")
    st_route.add_argument("--request", required=True, metavar="ID")
    st_route.add_argument("--input", default="", metavar="JSON",
                          help='the request\'s input {"kind": "snapshot", "pin_line": ..., "stage": ..., "name": ...}; '
                               'empty or null for the default')
    st_route.add_argument("--check-published", action="store_true",
                          help="download the input set's index.json and check the pin and the stage against it")
    st_route.add_argument("--scenarios", default=str(registries.SCENARIOS), metavar="PATH")
    st_route.add_argument("--evals", default=str(records.EVALS), metavar="PATH")
    st_snap = st_commands.add_parser(
        "snapshot-route", help="the tag, set and source assets of a snapshot build from a site run (KEY=VALUE lines)")
    st_snap.add_argument("--request", required=True, metavar="ID", help="the build's id")
    st_snap.add_argument("--source", required=True, metavar="ID", help="the request of the site run that kept the stage")
    st_snap.add_argument("--subeval", required=True, metavar="ID")
    st_snap.add_argument("--scenarios", default=str(registries.SCENARIOS), metavar="PATH")
    st_snap.add_argument("--evals", default=str(records.EVALS), metavar="PATH")
    st_poll = st_commands.add_parser(
        "poll", help="on the host: turn open site-run issues of host sub-evals into Hive cards, follow the cards, "
                     "and rebuild the site when a site run published records after its last deploy",
    )
    st_poll.add_argument("--repo", default="pasekahq/paseka-evals", metavar="OWNER/REPO")
    st_poll.add_argument("--site-repo", default="vladmesh/paseka-site", metavar="OWNER/REPO")
    st_poll.add_argument("--hive", default="paseka-hive", metavar="CMD", help="the Hive's command line")
    st_poll.add_argument("--dry-run", action="store_true", help="print the actions, change nothing")
    st_poll.add_argument("--scenarios", default=str(registries.SCENARIOS), metavar="PATH")
    st_poll.add_argument("--evals", default=str(records.EVALS), metavar="PATH")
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
    rows, warnings = thresholds.evaluate(entries, metrics, profile.name)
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
    for w in warnings:
        print(f"paseka-evals: warning: {w}", file=sys.stderr)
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


def _write_rows(path: str, rows: list[dict]) -> int:
    _write(path, records.dumps(rows))
    verdicts = {v: sum(r["verdict"] == v for r in rows) for v in cases.VERDICTS}
    print(f"rows {path}: {len(rows)} of {rows[0]['run'] if rows else 'no run'}, "
          + ", ".join(f"{v} {n}" for v, n in verdicts.items()))
    return 0


def run_cases_build(args: argparse.Namespace) -> int:
    if args.assets is not None and args.index is None:
        raise InputError("--assets goes with --index")
    rows = cases.build(pin=args.pin, index=args.index, assets=args.assets, base_url=args.base_url,
                       attribution=args.attribution, subeval=args.subeval)
    return _write_rows(args.out, rows)


def run_cases_score_list_frame(args: argparse.Namespace) -> int:
    rows = live_cases.score_list_frame(args.set, args.facts, args.run, registries.load().scenarios)
    return _write_rows(args.out, rows)


def run_cases_validate(args: argparse.Namespace) -> int:
    count, errors = 0, []
    for path in args.files:
        rows, errs = cases.read_rows(path)
        count += len(rows)
        errors += errs
    for e in errors:
        print(e, file=sys.stderr)
    print(f"{count} valid row(s) in {len(args.files)} file(s), {len(errors)} error(s)")
    return 2 if errors else 0


def run_cases_diff(args: argparse.Namespace) -> int:
    sides = []
    for path in (args.a, args.b):
        rows, errors = cases.read_rows(path)
        if errors:
            raise InputError(f"{errors[0]} ({len(errors)} error(s))")
        sides.append(rows)
    print(_json(cases.diff(*sides)), end="")
    return 0


def run_cases(args: argparse.Namespace) -> int:
    return {"build": run_cases_build, "score-list-frame": run_cases_score_list_frame, "validate": run_cases_validate,
            "diff": run_cases_diff}[args.cases_command](args)


def run_registry(args: argparse.Namespace) -> int:
    metrics = records.load_registry(args.metrics, args.evals)
    regs = registries.load(args.scenarios, args.evals, metrics)
    groups = {s["group"] for s in regs.scenarios}
    subevals = sum(len(e.get("subeval", [])) for e in regs.evals)
    print(f"{len(regs.scenarios)} scenario(s) in {len(groups)} group(s), {len(regs.evals)} eval(s), "
          f"{subevals} sub-eval(s), {len(regs.mappings)} mapping(s)")
    for path, scenario, count in live_cases.check(args.live_cases, regs.scenarios):
        print(f"{os.path.relpath(path)}: {scenario}, {count} case(s)")
    files = args.records or [os.path.relpath(p) for p in sorted(registries.RECORDS.glob("*.jsonl"))]
    errors = []
    for path in files:
        counts, errs = registries.map_records(path, regs, metrics)
        errors += errs
        named = sorted((k, v) for k, v in counts.items() if k != "none")
        print(f"{path}: " + ", ".join(f"{k} {v}" for k, v in named + [("none", counts["none"])]))
    for e in errors:
        print(e, file=sys.stderr)
    return 2 if errors else 0


def run_problems_validate(args: argparse.Namespace) -> int:
    scenarios = problems.scenario_ids()
    count, errors = 0, []
    for path in args.files:
        rows, errs = problems.read(path, scenarios)
        count += len(rows)
        errors += errs
    for e in errors:
        print(e, file=sys.stderr)
    print(f"{count} valid problem(s) in {len(args.files)} file(s), {len(errors)} error(s)")
    return 2 if errors else 0


def run_problems_project(args: argparse.Namespace) -> int:
    salt = problems.read_salt(args.salt_file)
    scenarios = problems.scenario_ids()
    rows, errors = problems.read(args.problems, scenarios)
    if errors:
        raise InputError(f"{errors[0]} ({len(errors)} error(s))")
    public, aggregates = problems.project(rows, salt, problems.read_case_rows(args.cases), scenarios)
    _write(args.public, records.dumps(public))
    _write(args.aggregates, _json(aggregates))
    print(f"projection {args.public}: {len(public)} problem(s); aggregates {args.aggregates}: "
          f"{len(aggregates)} scenario(s)")
    return 0


def run_problems(args: argparse.Namespace) -> int:
    return {"validate": run_problems_validate, "project": run_problems_project}[args.problems_command](args)


def run_privacy(args: argparse.Namespace) -> int:
    read, errors = privacy.check(Path(args.root))
    for e in errors:
        print(e, file=sys.stderr)
    print(f"{read} committed file(s) read, {len(errors)} error(s)")
    return 2 if errors else 0


def run_plan(args: argparse.Namespace) -> int:
    regs = registries.load(args.scenarios, args.evals, records.load_registry(evals_path=args.evals))
    subevals = plan.select(regs, args.subeval)
    if args.commands is not None:
        _write(args.commands, plan.commands(subevals))
    print(plan.markdown(subevals), end="")
    return 0


def run_ceiling(args: argparse.Namespace) -> int:
    if not 0 < args.max <= 100:
        raise InputError(f"--max {args.max:g} is not above 0 and at most 100")
    token = os.environ.get(workflows.TOKEN)
    if not token:
        raise InputError(f"{workflows.TOKEN} is not set; the weekly usage cannot be read")
    used = usage.seven_day(token)
    if used >= args.max:
        print(f"paseka-evals: weekly usage {used:g}% is at or above the ceiling {args.max:g}%; "
              f"no model step runs", file=sys.stderr)
        return 1
    print(f"weekly usage {used:g}%, below the ceiling {args.max:g}%")
    return 0


def run_workflows(args: argparse.Namespace) -> int:
    read, count, errors = workflows.check(Path(args.root))
    for e in errors:
        print(e, file=sys.stderr)
    print(f"{read} workflow(s) read, {count} reach environment {workflows.ENVIRONMENT} or {workflows.TOKEN}, "
          f"{len(errors)} error(s)")
    return 2 if errors else 0


def run_site(args: argparse.Namespace) -> int:
    regs = registries.load(args.scenarios, args.evals, records.load_registry(evals_path=args.evals))
    if args.site_command in ("route", "snapshot-route"):
        if args.site_command == "route":
            out = site.route(regs, args.subeval, args.request, site.parse_input(args.input),
                             published=args.check_published)
        else:
            out = site.snapshot_route(regs, args.request, args.source, args.subeval)
        for k, v in out.items():
            print(f"{k}={v}")
        return 0
    actions, errors = site_host.poll(regs, site_host.Gh(), site_host.Hive(args.hive), args.repo, args.site_repo,
                                     dry_run=args.dry_run)
    for line in actions:
        print(line)
    for e in errors:
        print(f"paseka-evals: error: {e}", file=sys.stderr)
    return 2 if errors else 0


COMMANDS = {"profile": run_profile, "table": run_table, "records": run_records, "cases": run_cases,
            "registry": run_registry, "problems": run_problems, "privacy": run_privacy, "plan": run_plan,
            "ceiling": run_ceiling, "workflows": run_workflows, "site": run_site}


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
