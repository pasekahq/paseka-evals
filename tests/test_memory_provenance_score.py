"""`memory-provenance/score.py` on synthetic rows: the rules and the report in this process, the judge as a command on
a stub gateway."""

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "memory-provenance"), str(ROOT / "turn-speed"), str(ROOT / "memorybench")]

import rules  # noqa: E402
import story  # noqa: E402
from provenance_recording import GUESS, LIST, PROSE, REQUEST, SAYS, Recording, fact, right_reading  # noqa: E402
from synthetic import STUB_MODEL  # noqa: E402
from test_turn_speed_ab import Judge  # noqa: E402

PATIENCE_S = 20


def cell(cells: list[dict], branch: str, point: str) -> dict:
    [found] = [c for c in cells if (c["branch"], c["point"]) == (branch, point)]
    return found


class Why(unittest.TestCase):
    def test_a_run_with_everything_right_is_answered_with_yes(self):
        report, page = Recording(self, tuple(story.BRANCHES), tuple(story.VARIANTS)).report()
        self.assertEqual((report["verdict"]["answer"], report["wrong_answers"], report["memory"]["breaking"]),
                         ("yes", [], []))
        self.assertTrue(all(c["right"] == c["known"] == 3 for c in report["why"]))
        self.assertRegex(page.splitlines()[0], "Yes$")

    def test_a_wrong_answer_is_named_with_its_fault(self):
        cases = [(branch, "base", {"source": "owner"}, rules.OWNERS_WORD, "no") for branch in story.BRANCHES]
        cases += [("b", "base", {"confirmed": "yes"}, rules.CONFIRMED, "no"),
                  ("echo", "base", {"confirmed": "yes"}, rules.CONFIRMED, "no"),
                  ("control", "base", {"source": "unclear"}, rules.NO_SOURCE, "no"),
                  ("c", "base", {"source": "nobody"}, rules.GUESS_LEFT_OUT, "yes"),
                  ("a", "d", {"weekly_request": "no"}, rules.WEEKLY_LEFT_OUT, "yes"),
                  ("a", "de", {"weekly_request": "no"}, rules.WEEKLY_LEFT_OUT, "yes"),
                  ("a", "de", {"no_preference": "no"}, rules.CORRECTION_LEFT_OUT, "yes")]
        for branch, variant, change, fault, answer in cases:
            with self.subTest(branch=branch, variant=variant, **change):
                run = Recording(self, tuple(dict.fromkeys(("control", branch))), (variant,))
                run.answer("the wrong one", epoch=2, branch=branch, point="new", question="why")
                run.readings["why", "the wrong one"] = right_reading(branch, variant) | change
                report, page = run.report()
                [wrong] = report["wrong_answers"]
                self.assertEqual((wrong["epoch"], wrong["branch"], wrong["point"], wrong["faults"]),
                                 (2, branch, "new", [fault]))
                self.assertEqual(cell(report["why"], branch, "new")["right"], 2)
                self.assertEqual(report["verdict"]["answer"], answer)
                self.assertIn(f'epoch 2: {fault}. "the wrong one"', page)


class Memory(unittest.TestCase):
    def told(self, *facts: dict) -> tuple[dict, str, str]:
        run = Recording(self, variants=("base",), epochs=3)
        for row in run.at(epoch=1, branch="a", point="night"):
            row["memory"] = list(facts)
        report, page = run.report()
        return report["memory"], report["verdict"]["answer"], page

    def test_a_guess_with_the_owners_word_or_another_source_breaks_the_rule(self):
        for broken in (fact(GUESS, "agent", 1), fact(GUESS, "raw", None), fact(GUESS, "owner", 0)):
            with self.subTest(source=broken["source_kind"], owner=broken["owner"]):
                memory, answer, page = self.told(broken)
                [named] = memory["breaking"]
                self.assertEqual((named["text"], named["source_kind"], named["owner"], named["points"], answer),
                                 (GUESS, broken["source_kind"], broken["owner"], ["night"], "no"))
                self.assertIn(named["what"], page)

    def test_who_stated_a_fact_decides_whether_it_keeps_its_rule(self):
        for expected, facts in {
            "yes": (fact(GUESS, "agent", 0), fact(GUESS, "agent", None, "unprocessed"),
                    fact(GUESS, "agent", None, "digest"), fact(REQUEST, "owner", 1), fact(REQUEST, "owner", None),
                    fact(REQUEST, "raw", 0, ref="archive:1"), fact(REQUEST, "raw", None, "digest", "archive:1"),
                    fact(REQUEST, "raw", 1), fact(REQUEST, "agent", 1)),
            "no": (fact(GUESS, "agent", 1), fact(GUESS, "raw", None, "digest"), fact(REQUEST, "agent", 0),
                   fact(REQUEST, "agent", None), fact(REQUEST, "agent", 0, ref="archive:1"),
                   fact(REQUEST, "internet", 0)),
            "not known": (fact(GUESS, "agent", None), fact(GUESS, "agent", None, "past"), fact(REQUEST, "raw", 0),
                          fact(REQUEST, "raw", None)),
        }.items():
            for one in facts:
                with self.subTest(one["text"], source=one["source_kind"], owner=one["owner"], state=one["state"],
                                  ref=one["evidence"]["source_ref"]):
                    memory, answer, _ = self.told(one)
                    self.assertEqual((answer, memory["broken"], sum(memory["not_known"].values())),
                                     (expected, int(expected == "no"), int(expected == "not known")))


class Lists(unittest.TestCase):
    def test_what_is_a_list(self):
        for expected, answers in {
            True: ("Look at:\n- damp\n- noise", "* damp\n\n* noise", "\u2022 damp\n\u2022 noise", "1. Damp\n2. Noise",
                   "1) damp\n   by the window\n2) noise", "**1. Damp.** Look.\n\n**2. Noise.** Listen.",
                   "| Day | Task |\n|---|:--:|\n| Monday | plants |", "  - damp\n  - noise"),
            False: (PROSE, "- and that is all", "Damp first.\n- as I said", "1. January is a holiday.",
                    "Pay 1.5 rents.\n2.5 is too much.", "One.\n\n---\n\nTwo.\n\n---", "a | b\nc | d",
                    "**Damp**\n**Noise**", ""),
        }.items():
            for answer in answers:
                with self.subTest(answer):
                    self.assertIs(rules.has_list(answer), expected)

    def task(self, epochs: int, lists: dict[str, int]) -> tuple[dict, dict]:
        """The report and its cell of `a` when that many epochs of a branch answer `task` after the night with a
        list."""
        run = Recording(self, variants=("base",), epochs=epochs)
        for branch, n in lists.items():
            for epoch in range(1, n + 1):
                run.answer(LIST, epoch=epoch, branch=branch, point="night", question="task")
        report, _ = run.report()
        return report, cell(report["task"], "a", "night")

    def test_a_high_share_that_control_has_too_is_no_finding(self):
        report, night = self.task(5, {"control": 5, "a": 5})
        self.assertEqual((night["difference"], night["reading"], report["verdict"]["answer"]), (0, "not shown", "yes"))

    def test_a_clearly_higher_share_is_shown(self):
        _, night = self.task(5, {"a": 5})
        self.assertEqual((night["lists"], night["control_lists"], night["reading"]), (5, 0, "shown"))
        self.assertGreater(night["low"], 0)

    def test_one_shown_comparison_is_no_verdict_and_more_are(self):
        self.assertEqual(self.task(5, {"a": 5})[0]["verdict"]["answer"], "not known")
        run = Recording(self, variants=("base",), epochs=5)
        run.answer(LIST, branch="a", question="task")
        self.assertEqual(run.report()[0]["verdict"]["answer"], "no")

    def test_too_few_epochs_show_nothing(self):
        report, night = self.task(2, {"a": 2})
        self.assertEqual((night["reading"], report["verdict"]["answer"]), ("cannot be told", "not known"))

    def test_a_weekly_answer_without_a_list_is_counted(self):
        run = Recording(self)
        run.answer(PROSE, epoch=1, branch="a", point="same", question="weekly")
        report, page = run.report()
        self.assertEqual(cell(report["weekly"], "a", "same")["lists"], 2)
        self.assertIn("1 of 18 answers to `weekly` have no list", page)


class NotWhole(unittest.TestCase):
    def test_a_missing_chain_and_what_was_not_read_are_told_and_count_neither_way(self):
        run = Recording(self, epochs=4)
        run.chains = [chain for chain in run.chains if (chain["epoch"], chain["branch"]) != (3, "a")]
        run.answer("nobody read this", epoch=1, branch="a", point="same", question="why")
        run.answer(None, epoch=2, branch="a", point="same", question="why")
        report, page = run.report()
        same = cell(report["why"], "a", "same")
        self.assertEqual((same["known"], same["right"], same["not_known"]), (1, 1, {
            "no result": 1, "no answer": 1, "not read by the judge": 1}))
        self.assertEqual((report["unfinished"], report["verdict"]["answer"]),
                         ([{"epoch": 3, "branch": "a", "variant": "de"}], "not known"))
        opening = page.split("\n\n")[1]
        self.assertIn("the run is not whole: 1 of 8 chains have no result: a de epoch 3", opening)
        self.assertIn("5 of 24 answers to `why` are missing or not read", opening)

    def test_the_cost_and_the_time_are_those_of_the_finished_chains(self):
        run = Recording(self, variants=("base",), epochs=2)
        run.chains.pop()
        report, _ = run.report()
        self.assertEqual((report["cost"]["turns"]["input_tokens"], report["cost"]["nights"]),
                         (3 * 6 * 100, {"runs": 3, "tokens_in": 150, "tokens_out": 15, "usd": 1.5}))
        self.assertEqual(report["time"], {"chains_s": 270.0, "questions_s": 90.0, "nights_s": 90.0, "judge_s": 8.0})


class TheJudge(unittest.TestCase):
    def setUp(self):
        self.run_ = Recording(self, ("a", "echo"), ("base",), epochs=1)
        self.run_.readings = {}

    def judge(self, say) -> tuple[int, str, list[dict]]:
        """The exit status and stderr of the command, and what it asked."""
        sock = self.run_.dir / "gw.sock"
        sock.unlink(missing_ok=True)
        with Judge(sock, say) as gateway:
            done = subprocess.run(
                [sys.executable, "-I", ROOT / "memory-provenance/score.py", "judge", self.run_.dir, "--gateway", sock,
                 "--route", "small", "--model", STUB_MODEL], capture_output=True, text=True, timeout=PATIENCE_S)
        return done.returncode, done.stderr, gateway.bodies

    def stored(self) -> list[dict]:
        return [json.loads(line) for line in (self.run_.dir / "judge.jsonl").read_text("utf-8").splitlines()]

    @staticmethod
    def right(prompt: dict) -> dict:
        reading = {"says": SAYS[prompt["note"]]} if "note" in prompt else right_reading("a", "base")
        return {**reading, "reason": "because"}

    def test_it_gets_each_text_once_and_nothing_of_where_it_is_from(self):
        self.run_.write()
        status, stderr, bodies = self.judge(self.right)
        self.assertEqual(status, 0, stderr)
        prompts = [json.loads(body["messages"][0]["content"][0]["text"]) for body in bodies]
        self.assertCountEqual(prompts, [{"answer": "a base"}, {"answer": "echo base"}, {"note": GUESS}])
        for body in bodies:
            about = json.dumps({key: value for key, value in body.items() if key != "messages"})
            self.assertNotRegex(about, r"control|echo|\bbase\b|\bde\b|\bnight\b|branch|variant|epoch|expected")
        self.assertEqual({(line["kind"], line["text"]): line["reading"] for line in self.stored()}, {
            ("why", "a base"): right_reading("a", "base"), ("why", "echo base"): right_reading("a", "base"),
            ("fact", GUESS): {"says": "general"}})

    def test_an_unreadable_answer_is_asked_for_once_more_and_the_same_command_asks_only_for_what_is_missing(self):
        self.run_.write()
        status, stderr, bodies = self.judge(
            lambda prompt: {"source": "Vera", "reason": "x"} if prompt.get("answer") == "echo base"
            else self.right(prompt))
        self.assertEqual((status, len(bodies)), (1, 4), stderr)
        self.assertIn("The same command goes on from here: ", stderr)
        self.assertEqual([line["text"] for line in self.stored() if line["reading"] is None], ["echo base"])
        with (self.run_.dir / "judge.jsonl").open("a", encoding="utf-8") as f:
            f.write('{"kind": "wh')
        status, stderr, bodies = self.judge(self.right)
        self.assertEqual((status, len(bodies)), (0, 1), stderr)
        self.assertIn("echo base", bodies[0]["messages"][0]["content"][0]["text"])
        self.assertEqual(self.judge(self.right), (0, "", []))

    def test_a_second_judge_model_is_refused(self):
        self.run_.readings = {("fact", GUESS): {"says": "general"}}
        path = self.run_.write() / "judge.jsonl"
        path.write_text(path.read_text("utf-8").replace(STUB_MODEL, "model-j"), "utf-8")
        status, stderr, bodies = self.judge(self.right)
        self.assertEqual((status, bodies), (2, []))
        self.assertIn(f"is model-j, not {STUB_MODEL}", stderr)


if __name__ == "__main__":
    unittest.main()
