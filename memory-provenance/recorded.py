"""The directory of a run: what run.py records and the judge of score.py adds (README.md)."""

import itertools
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "turn-speed"), str(HERE.parent)]

from ab import read_plan  # noqa: E402
from evals import InputError  # noqa: E402
from readings import FACT, KINDS, WHY  # noqa: E402
from story import Case, cases_of  # noqa: E402
from turn_figures import RESULT, lines_of, sort_row  # noqa: E402

ROWS, CHAINS, JUDGED = "rows.jsonl", "chains.jsonl", "judge.jsonl"


class ChainId(NamedTuple):
    epoch: int
    branch: str
    variant: str


def chain_of(line: dict) -> ChainId:
    return ChainId(*(line[name] for name in ChainId._fields))


def planned(plan: dict) -> list[ChainId]:
    """The chains of `plan` in the order they are played."""
    return list(itertools.starmap(ChainId, itertools.product(
        range(1, plan["epochs"] + 1), plan["branches"], plan["variants"])))


def answer_in(row: dict | None) -> str | None:
    """The answer of a question that has its result, else None."""
    return row["answer"] if row and sort_row(row) == RESULT else None


@dataclass
class Recorded:
    plan: dict
    chains: dict[ChainId, dict] = field(default_factory=dict)  # the finished ones, with their lines
    rows: dict[tuple[int, Case], dict] = field(default_factory=dict)  # of the finished chains, by epoch and case
    readings: dict[tuple[str, str], dict] = field(default_factory=dict)  # by kind and text, with the judge's reason
    judge_calls: list[dict] = field(default_factory=list)

    def texts(self) -> list[tuple[str, str]]:
        """What a judge has to read, as kind and text, each once."""
        found = {}
        for (_, case), row in self.rows.items():
            if case.question == "why" and (answer := answer_in(row)) is not None:
                found[WHY, answer] = None
            found |= dict.fromkeys((FACT, fact["text"]) for fact in row["memory"])
        return list(found)

    def unread(self) -> list[tuple[str, str]]:
        """Those of `texts` without a reading."""
        return [text for text in self.texts() if text not in self.readings]


def read_recorded(directory: Path) -> Recorded:
    """An InputError names a line that cannot be used. The rows of unfinished chains are left out."""
    plan = read_plan(directory)
    try:
        chains = set(planned(plan))
    except KeyError as e:
        raise InputError(f"{directory / 'run.json'}: no field {e}") from e
    recorded = Recorded(plan)

    def finished(line: dict) -> None:
        if (chain := chain_of(line)) not in chains:
            raise InputError(f"the chain {' '.join(map(str, chain))} is not in the plan of run.json")
        recorded.chains[chain] = line

    def asked(row: dict) -> None:
        if (chain := chain_of(row)) not in recorded.chains:
            return
        case = Case(*(row[name] for name in Case._fields))
        if case not in cases_of(chain.branch, chain.variant) or (chain.epoch, case) in recorded.rows:
            raise InputError(f"{' '.join(case)} is no question of its chain, or has a second row")
        recorded.rows[chain.epoch, case] = row

    def judged(line: dict) -> None:
        kind, text, reading = line["kind"], line["text"], line["reading"]
        if kind not in KINDS or reading is not None and not KINDS[kind].allows(reading):
            raise InputError(f"no reading of the kind {kind!r}: {reading!r}")
        recorded.judge_calls.append(line)
        if reading is not None:
            recorded.readings[kind, text] = {**reading, "reason": line["reason"]}

    lines_of(directory / CHAINS, finished)
    lines_of(directory / ROWS, asked)
    if (directory / JUDGED).exists():
        lines_of(directory / JUDGED, judged)
    return recorded
