"""Synthetic cases of the live problems in `live-cases/`, one set per problem shape, and the list-frame rule scorer.

A set is session rows (`.jsonl`, one extraction session per line) or an ADR-0125 gold file (`.json`). Every
set names one known scenario and holds 3 to 5 cases; a case id is `<set file stem>-<part>`, unique across sets.
"""

import json
import re
from pathlib import Path

from evals import InputError, cases, records

DIR = records.ROOT / "live-cases"
LIST_FRAME = DIR / "list-frame.jsonl"
LIST_FRAME_SUBEVAL = "gardener-schema.list-frame"
MIN_CASES, MAX_CASES = 3, 5
LANGS = ("ru", "en")
WHO = ("user", "assistant")
CASE_ID = re.compile(r"[a-z0-9][a-z0-9-]*")
ROW_KEYS = ("id", "scenario", "lang", "turns", "gold")
GOLD_KEYS = ("owner_facts", "list_items")
ENTRY_KEYS = ("text", "match")
SET_KEYS = ("persona", "scenario", "adr_id", "cases")
CASE_KEYS = ("id", "input", "lang", "gold")


def _text(v) -> bool:
    return isinstance(v, str) and v.strip() != ""


def _closed(obj, keys: tuple, what: str) -> None:
    if not isinstance(obj, dict):
        raise InputError(f"{what} is an object of exactly {', '.join(keys)}")
    missing = [k for k in keys if k not in obj]
    unknown = sorted(set(obj) - set(keys))
    if missing or unknown:
        raise InputError(f"{what} is an object of exactly {', '.join(keys)}; missing {missing}, unknown {unknown}")


def _case_id(cid, stem: str, where: str) -> str:
    if not isinstance(cid, str) or not CASE_ID.fullmatch(cid) or not cid.startswith(f"{stem}-"):
        raise InputError(f"{where}: id {cid!r} is not {stem}-<part> of lowercase letters, digits and hyphens")
    return cid


def _lang(case: dict, where: str) -> None:
    if case["lang"] not in LANGS:
        raise InputError(f"{where}: lang {case['lang']!r} is not one of {', '.join(LANGS)}")


def _entries(gold: dict, key: str, where: str, empty: bool) -> None:
    v = gold[key]
    if not isinstance(v, list) or (not empty and not v):
        raise InputError(f"{where}: gold {key} is a {'' if empty else 'non-empty '}list")
    for e in v:
        _closed(e, ENTRY_KEYS, f"{where}: gold {key} entry")
        if not _text(e["text"]) or not isinstance(e["match"], list) or not e["match"] \
                or not all(_text(m) for m in e["match"]):
            raise InputError(f"{where}: gold {key} entry has a text and a non-empty match list of strings")


def _session(row, stem: str, where: str) -> dict:
    """One case of a session set: an extraction session and its list-frame gold."""
    if not isinstance(row, dict) or "id" not in row:
        raise InputError(f"{where}: a case is an object with an id")
    where = f"{where}: case {_case_id(row['id'], stem, where)}"
    _closed(row, ROW_KEYS, where)
    _lang(row, where)
    turns = row["turns"]
    if not isinstance(turns, list) or not turns or not all(
            isinstance(t, dict) and set(t) == {"who", "text"} and t["who"] in WHO and _text(t["text"])
            for t in turns):
        raise InputError(f"{where}: turns is a non-empty list of {{who: {' | '.join(WHO)}, text}}")
    _closed(row["gold"], GOLD_KEYS, f"{where}: gold")
    _entries(row["gold"], "owner_facts", where, empty=True)
    _entries(row["gold"], "list_items", where, empty=False)
    return row


def _gold_case(case, stem: str, path: str, index: int) -> dict:
    """One case of an ADR-0125 gold set; its gold names the catalog products by `items`."""
    if not isinstance(case, dict) or "id" not in case:
        raise InputError(f"{path}: case {index}: a case is an object with an id")
    where = f"{path}: case {_case_id(case['id'], stem, f'{path}: case {index}')}"
    _closed(case, CASE_KEYS, where)
    _lang(case, where)
    if not _text(case["input"]):
        raise InputError(f"{where}: input is a non-empty string")
    gold = case["gold"]
    items = gold.get("items") if isinstance(gold, dict) else None
    if not isinstance(items, list) or not items or not all(
            isinstance(i, dict) and set(i) == {"product", "grams"} and _text(i["product"])
            and records.is_number(i["grams"]) and i["grams"] > 0 for i in items):
        raise InputError(f"{where}: gold items is a non-empty list of {{product, grams > 0}}")
    return case


def _scenario(sid, scenarios: dict, where: str) -> dict:
    if not isinstance(sid, str) or sid not in scenarios:
        raise InputError(f"{where}: scenario {sid!r} is not in scenarios.toml")
    return scenarios[sid]


def read_set(path: Path, scenarios: dict) -> tuple[str, list[dict]]:
    """The scenario and the cases of one set file; `scenarios` maps a scenario id to its registry table."""
    where, stem = str(path), path.stem
    if path.suffix == ".jsonl":
        found = []
        for line, row in records.read_jsonl(where):
            if isinstance(row, str):
                raise InputError(f"{where}:{line}: {row}")
            found.append(_session(row, stem, f"{where}:{line}"))
        sids = sorted({str(r["scenario"]) for r in found})
        if len(sids) > 1:
            raise InputError(f"{where}: the cases name scenarios {', '.join(sids)}; a set names one")
        sid = found[0]["scenario"] if found else None
        if sid is not None:
            _scenario(sid, scenarios, where)
    elif path.suffix == ".json":
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as e:
            raise InputError(f"cannot read {where}: {e}") from e
        _closed(data, SET_KEYS, where)
        if data["persona"] != "fictional":
            raise InputError(f"{where}: persona is fictional")
        sid = data["scenario"]
        if data["adr_id"] not in _scenario(sid, scenarios, where)["adr_ids"]:
            raise InputError(f"{where}: adr_id {data['adr_id']!r} is not an ADR-0125 alias of scenario {sid}")
        if not isinstance(data["cases"], list):
            raise InputError(f"{where}: cases is a list")
        found = [_gold_case(c, stem, where, i) for i, c in enumerate(data["cases"], 1)]
    else:
        raise InputError(f"{where}: a case set is a .jsonl of sessions or a .json of ADR-0125 gold")
    if not MIN_CASES <= len(found) <= MAX_CASES:
        raise InputError(f"{where}: {len(found)} case(s); a set holds {MIN_CASES} to {MAX_CASES}")
    ids = [c["id"] for c in found]
    for cid in ids:
        if ids.count(cid) > 1:
            raise InputError(f"{where}: case {cid} appears twice")
    return sid, found


def check(directory: str | Path, scenarios: list[dict]) -> list[tuple[str, str, int]]:
    """(file, scenario, case count) of every set in `directory`; raises on the first violation."""
    by_id = {s["id"]: s for s in scenarios}
    try:
        paths = sorted(p for p in Path(directory).iterdir() if p.is_file())
    except OSError as e:
        raise InputError(f"cannot read the live cases {directory}: {e.strerror}") from e
    seen, out = {}, []
    for path in paths:
        sid, found = read_set(path, by_id)
        for c in found:
            if c["id"] in seen:
                raise InputError(f"{path}: case {c['id']} is a case of {seen[c['id']]} too")
            seen[c["id"]] = path
        out.append((str(path), sid, len(found)))
    return out


def _matches(entry: dict, fact: str) -> bool:
    return any(m.casefold() in fact.casefold() for m in entry["match"])


def _facts(path: str) -> dict[str, list[str]]:
    try:
        data = json.loads(Path(path).read_text("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as e:
        raise InputError(f"cannot read {path}: {e}") from e
    if not isinstance(data, dict) or not all(
            isinstance(v, list) and all(isinstance(f, str) for f in v) for v in data.values()):
        raise InputError(f"{path}: an object of case id to a list of extracted fact strings")
    return data


def score_list_frame(set_path: str | Path, facts_path: str, run: str, scenarios: list[dict]) -> list[dict]:
    """The `paseka-case` rows of one extraction run over a list-frame set.

    A case fails when an extracted fact matches a list item, or no fact matches a required owner fact; an entry
    matches a fact holding one of its `match` strings, case-folded.
    """
    _, found = read_set(Path(set_path), {s["id"]: s for s in scenarios})
    facts = _facts(facts_path)
    ids = [c["id"] for c in found]
    unknown = sorted(set(facts) - set(ids))
    missing = [i for i in ids if i not in facts]
    if unknown or missing:
        raise InputError(f"{facts_path}: unknown case ids {unknown}, missing case ids {missing}")
    rows = []
    for c in found:
        extracted = facts[c["id"]]
        problems = [f"list item stored as an owner fact: {item['text']!r} in {fact!r}"
                    for item in c["gold"]["list_items"] for fact in extracted if _matches(item, fact)]
        problems += [f"owner fact missing: {need['text']!r}" for need in c["gold"]["owner_facts"]
                     if not any(_matches(need, fact) for fact in extracted)]
        rows.append(cases.row(run, LIST_FRAME_SUBEVAL, c["id"], "fail" if problems else "pass",
                              answer="\n".join(extracted), explanation="; ".join(problems) or None))
    return cases.checked(rows)
