"""The scenario and eval registries `scenarios.toml` and `evals.toml`.

`load` reads both against `metrics.toml` and raises `InputError` naming the table of the first
violation: closed key sets, the enums, source forms, ids that name nothing, duplicate ids.
"""

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from evals import InputError, records

ROOT = Path(__file__).resolve().parent.parent
SCENARIOS = ROOT / "scenarios.toml"
EVALS = ROOT / "evals.toml"

GROUPS = ("memory", "garden", "import", "answer", "plugins", "proactive", "channel", "install", "hive", "ops",
          "security")
KINDS = ("capability", "regression")
CADENCES = ("pr", "release", "weekly", "once", "manual")
VISIBILITIES = ("public", "private")
MODELS = ("none", "replay", "live")
PLACEMENTS = ("runner", "bitlaunch")

SCENARIO_KEYS = ("id", "group", "title", "kind", "primary", "adr_ids", "sources")
EVAL_KEYS = ("id", "scenarios", "cadence", "visibility")
EVAL_OPTIONAL = ("subeval",)
SUBEVAL_KEYS = ("id", "stage", "input", "metrics", "model", "scorer", "epochs", "placement")
SUBEVAL_OPTIONAL = ("cost_estimate",)
SCORER_KEYS = ("id", "version")

ID = re.compile(r"[a-z0-9][a-z0-9-]*")
SUBEVAL_ID = re.compile(r"[a-z0-9][a-z0-9-]*\.[a-z0-9][a-z0-9-]*")
ADR_ID = re.compile(r"[a-z][a-z0-9]*(\.[a-z0-9][a-z0-9-]*)+")
SOURCE = re.compile(r"paseka#[1-9][0-9]*|adr:[0-9]+|fb:[a-z][a-z0-9_]*")


@dataclass
class Registries:
    scenarios: list[dict]
    evals: list[dict]


def _read(path: Path, table: str) -> list:
    try:
        data = tomllib.loads(Path(path).read_text("utf-8"))
    except OSError as e:
        raise InputError(f"cannot read registry {path}: {e.strerror}") from e
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise InputError(f"registry {path} is not TOML: {e}") from e
    if set(data) != {table} or not isinstance(data[table], list):
        raise InputError(f"registry {path}: only [[{table}]] tables are allowed")
    return data[table]


def _keys(t, where: str, required: tuple, optional: tuple = ()) -> None:
    if not isinstance(t, dict):
        raise InputError(f"{where}: not a table")
    missing = [k for k in required if k not in t]
    unknown = sorted(set(t) - set(required) - set(optional))
    if missing:
        raise InputError(f"{where}: missing keys {', '.join(missing)}")
    if unknown:
        raise InputError(f"{where}: unknown keys {', '.join(unknown)}")


def _text(t: dict, key: str, where: str, empty: bool = False) -> str:
    v = t[key]
    if not isinstance(v, str) or (not empty and not v):
        raise InputError(f"{where}: {key} is a {'' if empty else 'non-empty '}string")
    return v


def _enum(t: dict, key: str, values: tuple, where: str) -> None:
    if t[key] not in values:
        raise InputError(f"{where}: {key} {t[key]!r} is not one of {', '.join(values)}")


def _strings(t: dict, key: str, where: str, pattern: re.Pattern | None = None) -> list[str]:
    v = t[key]
    if not isinstance(v, list) or not all(isinstance(s, str) for s in v):
        raise InputError(f"{where}: {key} is a list of strings")
    for s in v:
        if pattern is not None and not pattern.fullmatch(s):
            raise InputError(f"{where}: {key} entry {s!r} is malformed")
    dups = sorted({s for s in v if v.count(s) > 1})
    if dups:
        raise InputError(f"{where}: {key} repeats {', '.join(dups)}")
    return v


def _count(t: dict, key: str, where: str, least: int) -> int:
    v = t[key]
    if not isinstance(v, int) or isinstance(v, bool) or v < least:
        raise InputError(f"{where}: {key} is an integer of at least {least}")
    return v


def _scenario(s, where: str) -> None:
    _keys(s, where, SCENARIO_KEYS)
    if not ID.fullmatch(_text(s, "id", where)):
        raise InputError(f"{where}: id {s['id']!r} is not lowercase letters, digits and hyphens")
    _enum(s, "group", GROUPS, where)
    _text(s, "title", where)
    _enum(s, "kind", KINDS, where)
    _text(s, "primary", where, empty=True)
    _strings(s, "adr_ids", where, ADR_ID)
    for src in _strings(s, "sources", where):
        if not SOURCE.fullmatch(src):
            raise InputError(f"{where}: source {src!r} is not paseka#<issue>, adr:<number> or fb:<signal>")


def _stage(v, where: str) -> None:
    parts = v.split("..") if isinstance(v, str) else []
    if len(parts) not in (1, 2) or not all(p in records.STAGES for p in parts):
        raise InputError(f"{where}: stage {v!r} is not one of {', '.join(records.STAGES)} or <first>..<last>")


def _subeval(u, where: str, metrics: records.Registry) -> None:
    _keys(u, where, SUBEVAL_KEYS, SUBEVAL_OPTIONAL)
    if not SUBEVAL_ID.fullmatch(_text(u, "id", where)):
        raise InputError(f"{where}: id {u['id']!r} is not <eval>.<part>")
    _stage(u["stage"], where)
    _text(u, "input", where)
    names = _strings(u, "metrics", where)
    if not names:
        raise InputError(f"{where}: metrics is empty")
    for m in names:
        if metrics.get(m) is None:
            raise InputError(f"{where}: metric {m!r} is not in metrics.toml")
    _enum(u, "model", MODELS, where)
    _keys(u["scorer"], f"{where} scorer", SCORER_KEYS)
    for k in SCORER_KEYS:
        _text(u["scorer"], k, f"{where} scorer")
    _count(u, "epochs", where, 1)
    _enum(u, "placement", PLACEMENTS, where)
    if "cost_estimate" in u and _count(u, "cost_estimate", where, 0) == 0 and u["model"] == "live":
        raise InputError(f"{where}: cost_estimate 0 with a live model; leave it out when not estimated")


def load(scenarios_path: str | Path = SCENARIOS, evals_path: str | Path = EVALS,
         metrics: records.Registry | None = None) -> Registries:
    """Both registries, checked against each other and the metric registry (default `metrics.toml`)."""
    metrics = metrics if metrics is not None else records.load_registry()
    scenarios = _read(scenarios_path, "scenario")
    evals = _read(evals_path, "eval")
    scenario_ids: dict[str, str] = {}
    for i, s in enumerate(scenarios, 1):
        where = f"registry {scenarios_path}: scenario {i}"
        _scenario(s, where)
        if s["id"] in scenario_ids:
            raise InputError(f"{where}: duplicate id {s['id']} ({scenario_ids[s['id']]})")
        scenario_ids[s["id"]] = f"scenario {i}"
    eval_ids, subeval_ids = {}, {}
    for i, e in enumerate(evals, 1):
        where = f"registry {evals_path}: eval {i}"
        _keys(e, where, EVAL_KEYS, EVAL_OPTIONAL)
        if not ID.fullmatch(_text(e, "id", where)):
            raise InputError(f"{where}: id {e['id']!r} is not lowercase letters, digits and hyphens")
        if e["id"] in eval_ids:
            raise InputError(f"{where}: duplicate id {e['id']} ({eval_ids[e['id']]})")
        eval_ids[e["id"]] = f"eval {i}"
        for sid in _strings(e, "scenarios", where):
            if sid not in scenario_ids:
                raise InputError(f"{where}: scenario {sid!r} is not in the scenario registry")
        _enum(e, "cadence", CADENCES, where)
        _enum(e, "visibility", VISIBILITIES, where)
        subevals = e.get("subeval", [])
        if not isinstance(subevals, list):
            raise InputError(f"{where}: subeval is a list of [[eval.subeval]] tables")
        for j, u in enumerate(subevals, 1):
            sub_where = f"{where} subeval {j}"
            _subeval(u, sub_where, metrics)
            if u["id"] in subeval_ids:
                raise InputError(f"{sub_where}: duplicate id {u['id']} ({subeval_ids[u['id']][1]})")
            subeval_ids[u["id"]] = (e, f"eval {i} subeval {j}")
    for i, s in enumerate(scenarios, 1):
        if not s["primary"]:
            continue
        where = f"registry {scenarios_path}: scenario {i}"
        if s["primary"] not in subeval_ids:
            raise InputError(f"{where}: primary {s['primary']!r} is not a sub-eval of the eval registry")
        owner = subeval_ids[s["primary"]][0]
        if s["id"] not in owner["scenarios"]:
            raise InputError(f"{where}: primary {s['primary']} belongs to eval {owner['id']}, "
                             f"whose scenarios do not list {s['id']}")
    return Registries(scenarios, evals)
