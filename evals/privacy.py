"""`privacy check`: what the committed tree may carry of private data.

Files under `results/problems/` are problem projections (`.jsonl`) and aggregates (`.json`) only.
Elsewhere, a committed `.jsonl` line, `.json` object or object of a `.json` top-level list of
top-level `origin` private is refused, and a `.jsonl` `paseka-metric` record of `dataset.origin`
private carries only the whitelist of `private_metric`.
"""

import json
import re
import subprocess
from pathlib import Path

from evals import InputError, problems, records
from evals.records import read_jsonl

PROBLEMS_DIR = "results/problems/"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}")
PRODUCER = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._/-]{0,79}")
MODEL_KEY = re.compile(r"[a-z][a-z0-9_]{0,31}")
EMPTY = {"slice": {}, "setting": {}, "subject": {"release": None, "commit": None}}


def tracked(root: Path) -> list[str]:
    try:
        out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError) as e:
        raise InputError(f"cannot list the committed files of {root}: {e}") from e
    return sorted(p for p in out.decode("utf-8").split("\0") if p)


def private_metric(rec: dict, registry: records.Registry) -> list[str]:
    """The errors of a `paseka-metric` record of private origin: its format and the whitelist.

    Whitelisted: the v1.1 fields with `dataset.subset`, `slice`, `setting`, `subject`, `snapshot` (or
    `input_snapshot` and `output_snapshot`), `run.source` and `run.url` empty, and the free strings as short names.
    """
    errors = records.validate(rec, registry)
    if errors:
        return errors
    for field, empty in EMPTY.items():
        if rec[field] != empty:
            errors.append(f"{field} of a private record is {json.dumps(empty)}")
    for field in (records.SNAPSHOT,) + records.SNAPSHOT_PAIR:
        if rec.get(field) is not None:
            errors.append(f"{field} of a private record is null")
    if rec["dataset"]["subset"] is not None:
        errors.append("dataset.subset of a private record is null")
    for field in ("source", "url"):
        if rec["run"][field] is not None:
            errors.append(f"run.{field} of a private record is null")
    names = {"dataset.id": rec["dataset"]["id"], "run.id": rec["run"]["id"],
             "scorer.id": rec["scorer"]["id"], "scorer.version": rec["scorer"]["version"]}
    names.update((f"models.{k}", v) for k, v in rec["models"].items())
    errors += [f"{k} of a private record is a name of at most 64 letters, digits and ._:-"
               for k, v in names.items() if not NAME.fullmatch(v)]
    errors += [f"models key {k!r} of a private record is [a-z][a-z0-9_]*" for k in rec["models"]
               if not MODEL_KEY.fullmatch(k)]
    if not PRODUCER.fullmatch(rec["producer"]["name"]):
        errors.append("producer.name of a private record is at most 80 letters, digits, spaces and ._/-")
    return errors


def _line_errors(value, registry: records.Registry) -> list[str]:
    if not isinstance(value, dict):
        return []
    if value.get("origin") == "private":
        return ["a record of origin private is committed; only its public projection may be"]
    ds = value.get("dataset")
    if value.get("kind") == records.KIND and isinstance(ds, dict) and ds.get("origin") == "private":
        return private_metric(value, registry)
    return []


def _json_errors(root: Path, path: str) -> list[str]:
    """A top-level object, or an object of a top-level list, of origin private; other files pass."""
    try:
        obj = json.loads((root / path).read_text("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return []
    except OSError as e:
        raise InputError(f"cannot read {path}: {e.strerror}") from e
    if isinstance(obj, dict):
        items = [("", obj)]
    elif isinstance(obj, list):
        items = [(f"item {i}: ", v) for i, v in enumerate(obj, 1)]
    else:
        items = []
    return [f"{path}:1: {where}a record of origin private is committed; only its public projection may be"
            for where, v in items if isinstance(v, dict) and v.get("origin") == "private"]


def _problems_file(root: Path, path: str, scenarios: list[str]) -> list[str]:
    if path.endswith(".jsonl"):
        return [f"{path}:{line}: {e}" for line, value in read_jsonl(str(root / path))
                for e in ([value] if isinstance(value, str) else problems.check_public(value, scenarios))]
    if path.endswith(".json"):
        try:
            obj = json.loads((root / path).read_text("utf-8"))
        except (OSError, ValueError) as e:
            return [f"{path}:1: not JSON: {e}"]
        return [f"{path}:1: {e}" for e in problems.check_aggregates(obj, scenarios)]
    return [f"{path}:1: {PROBLEMS_DIR} holds only projections (.jsonl) and aggregates (.json)"]


def check(root: Path) -> tuple[int, list[str]]:
    """The number of committed files read and every error as `path:line: message`."""
    registry = records.load_registry()
    scenarios = problems.scenario_ids()
    errors, read = [], 0
    for path in tracked(root):
        if path.startswith(PROBLEMS_DIR):
            read += 1
            errors += _problems_file(root, path, scenarios)
        elif path.endswith(".jsonl"):
            read += 1
            for line, value in read_jsonl(str(root / path)):
                errors += [f"{path}:{line}: {e}" for e in _line_errors(value, registry)]
        elif path.endswith(".json"):
            read += 1
            errors += _json_errors(root, path)
    return read, errors
