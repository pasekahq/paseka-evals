"""Shared fixtures of the eval runner tests: synthetic inputs, reports and release files, calls of the commands."""

import contextlib
import io
import json
import os
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from evals.__main__ import main  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "evals-fixtures"
THRESHOLDS = ROOT / "thresholds.toml"
WRAPPER = ROOT / "paseka-evals"


def run_main(argv: list[str], env: dict | None = None) -> tuple[int, str, str]:
    """Runs the command line in-process with `env` added to the environment: (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.dict(os.environ, env or {}), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


def fixture(name: str) -> str:
    """Path of a hand-written fixture under tests/evals-fixtures."""
    return str(FIXTURES / name)


def fixture_json(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text("utf-8"))


def write_text(directory: Path, name: str, text: str) -> str:
    path = directory / name
    path.write_text(text, "utf-8")
    return str(path)


def write_json(directory: Path, name: str, obj) -> str:
    return write_text(directory, name, json.dumps(obj))


def write_thresholds(directory: Path, entries: list[dict]) -> str:
    """A thresholds file of `[[threshold]]` tables, one per entry dict."""
    lines = []
    for entry in entries:
        lines.append("[[threshold]]")
        lines.extend(f"{k} = {json.dumps(v)}" for k, v in entry.items())
        lines.append("")
    return write_text(directory, "thresholds.toml", "\n".join(lines))


def run_profile(directory: Path, profile: str, inputs: list[str], thresholds: str = str(THRESHOLDS)):
    """Runs `profile` through `main`: (exit code, report or None, stderr)."""
    out = directory / "report.json"
    argv = ["profile", profile, "--thresholds", thresholds, "--out", str(out)]
    for spec in inputs:
        argv += ["--input", spec]
    stderr = io.StringIO()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
        code = main(argv)
    report = json.loads(out.read_text("utf-8")) if out.exists() else None
    return code, report, stderr.getvalue()


GROUP_IDS = [
    "e2e_errors", "retrieval", "preload", "gardener",
    "false_premise", "zero_violations", "speed", "tokens",
]


def profile_report(profile: str, run_at: str, values: dict) -> dict:
    """A synthetic profile report: `values` maps groups to their `value`, the other groups are null."""
    return {
        "kind": "paseka-evals-profile-report",
        "version": 1,
        "profile": profile,
        "run_at": run_at,
        "inputs": [],
        "thresholds_file": {"path": "thresholds.toml", "sha256": "0" * 64},
        "metrics": {
            g: {"value": values[g], "reason": None} if g in values else {"value": None, "reason": "synthetic"}
            for g in GROUP_IDS
        },
        "thresholds": [],
    }


def release_metrics(release: str, entries: dict) -> dict:
    """A synthetic release metrics file; `entries` maps a profile to (the release it ran for, its report)."""
    return {
        "kind": "paseka-evals-release-metrics",
        "version": 1,
        "release": release,
        "profiles": {
            name: {"release": ran_for, "run_at": report["run_at"], "report": report}
            for name, (ran_for, report) in entries.items()
        },
    }


def run_table(directory: Path, release: str, reports: list[dict], previous=None):
    """Runs `table` through `main`; `previous` is a dict or a path.

    Returns (exit code, release metrics or None, Markdown or None, stderr).
    """
    out_metrics = directory / "release-metrics.json"
    out_md = directory / "release-table.md"
    argv = ["table", "--release", release, "--out-metrics", str(out_metrics), "--out-md", str(out_md)]
    for i, report in enumerate(reports):
        argv += ["--report", write_json(directory, f"report-{i}.json", report)]
    if previous is not None:
        path = previous if isinstance(previous, str) else write_json(directory, "previous.json", previous)
        argv += ["--previous", path]
    stderr = io.StringIO()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
        code = main(argv)
    metrics = json.loads(out_metrics.read_text("utf-8")) if out_metrics.exists() else None
    md = out_md.read_text("utf-8") if out_md.exists() else None
    return code, metrics, md, stderr.getvalue()


def table_rows(md: str) -> tuple[str, list[str], dict]:
    """The heading line, the column names and `(group, figure, dataset, profile) -> (before, after, change)`."""
    lines = md.splitlines()
    cells = [[c.strip() for c in line.strip("|").split("|")] for line in lines if line.startswith("|")]
    header, rows = cells[0], cells[2:]
    return lines[0], header, {tuple(r[:4]): tuple(r[4:]) for r in rows}
