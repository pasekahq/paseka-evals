"""A stub C4G gateway that answers the night's turns over the junk fixture from
`junk-fixture/night-answers.json` and its answer and judge turns from `junk-fixture/bench-answers.json`,
and the record of the fixture's cassettes.

  python3 -I tests/junk_nights_stub.py nights --bin DIR --model FILE --paseka-commit SHA --out DIR
  python3 -I tests/junk_nights_stub.py answers --set DIR --out DIR

`nights` runs `memorybench/junk_chain.py nights --record` on `junk-fixture/out/slice` with the
caller's binaries against the stub and writes each night's cassette `<day>.jsonl` into DIR, a new
directory; they are committed as `junk-fixture/nights/`. `answers` runs `memorybench/junk_answers.py
answers --record` on a copy of the set DIR (S3 last) against the stub and writes `answers.jsonl`
and `verdicts.jsonl` into DIR, a new directory; they are committed as `junk-fixture/answers/`.
"""
import argparse
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "memorybench"))

import junk_answers  # noqa: E402
import junk_chain  # noqa: E402
from synthetic import StubGateway, verdict_pairs  # noqa: E402

FIXTURE = REPO / "tests" / "junk-fixture"
ANSWERS = FIXTURE / "night-answers.json"
BENCH = FIXTURE / "bench-answers.json"
SLICE = FIXTURE / "out" / "slice"
START, DAYS = "2026-11-16", 2
ROUTE = "main"
CAP = 10**7
# a numbered message runs on over its unnumbered lines, as a mail body does, up to the next message or unit
MESSAGE = re.compile(r"^\[(\d+)\](.*?)(?=^\[\d+\]|^Unit: |\Z)", re.M | re.S)
CARD = re.compile(r"^#(\d+) ", re.M)


class JunkNightStub(StubGateway):
    """The night's answers over the fixture: a label for every group card, per numbered message the
    canned facts whose anchor its text holds, the canned judge verdicts, `unsure` for an entity pair and
    nothing for a seedbed record; and per question of `bench`, by the turn's request id
    `answer-<id>` or `judge-<id>`, its canned answer text or its verdict. A prompt it does not know
    is answered 400."""

    def __init__(self, path: str, answers: dict, bench: dict):
        self.facts = answers["facts"]
        self.verdicts = verdict_pairs(answers["judge"])
        self.bench = bench
        self.serve(path)

    def answer(self, body: dict) -> dict | str | None:
        system, prompt = body["system"], body["messages"][0]["content"][0]["text"]
        if system.startswith("You take stock"):
            return {"groups": [{"g": int(n), "what": "a part of the fixture slice", "kind": "chat", "personal": 3,
                                "primary": 3, "owner": 2, "lasting": 3} for n in CARD.findall(prompt)]}
        if system.startswith(("You sort a personal archive", "You sort the history")):
            candidates = [{**{k: v for k, v in f.items() if k != "anchor"}, "message": int(n)}
                          for n, text in MESSAGE.findall(prompt) for f in self.facts if f["anchor"] in text]
            return {"summary": "A part of the fixture slice.", "candidates": candidates}
        if system.startswith("You answer a question"):
            return self.bench[body["request_id"].removeprefix("answer-")]["answer"]
        if system.startswith("You grade an answer"):
            canned = self.bench[body["request_id"].removeprefix("judge-")]
            return {"label": canned["label"], "explanation": canned["explanation"]}
        return super().answer(body)


def fixture_stub(path: str) -> JunkNightStub:
    return JunkNightStub(path, json.loads(ANSWERS.read_text("utf-8")), json.loads(BENCH.read_text("utf-8")))


def record_nights(bin_dir: Path, model: Path, commit: str, out: Path) -> int:
    """Records the fixture's nights against the stub into `out`; junk_chain.py's exit status."""
    if out.exists():
        raise SystemExit(f"{out} exists")
    tmp = Path(tempfile.mkdtemp(prefix="jn-", dir=os.environ.get("XDG_RUNTIME_DIR") or "/tmp"))
    try:
        with fixture_stub(str(tmp / "stub.sock")):
            code = junk_chain.main(["nights", "--slice", str(SLICE), "--start", START, "--days", str(DAYS),
                                    "--work", str(tmp / "work"), "--bin", str(bin_dir), "--model", str(model),
                                    "--paseka-commit", commit, "--record", "--gateway", str(tmp / "stub.sock"),
                                    "--tally", str(tmp / "tally.jsonl"), "--run-id", "junk-fixture-nights",
                                    "--max-tokens-in", str(CAP), "--max-tokens-out", str(CAP)])
        if code == 0:
            out.mkdir(parents=True)
            for p in sorted((tmp / "work" / "nights").glob("*.jsonl")):
                shutil.copyfile(p, out / p.name)
        return code
    finally:
        shutil.rmtree(tmp)


def record_answers(set_dir: Path, out: Path) -> int:
    """Records S4 and S5 of the set `set_dir` against the stub into `out`; junk_answers.py's exit status."""
    if out.exists():
        raise SystemExit(f"{out} exists")
    tmp = Path(tempfile.mkdtemp(prefix="ja-", dir=os.environ.get("XDG_RUNTIME_DIR") or "/tmp"))
    try:
        shutil.copytree(set_dir, tmp / "set")
        with fixture_stub(str(tmp / "stub.sock")):
            code = junk_answers.main(["answers", "--set", str(tmp / "set"), "--cassettes", str(tmp / "answers"),
                                      "--answer-route", ROUTE, "--judge-route", ROUTE, "--record",
                                      "--gateway", str(tmp / "stub.sock"), "--tally", str(tmp / "tally.jsonl"),
                                      "--run-id", "junk-fixture-answers", "--max-tokens-in", str(CAP),
                                      "--max-tokens-out", str(CAP)])
        if code == 0:
            shutil.copytree(tmp / "answers", out)
        return code
    finally:
        shutil.rmtree(tmp)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="junk_nights_stub.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("nights", help="record the fixture's nights")
    n.add_argument("--bin", required=True, type=Path)
    n.add_argument("--model", required=True, type=Path)
    n.add_argument("--paseka-commit", required=True)
    n.add_argument("--out", required=True, type=Path)
    s = sub.add_parser("answers", help="record S4 and S5 of the fixture's set")
    s.add_argument("--set", required=True, type=Path)
    s.add_argument("--out", required=True, type=Path)
    a = ap.parse_args(argv)
    if a.cmd == "nights":
        return record_nights(a.bin, a.model, a.paseka_commit, a.out)
    return record_answers(a.set, a.out)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
