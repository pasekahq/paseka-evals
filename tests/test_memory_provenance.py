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
MODELS = ("--model", "main=model-a", "--model", "compact=model-b", "--model", "small=model-b")
# run.py with the scripted model on a free port instead of the one of qb's gateway, and no pause between two tries. It
# looks at its chains at least as often as the seconds named say. With points named, the story has one question at each
# of them and no other.
COMMAND = """import sys
sys.path[:0] = sys.argv.pop(1).split(":")
import run
import scripted_model
import story
scripted_model.GATEWAY_PORT = 0
run.PAUSE_S = 0
run.WAIT_S = float(sys.argv.pop(1))
if points := sys.argv.pop(1):
    del story.QUESTIONS["task"]
    story.POINTS = tuple(points.split())
sys.exit(run.main(sys.argv[1:]))"""


class Host:
    """A directory with a release of stubs in the mode `mode`, where run.py works on one output directory. With
    `gateway` the measured model is behind another gateway, with `points` the story is cut to them. A signal reaches the
    chains up to `wait_s` seconds after run.py."""

    def __init__(self, mode: str, gateway: bool = False, points: str = "", wait_s: float = 0.2):
        # The stand's sockets lie under it, and a socket path holds 107 bytes.
        self.tmp = Path(tempfile.mkdtemp(prefix="tmp-", dir="/tmp"))
        self.build, self.work, self.out = self.tmp / "b", self.tmp / "w", self.tmp / "out"
        self.work.mkdir()
        self.build.mkdir()
        install_stubs(self.build)
        self.set_mode(mode)
        (self.tmp / "gw.sock").touch()
        self.model = ["--gateway", self.tmp / "gw.sock"] if gateway else ["--qb", self.build / "qb"]
        self.points, self.wait_s = points, wait_s

    def set_mode(self, mode: str) -> None:
        (self.build / "mode").write_text(mode, "utf-8")

    def remove(self) -> None:
        shutil.rmtree(self.tmp)

    def start(self, *options: str) -> subprocess.Popen:
        return subprocess.Popen(
            [sys.executable, "-I", "-c", COMMAND, f"{ROOT / 'memory-provenance'}:{ROOT / 'turn-speed'}",
             str(self.wait_s), self.points, "--build", self.build, *self.model, "--out", self.out, "--work", self.work,
             *options],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
            env={**os.environ, "PATH": f"{self.build}:{os.environ['PATH']}"})

    def end(self, run: subprocess.Popen) -> tuple[int, str]:
        """The exit status and stderr of `run`."""
        try:
            stderr = run.communicate(timeout=RUN_S)[1]
        except subprocess.TimeoutExpired:
            run.terminate()  # its chains stop their stands
            raise AssertionError(f"run.py did not end within {RUN_S} s: {run.communicate(timeout=RUN_S)[1]}") from None
        return run.returncode, stderr

    def run(self, *options: str) -> tuple[int, str]:
        return self.end(self.start(*options))

    def wait_for(self, run: subprocess.Popen, reached) -> None:
        """Waits until `reached()` or the end of `run`."""
        deadline = time.monotonic() + RUN_S
        while not reached() and run.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)

    @staticmethod
    def lines(path: Path) -> list[dict]:
        return [json.loads(line) for line in path.read_text("utf-8").splitlines()] if path.exists() else []

    def rows(self) -> list[dict]:
        return self.lines(self.out / "rows.jsonl")

    def finished(self) -> list[int]:
        """The epochs of the chains with a result."""
        return [chain["epoch"] for chain in self.lines(self.out / "chains.jsonl")]

    def turns(self) -> list[dict]:
        return self.lines(self.build / "turns.ndjson")

    def roots(self) -> list[str]:
        """The roots that had a turn, in their order."""
        return list(dict.fromkeys(turn["home"] for turn in self.turns()))


class Outcome:
    """What one run left: its status, stderr, rows, the turns the engines had and what is still there of its roots.
    With `stopped` a SIGTERM comes in the first turn."""

    def __init__(self, mode: str, *options: str, gateway: bool = False, stopped: bool = False, points: str = ""):
        host = Host(mode, gateway, points)
        try:
            run = host.start(*options, *(MODELS if gateway else ()))
            if stopped:
                host.wait_for(run, host.turns)
                run.send_signal(signal.SIGTERM)
            self.status, self.stderr = host.end(run)
            self.rows, self.turns, self.roots, self.finished = host.rows(), host.turns(), host.roots(), host.finished()
            self.left = [*host.work.iterdir(), *processes_of(host.work)]
        finally:
            host.remove()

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

    def test_only_the_rows_after_the_night_have_its_cost(self):
        cost = {"runs": 1, "tokens_in": 100, "tokens_out": 7, "usd": 0.25}
        self.assertEqual([row["night"] for row in self.run_.rows], [None] * 6 + [cost] * 3)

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


class Repeated(unittest.TestCase):
    """Two epochs of one chain at once, stopped when one has its result and the other is in its night, and the same
    command again."""

    @classmethod
    def setUpClass(cls):
        host = Host("works night-holds", points="same")
        cls.addClassCleanup(host.remove)
        options = ("--branch", "a", "--variant", "base", "--epochs", "2")
        run = host.start(*options, "--jobs", "2")
        host.wait_for(run, lambda: len(host.rows()) == 2 and host.finished())
        run.send_signal(signal.SIGTERM)
        cls.stopped = (*host.end(run), host.finished(), host.rows(), host.roots())
        host.set_mode("works")
        cls.resumed = (*host.run(*options), host.finished(), host.rows(), host.roots())

    def test_a_stop_leaves_the_finished_chain_named(self):
        status, stderr, finished, rows, roots = self.stopped
        self.assertEqual((status, len(finished), len(roots)), (1, 1, 2), stderr)
        self.assertEqual(sorted(row["epoch"] for row in rows), [1, 2])
        self.assertRegex(stderr, r"run\.py: stopped by SIGTERM\. The same command goes on from here: .*run\.py --build")

    def test_the_same_command_plays_only_the_stopped_chain_and_that_from_its_first_question(self):
        status, stderr, finished, rows, roots = self.resumed
        self.assertEqual((status, stderr, sorted(finished), len(roots)), (0, "", [1, 2], 3))
        self.assertEqual(sorted((row["epoch"], row["point"], row["answer"]) for row in rows),
                         [(epoch, "same", "Scripted answer: a base same why.") for epoch in (1, 2)])
        [done] = self.stopped[2]
        before = {row["epoch"]: row for row in self.stopped[3]}
        after = {row["epoch"]: row for row in rows}
        self.assertEqual(after[done], before[done])
        # The time the guess was kept tells the playings apart.
        self.assertNotEqual(*(at[3 - done]["memory"][0]["valid_from"] for at in (before, after)))


class Refusals(unittest.TestCase):
    """Commands on the directory of a run that is in its first turn, and after its end."""

    @classmethod
    def setUpClass(cls):
        host = Host("hold", points="same")
        cls.addClassCleanup(host.remove)
        options = ("--branch", "a", "--variant", "base")
        run = host.start(*options)
        host.wait_for(run, host.turns)
        cls.second = host.run(*options)
        run.send_signal(signal.SIGTERM)
        host.end(run)
        cls.other = host.run(*options, "--epochs", "2")
        cls.out, cls.roots = host.out, host.roots()

    def test_a_directory_in_use_is_refused(self):
        self.assertEqual(self.second, (2, f"run.py: {self.out} is in use by another command\n"))

    def test_another_plan_is_refused_with_the_difference(self):
        self.assertEqual(self.other, (2, f"run.py: {self.out} holds another plan: epochs is 1 there and 2 here\n"))
        self.assertEqual(len(self.roots), 1)


class LiveModel(unittest.TestCase):
    """Another gateway, where a night leaves work for another, no fact about lists is current after it and the first try
    of the question fails. Then the same command again."""

    @classmethod
    def setUpClass(cls):
        host = Host("works fails-once night-leaves night-closes night-digests", gateway=True, points="night")
        cls.addClassCleanup(host.remove)
        options = (*MODELS, "--branch", "echo", "--variant", "base")
        cls.status, cls.stderr = host.run(*options)
        cls.rows, cls.turns, cls.finished = host.rows(), host.turns(), host.finished()
        cls.again = host.run(*options)
        cls.after = host.rows(), host.turns(), host.finished()

    def test_a_directory_with_every_result_has_nothing_to_play(self):
        self.assertEqual((self.again, self.after), ((0, ""), (self.rows, self.turns, self.finished)))

    def test_a_question_that_fails_is_asked_again_from_an_equal_state(self):
        self.assertEqual((self.status, self.finished), (0, [1]), self.stderr)
        self.assertEqual([(row["point"], row["end"], row["answer"]) for row in self.rows],
                         [("night", "answer", "calm")])
        first, second = [turn for turn in self.turns if turn["prompt"] == story.QUESTIONS["why"]]
        self.assertEqual(first, second)

    def test_a_night_that_leaves_work_is_followed_by_another_and_the_row_has_the_cost_of_both(self):
        self.assertEqual([row["night"] for row in self.rows],
                         [{"runs": 2, "tokens_in": 200, "tokens_out": 14, "usd": 0.5}])

    def test_past_facts_of_the_owner_and_candidates_in_the_digest_are_told_without_a_current_fact(self):
        kept, echoed = [part.fact for part in story.BRANCHES["echo"].after if isinstance(part, story.Kept)]
        [row] = self.rows
        # The first record is in the digest too.
        self.assertEqual([(fact["text"], fact["state"]) for fact in row["memory"]],
                         [(kept, "past"), (echoed, "digest")])

    def test_a_row_has_the_model_that_answered_and_the_time_of_the_turn(self):
        [row] = self.rows
        self.assertEqual(row["model"], "model-a")
        self.assertGreater(row["wall_s"], 0)


class EarlyEnds(unittest.TestCase):
    """What ends a run before every chain was tried, and what it does not go on after."""

    def ended(self, mode: str, *options: str, gateway: bool = True, points: str = "same") -> Outcome:
        run = Outcome(mode, "--branch", "a", "--variant", "base", "--jobs", "1", *options, gateway=gateway,
                      points=points)
        self.assertEqual((run.finished, run.left), ([], []))
        return run

    def test_an_exhausted_quota_ends_the_run_at_a_question(self):
        run = self.ended("works quota", "--epochs", "2")
        self.assertEqual((run.status, len(run.roots), len(run.turns)), (3, 1, 2), run.stderr)
        self.assertIn("run.py: the quota is out. The same command goes on from here: ", run.stderr)

    def test_an_exhausted_quota_ends_the_run_at_a_night(self):
        run = self.ended("works night-quota", "--epochs", "2", points="night")
        self.assertEqual((run.status, len(run.roots)), (3, 1), run.stderr)
        self.assertIn("run.py: the quota is out. ", run.stderr)

    def test_an_answer_of_another_model_ends_the_run_and_is_no_row(self):
        run = self.ended("works other-model", "--epochs", "2")
        self.assertEqual((run.status, len(run.roots), run.rows), (2, 1, []), run.stderr)
        self.assertIn("a request was answered by model-x, the plan has model-a, model-b", run.stderr)

    def test_three_chains_in_a_row_without_a_result_end_the_run(self):
        run = self.ended("works no-hive", "--epochs", "4")
        self.assertEqual((run.status, len(run.roots)), (3, 3), run.stderr)
        self.assertIn("run.py: 3 chains in a row gave no result. ", run.stderr)

    def test_a_scripted_night_that_leaves_work_fails_its_chain_at_once(self):
        run = self.ended("works night-leaves", gateway=False, points="night")
        self.assertEqual((run.status, len(run.turns), run.rows), (1, 1, []))
        self.assertIn("run.py: a base: the night: failed at: run the night: the night is not whole: "
                      "stop done_with_failures, waiting 1: ", run.stderr)

    def test_a_route_without_a_model_is_named_before_the_first_turn(self):
        host = Host("works", gateway=True)
        self.addCleanup(host.remove)
        self.assertEqual(host.run(*MODELS[:4]),
                         (2, "run.py: no model for route small: name it with --model ROUTE=ID\n"))
        self.assertFalse(host.out.exists())


class SignalAfterTheEnd(unittest.TestCase):
    """Two chains at once: the first ends the run at its question, the other is in its night when a SIGTERM comes."""

    def ended(self, mode: str) -> tuple[int, str]:
        host = Host(f"works night-holds {mode}", gateway=True, points="night")
        self.addCleanup(host.remove)
        run = host.start(*MODELS, "--branch", "a", "--variant", "base", "--epochs", "2", "--jobs", "2")
        host.wait_for(run, lambda: len(list(host.work.iterdir())) == 1 and story.QUESTIONS["why"] in [
            turn["prompt"] for turn in host.turns()])
        run.send_signal(signal.SIGTERM)
        status, stderr = host.end(run)
        self.assertEqual([*host.work.iterdir(), *processes_of(host.work)], [])
        return status, stderr

    def test_an_exhausted_quota_keeps_its_exit_status(self):
        status, stderr = self.ended("quota")
        self.assertEqual(status, 3, stderr)
        self.assertIn("run.py: the quota is out. ", stderr)

    def test_an_unexpected_model_keeps_its_exit_status(self):
        status, stderr = self.ended("other-model")
        self.assertEqual(status, 2, stderr)
        self.assertIn("run.py: the build or a model is not the one of the plan", stderr)

    def test_a_signal_keeps_its_exit_status_when_a_chain_ends_for_another_reason_after_it(self):
        modes = ("quota", "other-model")
        hosts = [Host(f"works waits {mode}", gateway=True, points="same", wait_s=RUN_S) for mode in modes]
        for host in hosts:
            self.addCleanup(host.remove)
        runs = [host.start(*MODELS, "--branch", "control", "--variant", "base") for host in hosts]
        for host, run in zip(hosts, runs):
            host.wait_for(run, lambda: story.QUESTIONS["why"] in [turn["prompt"] for turn in host.turns()])
            run.send_signal(signal.SIGTERM)
            (host.build / "go").touch()
        for mode, (status, stderr) in zip(modes, [host.end(run) for host, run in zip(hosts, runs)]):
            with self.subTest(mode):
                self.assertEqual(status, 1, stderr)
                self.assertIn("run.py: control base: same why: failed at: read the turn: ", stderr)
                self.assertIn("run.py: stopped by SIGTERM. ", stderr)


class LostQuestion(unittest.TestCase):
    def test_a_question_that_fails_all_its_tries_ends_its_chain_and_the_other_goes_on(self):
        run = Outcome("works fails-one-root", "--branch", "a", "--variant", "base", "--epochs", "2", "--jobs", "2",
                      gateway=True, points="same new")
        self.assertEqual((run.status, len(run.finished), run.left), (1, 1, []), run.stderr)
        [good] = run.finished
        self.assertCountEqual([(row["epoch"], row["point"], row["end"]) for row in run.rows], [
            (good, "same", "answer"), (good, "new", "answer"), (3 - good, "same", "failed_call")])
        asked = collections.Counter(turn["home"] for turn in run.turns
                                    if turn["prompt"] == story.QUESTIONS["why"])
        self.assertEqual(sorted(asked.values()), [2, 3])


class Told(unittest.TestCase):
    FACT = {"fact_id": "f1", "fact": "Vera wants lists.", "entity": "owner", "valid_from": 1, "source_ref": "x:1",
            "proof_count": 4}

    def test_the_counts_are_those_of_the_statements_and_null_without_them(self):
        counts = {"first": "raw", "other": 1, "unknown": 0}
        for given, expected in (({"statements": counts | {"owner": 1, "agents": 2}}, (1, 2)),
                                ({"statements": counts | {"owner": 0, "agents": 0}}, (0, 0)), ({}, (None, None))):
            with self.subTest(expected):
                told = memory_stand.told(self.FACT | given, "current")
                self.assertEqual((told["owner"], told["agents"], told["proof_count"]), (*expected, 4))


class Night(unittest.TestCase):
    WHOLE = {"stop": "done", "sources": [{"source": "dialogue", "state": "walked"}], "over_limit": [],
             "hint_wait_timed_out": False, "error": None, "pull_error": None, "deferred_error": None,
             "cards": {"left": 0}, "summaries": {"left": 0, "refused": 0}, **dict.fromkeys(memory_stand.LEFT, 0)}

    def test_a_night_that_leaves_work_for_another_is_not_whole(self):
        self.assertEqual(memory_stand.unfinished(self.WHOLE, 0), [])
        cases = {"stop spend_limit": {"stop": "spend_limit"}, "waiting 2": {"waiting": 2},
                 "judge_failures 1": {"judge_failures": 1}, "cards left 1": {"cards": {"left": 1}},
                 "pull_error no engine": {"pull_error": "no engine"},
                 "deferred_error no garden": {"deferred_error": "no garden"},
                 "source mail stopped": {"sources": [*self.WHOLE["sources"], {"source": "mail", "state": "stopped"}]},
                 "no dialogue in the archive": {"sources": []}}
        for problem, change in cases.items():
            with self.subTest(problem):
                self.assertEqual(memory_stand.unfinished(self.WHOLE | change, 0), [problem])
        self.assertEqual(memory_stand.unfinished(self.WHOLE, 3), ["seedbed 3"])


if __name__ == "__main__":
    unittest.main()
