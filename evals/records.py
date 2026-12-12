"""`paseka-metric` v1 records (paseka ADR-0180 section 6): one JSON Lines record per figure.

The registry `metrics.toml` names every metric; `validate` checks a record against it and the
format. `record` builds one with the fields in the format's order, `from_report` turns a profile
report into records. Standard library only.
"""

import json
import math
import re
import tomllib
from pathlib import Path

from evals import InputError

KIND = "paseka-metric"
VERSION = 1
REGISTRY = Path(__file__).resolve().parent.parent / "metrics.toml"

UNITS = ("share", "count", "ms", "tokens", "usd", "pp")
DIRECTIONS = ("higher", "lower", "zero")
STAGES = ("sources", "archive", "night", "search", "answer", "judge", "turn", "plugin", "release")
ORIGINS = ("public", "synthetic")
CLASSES = ("ci", "replay", "model-stage", "model-chain", "full")
STATUSES = ("measured", "harness-only", "uncalibrated")
FIELDS = ("kind", "version", "metric", "value", "unit", "n", "dataset", "slice", "setting", "stage",
          "subject", "models", "snapshot", "run", "producer", "status")
DATASET_FIELDS = ("id", "sha256", "subset", "origin")
RUN_FIELDS = ("id", "at", "class", "source", "url")
METRIC_ID = re.compile(r"[a-z][a-z0-9_]*\.[a-z0-9_]+(@<k>)?")
SHA256 = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{7,40}")
UTC = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


class Registry:
    """The metrics of `metrics.toml` by id; `<k>` ids match any positive integer."""

    def __init__(self, metrics: dict[str, dict]):
        self.metrics = metrics
        self._patterns = [
            (re.compile(re.escape(mid).replace(re.escape("<k>"), "[1-9][0-9]*")), m)
            for mid, m in metrics.items()
        ]

    def get(self, metric: str) -> dict | None:
        for pattern, m in self._patterns:
            if pattern.fullmatch(metric):
                return m
        return None


def load_registry(path: str | Path = REGISTRY) -> Registry:
    try:
        data = tomllib.loads(Path(path).read_text("utf-8"))
    except OSError as e:
        raise InputError(f"cannot read registry {path}: {e.strerror}") from e
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise InputError(f"registry {path} is not TOML: {e}") from e
    if set(data) != {"metric"} or not isinstance(data["metric"], list):
        raise InputError(f"registry {path}: only [[metric]] tables are allowed")
    metrics = {}
    for i, m in enumerate(data["metric"], 1):
        where = f"registry {path}: metric {i}"
        keys = ("id", "title", "unit", "direction", "stage", "site_check")
        if not isinstance(m, dict) or set(m) != set(keys):
            raise InputError(f"{where}: needs exactly the keys {', '.join(keys)}")
        if not all(isinstance(m[k], str) for k in keys):
            raise InputError(f"{where}: every key is a string")
        if not METRIC_ID.fullmatch(m["id"]):
            raise InputError(f"{where}: id {m['id']!r} is not <group>.<figure>")
        if m["id"] in metrics:
            raise InputError(f"{where}: duplicate id {m['id']}")
        if not m["title"]:
            raise InputError(f"{where}: empty title")
        if m["unit"] not in UNITS:
            raise InputError(f"{where}: unit {m['unit']!r} is not one of {', '.join(UNITS)}")
        if m["direction"] not in DIRECTIONS:
            raise InputError(f"{where}: direction {m['direction']!r} is not one of {', '.join(DIRECTIONS)}")
        if m["stage"] != "*" and m["stage"] not in STAGES:
            raise InputError(f"{where}: stage {m['stage']!r} is not one of {', '.join(STAGES)} or *")
        metrics[m["id"]] = m
    return Registry(metrics)


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _scalars(obj, name: str, errors: list[str]) -> None:
    if not isinstance(obj, dict):
        errors.append(f"{name} is not an object")
        return
    for k, v in obj.items():
        if not isinstance(v, (str, int, float, bool)) and v is not None:
            errors.append(f"{name}.{k} is not a string, number, boolean or null")
        elif isinstance(v, float) and not math.isfinite(v):
            errors.append(f"{name}.{k} is not finite")


def _opt_str(v) -> bool:
    return v is None or (isinstance(v, str) and v != "")


def validate(rec, registry: Registry) -> list[str]:
    """The errors of one record; empty when it is a valid `paseka-metric` v1 record."""
    if not isinstance(rec, dict):
        return ["a record is a JSON object"]
    errors = []
    missing = [f for f in FIELDS if f not in rec]
    extra = sorted(set(rec) - set(FIELDS))
    if missing:
        errors.append(f"missing fields: {', '.join(missing)}")
    if extra:
        errors.append(f"unknown fields: {', '.join(extra)}")
    if missing:
        return errors
    if rec["kind"] != KIND or rec["version"] != VERSION:
        errors.append(f"kind/version is not {KIND} {VERSION}")
    m = registry.get(rec["metric"]) if isinstance(rec["metric"], str) else None
    if m is None:
        errors.append(f"metric {rec['metric']!r} is not in the registry")
    value = rec["value"]
    if not _is_number(value):
        errors.append("value is not a finite number")
    if rec["unit"] not in UNITS:
        errors.append(f"unit {rec['unit']!r} is not one of {', '.join(UNITS)}")
    elif m is not None and rec["unit"] != m["unit"]:
        errors.append(f"unit {rec['unit']} differs from the registry's {m['unit']}")
    if _is_number(value):
        if rec["unit"] == "share" and not 0 <= value <= 1:
            errors.append("a share is between 0 and 1")
        if rec["unit"] in ("count", "ms", "tokens", "usd") and value < 0:
            errors.append(f"a value in {rec['unit']} is not negative")
        if rec["unit"] == "count" and value != int(value):
            errors.append("a count is a whole number")
    n = rec["n"]
    if n is not None and (not isinstance(n, int) or isinstance(n, bool) or n < 0):
        errors.append("n is null or a non-negative integer")
    ds = rec["dataset"]
    if not isinstance(ds, dict) or set(ds) != set(DATASET_FIELDS):
        errors.append(f"dataset needs exactly {', '.join(DATASET_FIELDS)}")
    else:
        if not isinstance(ds["id"], str) or not ds["id"]:
            errors.append("dataset.id is a non-empty string")
        if ds["sha256"] is not None and (not isinstance(ds["sha256"], str) or not SHA256.fullmatch(ds["sha256"])):
            errors.append("dataset.sha256 is null or 64 lowercase hex digits")
        if not _opt_str(ds["subset"]):
            errors.append("dataset.subset is null or a non-empty string")
        if ds["origin"] not in ORIGINS:
            errors.append(f"dataset.origin {ds['origin']!r} is not public or synthetic: no private dataset")
    _scalars(rec["slice"], "slice", errors)
    _scalars(rec["setting"], "setting", errors)
    stage = rec["stage"]
    if stage not in STAGES:
        errors.append(f"stage {stage!r} is not one of {', '.join(STAGES)}")
    elif m is not None and m["stage"] != "*" and stage != m["stage"]:
        errors.append(f"stage {stage} differs from the registry's {m['stage']}")
    if m is not None and m["stage"] == "*" and isinstance(rec["slice"], dict) \
            and rec["slice"].get("stage") not in STAGES:
        errors.append(f"{rec['metric']} needs slice.stage naming the stage")
    subj = rec["subject"]
    if not isinstance(subj, dict) or set(subj) != {"release", "commit"}:
        errors.append("subject needs exactly release, commit")
    else:
        if not _opt_str(subj["release"]):
            errors.append("subject.release is null or a non-empty string")
        if subj["commit"] is not None and (not isinstance(subj["commit"], str) or not COMMIT.fullmatch(subj["commit"])):
            errors.append("subject.commit is null or 7 to 40 lowercase hex digits")
    models = rec["models"]
    if not isinstance(models, dict) or not all(isinstance(k, str) and isinstance(v, str) and v for k, v in models.items()):
        errors.append("models maps a stage to a model id")
    if not _opt_str(rec["snapshot"]):
        errors.append("snapshot is null or a non-empty string")
    run = rec["run"]
    if not isinstance(run, dict) or set(run) != set(RUN_FIELDS):
        errors.append(f"run needs exactly {', '.join(RUN_FIELDS)}")
    else:
        if not isinstance(run["id"], str) or not run["id"]:
            errors.append("run.id is a non-empty string")
        if not isinstance(run["at"], str) or not UTC.fullmatch(run["at"]):
            errors.append("run.at is UTC YYYY-MM-DDTHH:MM:SSZ")
        if run["class"] not in CLASSES:
            errors.append(f"run.class {run['class']!r} is not one of {', '.join(CLASSES)}")
        if not _opt_str(run["source"]) or not _opt_str(run["url"]):
            errors.append("run.source and run.url are null or non-empty strings")
    prod = rec["producer"]
    if not isinstance(prod, dict) or set(prod) != {"name", "commit"} or not isinstance(prod.get("name"), str) \
            or not prod["name"] or not (prod["commit"] is None or (isinstance(prod["commit"], str) and COMMIT.fullmatch(prod["commit"]))):
        errors.append("producer needs a name and a commit (null or hex)")
    if rec["status"] not in STATUSES:
        errors.append(f"status {rec['status']!r} is not one of {', '.join(STATUSES)}")
    return errors


def record(metric: str, value, *, unit: str, n: int | None, dataset: dict, stage: str,
           run: dict, producer: dict, slice_: dict | None = None, setting: dict | None = None,
           subject: dict | None = None, models: dict | None = None, snapshot: str | None = None,
           status: str = "measured") -> dict:
    """One record, fields in the format's order."""
    return {
        "kind": KIND, "version": VERSION, "metric": metric, "value": value, "unit": unit, "n": n,
        "dataset": {k: dataset.get(k) for k in DATASET_FIELDS},
        "slice": slice_ or {}, "setting": setting or {}, "stage": stage,
        "subject": subject or {"release": None, "commit": None}, "models": models or {},
        "snapshot": snapshot, "run": {k: run.get(k) for k in RUN_FIELDS},
        "producer": producer, "status": status,
    }


def comparison_key(rec: dict) -> str:
    """Records with the same key are comparable (ADR-0180 section 6)."""
    ds = rec["dataset"]
    return json.dumps([rec["metric"], ds["id"], ds["sha256"], ds["subset"], rec["slice"], rec["setting"]],
                      sort_keys=True, separators=(",", ":"))


def dumps(records: list[dict]) -> str:
    return "".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in records)


def read_jsonl(path: str) -> list[tuple[int, object]]:
    """(line number, JSON value or the parse error as a string) of every non-empty line."""
    try:
        text = Path(path).read_text("utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise InputError(f"cannot read {path}: {e}") from e
    out = []
    for i, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            out.append((i, json.loads(line, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))))
        except ValueError as e:
            out.append((i, f"not JSON: {e}"))
    return out


def validate_files(paths: list[str], registry: Registry) -> list[str]:
    """Every error of the given files as `path:line: message`; also duplicate records."""
    errors = []
    for path in paths:
        seen = {}
        for line, value in read_jsonl(path):
            if isinstance(value, str):
                errors.append(f"{path}:{line}: {value}")
                continue
            errs = validate(value, registry)
            errors.extend(f"{path}:{line}: {e}" for e in errs)
            if not errs:
                key = (comparison_key(value), value["run"]["id"], value["stage"])
                if key in seen:
                    errors.append(f"{path}:{line}: same metric, key and run as line {seen[key]}")
                seen.setdefault(key, line)
    return errors


# --- profile report -> records ---

def from_report(report: dict, datasets: dict[str, dict], run: dict, producer: dict,
                subject: dict | None = None) -> list[dict]:
    """The records of a profile report's filled groups.

    `datasets` maps an input label to {"id", "sha256", "subset", "origin"}; a label without an
    entry is an error, so no record goes out without its origin.
    """
    out = []

    def ds(label: str) -> dict:
        if label not in datasets:
            raise InputError(f"--dataset {label}=<origin>[:<sha256>] is missing: no record without an origin")
        return datasets[label]

    def add(metric, value, unit, n, label, stage, slice_=None, setting=None):
        out.append(record(metric, value, unit=unit, n=n, dataset=ds(label), stage=stage, run=run,
                          producer=producer, subject=subject, slice_=slice_, setting=setting))

    metrics = report["metrics"]
    retrieval = metrics["retrieval"]["value"]
    for label, d in sorted(((retrieval or {}).get("datasets") or {}).items()):
        setting = {"mode": d["mode"], "embedder": d["embedder"]}
        rows = [({}, d)] + [({"category": c}, row) for c, row in sorted(d.get("per_category", {}).items())]
        for slice_, row in rows:
            for key, v in row.items():
                if key.startswith("recall@") and v is not None:
                    add(f"retrieval.{key}", v, "share", row["n"], label, "search", slice_, setting)
            if row.get("mrr") is not None:
                add("retrieval.mrr", row["mrr"], "share", row["n"], label, "search", slice_, setting)
    speed = metrics["speed"]["value"]
    for label, d in sorted(((speed or {}).get("datasets") or {}).items()):
        n = ((retrieval or {}).get("datasets") or {}).get(label, {}).get("n")
        for key in ("search_p50_ms", "search_p95_ms"):
            if d.get(key) is not None:
                add(f"speed.{key}", d[key], "ms", n, label, "search", setting={"measured": "garden-eval"})
    tokens = metrics["tokens"]["value"]
    if tokens:
        labels = [i["label"] for i in report["inputs"] if i["kind"] == "turn-context-tokens"]
        label = labels[0] if labels else None
        if label is not None:
            setting = {"estimator": tokens["estimator"]}
            for key in ("per_turn_median", "per_turn_max"):
                if tokens.get(key) is not None:
                    add(f"tokens.{key}", tokens[key], "tokens", tokens["turns"], label, "turn", setting=setting)
            if tokens.get("run_cost_usd") is not None:
                add("tokens.run_cost_usd", tokens["run_cost_usd"], "usd", None, label, "turn",
                    slice_={"stage": "turn"}, setting={"profile": report["profile"]})
    return out


def parse_dataset(spec: str) -> tuple[str, dict]:
    """`LABEL=ORIGIN[:SHA256]` of `profile --dataset`."""
    label, sep, rest = spec.partition("=")
    origin, _, sha = rest.partition(":")
    if not sep or not label or origin not in ORIGINS or (sha and not SHA256.fullmatch(sha)):
        raise InputError(f"--dataset {spec!r}: expected LABEL=public|synthetic[:<sha256>]")
    return label, {"id": label, "sha256": sha or None, "subset": None, "origin": origin}


# --- judge-eval output -> records ---

def from_judge_eval(result: dict, bank_sha256: str, run: dict, producer: dict, subject: dict | None = None,
                    subset: str | None = None, status: str = "measured") -> list[dict]:
    """The records of one `ci/judge_eval.py --out` result of paseka (ADR-0096's bank of synthetic
    cases): the judge's accuracy, overall and per gold relation, its silent corruptions and the
    run's tokens and cost."""
    try:
        scores, usage = result["scores"], result["usage"]
        acc = scores["accuracy"]
    except (KeyError, TypeError) as e:
        raise InputError(f"judge-eval result: missing {e}") from e
    dataset = {"id": "reconcile-eval", "sha256": bank_sha256, "subset": subset, "origin": "synthetic"}
    judge = str(result.get("judge") or "")
    model = usage.get("model") or (judge.split()[0] if judge else None)
    prompt = judge.split()[-1] if len(judge.split()) > 1 else None
    setting = {"prompt": prompt} if prompt else {}
    models = {"night_judge": model} if model else {}
    out = []

    def add(metric, value, unit, n, slice_=None):
        out.append(record(metric, value, unit=unit, n=n, dataset=dataset, stage="night", run=run,
                          producer=producer, subject=subject, slice_=slice_, setting=setting,
                          models=models, status=status))

    if acc.get("all") is not None:
        add("gardener.judge_accuracy", acc["all"], "share", acc.get("scored"))
    for rel, (right, total) in sorted((acc.get("counts") or {}).items()):
        if total:
            add("gardener.judge_accuracy", right / total, "share", total, {"relation": rel})
    pairs = scores.get("silent_damage_pairs")
    if isinstance(pairs, list) and len(pairs) == 2:
        add("gardener.silent_corruptions", pairs[0], "count", pairs[1])
    cost_status = status if status != "uncalibrated" else "measured"
    for key, metric, unit in (("tokens_in", "cost.tokens_in", "tokens"), ("tokens_out", "cost.tokens_out", "tokens"),
                              ("cost_usd", "cost.usd_api_equiv", "usd")):
        if usage.get(key) is not None:
            out.append(record(metric, usage[key], unit=unit, n=usage.get("calls"), dataset=dataset, stage="night",
                              run=run, producer=producer, subject=subject, slice_={"stage": "night", "part": "judge"},
                              setting=setting, models=models, status=cost_status))
    return out
