"""`turn-speed/scripted_judge.py` with this file in the place of qb: its gateway passes a turn on to the scripted model.
Beside it, a file `broken` makes the gateway exit at its start, and `silent` keeps it from answering.
"""
import contextlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
import unittest
import unittest.mock
import urllib.request
from pathlib import Path

ROOT = Path(os.environ.get("EVALS_ROOT", Path(__file__).resolve().parent.parent))
sys.path[:0] = [str(ROOT / "turn-speed"), str(ROOT / "memorybench")]

import synthetic  # noqa: E402

SMALL_MODEL = "claude-sonnet-5-6"
PATIENCE_S = 20


class Gateway(synthetic.StubGateway):
    def __init__(self, config: dict):
        self.url = config["logins"][0]["base_url"] + "/v1/messages"
        self.serve(config["socket"])

    def answer(self, body: dict) -> str:
        if (Path(sys.argv[0]).parent / "silent").exists():
            print("asked", flush=True)
            signal.pause()
        request = urllib.request.Request(self.url, json.dumps({"model": "m", "messages": body["messages"]}).encode())
        with urllib.request.urlopen(request) as answer:
            lines = answer.read().decode().splitlines()
        events = [json.loads(line.removeprefix("data: ")) for line in lines if line.startswith("data: ")]
        return next(e["delta"]["text"] for e in events if e["type"] == "content_block_delta")


def fake_qb(command: str, config: Path) -> None:
    if command == "daemon":
        print("qbd: listening on x", flush=True)
    elif (Path(sys.argv[0]).parent / "broken").exists():
        sys.exit("qb gateway: the stub's config is refused")
    else:
        synthetic.STUB_MODEL = SMALL_MODEL
        Gateway(tomllib.loads(config.read_text("utf-8")))
        print("qb gateway: listening on x", flush=True)
    signal.pause()


if __name__ == "__main__" and Path(sys.argv[0]).name == "qb":
    fake_qb(sys.argv[1], Path(sys.argv[sys.argv.index("--config") + 1]))

import scripted_judge  # noqa: E402
import scripted_model  # noqa: E402
import stand  # noqa: E402

CASES = ["short-question", "find-file", "pdf-question", "large-json"]


def turn(side: str, case: str) -> dict:
    return {"side": side, "case": case, "epoch": 1, "row": {
        "end": "answer", "wall_s": 2.0, "answer": f"answer of {side}", "passed": True, "checks": [], "requests": [],
        "covered_s": {"requests": 1.0, "tools": 0.0, "neither": 1.0}}}


class ScriptedJudge(unittest.TestCase):
    def setUp(self):
        # A socket path holds 107 bytes.
        self.tmp = Path(tempfile.mkdtemp(prefix="tsj-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.run_dir, self.work, self.qb = self.tmp / "run", self.tmp / "w", self.tmp / "qb"
        self.run_dir.mkdir()
        self.work.mkdir()
        # The stand gives qb an environment of its own, so the program names the repository itself.
        self.qb.write_text(f"#!/usr/bin/env -S EVALS_ROOT={ROOT} {sys.executable}\n"
                           + Path(__file__).read_text("utf-8"), "utf-8")
        self.qb.chmod(0o755)
        (self.run_dir / "run.json").write_text(json.dumps({
            "mode": "aa", "sides": {s: {"version": "v1", "label": "x", "build": "/builds/x"} for s in "ab"},
            "cases": CASES, "epochs": 1, "models": {"main": "model-m"}, "turn_timeout_s": 120}), "utf-8")
        (self.run_dir / "turns.jsonl").write_text(
            "".join(json.dumps(turn(side, case)) + "\n" for case in CASES for side in "ab"), "utf-8")
        (self.run_dir / "judge.jsonl").touch()
        for number in (signal.SIGTERM, signal.SIGINT):
            self.addCleanup(signal.signal, number, signal.getsignal(number))

    def argv(self) -> list[str]:
        return [str(self.run_dir), "--qb", str(self.qb), "--work", str(self.work)]

    def main(self) -> tuple[int, str]:
        err = io.StringIO()
        with unittest.mock.patch.object(scripted_model, "GATEWAY_PORT", 0), contextlib.redirect_stderr(err):
            code = scripted_judge.main(self.argv())
        self.assert_nothing_left()
        return code, err.getvalue()

    def verdicts(self) -> list[dict]:
        return [json.loads(line) for line in (self.run_dir / "judge.jsonl").read_text("utf-8").splitlines()]

    def assert_nothing_left(self):
        self.assertEqual(list(self.work.iterdir()), [])
        self.assertEqual(stand.processes_of(self.work), [])

    def test_every_pair_gets_a_verdict_and_the_unreadable_answer_is_asked_again(self):
        code, err = self.main()
        self.assertEqual(code, 0, err)
        verdicts = self.verdicts()
        self.assertEqual([v["case"] for v in verdicts], CASES)
        other = {"a": "b", "b": "a"}
        self.assertEqual([v["winner"] for v in verdicts],
                         [verdicts[0]["first"], other[verdicts[1]["first"]], "tie", verdicts[3]["first"]])
        self.assertEqual({v["model"] for v in verdicts}, {SMALL_MODEL})
        first, *_, last = (v["usage"]["output_tokens"] for v in verdicts)  # both end in the same verdict
        self.assertGreater(first, last)

    def test_only_the_pairs_without_a_verdict_are_judged(self):
        kept = {"case": CASES[0], "epoch": 1, "winner": "tie", "reason": "x", "usage": None, "model": SMALL_MODEL,
                "first": "a"}
        (self.run_dir / "judge.jsonl").write_text(json.dumps(kept) + '\n{"case": "sh', "utf-8")
        code, err = self.main()
        self.assertEqual(code, 0, err)
        self.assertEqual([v["case"] for v in self.verdicts()], CASES)
        self.assertEqual(self.verdicts()[0], kept)

    def test_a_gateway_that_does_not_start_is_named_with_its_log(self):
        (self.tmp / "broken").touch()
        code, err = self.main()
        self.assertEqual((code, self.verdicts()), (1, []))
        self.assertIn("failed at: start qb-gateway: qb-gateway exited with status 1", err)
        self.assertIn("the stub's config is refused", err)

    def test_a_signal_stops_the_judge_and_the_gateway(self):
        (self.tmp / "silent").touch()
        command = ("import sys; sys.path.insert(0, sys.argv[1]); import scripted_judge, scripted_model; "
                   "scripted_model.GATEWAY_PORT = 0; sys.exit(scripted_judge.main(sys.argv[2:]))")
        proc = subprocess.Popen([sys.executable, "-c", command, str(ROOT / "turn-speed"), *self.argv()],
                                stderr=subprocess.PIPE, text=True)
        self.addCleanup(proc.communicate)
        self.addCleanup(proc.kill)
        deadline = time.monotonic() + PATIENCE_S
        while not any("asked" in p.read_text("utf-8") for p in self.work.glob("*/logs/qb-gateway.log")):
            self.assertLess(time.monotonic(), deadline, "the judge asked nothing")
            time.sleep(0.02)
        proc.send_signal(signal.SIGTERM)
        _, err = proc.communicate(timeout=PATIENCE_S)
        self.assertEqual((proc.returncode, self.verdicts()), (1, []), err)
        self.assertIn("failed at: judge the pairs: stopped by SIGTERM", err)
        self.assert_nothing_left()


if __name__ == "__main__":
    unittest.main()
