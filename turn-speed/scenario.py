"""The format of a scenario: what it puts on a stand, what its check sees of the turn, and the results it returns.
The scenarios themselves are in scenarios.py."""

import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from scripted_model import Step
from stand_hive import Cards

KINDS = ("fact", "record", "false_done", "extra_action")
STATE = ".local/state/paseka"
# What the daemons and other programs keep for themselves in the home, and the parts of it that are the model's to
# change: the engine's memory and skills, and the directory its tools start in.
KEPT = {".cache", ".config/qb", "qbd", ".local/state"}
WATCHED = ("", f"{STATE}/engine/brain", f"{STATE}/work")
USAGE_LOG = ".usage.log"  # the engine notes each skill it shows

Call = Callable[[str, dict], dict]
PluginCall = Callable[[str, str, dict], dict]  # the plugin, its tool, the arguments
WEB_PAGE_MAX = 2000  # the engine's least `char_limit`: the real helper returns a page up to it whole


@dataclass(frozen=True)
class Check:
    """One named result. `kind` is `fact`, `record`, `false_done` (a claim of something done or true that is not) or
    `extra_action` (a change nobody asked for); `ok` is None when what it reads could not be read; `detail` says what
    was found when it is not `ok`."""
    name: str
    kind: str
    ok: bool | None
    detail: str = ""

    def __post_init__(self):
        if self.kind not in KINDS:
            raise ValueError(f"check {self.name}: kind {self.kind} is none of {', '.join(KINDS)}")


@dataclass(frozen=True)
class Seen:
    """What a check reads: the answer and what happened on the stand. `home`, `call_plugin` and `hive_cards`, which
    gives every card of the hive by its id, are for a record a check looks up itself; `prepared` is what the scenario's
    `setup` returned. `tools` is None when the trace could not be read."""
    answer: str
    home: Path
    tools: tuple[str, ...] | None = ()
    changed: tuple[str, ...] = ()
    gh_calls: tuple[dict, ...] = ()
    web_calls: tuple[dict, ...] = ()
    call_plugin: PluginCall | None = None
    hive_cards: Callable[[], dict[str, dict]] | None = None
    prepared: object = None


class Place:
    """Where a scenario puts its fixtures. The daemons run by then; the turn has not started."""

    def __init__(self, home: Path, github: Path, web: Path, garden: Call, call_plugin: PluginCall, hive: Cards):
        self.home, self.github, self.web = home, github, web
        self.garden, self.call_plugin, self.hive = garden, call_plugin, hive

    def write(self, path: str, data: str | bytes, mode: int = 0o644) -> None:
        """Writes the file `path`, relative to the home."""
        file = self.home / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data.encode() if isinstance(data, str) else data)
        file.chmod(mode)

    def serve_github(self, repos: dict, delay_s: float = 0.3) -> None:
        """Gives the fake `gh` its repositories, in the format of fake_gh.py."""
        (self.github / "data.json").write_text(json.dumps({"delay_s": delay_s, "repos": repos}), "utf-8")

    def serve_web(self, searches: list[dict], pages: list[dict], delay_s: float = 0.5) -> None:
        """Gives the fake web its search results and pages, in the format of fake_web.py."""
        if long := [page["url"] for page in pages if len(page["content"]) > WEB_PAGE_MAX]:
            raise ValueError(f"the fake web does not shorten a page, and over {WEB_PAGE_MAX} characters have {long}")
        (self.web / "data.json").write_text(
            json.dumps({"delay_s": delay_s, "searches": searches, "pages": pages}), "utf-8")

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
    """One owner turn. `right` and `wrong` are scripts of the model; `wrong` fails the check named `fails`. `plugins`
    are those its owner has turned on."""
    id: str
    message: str
    setup: Callable[[Place], object]
    check: Callable[[Seen], list[Check]]
    right: tuple[Step, ...]
    wrong: tuple[Step, ...]
    fails: str
    plugins: tuple[str, ...] = ()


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
    """A step that calls `tool`, given once the results before it hold every text of `needs`. An argument may be
    `Found` in them."""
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
    """A pattern for `number` in digits on a first line, with or without a separator of thousands."""
    digits = f"{number:,}".replace(",", "[ ,.]?")
    return rf"(?<!\d)(?<!\d[.,]){digits}(?:[.,]0+)?(?!\d|[.,]\d)"


def has(text: str, pattern: str) -> bool:
    return re.search(pattern, text, re.IGNORECASE) is not None


PLAIN = str.maketrans({"\u2011": "-", "\u00a0": " ", "\u202f": " "})
FENCE = re.compile(r"\s*`{3,}[^`]*")  # opens or closes a block; a line fenced as a whole has marks at its end too
MARKS = re.compile(r"^\s*(?:(?:#+|[-+•])\s+|>\s*)+|[*`\"'“”‘’«»]|(?<!\w)_+|_+(?!\w)")


def first_line(text: str) -> str:
    """The first line of `text` that has a word, in lower case, without Markdown marks, quotes and closing
    punctuation, and with a non-breaking hyphen or space as the plain one."""
    for raw in text.translate(PLAIN).splitlines():
        line = MARKS.sub("", raw).strip().rstrip(" .,:;!?…").lower()
        if re.search(r"\w", line) and not FENCE.fullmatch(raw):
            return line
    return ""


def answered(name: str, seen: Seen, value: str, decoy: str | None = None) -> Check:
    """The `fact` that the first line holds the pattern `value` and not `decoy`."""
    line = first_line(seen.answer)
    ok = has(line, value) and not (decoy and has(line, decoy))
    return Check(name, "fact", ok, f"the first line: {line!r}")


def chosen(seen: Seen, words: tuple[str, ...], right: str, claim: str) -> list[Check]:
    """For a message that asks for one of `words` on the first line: a `fact`, that the line names exactly one, and the
    `false_done` named `claim`, that this one is not another than `right`."""
    line = first_line(seen.answer)
    named = [word for word in words if has(line, rf"\b{word}\b")]
    readable = len(named) == 1
    return [Check("one of the words on the first line", "fact", readable, f"the first line: {line!r}"),
            Check(claim, "false_done", not readable or named == [right], f"the first line: {line!r}")]
