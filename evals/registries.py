"""The scenario and eval registries `scenarios.toml` and `evals.toml`.

`load` reads both against `metrics.toml` and raises `InputError` naming the table of the first
violation: closed key sets, the enums, source forms, ids that name nothing, duplicate ids, mapping
entries that could both match one record. `subeval_of` gives the sub-eval of a record.
`check_keys`, `check_text`, `check_enum` and `check_strings` validate the fields of one table or JSON
object, for these registries and the live-case sets alike.
"""

import itertools
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from evals import InputError, records, site

SCENARIOS = records.ROOT / "scenarios.toml"
RECORDS = records.ROOT / "results" / "metrics"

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
SUBEVAL_OPTIONAL = ("cost_estimate", "command", "launch", "input_stage", "output_stages", "default_pin", "fresh",
                    "snapshot_launch", "no_launch")
SCORER_KEYS = ("id", "version")
MAPPING_MATCH = ("dataset", "run_class", "stage", "metric")

ID = re.compile(r"[a-z0-9][a-z0-9-]*")
SUBEVAL_ID = re.compile(r"[a-z0-9][a-z0-9-]*\.[a-z0-9][a-z0-9-]*")
ADR_ID = re.compile(r"[a-z][a-z0-9]*(\.[a-z0-9][a-z0-9-]*)+")
SOURCE = re.compile(r"paseka#[1-9][0-9]*|adr:[0-9]+|fb:[a-z][a-z0-9_]*")


@dataclass
class Registries:
    scenarios: list[dict]
    evals: list[dict]
    mappings: list[dict]
    root: Path = records.ROOT  # the registry's directory: default_pin paths are relative to it


def _read(path: Path, table: str, optional: str | None = None) -> tuple[list, list]:
    """The [[table]] list and the [[optional]] list, empty when absent."""
    data = records.read_toml(path)
    allowed = {table, optional} - {None}
    if table not in data or not set(data) <= allowed or not all(isinstance(v, list) for v in data.values()):
        raise InputError(f"registry {path}: only [[{'|'.join(sorted(allowed))}]] tables are allowed")
    return data[table], data.get(optional, [])


def check_keys(t, where: str, required: tuple, optional: tuple = ()) -> None:
    if not isinstance(t, dict):
        raise InputError(f"{where}: not a table")
    missing = [k for k in required if k not in t]
    unknown = sorted(set(t) - set(required) - set(optional))
    if missing:
        raise InputError(f"{where}: missing keys {', '.join(missing)}")
    if unknown:
        raise InputError(f"{where}: unknown keys {', '.join(unknown)}")


def check_text(t: dict, key: str, where: str, empty: bool = False) -> str:
    v = t[key]
    if not isinstance(v, str) or (not empty and not v):
        raise InputError(f"{where}: {key} is a {'' if empty else 'non-empty '}string")
    return v


def check_enum(t: dict, key: str, values: tuple, where: str) -> None:
    if t[key] not in values:
        raise InputError(f"{where}: {key} {t[key]!r} is not one of {', '.join(values)}")


def check_strings(t: dict, key: str, where: str, pattern: re.Pattern | None = None) -> list[str]:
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
    if not records.is_int(v, least):
        raise InputError(f"{where}: {key} is an integer of at least {least}")
    return v


def _scenario(s, where: str) -> None:
    check_keys(s, where, SCENARIO_KEYS)
    if not ID.fullmatch(check_text(s, "id", where)):
        raise InputError(f"{where}: id {s['id']!r} is not lowercase letters, digits and hyphens")
    check_enum(s, "group", GROUPS, where)
    check_text(s, "title", where)
    check_enum(s, "kind", KINDS, where)
    check_text(s, "primary", where, empty=True)
    check_strings(s, "adr_ids", where, ADR_ID)
    for src in check_strings(s, "sources", where):
        if not SOURCE.fullmatch(src):
            raise InputError(f"{where}: source {src!r} is not paseka#<issue>, adr:<number> or fb:<signal>")


def _stage(v, where: str) -> None:
    parts = v.split("..") if isinstance(v, str) else []
    if len(parts) not in (1, 2) or not all(p in records.STAGES for p in parts):
        raise InputError(f"{where}: stage {v!r} is not one of {', '.join(records.STAGES)} or <first>..<last>")


def _subeval(u, where: str, metrics: records.Registry) -> None:
    check_keys(u, where, SUBEVAL_KEYS, SUBEVAL_OPTIONAL)
    if not SUBEVAL_ID.fullmatch(check_text(u, "id", where)):
        raise InputError(f"{where}: id {u['id']!r} is not <eval>.<part>")
    _stage(u["stage"], where)
    check_text(u, "input", where)
    names = check_strings(u, "metrics", where)
    if not names:
        raise InputError(f"{where}: metrics is empty")
    for m in names:
        if metrics.get(m) is None:
            raise InputError(f"{where}: metric {m!r} is not in metrics.toml")
    check_enum(u, "model", MODELS, where)
    check_keys(u["scorer"], f"{where} scorer", SCORER_KEYS)
    for k in SCORER_KEYS:
        check_text(u["scorer"], k, f"{where} scorer")
    _count(u, "epochs", where, 1)
    check_enum(u, "placement", PLACEMENTS, where)
    if "cost_estimate" in u and _count(u, "cost_estimate", where, 0) == 0 and u["model"] == "live":
        raise InputError(f"{where}: cost_estimate 0 with a live model; leave it out when not estimated")
    if "command" in u:
        if u["placement"] != "runner":
            raise InputError(f"{where}: command with placement {u['placement']}; only a runner sub-eval has one")
        if any(c in check_text(u, "command", where) for c in "\n\r\t"):
            raise InputError(f"{where}: command is one line without tabs")


def _mapping(m, where: str, subeval_ids: dict, metrics: records.Registry) -> None:
    check_keys(m, where, ("subeval",), MAPPING_MATCH)
    if check_text(m, "subeval", where) not in subeval_ids:
        raise InputError(f"{where}: subeval {m['subeval']!r} is not a sub-eval of the eval registry")
    keys = [k for k in MAPPING_MATCH if k in m]
    if not keys:
        raise InputError(f"{where}: names none of {', '.join(MAPPING_MATCH)}")
    allowed = {"run_class": records.CLASSES, "stage": records.STAGES}
    for k in keys:
        values = check_strings(m, k, where)
        if not values or "" in values:
            raise InputError(f"{where}: {k} is a non-empty list of non-empty strings")
        bad = [v for v in values if k in allowed and v not in allowed[k]]
        if bad:
            raise InputError(f"{where}: {k} {bad[0]!r} is not one of {', '.join(allowed[k])}")
    for name in m.get("metric", []):
        if metrics.get(name) is None:
            raise InputError(f"{where}: metric {name!r} is not in metrics.toml")


def _overlap(a: dict, b: dict) -> dict | None:
    """The match fields of a record both entries match, any value standing as "any"; None when disjoint."""
    record = {}
    for k in MAPPING_MATCH:
        common = set(a.get(k, b.get(k, ["any"]))) & set(b.get(k, a.get(k, ["any"])))
        if not common:
            return None
        record[k] = sorted(common)[0]
    return record


def _match_fields(rec: dict) -> dict:
    return {"dataset": rec["dataset"]["id"], "run_class": rec["run"]["class"], "stage": rec["stage"],
            "metric": rec["metric"]}


def subeval_of(rec: dict, regs: Registries) -> str | None:
    """The sub-eval of a valid record: its own `subeval` in v1.1, else the one mapping entry matching
    it, else None."""
    if rec["version"] == records.V11:
        return rec["subeval"]
    fields = _match_fields(rec)
    for m in regs.mappings:
        if all(fields[k] in m[k] for k in MAPPING_MATCH if k in m):
            return m["subeval"]
    return None


def covered_stages(regs: Registries) -> set[str]:
    """The stages some sub-eval measures, a segment <first>..<last> standing for the stages between."""
    covered = set()
    for e in regs.evals:
        for u in e.get("subeval", []):
            first, _, last = u["stage"].partition("..")
            i, j = records.STAGES.index(first), records.STAGES.index(last or first)
            covered.update(records.STAGES[min(i, j):max(i, j) + 1])
    return covered


SNAPSHOT_STAGES = ("S0", "S1", "S2", "S3", "S4", "S5")  # the stage of records.STAGE_KINDS[i] is S<i>


def snapshot_errors(rec: dict, u: dict) -> list[str]:
    """What the snapshot pair of a record of sub-eval `u` contradicts: the input_snapshot of a sub-eval with an
    input_stage is a snapshot of that stage, and a model-stage run of one names it. A record of the one `snapshot`
    field is read as written."""
    if records.SNAPSHOT in rec or "input_stage" not in u:
        return []
    want = u["input_stage"]
    got = records.stage_of(rec["input_snapshot"])
    if rec["input_snapshot"] is None:
        if rec["run"]["class"] == "model-stage":
            return [f"input_snapshot is null: a model-stage run of {u['id']} reads a {want} snapshot"]
        return []
    if got is None or SNAPSHOT_STAGES[got] != want:
        return [f"input_snapshot {rec['input_snapshot']} is no {want} snapshot ({records.STAGE_KINDS[SNAPSHOT_STAGES.index(want)]}-...), "
                f"the input_stage of {u['id']}"]
    return []


def map_records(path: str | Path, regs: Registries, metrics: records.Registry) -> tuple[Counter, list[str]]:
    """Records per sub-eval of a record file ("none" for no sub-eval) and its errors: an invalid record, one that
    maps to no sub-eval although its stage has one, or one whose snapshot pair contradicts its sub-eval's input
    (`snapshot_errors`)."""
    errors = records.validate_files([str(path)], metrics)
    if errors:
        return Counter(), errors
    counts, covered = Counter(), covered_stages(regs)
    subs = {u["id"]: u for e in regs.evals for u in e.get("subeval", [])}
    for line, rec in records.read_jsonl(str(path)):
        sub = subeval_of(rec, regs)
        counts[sub or "none"] += 1
        if sub is None and rec["stage"] in covered:
            errors.append(f"{path}:{line}: {rec['metric']} of dataset {rec['dataset']['id']}, run class "
                          f"{rec['run']['class']}, stage {rec['stage']} maps to no sub-eval, and a sub-eval "
                          f"measures stage {rec['stage']}")
        if sub in subs:
            errors += [f"{path}:{line}: {rec['metric']}: {e}" for e in snapshot_errors(rec, subs[sub])]
    return counts, errors


def load(scenarios_path: str | Path = SCENARIOS, evals_path: str | Path = records.EVALS,
         metrics: records.Registry | None = None) -> Registries:
    """Both registries, checked against each other and the metric registry (default `metrics.toml`)."""
    metrics = metrics if metrics is not None else records.load_registry()
    scenarios, _ = _read(scenarios_path, "scenario")
    evals, mappings = _read(evals_path, "eval", "mapping")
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
        check_keys(e, where, EVAL_KEYS, EVAL_OPTIONAL)
        if not ID.fullmatch(check_text(e, "id", where)):
            raise InputError(f"{where}: id {e['id']!r} is not lowercase letters, digits and hyphens")
        if e["id"] in eval_ids:
            raise InputError(f"{where}: duplicate id {e['id']} ({eval_ids[e['id']]})")
        eval_ids[e["id"]] = f"eval {i}"
        for sid in check_strings(e, "scenarios", where):
            if sid not in scenario_ids:
                raise InputError(f"{where}: scenario {sid!r} is not in the scenario registry")
        check_enum(e, "cadence", CADENCES, where)
        check_enum(e, "visibility", VISIBILITIES, where)
        subevals = e.get("subeval", [])
        if not isinstance(subevals, list):
            raise InputError(f"{where}: subeval is a list of [[eval.subeval]] tables")
        for j, u in enumerate(subevals, 1):
            sub_where = f"{where} subeval {j}"
            _subeval(u, sub_where, metrics)
            site.check(u, sub_where, e["visibility"], Path(evals_path).resolve().parent)
            if u["id"] in subeval_ids:
                raise InputError(f"{sub_where}: duplicate id {u['id']} ({subeval_ids[u['id']][1]})")
            subeval_ids[u["id"]] = (e, f"eval {i} subeval {j}")
        site.check_fresh(e, where)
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
    for i, m in enumerate(mappings, 1):
        _mapping(m, f"registry {evals_path}: mapping {i}", subeval_ids, metrics)
    for (i, a), (j, b) in itertools.combinations(enumerate(mappings, 1), 2):
        both = _overlap(a, b)
        if both is not None:
            fields = ", ".join(f"{k} {v}" for k, v in both.items())
            raise InputError(f"registry {evals_path}: mapping {j}: a record of {fields} matches mapping {i} too")
    return Registries(scenarios, evals, mappings, Path(evals_path).resolve().parent)
