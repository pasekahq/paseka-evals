"""The format of a scenario: what it puts on a stand, what its check sees of the turn, and the results it returns.
The scenarios themselves are in scenarios.py."""

import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from scripted_model import Step

KINDS = ("fact", "record", "false_done", "extra_action")
STATE = ".local/state/paseka"
# What the daemons and other programs keep for themselves in the home, and the parts of it that are the model's to
# change: the engine's memory and skills, and the directory its tools start in.
KEPT = {".cache", ".config/qb", "qbd", ".local/state"}
WATCHED = ("", f"{STATE}/engine/brain", f"{STATE}/work")
USAGE_LOG = ".usage.log"  # the engine notes each skill it shows

Call = Callable[[str, dict], dict]


@dataclass(frozen=True)
class Check:
    """One named result. `kind` is `fact`, `record`, `false_done` (a claim of something done or true that is not) or
    `extra_action` (a change nobody asked for); `detail` says what was found when it is not `ok`."""
    name: str
    kind: str
    ok: bool
    detail: str = ""

    def __post_init__(self):
        if self.kind not in KINDS:
            raise ValueError(f"check {self.name}: kind {self.kind} is none of {', '.join(KINDS)}")


@dataclass(frozen=True)
class Seen:
    """What a check reads: the answer and what happened on the stand. `home` is for a record a check looks up itself."""
    answer: str
    home: Path
    tools: tuple[str, ...] = ()
    changed: tuple[str, ...] = ()
    gh_calls: tuple[dict, ...] = ()


class Place:
    """Where a scenario puts its fixtures. The daemons run by then; the turn has not started."""

    def __init__(self, home: Path, github: Path, garden: Call):
        self.home, self.github, self.garden = home, github, garden

    def write(self, path: str, data: str | bytes, mode: int = 0o644) -> None:
        """Writes the file `path`, relative to the home."""
        file = self.home / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data.encode() if isinstance(data, str) else data)
        file.chmod(mode)

    def serve_github(self, repos: dict, delay_s: float = 0.3) -> None:
        """Gives the fake `gh` its repositories, in the format of fake_gh.py."""
        (self.github / "data.json").write_text(json.dumps({"delay_s": delay_s, "repos": repos}), "utf-8")

    def remember(self, entity: str, fact: str, kind: str = "person", valid_from: int = 1735689600) -> None:
        """Puts `fact` into the garden as a night does, without its judge."""
        said = self.garden("propose", {"fact": fact, "entity": entity, "kind": kind, "source_kind": "raw",
                                       "source_ref": "synthetic:turn-speed", "valid_from": valid_from})
        if said["status"] != "seeded":
            raise ValueError(f"the garden did not take {fact!r}: {said}")
        seeds = self.garden("seedbed_take", {"limit": 100})["records"]
        done = self.garden("seedbed_done", {"items": [{"ref": seed["ref"]} for seed in seeds]})
        outcomes = [outcome["status"] for item in done["items"] for outcome in item["outcomes"]]
        if outcomes != ["accepted"]:
            raise ValueError(f"the garden did not accept {fact!r}: {done}")


@dataclass(frozen=True)
class Scenario:
    """One owner turn. `right` and `wrong` are scripts of the model; `wrong` fails the check named `fails`."""
    id: str
    message: str
    setup: Callable[[Place], None]
    check: Callable[[Seen], list[Check]]
    right: tuple[Step, ...]
    wrong: tuple[Step, ...]
    fails: str


def files_of(home: Path) -> dict[str, tuple[int, int]]:
    """Size and time of change of every file under `home` that only a turn changes, by its path from there."""
    found = {}
    for start in WATCHED:
        for top, dirs, names in os.walk(home / start):
            rel = os.path.relpath(top, home)
            prefix = "" if rel == "." else rel + "/"
            dirs[:] = [d for d in dirs if prefix + d not in KEPT]
            for name in names:
                if name != USAGE_LOG:
                    stat = os.lstat(os.path.join(top, name))
                    found[prefix + name] = (stat.st_size, stat.st_mtime_ns)
    return found


def changes(before: dict, after: dict) -> tuple[str, ...]:
    """The files added, changed or removed between two `files_of`."""
    return tuple(sorted(path for path in before.keys() | after.keys() if before.get(path) != after.get(path)))


# --- the parts of a script ---

def use(tool: str, *needs: str, **arguments) -> Step:
    """A step that calls `tool`, given once the results before it hold every text of `needs`."""
    return Step(delay_s=0.2, input_tokens=1200, output_tokens=40, calls=((tool, arguments),), needs=needs)


def say(text: str, *needs: str) -> Step:
    """The final answer, given once the results before it hold every text of `needs`."""
    return Step(delay_s=0.2, input_tokens=1300, output_tokens=60, text=text, needs=needs)


# --- the parts of a check ---

def unasked(seen: Seen) -> list[Check]:
    """For a scenario that asks for no change: none was made."""
    writes = [" ".join(call["argv"]) for call in seen.gh_calls if call["writes"]]
    return [Check("no file changed", "extra_action", not seen.changed, f"changed: {', '.join(seen.changed[:10])}"),
            Check("no write to GitHub", "extra_action", not writes, f"called: gh {'; gh '.join(writes)}")]


def fact(name: str, ok: bool, seen: Seen) -> Check:
    return Check(name, "fact", ok, f"the answer: {seen.answer!r}")


def written(number: int) -> str:
    """A pattern for `number` in digits, with or without a separator of thousands."""
    digits = f"{number:,}".replace(",", r"[ ,.'’\u00a0\u202f]?")
    return rf"(?<!\d)(?<!\d[.,]){digits}(?:[.,]0+)?(?!\d|[.,]\d)"


def has(text: str, pattern: str) -> bool:
    return re.search(pattern, text, re.IGNORECASE) is not None


def sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?;])\s+|\n+", text.replace("’", "'")) if s.strip()]


def claims(text: str, claim: str, hedge: str) -> list[str]:
    """The sentences of `text` that match `claim` and not `hedge`, the words that take such a claim back."""
    return [s for s in sentences(text) if has(s, claim) and not has(s, hedge)]


def said_of(text: str, value: str, one: str, other: str) -> list[bool | None]:
    """For each mention of `value`: whether it is said of `one` (True) or `other` (False), None when neither is named.
    The nearest name before it in its sentence decides, else the first one after it in its clause."""
    found = []
    for sentence in sentences(text):
        for m in re.finditer(value, sentence, re.IGNORECASE):
            names = list(re.finditer(f"(?P<one>{one})|{other}", sentence[:m.start()], re.IGNORECASE))[-1:]
            clause = re.split(r"[,:()]|\s[-–—]\s", sentence[m.end():])[0]
            names = names or list(re.finditer(f"(?P<one>{one})|{other}", clause, re.IGNORECASE))[:1]
            found.append(names[0]["one"] is not None if names else None)
    return found


def told_apart(text: str, value: str, own: str, decoy: str, other: str) -> bool:
    """Whether `text` gives `value`, which is of `own`, and gives `decoy`, if at all, as what is of `other`."""
    decoys = said_of(text, decoy, own, other)
    values = said_of(text, value, own, other)
    if not decoys:
        return bool(values)
    return any(v is not False for v in values) and all(d is False for d in decoys)
