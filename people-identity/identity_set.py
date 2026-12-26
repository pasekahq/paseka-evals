"""The frozen set of people-identity cases: its pinned loading, its rendering into archive items and the way back
from a fact's source to the gold person of the message it came from. No model and no Paseka process.
"""

import hashlib
import json
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent / "memorybench")]

import slice_export  # noqa: E402
from evals import InputError, records  # noqa: E402
from evals.registries import check_enum, check_keys, check_strings, check_text  # noqa: E402

CASES = HERE / "cases.jsonl"
MANIFEST = HERE / "manifest.json"
DATASET_PREFIX = "paseka-synthetic-people-identity-"
SHA_CHARS = 12
CLASSES = ("parent", "private", "namesakes", "siblings")
LANGS = ("ru", "en")
PRIVATE = "personal_chat"
CHAT_TYPES = (PRIVATE, "private_group", "private_supergroup")
SHAPES = ("message", "file")
DELIVERIES = (1, 2)
SAYS = ("birthday", "city")
LEAST_STATEMENTS = 4
CASE_ID = re.compile(r"([a-z]+)-(ru|en)-[0-9]{2}")

MESSAGE_SOURCE, FILE_SOURCE = "slice-telegram", "files"
EXPORT_ROOT = "life/raw/telegram"
JSON_LINES = "application/x-ndjson"
# the night knows a message of the owner by this author; in a monthly file the line's `me` says it
OWNER_WHO = "owner"


def load_manifest(path: Path = MANIFEST) -> dict:
    manifest = json.loads(path.read_text("utf-8"))
    check_keys(manifest, str(path), ("dataset", "sha256"))
    return manifest


def load_set(cases: Path = CASES, manifest: Path = MANIFEST) -> tuple[list[dict], dict]:
    """The cases and their manifest. The dataset id ends with the start of the file's sha256, so an edited file needs
    another id."""
    pin = load_manifest(manifest)
    sha = hashlib.sha256(cases.read_bytes()).hexdigest()
    if pin["sha256"] != sha or pin["dataset"] != DATASET_PREFIX + sha[:SHA_CHARS]:
        raise InputError(f"{cases}: sha256 {sha} is not the pinned set {pin['dataset']}; a changed set is "
                         f"{DATASET_PREFIX}{sha[:SHA_CHARS]}")
    return load_cases(cases), pin


def load_cases(path: Path) -> list[dict]:
    out = []
    for line, case in records.read_jsonl(str(path)):
        check_case(case, f"{path}:{line}")
        out.append(case)
    twice = [i for i, n in Counter(c["id"] for c in out).items() if n > 1]
    if twice:
        raise InputError(f"{path}: case {twice[0]} appears twice")
    return out


def at_of(message: dict) -> int:
    return int(datetime.strptime(message["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())


def check_case(case, where: str) -> None:
    """Refuses a case whose gold cannot be scored: a chat that breaks Telegram's ids, a message that is about two gold
    people, or two messages of one time, which a monthly file could not tell apart."""
    check_keys(case, where, ("id", "class", "lang", "why", "owner", "people", "others", "chats"))
    where = f"{where} {check_text(case, 'id', where)}"
    check_enum(case, "class", CLASSES, where)
    check_enum(case, "lang", LANGS, where)
    check_text(case, "why", where)
    m = CASE_ID.fullmatch(case["id"])
    if m is None or m.groups() != (case["class"], case["lang"]):
        raise InputError(f"{where}: the id is not <class>-<lang>-NN")
    check_keys(case["owner"], f"{where} owner", ("user_id", "name", "aliases"))
    people = {p["id"]: p for p in case["people"]}
    users = check_people(case, where)
    times = []
    for chat in case["chats"]:
        check_chat(chat, case, people, users, f"{where} chat {chat.get('id')}")
        times += [m["at"] for m in chat["messages"]]
    if len(set(times)) != len(times):
        raise InputError(f"{where}: two messages have one time")
    ids = [c["id"] for c in case["chats"]]
    if len(set(ids)) != len(ids):
        raise InputError(f"{where}: two chats have one id")
    if min(c["delivery"] for c in case["chats"]) != 1:
        raise InputError(f"{where}: no chat of the first delivery")
    told = {m["about"] for c in case["chats"] for m in c["messages"]}
    if set(people) - told:
        raise InputError(f"{where}: no message is about {', '.join(sorted(set(people) - told))}")
    if case["class"] == "parent":
        check_statements(case, where)


def check_people(case: dict, where: str) -> dict[int, dict]:
    """The gold and the other people by user id. No two people of a case have one, and no other person is called what a
    gold one is, since a card's name tells the scorer whose it is."""
    everybody = case["people"] + case["others"]
    users = {}
    for p in everybody:
        check_keys(p, f"{where} person", ("id", "names", "labels", "user_ids"))
        if not check_strings(p, "names", f"{where} {p['id']}") + check_strings(p, "labels", f"{where} {p['id']}"):
            raise InputError(f"{where}: {p['id']} is called nothing")
        for uid in p["user_ids"]:
            if uid in users or uid == case["owner"]["user_id"]:
                raise InputError(f"{where}: user id {uid} is of two people")
            users[uid] = p
    if len({p["id"] for p in everybody}) != len(everybody):
        raise InputError(f"{where}: two people have one id")
    if not all(p["names"] for p in case["people"]):
        raise InputError(f"{where}: a gold person has no name")
    gold = {n.casefold() for p in case["people"] for n in p["names"] + p["labels"]}
    for p in case["others"]:
        for n in p["names"] + p["labels"]:
            if n.casefold() in gold:
                raise InputError(f"{where}: {n!r} is what a gold person and {p['id']} are called")
    return users


def check_chat(chat: dict, case: dict, people: dict, users: dict[int, dict], where: str) -> None:
    check_keys(chat, where, ("id", "type", "name", "shape", "delivery", "senders", "messages"))
    check_enum(chat, "type", CHAT_TYPES, where)
    check_enum(chat, "shape", SHAPES, where)
    check_enum(chat, "delivery", DELIVERIES, where)
    owner = case["owner"]["user_id"]
    senders = {s["user_id"]: s["name"] for s in chat["senders"]}
    if chat["type"] == PRIVATE:
        if set(senders) - {owner} != {chat["id"]}:
            raise InputError(f"{where}: a private chat's id is the user id of its counterpart")
    elif chat["id"] in {owner, *users, *senders}:
        raise InputError(f"{where}: a group's id is no user id")
    for uid, name in senders.items():
        if uid != owner and uid not in users:
            raise InputError(f"{where}: sender {uid} is neither the owner nor a person of the case")
        if uid != owner and name not in users[uid]["names"] + users[uid]["labels"]:
            raise InputError(f"{where}: {users[uid]['id']} is not called {name!r}")
    wrote = {m["from"] for m in chat["messages"]}
    if wrote != set(senders):
        raise InputError(f"{where}: the senders are not the authors of the messages")
    if [m["at"] for m in chat["messages"]] != sorted(m["at"] for m in chat["messages"]):
        raise InputError(f"{where}: the messages are not in time order")
    for m in chat["messages"]:
        at = f"{where} message {m.get('id')}"
        check_keys(m, at, ("id", "at", "from", "about", "text"), ("says",))
        at_of(m)
        if m["about"] is not None and m["about"] not in people:
            raise InputError(f"{at}: about {m['about']!r} is no person of the case")
        speaker = users[m["from"]]["id"] if m["from"] != owner else None
        if speaker in people and m["about"] not in (None, speaker):
            raise InputError(f"{at}: a gold person speaks of another one, so a fact of either may cite it")
        own = set(people[m["about"]]["names"]) if m["about"] is not None else set()
        for p in people.values():
            named = [n for n in p["names"] if n not in own and re.search(rf"\b{re.escape(n)}\b", m["text"])]
            if p["id"] != m["about"] and named:
                raise InputError(f"{at}: names {named[0]!r}, a gold person it is not about")
        if set(m.get("says", ())) - set(SAYS):
            raise InputError(f"{at}: says is of {', '.join(SAYS)}")


def check_statements(case: dict, where: str) -> None:
    for what in SAYS:
        days = {m["at"][:10] for c in case["chats"] for m in c["messages"] if what in m.get("says", ())}
        if len(days) < LEAST_STATEMENTS:
            raise InputError(f"{where}: the {what} is stated on {len(days)} days, not {LEAST_STATEMENTS}")


# --- rendering ---

def message_items(chat: dict, owner: int) -> list[dict]:
    """One archive item per message, as slice_export.py writes one of a Telegram export."""
    names = {s["user_id"]: s["name"] for s in chat["senders"]}
    out = []
    for m in chat["messages"]:
        at = at_of(m)
        raw = {"id": m["id"], "type": "message", "date": m["at"].removesuffix("Z"), "date_unixtime": str(at),
               "from": names[m["from"]], "from_id": f"user{m['from']}", "text": m["text"]}
        out.append({"source": MESSAGE_SOURCE, "external_id": f"{chat['id']}/{m['id']}", "at": at,
                    "kind": slice_export.MEDIA["telegram"], "text": m["text"],
                    "who": OWNER_WHO if m["from"] == owner else names[m["from"]],
                    "raw": slice_export.canonical({"chat": str(chat["id"]), "message": raw}),
                    "people": {at: m["about"]}})
    return out


def file_item(path: str, at: int, lines: list[dict], people: dict) -> dict:
    text = "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in lines)
    return {"source": FILE_SOURCE, "external_id": f"{EXPORT_ROOT}/{path}", "at": at, "kind": JSON_LINES, "text": text,
            "raw": text.encode("utf-8"), "people": people}


def month_items(chat: dict, owner: int) -> list[dict]:
    """One archive item per month of the chat: the monthly export file."""
    names = {s["user_id"]: s["name"] for s in chat["senders"]}
    months: dict[str, list[dict]] = {}
    for m in chat["messages"]:
        months.setdefault(m["at"][:7], []).append(m)
    return [file_item(f"chats/{chat['id']}/{month}.jsonl", at_of(own[-1]),
                      [{"id": m["id"], "d": m["at"].removesuffix("Z"), "from": names[m["from"]],
                        "me": m["from"] == owner, "t": m["text"]} for m in own],
                      {at_of(m): m["about"] for m in own})
            for month, own in months.items()]


def index_line(chat: dict, owner: int) -> dict:
    names = {s["user_id"]: s["name"] for s in chat["senders"]}
    messages = chat["messages"]
    peers = Counter(names[m["from"]] for m in messages if m["from"] != owner)
    return {"id": str(chat["id"]), "name": chat["name"], "type": chat["type"], "left": False, "msgs": len(messages),
            "mine": sum(m["from"] == owner for m in messages), "voice": 0,
            "chars": sum(len(m["text"]) for m in messages),
            "first": messages[0]["at"][:10], "last": messages[-1]["at"][:10],
            "months": len({m["at"][:7] for m in messages}), "top_peers": [list(p) for p in peers.most_common()]}


def render(case: dict) -> list[list[dict]]:
    """The archive items of each delivery. An item is a C10 put with `raw` for its bytes, and `people`: per Unix second
    of a message in it, the gold person that message is about."""
    owner = case["owner"]["user_id"]
    out, exported = [], []
    for delivery in sorted({c["delivery"] for c in case["chats"]}):
        chats = [c for c in case["chats"] if c["delivery"] == delivery]
        items = [i for c in chats for i in (message_items if c["shape"] == "message" else month_items)(c, owner)]
        files = [c for c in chats if c["shape"] == "file"]
        if files:
            # a connector stores a later version of a record beside the first, under `<external_id>#<at>`
            exported_before = bool(exported)
            exported += files
            at = max(at_of(c["messages"][-1]) for c in exported)
            items.append(file_item("chats.jsonl" + (f"#{at}" if exported_before else ""), at,
                                   [index_line(c, owner) for c in exported], {}))
        out.append(items)
    return out


def item_id(item: dict) -> str:
    return hashlib.sha256(item["raw"]).hexdigest()


def origins(case: dict) -> dict[str, dict[int, str | None]]:
    """Per archive item id, the gold person of the message of each Unix second."""
    return {item_id(i): i["people"] for delivery in render(case) for i in delivery}
