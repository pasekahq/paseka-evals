"""A stub C4G gateway that answers the night's turns over the junk fixture from
`junk-fixture/night-answers.json`, and the record of the fixture's night cassettes.

  python3 -I tests/junk_nights_stub.py --bin DIR --model FILE --paseka-commit SHA --out DIR

runs `memorybench/junk_chain.py nights --record` on `junk-fixture/out/slice` with the caller's
binaries against the stub and writes each night's cassette `<day>.jsonl` into DIR, a new
directory; they are committed as `junk-fixture/nights/`.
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

import junk_chain  # noqa: E402
from synthetic import StubGateway, verdict_pairs  # noqa: E402

FIXTURE = REPO / "tests" / "junk-fixture"
ANSWERS = FIXTURE / "night-answers.json"
SLICE = FIXTURE / "out" / "slice"
START, DAYS = "2026-11-16", 2
CAP = 10**7
# a numbered message runs on over its unnumbered lines, as a mail body does, up to the next message or unit
MESSAGE = re.compile(r"^\[(\d+)\](.*?)(?=^\[\d+\]|^Unit: |\Z)", re.M | re.S)
CARD = re.compile(r"^#(\d+) ", re.M)


class JunkNightStub(StubGateway):
    """The night's answers over the fixture: a label for every group card, per numbered message the
    canned facts whose anchor its text holds, the canned judge verdicts, `unsure` for an entity pair and
    nothing for a seedbed record. A prompt it does not know is answered 400."""

    def __init__(self, path: str, answers: dict):
        self.facts = answers["facts"]
        self.verdicts = verdict_pairs(answers["judge"])
        self.serve(path)

    def answer(self, body: dict) -> dict | None:
        system, prompt = body["system"], body["messages"][0]["content"][0]["text"]
        if system.startswith("You take stock"):
            return {"groups": [{"g": int(n), "what": "a part of the fixture slice", "kind": "chat", "personal": 3,
                                "primary": 3, "owner": 2, "lasting": 3} for n in CARD.findall(prompt)]}
        if system.startswith(("You sort a personal archive", "You sort the history")):
            candidates = [{**{k: v for k, v in f.items() if k != "anchor"}, "message": int(n)}
                          for n, text in MESSAGE.findall(prompt) for f in self.facts if f["anchor"] in text]
            return {"summary": "A part of the fixture slice.", "candidates": candidates}
        return super().answer(body)


def record(bin_dir: Path, model: Path, commit: str, out: Path) -> int:
    """Records the fixture's nights against the stub into `out`; junk_chain.py's exit status."""
    if out.exists():
        raise SystemExit(f"{out} exists")
    tmp = Path(tempfile.mkdtemp(prefix="jn-", dir=os.environ.get("XDG_RUNTIME_DIR") or "/tmp"))
    try:
        with JunkNightStub(str(tmp / "stub.sock"), json.loads(ANSWERS.read_text("utf-8"))):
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


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="junk_nights_stub.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("--bin", required=True, type=Path)
    ap.add_argument("--model", required=True, type=Path)
    ap.add_argument("--paseka-commit", required=True)
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args(argv)
    return record(a.bin, a.model, a.paseka_commit, a.out)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
