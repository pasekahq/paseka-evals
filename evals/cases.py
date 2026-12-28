"""`paseka-case` v1 rows: one JSON line per case and epoch of a run, built from a MemoryBench
snapshot set's S4 answers and S5 verdicts and the run's attribution file.

`build` reads the set through its pin or its index (every asset sha256-checked), `row` builds a row of any
scorer and `checked` refuses invalid rows, `validate` checks the closed format, `diff` pairs two row files by
(subeval, case, epoch). Standard library only.
"""

import json
import math
import tempfile
from pathlib import Path

from evals import InputError
from evals.records import is_int, opt_str, read_jsonl

KIND = "paseka-case"
VERSION = 1
FIELDS = ("kind", "version", "run", "subeval", "case", "epoch", "verdict", "answer", "explanation", "usage",
          "judge_usage", "wall_s", "attribution", "transcript_ref", "model", "judge_model")
USAGE_FIELDS = ("in", "out", "cache_r", "cache_w")
VERDICTS = ("pass", "fail", "error")
COUNTERS = ("pass_to_fail", "fail_to_pass", "both_pass", "both_fail", "with_error", "only_a", "only_b")


def _set_error(e: SystemExit) -> InputError:
    return InputError(f"snapshot set: {e.code}")


def extract_pinned(pin_path: str, base_url: str | None, dest: Path) -> dict:
    """Download the set of the pin file from `base_url` (GitHub when None) into `dest`, a new directory;
    its index."""
    # memorybench/publish.py prepends memorybench/ to sys.path, so only `cases build` imports it
    from memorybench import publish
    try:
        pin = publish.parse_pin(Path(pin_path).read_text("utf-8"), pin_path)
        return publish.fetch(pin, dest, publish.GITHUB if base_url is None else base_url)
    except OSError as e:
        raise InputError(f"cannot read {pin_path}: {e.strerror}") from e
    except SystemExit as e:
        raise _set_error(e) from e


def extract_indexed(index_path: str, assets: str, dest: Path) -> dict:
    """Extract the set of a local index and its assets into `dest`; the index."""
    from memorybench import snapshots
    try:
        snapshots.extract(Path(index_path), Path(assets), dest)
        return json.loads((dest / "index.json").read_text("utf-8"))
    except OSError as e:
        raise InputError(f"snapshot set {index_path}: {e}") from e
    except SystemExit as e:
        raise _set_error(e) from e


def _stage_rows(set_dir: Path, index: dict, stage: str, file: str) -> dict[tuple[str, str], dict]:
    """The rows of one stage's JSON Lines file by (bench run, questionId)."""
    stages = [s for s in index["snapshots"] if s["stage"] == stage]
    if len(stages) != 1:
        raise InputError(f"snapshot set {index['set']}: {len(stages)} {stage} snapshots, expected 1")
    path = set_dir / stages[0]["name"] / file
    out = {}
    for line, row in read_jsonl(str(path)):
        where = f"{stage} {file}:{line}"
        if not isinstance(row, dict):
            raise InputError(f"{where}: {row if isinstance(row, str) else 'not an object'}")
        key = (row.get("run"), row.get("questionId"))
        if not all(isinstance(k, str) and k for k in key):
            raise InputError(f"{where}: run and questionId are non-empty strings")
        if key in out:
            raise InputError(f"{where}: {key[0]}/{key[1]} appears twice")
        out[key] = row
    return out


def _field(row: dict, name: str, where: str):
    if name not in row:
        raise InputError(f"{where}: missing field {name}")
    return row[name]


def _usage(tokens_in, tokens_out) -> dict:
    return {"in": tokens_in, "out": tokens_out, "cache_r": None, "cache_w": None}


def _judge_usage(tokens, where: str) -> dict:
    if tokens is None:
        return _usage(None, None)
    if not isinstance(tokens, dict) or set(tokens) != {"in", "out"}:
        raise InputError(f"{where}: tokens is null or {{in, out}}")
    return _usage(tokens["in"], tokens["out"])


def _verdict(answer_status, verdict_status, label, where: str) -> str:
    if answer_status != "completed" or verdict_status != "completed":
        return "error"
    if label == "correct":
        return "pass"
    if label == "incorrect":
        return "fail"
    raise InputError(f"{where}: label {label!r} of a completed verdict is not correct or incorrect")


def _attribution(path: str) -> dict[tuple[str, str], str]:
    """The link of every line of an attribution file by (bench run, questionId)."""
    out = {}
    for line, row in read_jsonl(path):
        where = f"{path}:{line}"
        if not isinstance(row, dict):
            raise InputError(f"{where}: {row if isinstance(row, str) else 'not an object'}")
        key = (row.get("run"), row.get("questionId"))
        link = row.get("link")
        if not all(isinstance(k, str) and k for k in key) or not isinstance(link, str) or not link:
            raise InputError(f"{where}: run, questionId and link are non-empty strings")
        if key in out:
            raise InputError(f"{where}: {key[0]}/{key[1]} appears twice")
        out[key] = link
    return out


def rows_of_set(set_dir: Path, index: dict, attribution_path: str, subeval: str) -> list[dict]:
    """The `paseka-case` rows of an extracted set, one per question of its S4 and S5."""
    answers = _stage_rows(set_dir, index, "S4", "answers.jsonl")
    verdicts = _stage_rows(set_dir, index, "S5", "verdicts.jsonl")
    for missing, have, absent in (("S4", verdicts, answers), ("S5", answers, verdicts)):
        lost = sorted(set(have) - set(absent))
        if lost:
            raise InputError(f"{len(lost)} question(s) without an {missing} row, first {lost[0][0]}/{lost[0][1]}")
    links = _attribution(attribution_path)
    unknown = sorted(set(links) - set(answers))
    if unknown:
        raise InputError(f"{attribution_path}: {len(unknown)} line(s) name no case of the set, "
                         f"first {unknown[0][0]}/{unknown[0][1]}")
    rows = []
    for key in sorted(answers):
        a, v = answers[key], verdicts[key]
        where = f"{key[0]}/{key[1]}"
        verdict = _verdict(_field(a, "status", f"S4 {where}"), _field(v, "status", f"S5 {where}"),
                           _field(v, "label", f"S5 {where}"), f"S5 {where}")
        if key in links and verdict != "fail":
            raise InputError(f"{attribution_path}: {where} is attributed but its verdict is {verdict}")
        duration = _field(a, "durationMs", f"S4 {where}")
        rows.append(row(
            index["set"], subeval, where, verdict, answer=_field(a, "answer", f"S4 {where}"),
            explanation=_field(v, "explanation", f"S5 {where}"),
            usage=_usage(_field(a, "promptTokens", f"S4 {where}"), None),
            judge_usage=_judge_usage(_field(v, "tokens", f"S5 {where}"), f"S5 {where}"),
            wall_s=None if duration is None else duration / 1000, attribution=links.get(key),
            model=_field(a, "model", f"S4 {where}"), judge_model=_field(v, "model", f"S5 {where}"),
        ))
    return rows


def row(run: str, subeval: str, case: str, verdict: str, *, answer: str | None = None,
        explanation: str | None = None, usage: dict | None = None, judge_usage: dict | None = None,
        wall_s: float | None = None, attribution: str | None = None, model: str | None = None,
        judge_model: str | None = None) -> dict:
    """The `paseka-case` v1 row of a case's epoch 0, fields in order; a value the source does not carry is null."""
    return {"kind": KIND, "version": VERSION, "run": run, "subeval": subeval, "case": case, "epoch": 0,
            "verdict": verdict, "answer": answer, "explanation": explanation,
            "usage": _usage(None, None) if usage is None else usage,
            "judge_usage": _usage(None, None) if judge_usage is None else judge_usage,
            "wall_s": wall_s, "attribution": attribution, "transcript_ref": None, "model": model,
            "judge_model": judge_model}


def checked(rows: list[dict]) -> list[dict]:
    """`rows` when every one is valid and no two share (subeval, case, epoch); else the first error."""
    errors = [e for i, r in enumerate(rows, 1) for e in (f"row {i}: {m}" for m in validate(r))]
    errors += duplicates(enumerate(rows, 1))
    if errors:
        raise InputError(f"rows: {errors[0]}")
    return rows


def build(*, pin: str | None, index: str | None, assets: str | None, base_url: str | None,
          attribution: str, subeval: str) -> list[dict]:
    """The checked rows of the set named by `pin` or by `index` with its `assets` directory."""
    if not subeval:
        raise InputError("--subeval is a non-empty string")
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp) / "set"
        if pin is not None:
            idx = extract_pinned(pin, base_url, dest)
        else:
            idx = extract_indexed(index, assets if assets is not None else str(Path(index).parent), dest)
        rows = rows_of_set(dest, idx, attribution, subeval)
    return checked(rows)


# --- format ---

def _check_usage(obj, name: str, errors: list[str]) -> None:
    if not isinstance(obj, dict) or set(obj) != set(USAGE_FIELDS):
        errors.append(f"{name} needs exactly {', '.join(USAGE_FIELDS)}")
    elif not all(v is None or is_int(v, 0) for v in obj.values()):
        errors.append(f"{name} values are null or non-negative integers")


def validate(row) -> list[str]:
    """The errors of one row; empty when it is a valid `paseka-case` v1 row."""
    if not isinstance(row, dict):
        return ["a row is a JSON object"]
    errors = []
    missing = [f for f in FIELDS if f not in row]
    extra = sorted(set(row) - set(FIELDS))
    if missing:
        errors.append(f"missing fields: {', '.join(missing)}")
    if extra:
        errors.append(f"unknown fields: {', '.join(extra)}")
    if missing:
        return errors
    if row["kind"] != KIND or row["version"] != VERSION or isinstance(row["version"], bool):
        errors.append(f"kind/version is not {KIND} {VERSION}")
    for name in ("run", "subeval", "case"):
        if not isinstance(row[name], str) or not row[name]:
            errors.append(f"{name} is a non-empty string")
    if not is_int(row["epoch"], 0):
        errors.append("epoch is a non-negative integer")
    if row["verdict"] not in VERDICTS:
        errors.append(f"verdict {row['verdict']!r} is not one of {', '.join(VERDICTS)}")
    for name in ("answer", "explanation"):
        if row[name] is not None and not isinstance(row[name], str):
            errors.append(f"{name} is null or a string")
    _check_usage(row["usage"], "usage", errors)
    _check_usage(row["judge_usage"], "judge_usage", errors)
    wall = row["wall_s"]
    if wall is not None and (not isinstance(wall, (int, float)) or isinstance(wall, bool)
                             or not math.isfinite(wall) or wall < 0):
        errors.append("wall_s is null or a non-negative number")
    if not opt_str(row["attribution"]):
        errors.append("attribution is null or a non-empty string")
    elif row["attribution"] is not None and row["verdict"] != "fail":
        errors.append("attribution is null unless the verdict is fail")
    for name in ("transcript_ref", "model", "judge_model"):
        if not opt_str(row[name]):
            errors.append(f"{name} is null or a non-empty string")
    return errors


def pair_key(row: dict) -> tuple[str, str, int]:
    return row["subeval"], row["case"], row["epoch"]


def duplicates(numbered) -> list[str]:
    """An error per row whose (subeval, case, epoch) an earlier row of the same file holds."""
    seen, errors = {}, []
    for line, row in numbered:
        key = pair_key(row)
        if key in seen:
            errors.append(f"row {line}: subeval, case and epoch of row {seen[key]}")
        seen.setdefault(key, line)
    return errors


def read_rows(path: str) -> tuple[list[dict], list[str]]:
    """The valid rows of a file and every error as `path:line: message`."""
    rows, errors, valid = [], [], []
    for line, value in read_jsonl(path):
        errs = [value] if isinstance(value, str) else validate(value)
        errors.extend(f"{path}:{line}: {e}" for e in errs)
        if not errs:
            rows.append(value)
            valid.append((line, value))
    errors.extend(f"{path}: {e}" for e in duplicates(valid))
    return rows, errors


# --- paired counters ---

def _side(rows: list[dict]) -> dict:
    return {"runs": sorted({r["run"] for r in rows}), "rows": len(rows),
            "model": sorted({r["model"] for r in rows}, key=str),
            "judge_model": sorted({r["judge_model"] for r in rows}, key=str)}


def diff(a: list[dict], b: list[dict]) -> dict:
    """Counters of the rows of `a` and `b` paired by (subeval, case, epoch), the pairs whose verdicts differ, and
    whether their models differ."""
    by_a = {pair_key(r): r["verdict"] for r in a}
    by_b = {pair_key(r): r["verdict"] for r in b}
    counters = dict.fromkeys(COUNTERS, 0)
    for key in by_a.keys() | by_b.keys():
        if key not in by_b:
            counters["only_a"] += 1
        elif key not in by_a:
            counters["only_b"] += 1
        else:
            pair = (by_a[key], by_b[key])
            name = {("pass", "fail"): "pass_to_fail", ("fail", "pass"): "fail_to_pass",
                    ("pass", "pass"): "both_pass", ("fail", "fail"): "both_fail"}.get(pair, "with_error")
            counters[name] += 1
    side_a, side_b = _side(a), _side(b)
    differs = {"model": side_a["model"] != side_b["model"],
               "judge_model": side_a["judge_model"] != side_b["judge_model"]}
    changed = [{**dict(zip(("subeval", "case", "epoch"), key)), "a": by_a[key], "b": by_b[key]}
               for key in sorted(by_a.keys() & by_b.keys()) if by_a[key] != by_b[key]]
    return {"a": side_a, "b": side_b, "counters": counters, "changed": changed, "differs": differs,
            "comparable": not (differs["model"] or differs["judge_model"])}
