"""Live problems: the host's private `problems.jsonl`, its public projection and per-scenario aggregates.

`validate` checks host rows, `project` turns valid rows and `paseka-case` rows into the projection
(an opaque id keyed by the host salt, scenario, failure class, status) and the aggregates.
"""

import hashlib
import hmac
import re
from pathlib import Path

from evals import InputError, cases, registries
from evals.records import read_jsonl

KINDS = ("bug-log", "feedback")
DECISIONS = ("case-in", "new-subeval", "new-scenario", "wontfix")
STATUSES = ("no_case", "case", "case_fails", "case_passes")
REQUIRED = ("id", "scenario", "failure_class", "kind", "decision", "cases", "origin")
PUBLIC_FIELDS = ("id", "scenario", "failure_class", "status")
AGGREGATE_FIELDS = ("problems", "with_case", "occurrences", "live_cases")
FAILURE_CLASS = re.compile(r"[a-z][a-z0-9_]{0,31}")
OPAQUE_ID = re.compile(r"[0-9a-f]{16}")
MIN_SALT = 16


def scenario_ids() -> list[str]:
    return [s["id"] for s in registries.load().scenarios]


def _positive(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 1


def validate(row, scenarios: list[str]) -> list[str]:
    """The errors of one host row; fields outside REQUIRED and `occurrences` are the host's own."""
    if not isinstance(row, dict):
        return ["a problem is a JSON object"]
    missing = [f for f in REQUIRED if f not in row]
    if row.get("kind") == "feedback" and "occurrences" not in row:
        missing.append("occurrences")
    if missing:
        return [f"missing fields: {', '.join(missing)}"]
    errors = []
    pid = row["id"]
    if not isinstance(pid, str) or not registries.ID.fullmatch(pid):
        errors.append("id is a slug of lowercase letters, digits and hyphens")
    if row["scenario"] not in scenarios:
        errors.append(f"scenario {row['scenario']!r} is not in scenarios.toml")
    fc = row["failure_class"]
    if not isinstance(fc, str) or not FAILURE_CLASS.fullmatch(fc):
        errors.append("failure_class is [a-z][a-z0-9_]* of at most 32 characters")
    elif isinstance(pid, str) and pid and (pid in fc or pid.replace("-", "_") in fc):
        errors.append("failure_class equals or contains the id")
    if row["kind"] not in KINDS:
        errors.append(f"kind {row['kind']!r} is not one of {', '.join(KINDS)}")
    if "occurrences" in row and not _positive(row["occurrences"]):
        errors.append("occurrences is a positive integer")
    if row["decision"] is not None and row["decision"] not in DECISIONS:
        errors.append(f"decision {row['decision']!r} is not null or one of {', '.join(DECISIONS)}")
    ids = row["cases"]
    if not isinstance(ids, list) or not all(isinstance(c, str) and c for c in ids):
        errors.append("cases is a list of case ids")
    elif len(set(ids)) != len(ids):
        errors.append("cases repeats a case id")
    if row["origin"] != "private":
        errors.append("origin is private")
    return errors


def read(path: str, scenarios: list[str]) -> tuple[list[dict], list[str]]:
    """The valid rows of a host file and every error as `path:line: message`, a repeated id included."""
    rows, errors, seen = [], [], {}
    for line, value in read_jsonl(path):
        errs = [value] if isinstance(value, str) else validate(value, scenarios)
        if not errs and value["id"] in seen:
            errs = [f"id of line {seen[value['id']]}"]
        errors.extend(f"{path}:{line}: {e}" for e in errs)
        if not errs:
            seen[value["id"]] = line
            rows.append(value)
    return rows, errors


def read_salt(path: str) -> bytes:
    try:
        salt = Path(path).read_bytes().strip()
    except OSError as e:
        raise InputError(f"cannot read the salt file {path}: {e.strerror}") from e
    if len(salt) < MIN_SALT:
        raise InputError(f"salt file {path}: at least {MIN_SALT} bytes")
    return salt


def opaque_id(salt: bytes, pid: str) -> str:
    return hmac.new(salt, pid.encode("utf-8"), hashlib.sha256).hexdigest()[:16]


def newest_verdicts(rows: list[dict]) -> dict[str, set[str]]:
    """Per case id, the verdicts of its rows of the run of its last row; rows go oldest first."""
    last_run = {r["case"]: r["run"] for r in rows}
    out: dict[str, set[str]] = {}
    for r in rows:
        if r["run"] == last_run[r["case"]]:
            out.setdefault(r["case"], set()).add(r["verdict"])
    return out


def status(ids: list[str], newest: dict[str, set[str]]) -> str:
    """`case_fails` when a case's newest verdicts hold a fail, `case_passes` when every case has newest
    verdicts and all pass."""
    if not ids:
        return "no_case"
    verdicts = [newest.get(c, set()) for c in ids]
    if any("fail" in v for v in verdicts):
        return "case_fails"
    if all(v == {"pass"} for v in verdicts):
        return "case_passes"
    return "case"


def project(rows: list[dict], salt: bytes, case_rows: list[dict],
            scenarios: list[str]) -> tuple[list[dict], dict[str, dict]]:
    """The public projection, sorted by scenario and opaque id, and the aggregates of every scenario."""
    newest = newest_verdicts(case_rows)
    public = [{"id": opaque_id(salt, r["id"]), "scenario": r["scenario"], "failure_class": r["failure_class"],
               "status": status(r["cases"], newest)} for r in rows]
    if len({p["id"] for p in public}) != len(public):
        raise InputError("two problem ids share an opaque id; change the salt")
    public.sort(key=lambda p: (scenarios.index(p["scenario"]), p["id"]))
    aggregates = {}
    for sid in scenarios:
        mine = [r for r in rows if r["scenario"] == sid]
        aggregates[sid] = {
            "problems": len(mine),
            "with_case": sum(bool(r["cases"]) for r in mine),
            "occurrences": sum(r.get("occurrences", 1) for r in mine),
            "live_cases": len({c for r in mine for c in r["cases"]}),
        }
    return public, aggregates


def read_case_rows(paths: list[str]) -> list[dict]:
    rows = []
    for path in paths:
        valid, errors = cases.read_rows(path)
        if errors:
            raise InputError(f"{errors[0]} ({len(errors)} error(s))")
        rows += valid
    return rows


def _count(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def check_public(row, scenarios: list[str]) -> list[str]:
    """The errors of one public projection row: exactly PUBLIC_FIELDS with valid values."""
    if not isinstance(row, dict) or set(row) != set(PUBLIC_FIELDS):
        return [f"a problem projection has exactly the fields {', '.join(PUBLIC_FIELDS)}"]
    errors = []
    if not isinstance(row["id"], str) or not OPAQUE_ID.fullmatch(row["id"]):
        errors.append("id is 16 lowercase hex digits")
    if row["scenario"] not in scenarios:
        errors.append(f"scenario {row['scenario']!r} is not in scenarios.toml")
    if not isinstance(row["failure_class"], str) or not FAILURE_CLASS.fullmatch(row["failure_class"]):
        errors.append("failure_class is [a-z][a-z0-9_]* of at most 32 characters")
    if row["status"] not in STATUSES:
        errors.append(f"status {row['status']!r} is not one of {', '.join(STATUSES)}")
    return errors


def check_aggregates(obj, scenarios: list[str]) -> list[str]:
    """The errors of an aggregates file: scenario ids to exactly AGGREGATE_FIELDS, each a count."""
    if not isinstance(obj, dict):
        return ["aggregates are a JSON object of scenario ids"]
    errors = [f"{sid!r} is not a scenario of scenarios.toml" for sid in obj if sid not in scenarios]
    for sid, counts in obj.items():
        if not isinstance(counts, dict) or set(counts) != set(AGGREGATE_FIELDS) \
                or not all(_count(v) for v in counts.values()):
            errors.append(f"{sid}: exactly {', '.join(AGGREGATE_FIELDS)}, non-negative integers")
    return errors
