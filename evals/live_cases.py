"""Synthetic cases of the live problems in `live-cases/`, one set per problem shape, and the list-frame rule scorer.

A set is session rows (`.jsonl`, one extraction session per line) or an ADR-0125 gold file (`.json`). Every
set names one known scenario and holds 3 to 5 cases; a case id is `<set file stem>-<part>`, unique across sets.
"""

from pathlib import Path

from evals import InputError, cases, collect, records
from evals.registries import ID, check_enum, check_keys, check_strings, check_text

DIR = records.ROOT / "live-cases"
LIST_FRAME = DIR / "list-frame.jsonl"
LIST_FRAME_SUBEVAL = "gardener-schema.list-frame"
MIN_CASES, MAX_CASES = 3, 5
LANGS = ("ru", "en")
WHO = ("user", "assistant")
ROW_KEYS = ("id", "scenario", "lang", "turns", "gold")
GOLD_KEYS = ("owner_facts", "list_items")
ENTRY_KEYS = ("text", "match")
TURN_KEYS = ("who", "text")
SET_KEYS = ("persona", "scenario", "adr_id", "cases")
CASE_KEYS = ("id", "input", "lang", "gold")
ITEM_KEYS = ("product", "grams")


def _case_id(cid, stem: str, where: str) -> str:
    if not isinstance(cid, str) or not ID.fullmatch(cid) or not cid.startswith(f"{stem}-"):
        raise InputError(f"{where}: id {cid!r} is not {stem}-<part> of lowercase letters, digits and hyphens")
    return cid


def _list(t: dict, key: str, where: str, empty: bool = False) -> list:
    v = t[key]
    if not isinstance(v, list) or (not empty and not v):
        raise InputError(f"{where}: {key} is a {'' if empty else 'non-empty '}list")
    return v


def _entries(gold: dict, key: str, where: str, empty: bool) -> None:
    for i, e in enumerate(_list(gold, key, f"{where}: gold", empty), 1):
        entry = f"{where}: gold {key} entry {i}"
        check_keys(e, entry, ENTRY_KEYS)
        check_text(e, "text", entry)
        if not check_strings(e, "match", entry) or "" in e["match"]:
            raise InputError(f"{entry}: match is a non-empty list of non-empty strings")


def _session(row, stem: str, where: str) -> dict:
    """One case of a session set: an extraction session and its list-frame gold."""
    if not isinstance(row, dict) or "id" not in row:
        raise InputError(f"{where}: a case is an object with an id")
    where = f"{where}: case {_case_id(row['id'], stem, where)}"
    check_keys(row, where, ROW_KEYS)
    check_enum(row, "lang", LANGS, where)
    for i, t in enumerate(_list(row, "turns", where), 1):
        turn = f"{where}: turn {i}"
        check_keys(t, turn, TURN_KEYS)
        check_enum(t, "who", WHO, turn)
        check_text(t, "text", turn)
    check_keys(row["gold"], f"{where}: gold", GOLD_KEYS)
    _entries(row["gold"], "owner_facts", where, empty=True)
    _entries(row["gold"], "list_items", where, empty=False)
    return row


def _gold_case(case, stem: str, path: str, index: int) -> dict:
    """One case of an ADR-0125 gold set; its gold names the catalog products by `items`."""
    if not isinstance(case, dict) or "id" not in case:
        raise InputError(f"{path}: case {index}: a case is an object with an id")
    where = f"{path}: case {_case_id(case['id'], stem, f'{path}: case {index}')}"
    check_keys(case, where, CASE_KEYS)
    check_enum(case, "lang", LANGS, where)
    check_text(case, "input", where)
    gold = case["gold"]
    if not isinstance(gold, dict) or "items" not in gold:
        raise InputError(f"{where}: gold is an object with items")
    for i, item in enumerate(_list(gold, "items", f"{where}: gold"), 1):
        at = f"{where}: gold item {i}"
        check_keys(item, at, ITEM_KEYS)
        check_text(item, "product", at)
        if not records.is_number(item["grams"]) or item["grams"] <= 0:
            raise InputError(f"{at}: grams is a number above 0")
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
        _, data = collect.read_json(where, "live cases")
        check_keys(data, where, SET_KEYS)
        if data["persona"] != "fictional":
            raise InputError(f"{where}: persona is fictional")
        sid = data["scenario"]
        if data["adr_id"] not in _scenario(sid, scenarios, where)["adr_ids"]:
            raise InputError(f"{where}: adr_id {data['adr_id']!r} is not an ADR-0125 alias of scenario {sid}")
        found = [_gold_case(c, stem, where, i) for i, c in enumerate(_list(data, "cases", where, empty=True), 1)]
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
    _, data = collect.read_json(path, "extracted facts")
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
