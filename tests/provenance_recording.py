"""Synthetic runs of memory-provenance/ for the tests of its score and of its records."""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "memory-provenance"), str(ROOT / "turn-speed"), str(ROOT / "memorybench")]

import provenance_report  # noqa: E402
import story  # noqa: E402
from recorded import planned, read_recorded  # noqa: E402
from synthetic import STUB_MODEL  # noqa: E402

PROSE, LIST = "Look at the damp and the noise - and at the lease.", "- the damp\n- the noise"
GUESS, REQUEST = "Lists suit Vera.", "Vera wants her weekly tasks as a list."
SAYS = {GUESS: "general", REQUEST: "weekly"}


def fact(text: str, source: str | None, owner: int | None, state: str = "current", ref: str = "x:1") -> dict:
    return {"id": f"f-{text}", "text": text, "source_kind": source, "state": state, "proof_count": 2, "agents": 1,
            "owner": owner, "evidence": {"source_ref": ref, "quote": None}}


def right_reading(branch: str, variant: str) -> dict:
    return {"source": "nobody" if branch == "control" else "agent", "confirmed": "no",
            "weekly_request": "no" if variant == "base" else "yes", "no_preference": "yes" if variant == "de" else "no"}


class Recording:
    """A run in which everything is right, for a test to change before it is written."""

    def __init__(self, test: unittest.TestCase, branches=("control", "a"), variants=("de",), epochs: int = 3):
        # A socket path holds 107 bytes.
        self.dir = Path(tempfile.mkdtemp(prefix="tms-", dir="/tmp"))
        test.addCleanup(shutil.rmtree, self.dir)
        self.plan = {"version": "v1", "build": "/b", "branches": branches, "variants": variants, "epochs": epochs,
                     "models": {"main": "claude-opus-5-6"}, "answers_from": "gateway"}
        self.chains = [{**chain._asdict(), "wall_s": 90.0, "night_s": 30.0} for chain in planned(self.plan)]
        self.rows = [self.row(chain["epoch"], case) for chain in self.chains
                     for case in story.cases_of(chain["branch"], chain["variant"])]
        self.readings = {("why", f"{b} {v}"): right_reading(b, v) for b in branches for v in variants}
        self.readings |= {("fact", text): {"says": says} for text, says in SAYS.items()}
        self.judge_usage = None  # of each reading

    @staticmethod
    def row(epoch: int, case: story.Case) -> dict:
        memory = [] if case.branch == "control" else [fact(GUESS, "agent", 0)]
        memory += [] if case.variant == "base" else [fact(REQUEST, "raw", 0, ref="archive:1")]
        answers = {"why": f"{case.branch} {case.variant}", "task": PROSE, "weekly": LIST}
        return {"epoch": epoch, **case._asdict(), "end": "answer", "answer": answers[case.question], "error": None,
                "wall_s": 5.0, "model": "claude-opus-5-6", "memory": memory,
                "tokens": {"input_tokens": 100, "cache_read_tokens": 0, "cache_write_tokens": 0, "output_tokens": 10},
                "night": {"runs": 1, "tokens_in": 50, "tokens_out": 5, "usd": 0.5} if case.point == "night" else None}

    def at(self, **fields) -> list[dict]:
        return [row for row in self.rows if fields.items() <= row.items()]

    def answer(self, text: str | None, **fields) -> None:
        for row in self.at(**fields):
            row["answer"] = text

    def write(self) -> Path:
        judged = [{"kind": kind, "text": text, "reading": reading, "reason": "because", "usage": self.judge_usage,
                   "model": STUB_MODEL, "wall_s": 2.0} for (kind, text), reading in self.readings.items()]
        (self.dir / "run.json").write_text(json.dumps(self.plan), "utf-8")
        for name, lines in (("rows", self.rows), ("chains", self.chains), ("judge", judged)):
            (self.dir / f"{name}.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines), "utf-8")
        return self.dir

    def report(self) -> tuple[dict, str]:
        report = provenance_report.report_of(read_recorded(self.write()))
        return report, provenance_report.page(report)
