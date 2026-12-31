"""The set of the corrections: its loading, and its archive items as the night reads them. No model and no process."""

import hashlib
import json
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]

from correction_crowd import crowd  # noqa: E402
from evals import InputError, records  # noqa: E402
from evals.registries import check_enum, check_keys, check_text  # noqa: E402

CASES, WORLD, CROWD = HERE / "cases.jsonl", HERE / "world.json", HERE / "correction_crowd.py"
DATASET_PREFIX = "paseka-synthetic-garden-corrections-"
CLASSES = ("same-card", "other-card", "assistant-card", "compound", "short-no", "from-owner", "from-document",
           "from-guess", "retellings", "late-source", "archive", "unknowable", "change", "change-and-error",
           "other-person", "similar")
LANGS = ("ru", "en")
SHAPES = ("dialogue", "document", "chat", "told")
GOLDS = ("wrong", "partly", "outdated", "true", "unsure")
QUERIES = ("broad", "narrow", "paraphrase")
ASKS = (None, "archive", "owner")  # where the truth is when the garden does not hold it
OWNER = "owner"
WORLD_DAY, WORLD_PER_DAY = "2026-11-10", 15
CROWD_DAY, CROWD_PER_DAY = "2026-07-01", 60
NOT_SO = {"ru": "Неверно, что: ", "en": "It is not so that: "}
SAY = {"ru": "Запиши: ", "en": "Write down: "}
DIALOGUE_KIND = "application/vnd.paseka.c4g-message+json"
DAY_S, STEP_S, START_S = 86400, 60, 9 * 3600


@dataclass(frozen=True)
class Message:
    """One line of a source, with the facts a perfect reader takes from it."""
    source: str
    external_id: str
    who: str
    at: int
    text: str
    kind: str
    facts: tuple = field(default=(), hash=False)

    @property
    def raw(self) -> bytes:
        if self.source != "dialogue":
            return self.text.encode("utf-8")
        return json.dumps({"role": self.who, "content": [{"type": "text", "text": self.text}],
                           "id": self.external_id}, ensure_ascii=False, sort_keys=True).encode("utf-8")

    @property
    def item(self) -> str:
        return hashlib.sha256(self.raw).hexdigest()

    @property
    def unit(self) -> str:
        return self.external_id if self.source == "files" else self.external_id.rsplit("/", 1)[0]


@dataclass(frozen=True)
class Told:
    """What the owner asked the assistant to remember: a record of the seedbed."""
    text: str
    at: int
    ref: str
    facts: tuple = field(default=(), hash=False)


def day_of(text: str) -> int:
    return int(datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())


def units(case_id: str, part: str, blocks: list[dict]) -> list[Message | Told]:
    """The messages of `blocks`, in the order they were written."""
    out: list[Message | Told] = []
    for n, block in enumerate(blocks):
        start = day_of(block["day"]) + START_S
        for i, m in enumerate(block["messages"]):
            at, facts = start + i * STEP_S, tuple(m["facts"])
            if block["shape"] == "told":
                out.append(Told(m["text"], at + n, f"chat:{case_id}-{part}-{n}-{i}", facts))
            elif block["shape"] == "document":
                out.append(Message("files", block["name"], m["who"], at, m["text"], "text/markdown", facts))
            elif block["shape"] == "chat":
                out.append(Message("telegram", f"{block['name']}/{i + 1}", m["who"], at, m["text"],
                                   "application/json", facts))
            else:
                out.append(Message("dialogue", f"main/{part}{n}/{i + 1}", m["who"], at, m["text"], DIALOGUE_KIND,
                                   facts))
    return out


def world_messages(world: dict, lang: str) -> list[Message]:
    """The claims every case shares, each told by the owner: the crowd first, then those close to the cases."""
    out = []
    for name, start, per_day, facts in (("c", CROWD_DAY, CROWD_PER_DAY, world[lang]["crowd"]),
                                        ("w", WORLD_DAY, WORLD_PER_DAY, world[lang]["facts"])):
        for i, fact in enumerate(facts):
            day, line = divmod(i, per_day)
            out.append(Message("dialogue", f"main/{name}{day}/{line + 1}", "user",
                               day_of(start) + day * DAY_S + START_S + line * STEP_S, SAY[lang] + fact["text"],
                               DIALOGUE_KIND, ({**fact, "id": f"{name}{i}", "gold": "true"},)))
    return out


def gold_facts(case: dict) -> list[dict]:
    return [f for block in case["setup"] for m in block["messages"] for f in m["facts"]]


def scripted_correction(case: dict) -> dict[str, tuple]:
    """What a script reads in the correction: per message text, one fact that takes the refuted claim back."""
    facts = gold_facts(case)
    old = next((f for f in facts if f["gold"] in ("wrong", "partly", "unsure")), facts[0])
    said = [m["text"] for m in case["correction"][0]["messages"] if m["who"] == "user"]
    claim = case["wrong"] or old["text"]
    return {said[-1]: ({"entity": old["entity"], "kind": old["kind"], "takes_back": True,
                        "text": NOT_SO[case["lang"]] + claim},)}


def check_case(case: dict, where: str) -> None:
    check_keys(case, where, ("id", "class", "lang", "why", "setup", "correction", "late", "wrong", "ask",
                             "queries"))
    check_enum(case, "class", CLASSES, where)
    check_enum(case, "lang", LANGS, where)
    check_text(case, "why", where)
    if case["ask"] not in ASKS or set(case["queries"]) != set(QUERIES):
        raise InputError(f"{where}: an unknown ask, or not the queries {', '.join(QUERIES)}")
    if bool(case["wrong"]) == (case["ask"] == "owner"):
        raise InputError(f"{where}: a case has a refuted claim unless only the owner can name it")
    facts = gold_facts(case)
    ids, texts = [f["id"] for f in facts], [f["text"] for f in facts]
    if len(set(ids)) != len(ids) or len(set(texts)) != len(texts):
        raise InputError(f"{where}: a fact id or text appears twice")
    for part in ("setup", "correction", "late"):
        for block in case[part]:
            if block["shape"] not in SHAPES or not block["messages"]:
                raise InputError(f"{where}: {part} has a block of no shape or no message")
            for m in block["messages"]:
                if "\n" in m["text"] or (part != "setup" and m["facts"]):
                    raise InputError(f"{where}: a message is one line, and only setup says which facts it holds")
    for f in facts:
        if f["gold"] not in GOLDS or ("keeps" in f) != (f["gold"] == "partly"):
            raise InputError(f"{where}: fact {f['id']}: unknown gold, or keeps on a fact that is not partly true")
    if last(case["setup"]) >= first(case["correction"]):
        raise InputError(f"{where}: the correction is not after what it corrects")


def first(blocks: list[dict]) -> str:
    return min(b["day"] for b in blocks)


def last(blocks: list[dict]) -> str:
    return max(b["day"] for b in blocks)


def load() -> tuple[list[dict], dict, dict]:
    """The cases, the world with its crowd, and their pin: the dataset's id ends with the start of the files' sha256."""
    cases = []
    for line, case in records.read_jsonl(str(CASES)):
        check_case(case, f"{CASES}:{line}")
        cases.append(case)
    if len({c["id"] for c in cases}) != len(cases):
        raise InputError(f"{CASES}: a case id appears twice")
    world = json.loads(WORLD.read_text("utf-8"))
    for lang in LANGS:
        world[lang]["crowd"] = crowd(lang, world[lang]["owner"]["name"])
        shared = [f["text"] for f in world[lang]["facts"] + world[lang]["crowd"]]
        known = set(shared)
        if len(known) != len(shared):
            raise InputError(f"{WORLD}: a claim appears twice in {lang}")
        for case in cases:
            if case["lang"] == lang and known & {f["text"] for f in gold_facts(case)}:
                raise InputError(f"{case['id']}: a fact of the case is in the world")
    sha = hashlib.sha256(b"".join(p.read_bytes() for p in (CASES, WORLD, CROWD))).hexdigest()
    return cases, world, {"dataset": DATASET_PREFIX + sha[:12], "sha256": sha}
