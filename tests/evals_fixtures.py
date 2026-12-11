"""Shared fixtures of the eval runner tests: synthetic input files and a call of the command."""

import contextlib
import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from evals.__main__ import main  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "evals-fixtures"
THRESHOLDS = ROOT / "thresholds.toml"
WRAPPER = ROOT / "paseka-evals"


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
