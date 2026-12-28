"""`turn-speed/ab.py` with this file in the place of stand.py and a fake gateway: which turns run, what a stop leaves,
and what the judge sees.

As a stand it writes the trace and the row that `ends.json` beside it names for the build and the case, a list of `end`s
taken one per call and `answer` after them; `none` leaves no row, `quota` is a turn without quota, `hold` one that runs
until SIGTERM. `fake.json` names the model that answers and the directory of turn_row.py.
"""
import contextlib
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUTCOMES = {"answer": "completed", "failed_call": "failed", "quota": "quota_exhausted", "stand": "interrupted",
            "timeout": "interrupted", "gave_up": "max_steps"}


def fake_stand(argv: list[str]) -> None:
    option = dict(zip(argv[1::2], argv[2::2]))
    build, case = Path(option["--build"]), option["--case"]
    calls = HERE / "calls.jsonl"
    before = [json.loads(line) for line in calls.read_text("utf-8").splitlines()] if calls.exists() else []
    nth = sum((call["build"], call["case"]) == (build.name, case) for call in before)
    with calls.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"build": build.name, "case": case, "argv": argv}) + "\n")
    ends = json.loads((HERE / "ends.json").read_text("utf-8")).get(f"{build.name} {case}", [])
    end = ends[nth] if nth < len(ends) else "answer"
    print(f"the stand of {build.name} says {end}", file=sys.stderr, flush=True)
    if end == "none":
        sys.exit(1)
    if end == "hold":
        signal.signal(signal.SIGTERM, lambda *_: None)
        (HERE / "holding").touch()
        signal.pause()
        end = "stand"
    fake = json.loads((HERE / "fake.json").read_text("utf-8"))
    sys.path.insert(0, fake["turn_row"])
    from turn_row import Turn, build_row, read_trace
    answer = f"See /tmp/ts-ab{nth}defg_/home/notes.txt and {build}/skills/x.md." if end == "answer" else None
    # The time differs from call to call, by the same few percent for every build.
    wall = {"slow": 60.0, "fast": 30.0}[build.name] * (1 + 0.02 * (nth % 3))
    request = {"v": 1, "kind": "request", "start": 0.0, "end": wall - 1, "stop": "end", "error": None,
               "usage": {"input": 10, "cache_read": 0, "cache_write": 0, "output": 5},
               "route": {"vendor": "anthropic", "model": fake["model"], "login_label": "vera-login", "lease": "l-42"}}
    if end in ("failed_call", "quota", "timeout"):
        request.update(stop=None, usage=None, route=None, error="nothing answered")
    trace = HERE / "trace.ndjson"
    trace.write_text(json.dumps(request) + "\n", "utf-8")
    turn = Turn(0.0, wall, OUTCOMES[end], answer, None if answer else "it broke",
                cut=end if end in ("stand", "timeout") else None)
    row = build_row(f"v1-{build.name}", case, turn, read_trace(trace)) | {
        "checks": [{"name": "the hidden check", "kind": "fact", "ok": True if answer else None, "detail": None}],
        "passed": bool(answer)}
    path = Path(option["--out"]) / case / "row.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(row), "utf-8")


if __name__ == "__main__":
    fake_stand(sys.argv[1:])
    sys.exit()

ROOT = HERE.parent
sys.path[:0] = [str(ROOT / "turn-speed"), str(ROOT / "memorybench")]

import ab  # noqa: E402
import report  # noqa: E402
import stand  # noqa: E402
from scenarios import SCENARIOS  # noqa: E402
from synthetic import STUB_MODEL, StubGateway  # noqa: E402

CASES = ["short-question", "find-file", "pdf-question", "large-json"]
MODELS = ["--model", "main=model-m", "--model", "compact=model-s", "--model", "small=model-s"]
PATIENCE_S = 20


class Judge(StubGateway):
    """A gateway that answers with `say(prompt)`, the prompt as the JSON it is, and keeps every request."""

    def __init__(self, path: Path, say):
        self.say, self.bodies = say, []
        self.serve(str(path))

    def answer(self, body: dict) -> dict | str | None:
        self.bodies.append(body)
        return self.say(json.loads(body["messages"][0]["content"][0]["text"]))


class SideBySide(unittest.TestCase):
    def setUp(self):
        # A socket path holds 107 bytes.
        self.tmp = Path(tempfile.mkdtemp(prefix="tab-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.out, self.sock = self.tmp / "out", self.tmp / "gw.sock"
        self.stand = self.tmp / "stand.py"
        shutil.copy(__file__, self.stand)
        self.answered_by("model-m")
        self.ends({})
        for build in ("slow", "fast"):
            self.release(build, f"v1-{build}")
        (self.tmp / "unused.sock").touch()
        for number in (signal.SIGTERM, signal.SIGINT):
            self.addCleanup(signal.signal, number, signal.getsignal(number))
        for name, value in (("STAND", self.stand), ("PAUSE_S", 0.0)):
            patch = unittest.mock.patch.object(ab, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def release(self, build: str, version: str) -> None:
        engine = self.tmp / build / "paseka-engine"
        engine.parent.mkdir(exist_ok=True)
        engine.write_text(f"#!/bin/sh\necho paseka-engine {version}\n", "utf-8")
        engine.chmod(0o755)

    def answered_by(self, model: str) -> None:
        (self.tmp / "fake.json").write_text(json.dumps({"model": model, "turn_row": str(ROOT / "turn-speed")}), "utf-8")

    def ends(self, ends: dict) -> None:
        """What the next stands do, in place of what they did."""
        (self.tmp / "ends.json").write_text(json.dumps(ends), "utf-8")
        (self.tmp / "calls.jsonl").unlink(missing_ok=True)

    def calls(self) -> list[dict]:
        return self.lines(self.tmp / "calls.jsonl")

    def lines(self, path: Path) -> list[dict]:
        return [json.loads(line) for line in path.read_text("utf-8").splitlines()] if path.exists() else []

    def turns(self) -> list[dict]:
        return self.lines(self.out / "turns.jsonl")

    def verdicts(self) -> list[dict]:
        return self.lines(self.out / "judge.jsonl")

    def argv(self, *options, cases=CASES[:2], epochs=2, sides=("--a", "slow", "--b", "fast"), models=MODELS) -> list:
        builds = [part if part.startswith("--") else str(self.tmp / part) for part in sides]
        return ["run", *builds, "--out", str(self.out), "--epochs", str(epochs), "--gateway",
                str(self.tmp / "unused.sock"), *models, *(x for case in cases for x in ("--case", case)), *options]

    def main(self, argv: list) -> tuple[int, str]:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = ab.main([str(a) for a in argv])
        return code, err.getvalue()

    def record(self, *options, **shape) -> tuple[int, str]:
        return self.main(self.argv(*options, **shape))

    def judge(self, say, model: str = STUB_MODEL) -> tuple[int, str, list[dict]]:
        """The exit status and stderr of a judge run on a gateway that says `say`, and the requests it got."""
        self.sock.unlink(missing_ok=True)
        with Judge(self.sock, say) as gateway:
            code, err = self.main(["judge", self.out, "--gateway", self.sock, "--route", "judge", "--model", model])
        return code, err, gateway.bodies

    # --- the turns ---

    def test_each_side_goes_first_in_half_of_the_pairs_and_of_each_case(self):
        for cases, epochs in ((CASES, 5), (CASES[:3], 4), (CASES[:3], 5), (CASES[:1], 5)):
            with self.subTest(cases=len(cases), epochs=epochs):
                order = ab.order_of(cases, epochs)
                self.assertEqual(order, ab.order_of(cases, epochs))
                self.assertEqual(sorted((case, epoch) for case, epoch, _ in order),
                                 sorted((case, epoch) for case in cases for epoch in range(1, epochs + 1)))
                for part in (cases, *([case] for case in cases)):
                    first = Counter(side for case, _, side in order if case in part)
                    self.assertLessEqual(abs(first["a"] - first["b"]), len(part) * epochs % 2)

    def test_the_turns_of_a_pair_run_one_after_the_other_in_the_order_of_the_plan(self):
        self.assertEqual(self.record(epochs=3)[0], 0)
        plan = json.loads((self.out / "run.json").read_text("utf-8"))
        build = {"a": "slow", "b": "fast"}
        want = [(build[side], case) for case, _, first in plan["order"] for side in (first, ab.OTHER[first])]
        self.assertEqual([(call["build"], call["case"]) for call in self.calls()], want)
        self.assertEqual([(build[t["side"]], t["case"]) for t in self.turns()], want)
        epochs = [epoch for _, epoch, _ in plan["order"]]
        self.assertEqual(epochs, sorted(epochs))

    def test_an_ab_run_with_its_noise_run_gives_a_verdict(self):
        noise = self.out = self.tmp / "noise"
        shape = {"cases": CASES[:2], "epochs": 3}
        self.assertEqual(self.record("--label-a", "release", sides=("--aa", "slow"), **shape)[0], 0)
        self.assertEqual(self.judge(lambda _: {"winner": "tie", "reason": "equal"})[0], 0)
        self.ends({})
        self.out = self.tmp / "out"
        self.assertEqual(self.record(**shape)[0], 0)
        self.assertEqual(self.judge(lambda _: {"winner": "tie", "reason": "equal"})[0], 0)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(report.main([str(self.out), "--noise", str(noise), "--out", str(self.tmp / "report")]), 0)
        got = json.loads((self.tmp / "report/report.json").read_text("utf-8"))
        self.assertEqual(got["verdict"]["answer"], "accepted")
        self.assertEqual(got["sides"]["b"], {"version": "v1-fast", "label": "fast"})
        self.assertEqual(got["models"], {"main": "model-m", "compact": "model-s", "small": "model-s",
                                         "judge": STUB_MODEL})
        self.assertEqual(list(got["cost"]["a"]["by_model"]), ["model-m"])

    def test_the_scripted_model_has_the_models_the_stand_pins(self):
        qb = self.tmp / "qb"
        qb.touch()
        self.answered_by(stand.MODELS["main"])
        argv = ["run", "--aa", self.tmp / "slow", "--out", self.out, "--qb", qb, "--answers", "right", "--epochs", "1",
                "--case", CASES[0], "--turn-timeout", "7", "--work", self.tmp]
        self.assertEqual(self.main(argv)[0], 0)
        models = json.loads((self.out / "run.json").read_text("utf-8"))["models"]
        self.assertEqual(models, {"main": stand.MODELS["main"], "compact": stand.MODELS["small"],
                                  "small": stand.MODELS["small"]})
        delays = json.loads((self.out / "run.json").read_text("utf-8"))["scripted_delay_s"]
        self.assertEqual(delays, {CASES[0]: sum(step.delay_s for step in SCENARIOS[CASES[0]].right)})
        given = self.calls()[0]["argv"]
        for option, value in (("--qb", str(qb)), ("--answers", "right"), ("--turn-timeout", "7.0"),
                              ("--work", str(self.tmp))):
            self.assertEqual(given[given.index(option) + 1], value)

    def test_a_line_of_progress_says_what_ended_and_what_is_left(self):
        _, err = self.record(cases=CASES[:1], epochs=1)
        self.assertRegex(err.splitlines()[0],
                         rf"^[AB] {CASES[0]} epoch 1: answer, \d+\.\d s; 1 turns left, about 0 min$")
        self.assertIn("0 turns left", err.splitlines()[1])

    def test_a_failed_turn_is_tried_again_and_recorded_too(self):
        self.ends({f"fast {CASES[0]}": ["failed_call", "none"]})
        code, err = self.record(cases=CASES[:1], epochs=1)
        self.assertEqual(code, 0, err)
        rows = [t["row"] for t in self.turns() if t["side"] == "b"]
        self.assertEqual([(row["end"], row["requests"][0]["model"]) for row in rows],
                         [("failed_call", None), ("answer", "model-m")])
        said = [(self.out / f"logs/1-{CASES[0]}-b-{n}.log").read_text("utf-8").split()[-1] for n in (1, 2, 3)]
        self.assertEqual(said, ["failed_call", "none", "answer"])

    def test_a_turn_that_fails_three_times_is_left_for_the_next_run(self):
        self.ends({f"fast {CASES[0]}": ["stand"] * 3})
        code, err = self.record(epochs=1)
        self.assertEqual((code, len(self.calls())), (1, 6))
        self.assertIn("goes on", err)
        self.assertEqual(self.record(epochs=1)[0], 0)
        self.assertEqual(len(self.calls()), 7)
        self.assertEqual(Counter(t["row"]["end"] for t in self.turns()), {"answer": 4, "stand": 3})

    def test_three_turns_in_a_row_without_a_result_stop_the_run(self):
        self.ends({f"{build} {case}": ["none"] * 9 for build in ("slow", "fast") for case in CASES[:2]})
        code, err = self.record()
        self.assertEqual((code, len(self.calls())), (3, 9))
        self.assertRegex(err.splitlines()[-1], "3 turns in a row.*goes on from here: .*ab.py run --a ")

    def test_an_exhausted_quota_stops_the_run_at_once_and_the_same_command_goes_on(self):
        self.ends({f"{build} {CASES[0]}": ["quota"] for build in ("slow", "fast")})
        code, err = self.record(cases=CASES[:1], epochs=1)
        self.assertEqual((code, len(self.calls())), (3, 1))
        self.assertIn("the quota is out", err)
        self.ends({})
        self.assertEqual(self.record(cases=CASES[:1], epochs=1)[0], 0)
        self.assertEqual([(t["row"]["end"], t["row"]["requests"][0]["model"]) for t in self.turns()],
                         [("failed_call", None), ("answer", "model-m"), ("answer", "model-m")])

    def test_a_timeout_in_a_request_nothing_answered_is_a_result(self):
        self.ends({f"fast {CASES[0]}": ["timeout"]})
        code, err = self.record(cases=CASES[:1], epochs=1)
        self.assertEqual((code, len(self.calls())), (0, 2), err)
        [row] = [t["row"] for t in self.turns() if t["side"] == "b"]
        self.assertEqual((row["end"], row["requests"][0]["model"]), ("timeout", None))

    def test_a_turn_keeps_the_model_and_not_the_login_of_a_request(self):
        self.record(cases=CASES[:1], epochs=1)
        self.assertIn("vera-login", (self.tmp / "trace.ndjson").read_text("utf-8"))
        self.assertEqual({t["row"]["requests"][0]["model"] for t in self.turns()}, {"model-m"})
        self.assertNotRegex((self.out / "turns.jsonl").read_text("utf-8"), "vera-login|l-42")

    def held_run(self) -> subprocess.Popen:
        """`ab.py run` in a process of its own, in a turn that lasts until a signal."""
        self.ends({f"slow {CASES[0]}": ["answer", "hold"]})
        command = ("import sys, pathlib; sys.path.insert(0, sys.argv[1]); import ab; "
                   "ab.STAND = pathlib.Path(sys.argv[2]); sys.exit(ab.main(sys.argv[3:]))")
        proc = subprocess.Popen([sys.executable, "-c", command, str(ROOT / "turn-speed"), str(self.stand),
                                 *self.argv()], stderr=subprocess.PIPE, text=True,
                                env={**os.environ, "TMPDIR": str(self.tmp)})
        self.addCleanup(proc.communicate)
        self.addCleanup(proc.kill)
        deadline = time.monotonic() + PATIENCE_S
        while not (self.tmp / "holding").exists():
            self.assertLess(time.monotonic(), deadline, "no turn was held")
            time.sleep(0.02)
        return proc

    def test_a_directory_in_use_is_refused_until_the_command_on_it_is_gone(self):
        holder = self.held_run()
        [stand_pid] = [int(p) for p in Path(f"/proc/{holder.pid}/task/{holder.pid}/children").read_text().split()]
        self.addCleanup(lambda: Path(f"/proc/{stand_pid}").exists() and os.kill(stand_pid, signal.SIGKILL))
        before = self.turns()
        code, err = self.record()
        self.assertEqual(code, 2)
        self.assertIn(f"{self.out} is in use by another command", err)
        code, err, bodies = self.judge(lambda _: {"winner": "tie", "reason": "x"})
        self.assertEqual((code, bodies, self.turns()), (2, [], before))
        self.assertIn("is in use by another command", err)
        holder.kill()
        holder.wait()
        self.ends({})
        code, err = self.record()
        self.assertEqual((code, len(self.turns())), (0, 8), err)

    def test_a_stopped_run_goes_on_after_a_torn_line_with_the_turns_it_lacks(self):
        proc = self.held_run()
        proc.terminate()
        _, err = proc.communicate(timeout=PATIENCE_S)
        self.assertEqual(proc.returncode, 1, err)
        self.assertIn("stopped by SIGTERM", err)
        kept = self.turns()
        self.assertEqual({t["row"]["end"] for t in kept}, {"answer"})
        self.assertEqual(len(kept), len(self.calls()) - 1)
        with (self.out / "turns.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(kept[0])[:-9])
        self.ends({})
        code, err = self.record()
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.calls()), 8 - len(kept))
        self.assertEqual(self.turns()[:len(kept)], kept)
        self.assertEqual(len({(t["side"], t["case"], t["epoch"]) for t in self.turns()}), 8)

    def test_a_directory_of_another_plan_is_refused_with_the_difference(self):
        shape = {"cases": CASES[:1], "epochs": 1}
        self.assertEqual(self.record(**shape)[0], 0)
        before, calls = (self.out / "run.json").read_bytes(), len(self.calls())
        others = [("epochs", self.argv(cases=CASES[:1], epochs=2)), ("cases", self.argv(cases=CASES[:2], epochs=1)),
                  ("turn_timeout_s", self.argv("--turn-timeout", "60", **shape)),
                  ("build of side b", self.argv(sides=("--a", "slow", "--b", "slow"), **shape)),
                  ("mode", self.argv(sides=("--aa", "slow"), **shape)),
                  ("model of route small", self.argv(models=[*MODELS[:4], "--model", "small=other"], **shape))]
        for name, argv in others:
            with self.subTest(name):
                code, err = self.main(argv)
                self.assertEqual(code, 2)
                self.assertRegex(err, rf"another plan: .*{name} is .* there and .* here")
        self.release("fast", "v2")
        code, err = self.record(**shape)
        self.assertEqual(code, 2)
        self.assertIn("version of side b is 'v1-fast' there and 'v2' here", err)
        self.assertEqual(((self.out / "run.json").read_bytes(), len(self.calls())), (before, calls))

    def test_a_route_without_a_model_is_named_before_the_first_turn(self):
        code, err = self.record(models=MODELS[:4])
        self.assertEqual((code, self.calls(), self.out.exists()), (2, [], False))
        self.assertIn("no model for route small", err)

    def test_a_model_that_is_not_expected_stops_the_run_before_its_turn_is_recorded(self):
        shape = {"cases": CASES[:1], "epochs": 1}
        self.answered_by("model-x")
        code, err = self.record(**shape)
        self.assertEqual((code, len(self.calls()), self.turns()), (2, 1, []))
        self.assertIn("answered by model-x, the plan has model-m, model-s", err)
        self.answered_by("model-m")
        self.assertEqual(self.record(**shape)[0], 0)

    def test_the_model_of_the_judge_is_not_expected_in_a_turn(self):
        self.ends({f"fast {CASES[1]}": ["none"] * 3})
        self.record(epochs=1)
        self.judge(lambda _: {"winner": "tie", "reason": "x"})
        self.answered_by(STUB_MODEL)
        code, err = self.record(epochs=1)
        self.assertEqual(code, 2)
        self.assertIn(f"answered by {STUB_MODEL}", err)

    # --- the judge ---

    def test_nothing_the_judge_gets_tells_the_side(self):
        self.record("--label-a", "release-label", "--label-b", "candidate-label", epochs=1)
        code, _, bodies = self.judge(lambda _: {"winner": 1, "reason": "it is shorter"})
        self.assertEqual((code, len(bodies)), (0, 2))
        for body in bodies:
            prompt = json.loads(body["messages"][0]["content"][0]["text"])
            case = next(case for case in CASES if SCENARIOS[case].message == prompt["message"])
            self.assertEqual(prompt["reference"], SCENARIOS[case].right[-1].text)
            # The fake's answers differ only in the paths of the stand and of the build.
            self.assertEqual([prompt["answer 1"], prompt["answer 2"]], ["See ~/notes.txt and ~/skills/x.md."] * 2)
            self.assertNotRegex(json.dumps(body), re.compile(r"slow|fast|label|v1-|wall|hidden check|/ts-|side"))

    def test_a_verdict_is_of_the_side_whose_answer_won_and_each_comes_first_in_half_of_the_pairs(self):
        self.record(epochs=3)
        turns = self.turns()
        for turn in turns:
            turn["row"]["answer"] = "good" if turn["side"] == "b" else "bad"
        (self.out / "turns.jsonl").write_text("".join(json.dumps(t) + "\n" for t in turns), "utf-8")
        places = []

        def say(prompt: dict) -> dict:
            places.append(1 if prompt["answer 1"] == "good" else 2)
            return {"winner": places[-1], "reason": "good"}

        self.assertEqual(self.judge(say)[0], 0)
        self.assertEqual([v["winner"] for v in self.verdicts()], ["b"] * 6)
        self.assertEqual(Counter(places), {1: 3, 2: 3})
        self.assertEqual([v["first"] for v in self.verdicts()], ["b" if place == 1 else "a" for place in places])

    def test_an_answer_the_judge_did_not_give_properly_is_asked_for_once_more(self):
        self.record(cases=CASES[:1], epochs=1)
        good = '```json\n{"winner": "tie", "reason": "equal"}\n```'
        for first in ("The first one.", '{"winner": 3, "reason": "x"}', '{"winner": true, "reason": "x"}', None):
            with self.subTest(first):
                (self.out / "judge.jsonl").write_text("", "utf-8")
                says = iter([first, good])
                code, _, bodies = self.judge(lambda _: next(says))
                self.assertEqual((code, len(bodies)), (0, 2))
                self.assertEqual([(v["winner"], v["reason"], v["model"]) for v in self.verdicts()],
                                 [("tie", "equal", STUB_MODEL)])
        (self.out / "judge.jsonl").write_text("", "utf-8")
        self.judge(lambda _: good)
        once = self.verdicts()[0]["usage"]
        (self.out / "judge.jsonl").write_text("", "utf-8")
        says = iter(["x" * len(good), good])
        self.judge(lambda _: next(says))
        self.assertEqual(self.verdicts()[0]["usage"], {field: 2 * n for field, n in once.items()})

    def test_pairs_without_a_verdict_are_recorded_stop_the_judge_and_are_asked_again(self):
        self.record()
        code, err, bodies = self.judge(lambda _: "I like both.")
        self.assertEqual((code, len(bodies)), (3, 6))
        self.assertIn("goes on", err)
        self.assertEqual([v["winner"] for v in self.verdicts()], [None] * 3)
        self.assertIn("I like both.", self.verdicts()[0]["reason"])
        with (self.out / "judge.jsonl").open("a", encoding="utf-8") as f:
            f.write('{"case": "sh')
        code, _, bodies = self.judge(lambda _: {"winner": 2, "reason": "x"})
        self.assertEqual((code, len(bodies), len(self.verdicts())), (0, 4, 7))
        self.assertEqual(self.judge(lambda _: None), (0, "", []))
        self.assertEqual(self.record()[0], 0)
        self.assertEqual(len(self.calls()), 8)

    def test_a_signal_ends_the_judge_like_a_run(self):
        self.record(cases=CASES[:1], epochs=1)
        for number in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(number.name):
                asked, release = threading.Event(), threading.Event()
                self.addCleanup(release.set)

                def hold(_: dict) -> None:
                    asked.set()
                    release.wait(PATIENCE_S)

                self.sock.unlink(missing_ok=True)
                with Judge(self.sock, hold):
                    proc = subprocess.Popen([sys.executable, "-I", str(ROOT / "turn-speed/ab.py"), "judge",
                                             str(self.out), "--gateway", str(self.sock), "--route", "judge", "--model",
                                             STUB_MODEL], stderr=subprocess.PIPE, text=True)
                    self.addCleanup(proc.communicate)
                    self.addCleanup(proc.kill)
                    self.assertTrue(asked.wait(PATIENCE_S))
                    proc.send_signal(number)
                    _, err = proc.communicate(timeout=PATIENCE_S)
                self.assertEqual((proc.returncode, self.verdicts()), (1, []), err)
                self.assertRegex(err, rf"^ab\.py: stopped by {number.name}\. The same command goes on from here: ")

    def test_the_judge_drops_a_torn_last_turn(self):
        self.record(cases=CASES[:1], epochs=1)
        with (self.out / "turns.jsonl").open("a", encoding="utf-8") as f:
            f.write('{"side": "a", "ca')
        self.assertEqual(self.judge(lambda _: {"winner": "tie", "reason": "x"})[0], 0)
        self.assertEqual((len(self.turns()), len(self.verdicts())), (2, 1))

    def test_only_a_pair_with_two_answers_is_judged(self):
        self.ends({f"fast {CASES[0]}": ["gave_up"]})
        self.record(epochs=1)
        _, _, bodies = self.judge(lambda _: {"winner": "tie", "reason": "x"})
        self.assertEqual([v["case"] for v in self.verdicts()], [CASES[1]])
        self.assertEqual(len(bodies), 1)

    def test_a_judge_of_another_model_is_refused(self):
        self.record(cases=CASES[:1], epochs=1)
        code, err, _ = self.judge(lambda _: {"winner": 1, "reason": "x"}, model="model-j")
        self.assertEqual((code, self.verdicts()), (2, []))
        self.assertIn(f"route judge runs {STUB_MODEL}, not model-j", err)
        self.assertEqual(self.judge(lambda _: {"winner": 1, "reason": "x"})[0], 0)
        code, err, bodies = self.judge(lambda _: {"winner": 1, "reason": "x"}, model="model-j")
        self.assertEqual((code, bodies), (2, []))
        self.assertIn(f"is {STUB_MODEL}, not model-j", err)
