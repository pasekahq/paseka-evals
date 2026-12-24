"""`paseka-metric` v1 and v1.1 records (paseka ADR-0180 section 6): one JSON Lines record per figure.

The registry `metrics.toml` names every metric and `evals.toml` every eval and sub-eval; `validate`
checks a record against both and the format. `record` builds a v1 record with the fields in the
format's order, `from_report` turns a profile report into records. Standard library only.
"""

import json
import math
import re
import tomllib
from pathlib import Path

from evals import InputError

KIND = "paseka-metric"
VERSION = 1
V11 = 1.1
ROOT = Path(__file__).resolve().parent.parent
REGISTRY = ROOT / "metrics.toml"
EVALS = ROOT / "evals.toml"

UNITS = ("share", "count", "ms", "tokens", "usd", "pp")
DIRECTIONS = ("higher", "lower", "zero")
STAGES = ("sources", "archive", "night", "search", "answer", "judge", "turn", "plugin", "release")
ORIGINS = ("public", "synthetic")
V11_ORIGINS = ORIGINS + ("private",)
CLASSES = ("ci", "replay", "model-stage", "model-chain", "full")
STATUSES = ("measured", "harness-only", "uncalibrated")
V11_STATUSES = STATUSES + ("partial",)
FIELDS = ("kind", "version", "metric", "value", "unit", "n", "dataset", "slice", "setting", "stage",
          "subject", "models", "snapshot", "run", "producer", "status")
V11_FIELDS = FIELDS + ("eval", "subeval", "n_total", "epochs", "scorer")
SCORER_FIELDS = ("id", "version")
DATASET_FIELDS = ("id", "sha256", "subset", "origin")
RUN_FIELDS = ("id", "at", "class", "source", "url")
METRIC_ID = re.compile(r"[a-z][a-z0-9_]*\.[a-z0-9_]+(@<k>)?")
SHA256 = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{7,40}")
UTC = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
# The snapshots of a record. `snapshot`, the one field of the format's first records, named the stage snapshot a
# model-stage run read and, for any other run, the snapshot the figure is measured on; such records stay valid and
# are read so (`snapshots`). A record may carry the pair instead: `input_snapshot`, the stage snapshot the run read
# (null for a run from the sources), and `output_snapshot`, the stage snapshot the figure is measured on (the run's
# own output stage, or a stage of its input set it carries).
SNAPSHOT = "snapshot"
SNAPSHOT_PAIR = ("input_snapshot", "output_snapshot")
# a stage snapshot's name begins with its kind: bench-<kind>-<identity>-<inputs sha256 prefix>-s<schema>
# (memorybench/snapshots.py), the kinds of S0 to S5
STAGE_KINDS = ("bench-sources", "bench-archive", "bench-garden", "bench-search", "bench-answers", "bench-verdicts")
STAGE_NAME = re.compile(r"(bench-[a-z]+)-.+")
# a model-stage run from here on names the stage snapshot it read in `input_snapshot` (the pair); older records are
# kept as written
SNAPSHOT_REQUIRED_FROM = "2026-12-21T00:00:00Z"


class Registry:
    """The metrics of `metrics.toml` by id, `<k>` ids matching any positive integer, and the eval ids
    and sub-eval owners (sub-eval id -> eval id) of `evals.toml`."""

    def __init__(self, metrics: dict[str, dict], evals: frozenset[str], owners: dict[str, str]):
        self.metrics = metrics
        self.evals = evals
        self.owners = owners
        self._patterns = [
            (re.compile(re.escape(mid).replace(re.escape("<k>"), "[1-9][0-9]*")), m)
            for mid, m in metrics.items()
        ]

    def get(self, metric: str) -> dict | None:
        for pattern, m in self._patterns:
            if pattern.fullmatch(metric):
                return m
        return None


def read_toml(path: str | Path) -> dict:
    try:
        return tomllib.loads(Path(path).read_text("utf-8"))
    except OSError as e:
        raise InputError(f"cannot read registry {path}: {e.strerror}") from e
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise InputError(f"registry {path} is not TOML: {e}") from e


def _owners(path: str | Path) -> tuple[frozenset[str], dict[str, str]]:
    """Eval ids and sub-eval owners of `evals.toml`; `registries.load` checks the rest of the file."""
    evals, owners = set(), {}
    tables = read_toml(path).get("eval")
    if not isinstance(tables, list):
        raise InputError(f"registry {path}: no [[eval]] tables")
    for i, e in enumerate(tables, 1):
        subevals = e.get("subeval", []) if isinstance(e, dict) else []
        if not isinstance(e, dict) or not isinstance(e.get("id"), str) or not isinstance(subevals, list) \
                or not all(isinstance(u, dict) and isinstance(u.get("id"), str) for u in subevals):
            raise InputError(f"registry {path}: eval {i} or one of its sub-evals has no string id")
        evals.add(e["id"])
        owners.update((u["id"], e["id"]) for u in subevals)
    return frozenset(evals), owners


def load_registry(path: str | Path = REGISTRY, evals_path: str | Path = EVALS) -> Registry:
    data = read_toml(path)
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
    return Registry(metrics, *_owners(evals_path))


def is_number(v) -> bool:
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


def opt_str(v) -> bool:
    return v is None or (isinstance(v, str) and v != "")


def is_int(v, least: int) -> bool:
    """An int, not a bool, of at least `least`."""
    return isinstance(v, int) and not isinstance(v, bool) and v >= least


def fields_of(rec: dict, v11: bool) -> tuple[str, ...]:
    """The fields a record of its version carries: `snapshot`, or the pair in its place when it has no `snapshot`
    but one of the pair."""
    fields = V11_FIELDS if v11 else FIELDS
    if SNAPSHOT not in rec and any(f in rec for f in SNAPSHOT_PAIR):
        i = fields.index(SNAPSHOT)
        fields = fields[:i] + SNAPSHOT_PAIR + fields[i + 1:]
    return fields


def stage_of(name: str | None) -> int | None:
    """The stage index 0-5 of a stage snapshot's name, None for None or a name of no stage kind."""
    m = STAGE_NAME.fullmatch(name) if isinstance(name, str) else None
    return STAGE_KINDS.index(m.group(1)) if m and m.group(1) in STAGE_KINDS else None


def snapshots(rec: dict) -> tuple[str | None, str | None]:
    """(input, output) snapshot of a valid record: the pair as written, or what a record with the one `snapshot`
    field meant by it: the input of a model-stage run, the output of any other."""
    if SNAPSHOT not in rec:
        return rec.get("input_snapshot"), rec.get("output_snapshot")
    if rec["run"]["class"] == "model-stage":
        return rec[SNAPSHOT], None
    return None, rec[SNAPSHOT]


def _validate_snapshots(rec: dict, errors: list[str]) -> None:
    if SNAPSHOT in rec:
        if not opt_str(rec[SNAPSHOT]):
            errors.append("snapshot is null or a non-empty string")
        return
    inp, out = rec["input_snapshot"], rec["output_snapshot"]
    if not opt_str(inp) or not opt_str(out):
        errors.append("input_snapshot and output_snapshot are null or non-empty strings")
        return
    si, so = stage_of(inp), stage_of(out)
    if si is not None and so is not None and so < si:
        errors.append(f"output_snapshot {out} is a stage before input_snapshot {inp}")


def validate(rec, registry: Registry) -> list[str]:
    """The errors of one record; empty when it is a valid `paseka-metric` v1 or v1.1 record.

    A record is v1.1 when its `version` is the number 1.1, and then carries the fields of V11_FIELDS. Either
    version carries `snapshot` or, in its place, `input_snapshot` and `output_snapshot` (SNAPSHOT_PAIR).
    """
    if not isinstance(rec, dict):
        return ["a record is a JSON object"]
    errors = []
    v11 = rec.get("version") == V11
    fields = fields_of(rec, v11)
    missing = [f for f in fields if f not in rec]
    extra = sorted(set(rec) - set(fields))
    if missing:
        errors.append(f"missing fields: {', '.join(missing)}")
    if extra:
        errors.append(f"unknown fields: {', '.join(extra)}")
    if missing:
        return errors
    if rec["kind"] != KIND or rec["version"] not in (VERSION, V11):
        errors.append(f"kind/version is not {KIND} {VERSION} or {V11}")
    if v11:
        _validate_v11(rec, registry, errors)
    m = registry.get(rec["metric"]) if isinstance(rec["metric"], str) else None
    if m is None:
        errors.append(f"metric {rec['metric']!r} is not in the registry")
    value = rec["value"]
    if not is_number(value):
        errors.append("value is not a finite number")
    if rec["unit"] not in UNITS:
        errors.append(f"unit {rec['unit']!r} is not one of {', '.join(UNITS)}")
    elif m is not None and rec["unit"] != m["unit"]:
        errors.append(f"unit {rec['unit']} differs from the registry's {m['unit']}")
    if is_number(value):
        if rec["unit"] == "share" and not 0 <= value <= 1:
            errors.append("a share is between 0 and 1")
        if rec["unit"] in ("count", "ms", "tokens", "usd") and value < 0:
            errors.append(f"a value in {rec['unit']} is not negative")
        if rec["unit"] == "count" and value != int(value):
            errors.append("a count is a whole number")
    n = rec["n"]
    if n is not None and not is_int(n, 0):
        errors.append("n is null or a non-negative integer")
    ds = rec["dataset"]
    if not isinstance(ds, dict) or set(ds) != set(DATASET_FIELDS):
        errors.append(f"dataset needs exactly {', '.join(DATASET_FIELDS)}")
    else:
        if not isinstance(ds["id"], str) or not ds["id"]:
            errors.append("dataset.id is a non-empty string")
        if ds["sha256"] is not None and (not isinstance(ds["sha256"], str) or not SHA256.fullmatch(ds["sha256"])):
            errors.append("dataset.sha256 is null or 64 lowercase hex digits")
        if not opt_str(ds["subset"]):
            errors.append("dataset.subset is null or a non-empty string")
        if v11 and ds["origin"] not in V11_ORIGINS:
            errors.append(f"dataset.origin {ds['origin']!r} is not one of {', '.join(V11_ORIGINS)}")
        elif not v11 and ds["origin"] not in ORIGINS:
            errors.append(f"dataset.origin {ds['origin']!r} is not public or synthetic: no private dataset in v1")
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
        if not opt_str(subj["release"]):
            errors.append("subject.release is null or a non-empty string")
        if subj["commit"] is not None and (not isinstance(subj["commit"], str) or not COMMIT.fullmatch(subj["commit"])):
            errors.append("subject.commit is null or 7 to 40 lowercase hex digits")
    models = rec["models"]
    if not isinstance(models, dict) or not all(isinstance(k, str) and isinstance(v, str) and v for k, v in models.items()):
        errors.append("models maps a stage to a model id")
    _validate_snapshots(rec, errors)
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
        if not opt_str(run["source"]) or not opt_str(run["url"]):
            errors.append("run.source and run.url are null or non-empty strings")
        if run["class"] == "model-stage" and isinstance(run["at"], str) and run["at"] >= SNAPSHOT_REQUIRED_FROM:
            if SNAPSHOT in rec:
                errors.append(f"snapshot: a model-stage run from {SNAPSHOT_REQUIRED_FROM} on names the stage "
                              "snapshot it read in input_snapshot, and its own in output_snapshot")
            elif rec.get("input_snapshot") is None:
                errors.append(f"input_snapshot is null: a model-stage run from {SNAPSHOT_REQUIRED_FROM} on names "
                              "the stage snapshot it read")
    prod = rec["producer"]
    if not isinstance(prod, dict) or set(prod) != {"name", "commit"} or not isinstance(prod.get("name"), str) \
            or not prod["name"] or not (prod["commit"] is None or (isinstance(prod["commit"], str) and COMMIT.fullmatch(prod["commit"]))):
        errors.append("producer needs a name and a commit (null or hex)")
    statuses = V11_STATUSES if v11 else STATUSES
    if rec["status"] not in statuses:
        errors.append(f"status {rec['status']!r} is not one of {', '.join(statuses)}")
    return errors


def _validate_v11(rec: dict, registry: Registry, errors: list[str]) -> None:
    ev, sub = rec["eval"], rec["subeval"]
    if not isinstance(ev, str) or ev not in registry.evals:
        errors.append(f"eval {ev!r} is not in evals.toml")
    if not isinstance(sub, str) or sub not in registry.owners:
        errors.append(f"subeval {sub!r} is not in evals.toml")
    elif registry.owners[sub] != ev:
        errors.append(f"subeval {sub} belongs to eval {registry.owners[sub]}, not {ev}")
    n_total = rec["n_total"]
    if n_total is not None and not is_int(n_total, 0):
        errors.append("n_total is null or a non-negative integer")
    elif n_total is not None and is_int(rec["n"], 0) and n_total < rec["n"]:
        errors.append(f"n_total {n_total} is below n {rec['n']}")
    if not is_int(rec["epochs"], 1):
        errors.append("epochs is an integer of at least 1")
    scorer = rec["scorer"]
    if not isinstance(scorer, dict) or set(scorer) != set(SCORER_FIELDS) \
            or not all(isinstance(v, str) and v for v in scorer.values()):
        errors.append(f"scorer needs exactly {', '.join(SCORER_FIELDS)}, non-empty strings")


def record(metric: str, value, *, unit: str, n: int | None, dataset: dict, stage: str,
           run: dict, producer: dict, slice_: dict | None = None, setting: dict | None = None,
           subject: dict | None = None, models: dict | None = None, input_snapshot: str | None = None,
           output_snapshot: str | None = None, status: str = "measured") -> dict:
    """One record, fields in the format's order, with the snapshot pair."""
    return {
        "kind": KIND, "version": VERSION, "metric": metric, "value": value, "unit": unit, "n": n,
        "dataset": {k: dataset.get(k) for k in DATASET_FIELDS},
        "slice": slice_ or {}, "setting": setting or {}, "stage": stage,
        "subject": subject or {"release": None, "commit": None}, "models": models or {},
        "input_snapshot": input_snapshot, "output_snapshot": output_snapshot,
        "run": {k: run.get(k) for k in RUN_FIELDS},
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
    # the judge reads a case bank and no stage snapshot: the bank's sha256 names the run's input
    bank = f"reconcile-eval-{bank_sha256[:12]}"
    out = []

    def add(metric, value, unit, n, slice_=None):
        out.append(record(metric, value, unit=unit, n=n, dataset=dataset, stage="night", run=run,
                          producer=producer, subject=subject, slice_=slice_, setting=setting,
                          models=models, status=status, input_snapshot=bank))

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
                              setting=setting, models=models, status=cost_status, input_snapshot=bank))
    return out
