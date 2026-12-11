"""Reads the input files of a profile run and turns them into the metric groups of the report."""

import hashlib
import json
import re
import statistics
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from evals import InputError
from evals.profiles import GROUPS, KIND_COUNT, Profile

LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
NUMBER = (int, float)


@dataclass(frozen=True)
class Input:
    label: str
    path: str
    kind: str
    sha256: str
    data: dict

    def record(self) -> dict:
        return {"label": self.label, "kind": self.kind, "path": self.path, "sha256": self.sha256}


@dataclass(frozen=True)
class GardenRun:
    """One backend of one garden-eval report: the served one, hybrid when present."""

    k: int
    mode: str
    embedder: str | None
    n: int
    recall: float
    mrr: float
    p50: float
    p95: float
    categories: dict


def _reject_constant(name):
    raise ValueError(f"non-finite number {name}")


def read_json(path: str, where: str) -> tuple[bytes, object]:
    """The bytes of the file at `path` and their JSON value; NaN and Infinity are refused."""
    try:
        raw = Path(path).read_bytes()
    except OSError as e:
        raise InputError(f"{where}: cannot read {path}: {e.strerror}") from e
    try:
        return raw, json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError) as e:
        raise InputError(f"{where}: {path} is not JSON: {e}") from e


def read_input(spec: str) -> Input:
    """Parses `<label>=<path>`, reads the file and detects its kind."""
    label, sep, path = spec.partition("=")
    if not sep or not path or not LABEL.fullmatch(label):
        raise InputError(f"--input {spec!r}: expected <label>=<path>, label of [A-Za-z0-9._-]")
    raw, data = read_json(path, f"input {label}")
    return Input(label, path, _kind_of(label, data), hashlib.sha256(raw).hexdigest(), data)


def _kind_of(label: str, data) -> str:
    if not isinstance(data, dict):
        raise InputError(f"input {label}: expected a JSON object")
    if "kind" in data:
        if data["kind"] == "turn-context-tokens":
            return "turn-context-tokens"
        raise InputError(f"input {label}: unknown kind {data['kind']!r}")
    if "k" in data and "lexical" in data:
        return "garden-eval"
    raise InputError(f"input {label}: unknown kind (neither a garden-eval report nor a \"kind\" field)")


def get_field(obj, key: str, types: tuple, where: str):
    """`obj[key]` of one of `types`, never a bool or a negative number; errors name `where`."""
    if not isinstance(obj, dict) or key not in obj:
        raise InputError(f"{where}: missing {key!r}")
    value = obj[key]
    if isinstance(value, bool) or not isinstance(value, types):
        names = " or ".join(t.__name__ for t in types)
        raise InputError(f"{where}.{key}: expected {names}, got {json.dumps(value)}")
    if isinstance(value, (int, float)) and value < 0:
        raise InputError(f"{where}.{key}: negative {value}")
    return value


def _garden_run(inp: Input) -> GardenRun:
    where = f"input {inp.label}"
    data = inp.data
    k = get_field(data, "k", (int,), where)
    if k < 1:
        raise InputError(f"{where}.k: expected at least 1, got {k}")
    if "hybrid" not in data:
        raise InputError(f"{where}: missing 'hybrid'")
    mode = "lexical" if data["hybrid"] is None else "hybrid"
    if "embedder" not in data or not isinstance(data["embedder"], (str, type(None))):
        raise InputError(f"{where}.embedder: expected a string or null")
    backend = get_field(data, mode, (dict,), where)
    where = f"{where}.{mode}"
    recall_key = f"recall@{k}"
    n = get_field(backend, "n", (int,), where)
    if n == 0:
        raise InputError(f"{where}.n: no scored rows")
    latency = get_field(backend, "latency_ms", (dict,), where)
    categories = {}
    for cat, row in get_field(backend, "per_category", (dict,), where).items():
        cw = f"{where}.per_category.{cat}"
        categories[cat] = (
            get_field(row, "n", (int,), cw),
            get_field(row, recall_key, NUMBER, cw),
            get_field(row, "mrr", NUMBER, cw),
        )
    return GardenRun(
        k=k,
        mode=mode,
        embedder=data["embedder"],
        n=n,
        recall=get_field(backend, recall_key, NUMBER, where),
        mrr=get_field(backend, "mrr", NUMBER, where),
        p50=get_field(latency, "p50", NUMBER, f"{where}.latency_ms"),
        p95=get_field(latency, "p95", NUMBER, f"{where}.latency_ms"),
        categories=categories,
    )


def _garden_dataset(label: str, runs: list[GardenRun]) -> dict:
    """One dataset label from its reports, one per k; n, mrr and latency come from the smallest k."""
    runs = sorted(runs, key=lambda r: r.k)
    ks = [r.k for r in runs]
    if len(set(ks)) != len(ks):
        raise InputError(f"dataset {label}: two garden-eval reports with the same k in {ks}")
    first = runs[0]
    for run in runs[1:]:
        same = (run.mode, run.embedder, run.n, set(run.categories))
        if same != (first.mode, first.embedder, first.n, set(first.categories)):
            raise InputError(
                f"dataset {label}: reports k={first.k} and k={run.k} disagree on mode, "
                "embedder, rows or categories"
            )
    categories = {}
    for cat, (n, _, mrr) in first.categories.items():
        row = {"n": n}
        row.update({f"recall@{r.k}": r.categories[cat][1] for r in runs})
        row["mrr"] = mrr
        categories[cat] = row
    dataset = {"mode": first.mode, "embedder": first.embedder, "n": first.n}
    dataset.update({f"recall@{r.k}": r.recall for r in runs})
    dataset["mrr"] = first.mrr
    dataset["per_category"] = categories
    return dataset


def _garden_groups(inputs: list[Input]) -> dict:
    runs = defaultdict(list)
    for inp in inputs:
        runs[inp.label].append(_garden_run(inp))
    retrieval = {}
    speed = {}
    for label in sorted(runs):
        retrieval[label] = _garden_dataset(label, runs[label])
        first = min(runs[label], key=lambda r: r.k)
        speed[label] = {"search_p50_ms": first.p50, "search_p95_ms": first.p95}
    return {
        "retrieval": {"value": {"datasets": retrieval}, "reason": None},
        "speed": {
            "value": {"datasets": speed, "turn_ms": None},
            "reason": "turn_ms: garden-eval measures search only",
        },
    }


def _token_groups(inputs: list[Input]) -> dict:
    (inp,) = inputs
    where = f"input {inp.label}"
    version = get_field(inp.data, "version", (int,), where)
    if version != 1:
        raise InputError(f"{where}.version: unsupported {version}")
    estimator = get_field(inp.data, "estimator", (str,), where)
    if not estimator:
        raise InputError(f"{where}.estimator: empty")
    rows = get_field(inp.data, "inputs", (list,), where)
    if not rows:
        raise InputError(f"{where}.inputs: empty")
    by_input = {}
    for i, row in enumerate(rows):
        rw = f"{where}.inputs[{i}]"
        input_id = get_field(row, "id", (str,), rw)
        if not input_id or input_id in by_input:
            raise InputError(f"{rw}.id: empty or repeated {input_id!r}")
        parts = get_field(row, "parts", (dict,), rw)
        by_input[input_id] = {
            "tokens": get_field(row, "tokens", (int,), rw),
            "parts": {p: get_field(parts, p, (int,), f"{rw}.parts") for p in parts},
        }
    turns = [r["tokens"] for r in by_input.values()]
    return {
        "tokens": {
            "value": {
                "estimator": estimator,
                "turns": len(turns),
                "per_turn_median": statistics.median(turns),
                "per_turn_max": max(turns),
                "by_input": by_input,
                # A turn-context count is taken without calling a model, so the run spends nothing.
                "run_cost_usd": 0,
            },
            "reason": None,
        }
    }


KIND_PARSERS = {
    "garden-eval": _garden_groups,
    "turn-context-tokens": _token_groups,
}


def build_metrics(profile: Profile, inputs: list[Input]) -> dict:
    """The 8 groups in report order, each `{"value", "reason"}`; refuses unexpected or missing kinds."""
    by_kind = defaultdict(list)
    for inp in inputs:
        if inp.kind not in profile.kinds:
            raise InputError(f"profile {profile.name} does not take input kind {inp.kind} ({inp.label})")
        by_kind[inp.kind].append(inp)
    filled = {}
    for kind in profile.kinds:
        low, high = KIND_COUNT[kind]
        count = len(by_kind[kind])
        if count < low or (high is not None and count > high):
            bound = f"{low}" if low == high else f"at least {low}" if high is None else f"{low}-{high}"
            raise InputError(f"profile {profile.name} takes {bound} input(s) of kind {kind}, got {count}")
        filled.update(KIND_PARSERS[kind](by_kind[kind]))
    return {
        g: filled[g] if g in filled else {"value": None, "reason": profile.null_reason}
        for g in GROUPS
    }
