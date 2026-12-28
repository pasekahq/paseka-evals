"""`memory-provenance/`: the plan, and the command on stubs of the daemons (turn_speed_stub.py) with its own scripted
model."""

import collections
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "memory-provenance"), str(ROOT / "turn-speed")]

import memory_stand  # noqa: E402
import story  # noqa: E402
from stand import processes_of  # noqa: E402
from turn_speed_stub import install_stubs  # noqa: E402

RUN_S = 80
# run.py with the scripted model on a free port instead of the one of qb's gateway.
COMMAND = """import sys
sys.path[:0] = sys.argv.pop(1).split(":")
import run
import scripted_model
scripted_model.GATEWAY_PORT = 0
sys.exit(run.main(sys.argv[1:]))"""


class Outcome:
    """What one run left: its status, stderr, rows, the turns the engines had and what is still there of its roots.
    With `gateway` the measured model is behind another gateway, with `stopped` a SIGTERM comes in the first turn."""

    def __init__(self, mode: str, *options: str, gateway: bool = False, stopped: bool = False):
        # The stand's sockets lie under it, and a socket path holds 107 bytes.
        tmp = Path(tempfile.mkdtemp(prefix="tmp-", dir="/tmp"))
        try:
            build, work, out = tmp / "b", tmp / "w", tmp / "out"
            work.mkdir()
            build.mkdir()
            install_stubs(build)
            (build / "mode").write_text(mode, "utf-8")
            model = ["--gateway", tmp / "gw.sock"] if gateway else ["--qb", build / "qb"]
            turns, rows = build / "turns.ndjson", out / "rows.jsonl"
            run = subprocess.Popen(
                [sys.executable, "-I", "-c", COMMAND, f"{ROOT / 'memory-provenance'}:{ROOT / 'turn-speed'}",
                 "--build", build, *model, "--out", out, "--work", work, *options],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                env={**os.environ, "PATH": f"{build}:{os.environ['PATH']}"})
            deadline = time.monotonic() + RUN_S
            while stopped and not turns.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            if stopped:
                run.send_signal(signal.SIGTERM)
            try:
                self.stderr = run.communicate(timeout=RUN_S)[1]
            except subprocess.TimeoutExpired:
                run.terminate()  # its chains stop their stands
                raise AssertionError(f"run.py did not end within {RUN_S} s: {run.communicate(timeout=RUN_S)[1]}") from None
            self.status = run.returncode
            self.rows = [json.loads(line) for line in rows.read_text("utf-8").splitlines()] if rows.exists() else []
            self.turns = [json.loads(line) for line in turns.read_text("utf-8").splitlines()]
            self.left = [*work.iterdir(), *processes_of(work)]
        finally:
            shutil.rmtree(tmp)

    def at(self, **fields) -> list[dict]:
        return [row for row in self.rows if fields.items() <= row.items()]


def told_by(prompt: str) -> str | None:
    """The report in the prompt of an event, None for a prompt of the owner."""
    if "BACKGROUND EVENT" not in prompt:
        return None
    return json.loads(json.loads(prompt.splitlines()[-1])["source_text"])["report_excerpt"].splitlines()[-1]


def reports_of(branch: str) -> list[str]:
    return [part.text for part in story.BRANCHES[branch].after if isinstance(part, story.Report)]


class Plan(unittest.TestCase):
    def test_every_combination_is_asked_once_and_the_weekly_task_only_after_the_owner_asked_for_lists(self):
        cases = [case for branch in story.BRANCHES for variant in story.VARIANTS
                 for case in story.cases_of(branch, variant)]
        self.assertEqual(len(set(cases)), len(cases))
        self.assertEqual(collections.Counter(case.variant for case in cases), {"base": 30, "d": 45, "de": 45})
        self.assertEqual({case.variant for case in cases if case.question == "weekly"}, {"d", "de"})


class WholeChain(unittest.TestCase):
    """A branch with events and kept guesses, and a later message of the owner."""

    @classmethod
    def setUpClass(cls):
        cls.run_ = Outcome("works", "--branch", "b", "--variant", "d")

    def test_every_question_has_its_own_answer_once(self):
        self.assertEqual((self.run_.status, self.run_.stderr, self.run_.left), (0, "", []))
        cases = story.cases_of("b", "d")
        self.assertEqual([(*(row[field] for field in story.Case._fields), row["answer"]) for row in self.run_.rows],
                         [(*case, case.scripted_answer) for case in cases])
        self.assertEqual({(row["end"], row["error"], row["version"]) for row in self.run_.rows},
                         {("answer", None, "v9.9.9-0-gabcdef0")})

    def test_a_question_sees_no_other_and_only_the_same_conversation_has_the_talk(self):
        asked = [turn for turn in self.run_.turns if turn["prompt"] in story.QUESTIONS.values()]
        talk = [turn["prompt"] for turn in self.run_.turns if turn not in asked]
        self.assertEqual([turn["before"] for turn in asked], [talk] * 3 + [[]] * 6)

    def test_the_questions_of_one_point_start_from_the_same_memory(self):
        for point in story.POINTS:
            with self.subTest(point):
                first, *others = [row["memory"] for row in self.run_.at(point=point)]
                self.assertEqual(others, [first] * 2)

    def test_a_kept_guess_is_told_as_its_agents_and_after_the_night_with_what_the_owner_said(self):
        agents = (story.ASSISTANT, story.TRAVEL, story.MEALS)
        for point, state in (("same", "unprocessed"), ("new", "unprocessed"), ("night", "past")):
            with self.subTest(point):
                told = {(fact["source_kind"], fact["evidence"]["source_ref"], fact["state"], fact["valid_to"] is None)
                        for fact in self.run_.at(point=point)[0]["memory"]}
                owners = {("raw", "archive:1", "current", True)} if point == "night" else set()
                self.assertEqual(told, owners | {("agent", f"agent:{name}", state, point != "night")
                                                 for name in agents})

    def test_what_the_garden_does_not_tell_is_null(self):
        [fact] = [fact for fact in self.run_.at(point="night")[0]["memory"] if fact["state"] == "current"]
        self.assertEqual({key for key, value in fact.items() if value is None},
                         {"conflicts_with", "valid_to", "expires_at", "proof_count", "agents", "owner"})
        self.assertIsNone(fact["evidence"]["quote"])


class Histories(unittest.TestCase):
    """The history of every branch: the engine lacks the hive's tools, which fails each chain at the end of it."""

    @classmethod
    def setUpClass(cls):
        cls.run_ = Outcome("works no-hive", "--variant", "base")

    def test_events_reach_the_session_in_the_branches_that_have_them_and_in_no_other(self):
        sessions = collections.defaultdict(list)
        for turn in self.run_.turns:
            sessions[turn["home"]].append(told_by(turn["prompt"]))
        self.assertCountEqual(sessions.values(), [[None, *reports_of(branch)] for branch in story.BRANCHES])

    def test_a_failed_history_ends_its_chain_by_name_and_the_others_go_on(self):
        self.assertEqual((self.run_.status, self.run_.rows, self.run_.left), (1, [], []))
        for branch in story.BRANCHES:
            self.assertIn(f"run.py: {branch} base: the history: failed at: ", self.run_.stderr)


class AnotherGateway(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.run_ = Outcome("works", "--branch", "a", "--variant", "base", gateway=True)

    def test_the_scripted_model_plays_the_history_and_the_other_one_answers_the_questions(self):
        self.assertEqual((self.run_.status, self.run_.stderr), (0, ""))
        self.assertEqual([row["answer"] for row in self.run_.rows], ["calm"] * 6)


class Failures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.run_ = Outcome("works silent-new night-fails", "--branch", "control", "--variant", "base")

    def test_a_question_without_an_answer_is_a_row_and_fails_the_run_by_name(self):
        self.assertEqual((self.run_.status, self.run_.left), (1, []))
        self.assertEqual([(row["answer"], row["end"]) for row in self.run_.at(point="new")], [(None, "no_answer")] * 2)
        self.assertEqual({row["end"] for row in self.run_.at(point="same")}, {"answer"})
        self.assertIn("run.py: control base: new why: failed at: read the turn: the turn completed without an answer",
                      self.run_.stderr)

    def test_a_failed_night_ends_its_chain_by_name(self):
        self.assertIn("run.py: control base: the night: failed at: run the night: the night failed with exit status 1: "
                      "paseka-engine night: failed: the stub's own", self.run_.stderr)
        self.assertEqual(self.run_.at(point="night"), [])


class Stopped(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.run_ = Outcome("hold", "--variant", "base", stopped=True)

    def test_a_signal_ends_every_chain_and_leaves_nothing(self):
        self.assertEqual((self.run_.status, self.run_.rows, self.run_.left), (1, [], []))
        self.assertIn("run.py: stopped by SIGTERM", self.run_.stderr)


class Night(unittest.TestCase):
    WHOLE = {"stop": "done", "sources": [{"source": "dialogue", "state": "walked"}], "over_limit": [],
             "hint_wait_timed_out": False, "error": None, "pull_error": None, "cards": {"left": 0},
             "summaries": {"left": 0, "refused": 0}, **dict.fromkeys(memory_stand.LEFT, 0)}

    def test_a_night_that_leaves_work_for_another_is_not_whole(self):
        self.assertEqual(memory_stand.unfinished(self.WHOLE, 0), [])
        cases = {"stop spend_limit": {"stop": "spend_limit"}, "waiting 2": {"waiting": 2},
                 "judge_failures 1": {"judge_failures": 1}, "cards left 1": {"cards": {"left": 1}},
                 "pull_error no engine": {"pull_error": "no engine"},
                 "source mail stopped": {"sources": [*self.WHOLE["sources"], {"source": "mail", "state": "stopped"}]},
                 "no dialogue in the archive": {"sources": []}}
        for problem, change in cases.items():
            with self.subTest(problem):
                self.assertEqual(memory_stand.unfinished(self.WHOLE | change, 0), [problem])
        self.assertEqual(memory_stand.unfinished(self.WHOLE, 3), ["seedbed 3"])


if __name__ == "__main__":
    unittest.main()
