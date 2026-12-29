"""The thresholds file: `[[threshold]]` entries checked against the metric groups of a report."""

import hashlib
import operator
import tomllib
from dataclasses import dataclass
from pathlib import Path

from evals import InputError
from evals.profiles import FIGURES, PROFILES, figure_allowed

OPS = {">=": operator.ge, "<=": operator.le, "==": operator.eq, ">": operator.gt, "<": operator.lt}
MODES = ("report", "gate")
REQUIRED = ("metric", "op", "value", "mode")
OPTIONAL = ("label", "profile")


@dataclass(frozen=True)
class Threshold:
    group: str
    figure: str
    label: str | None
    op: str
    value: int | float
    mode: str
    profile: str | None = None  # the one profile the entry is for, None for every profile

    def observe(self, metrics: dict):
        """The observed figure, or None when the report holds no data for it."""
        value = metrics[self.group]["value"]
        if value is None:
            return None
        if self.label is not None:
            value = value["datasets"].get(self.label)
            if value is None:
                return None
        return value.get(self.figure)


def _entry(i: int, entry) -> Threshold:
    where = f"thresholds [[threshold]] #{i + 1}"
    if not isinstance(entry, dict):
        raise InputError(f"{where}: expected a table")
    unknown = set(entry) - set(REQUIRED) - set(OPTIONAL)
    missing = [k for k in REQUIRED if k not in entry]
    if unknown or missing:
        raise InputError(f"{where}: unknown keys {sorted(unknown)}, missing keys {missing}")
    metric, op, value, mode = (entry[k] for k in REQUIRED)
    label = entry["label"] if "label" in entry else None
    group, dot, figure = str(metric).partition(".")
    if not isinstance(metric, str) or not dot or group not in FIGURES:
        raise InputError(f"{where}: metric {metric!r} is not <group>.<figure> of a known group")
    if label is not None and (not isinstance(label, str) or not label):
        raise InputError(f"{where}: label must be a non-empty string")
    if not figure_allowed(group, figure, label is not None):
        scope = "per dataset label" if label is not None else "without a dataset label"
        raise InputError(f"{where}: {metric} is not a figure {scope}")
    profile = entry.get("profile")
    if profile is not None and (not isinstance(profile, str) or profile not in PROFILES):
        raise InputError(f"{where}: profile {profile!r} is not one of {list(PROFILES)}")
    if op not in OPS:
        raise InputError(f"{where}: op {op!r} is not one of {list(OPS)}")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InputError(f"{where}: value must be a number")
    if mode not in MODES:
        raise InputError(f"{where}: mode {mode!r} is not one of {list(MODES)}")
    return Threshold(group, figure, label, op, value, mode, profile)


def load(path: str) -> tuple[list[Threshold], dict]:
    """The entries of the thresholds file and its `{"path", "sha256"}` record."""
    try:
        raw = Path(path).read_bytes()
    except OSError as e:
        raise InputError(f"thresholds: cannot read {path}: {e.strerror}") from e
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise InputError(f"thresholds: {path} is not TOML: {e}") from e
    if set(data) != {"threshold"} or not isinstance(data["threshold"], list):
        raise InputError(f"thresholds: {path} must hold only [[threshold]] entries")
    entries = [_entry(i, e) for i, e in enumerate(data["threshold"])]
    return entries, {"path": path, "sha256": hashlib.sha256(raw).hexdigest()}


def evaluate(entries: list[Threshold], metrics: dict, profile: str) -> tuple[list[dict], list[str]]:
    """(one row per entry for `profile` with the observed figure and `pass`, `fail` or `no data`, warnings). An entry
    with a label that finds no figure in a filled group checks nothing: a warning, and a `gate` entry fails."""
    rows, warnings = [], []
    for t in entries:
        if t.profile not in (None, profile):
            continue
        observed = t.observe(metrics)
        group = metrics[t.group]["value"]
        unmatched = t.label is not None and group is not None and observed is None
        if unmatched:
            warnings.append(f"thresholds: {t.group}.{t.figure}[{t.label}] checks nothing: the report has no such "
                            f"figure, its datasets are {', '.join(sorted(group['datasets']))}")
        if unmatched and t.mode == "gate":
            outcome = "fail"
        elif observed is None:
            outcome = "no data"
        else:
            outcome = "pass" if OPS[t.op](observed, t.value) else "fail"
        rows.append({
            "metric": f"{t.group}.{t.figure}",
            "label": t.label,
            "op": t.op,
            "value": t.value,
            "mode": t.mode,
            "observed": observed,
            "outcome": outcome,
        })
    return rows, warnings
