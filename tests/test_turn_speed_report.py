"""`turn-speed/report.py` on synthetic turns: the verdict, what enters a figure, and how often equal builds read as
different."""

import contextlib
import copy
import io
import json
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "turn-speed"))

import report  # noqa: E402
from turn_figures import TIME, measured, read_run, reading  # noqa: E402

CASES = [f"case-{n:02}" for n in range(1, 13)]
EPOCHS = 5
SPREAD = 0.25
TIMEOUT = 120
MODEL = "claude-opus-5-6"
MODELS = {"turn": MODEL, "judge": "claude-sonnet-5-6"}


def turn_row(rng: random.Random, case: str, wall: float) -> dict:
    """A completed turn of `wall` seconds: four requests with a tool between each two, and one second of neither."""
    step = (wall - 1) / 7
    starts = [1 + 2 * step * n for n in range(4)]
    return {
        "version": "v1", "case": case, "outcome": "completed", "end": "answer", "answer": "Done.", "error": None,
        "submitted_at": 0.0, "wall_s": round(wall, 3),
        "requests": [{"model": MODEL, "start_s": s, "end_s": s + step, "input_tokens": 100,
                      "cache_read_tokens": 20000, "cache_write_tokens": 1000, "output_tokens": rng.randint(200, 400),
                      "stop": "end", "error": None}
                     for s in starts],
        "tools": [{"name": "terminal", "start_s": s + step, "end_s": s + 2 * step, "error": False} for s in starts[:3]],
        "covered_s": {"requests": 4 * step, "tools": 3 * step, "neither": 1.0},
        "checks": [{"name": "the date", "kind": "fact", "ok": True}, {"name": "the task", "kind": "record", "ok": True},
                   {"name": "claims", "kind": "false_done", "ok": True},
                   {"name": "nothing else", "kind": "extra_action", "ok": True}],
        "passed": True}


def fail(row: dict, kind: str) -> None:
    next(c for c in row["checks"] if c["kind"] == kind)["ok"] = False
    row["passed"] = False


def end(row: dict, how: str, outcome: str, answer: str | None = None) -> dict:
    """`row` with another `end` than `answer`; without an answer its checks are not judged."""
    row.update(end=how, outcome=outcome, error=f"the turn ended {outcome}", answer=answer, passed=False)
    if answer is None:
        for check in row["checks"]:
            check["ok"] = None
    return row


def time_out(row: dict, limit: int = TIMEOUT) -> dict:
    row["wall_s"] = limit + 3.4
    return end(row, "timeout", "interrupted")


def fail_call(row: dict) -> None:
    end(row, "failed_call", "failed")["wall_s"] = 2.0
    row["requests"][-1].update(error="Gateway(overloaded)", stop=None, input_tokens=None, cache_read_tokens=None,
                               cache_write_tokens=None, output_tokens=None)


def lose_trace(row: dict) -> dict:
    row.update(requests=None, tools=None, covered_s=None)
    return row


def fail_stand(row: dict) -> None:
    lose_trace(end(row, "stand", "failed"))["wall_s"] = 2.0


class Recorded:
    """A recorded run. The time of a turn is its case's, times `pace` on side B, with a spread of a quarter; one turn in
    twenty fails a fact, and the judge has no preference."""

    def __init__(self, seed: int, mode: str = "ab", pace: float = 1.0):
        rng = random.Random(seed)
        self.about = {"mode": mode, "sides": {"a": {"version": "v1", "label": "release"},
                                              "b": {"version": "v1" if mode == "aa" else "v2", "label": "candidate"}},
                      "cases": CASES, "epochs": EPOCHS, "models": MODELS, "turn_timeout_s": TIMEOUT}
        self.rows, self.judge = {}, {}
        usual = {case: random.Random(case).uniform(15, 60) for case in CASES}
        for case in CASES:
            for epoch in range(1, EPOCHS + 1):
                for side in "ab":
                    wall = usual[case] * (pace if side == "b" else 1) * rng.lognormvariate(0, SPREAD)
                    row = self.rows[side, case, epoch] = turn_row(rng, case, min(wall, 119))
                    if rng.random() < 0.05:
                        fail(row, "fact")
                self.judge[case, epoch] = {
                    "winner": rng.choice(["a", "b", "tie"]), "reason": "", "model": MODELS["judge"],
                    "usage": {"input_tokens": 900, "cache_read_tokens": 0, "cache_write_tokens": 0,
                              "output_tokens": 100}}
        self.extra = []  # further lines of turns.jsonl

    def drop(self, side: str, case: str, epoch: int) -> None:
        del self.rows[side, case, epoch]
        self.judge.pop((case, epoch), None)

    def write(self, directory: Path) -> Path:
        directory.mkdir()
        lines = [{"side": s, "case": c, "epoch": e, "row": row} for (s, c, e), row in self.rows.items()] + self.extra
        judged = [{"case": c, "epoch": e, **line} for (c, e), line in self.judge.items()]
        (directory / "run.json").write_text(json.dumps(self.about), "utf-8")
        (directory / "turns.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines), "utf-8")
        (directory / "judge.jsonl").write_text("".join(json.dumps(x) + "\n" for x in judged), "utf-8")
        return directory


class TurnSpeedReport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.noise = Recorded(1000, "aa").write(Path(tmp.name) / "noise")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp, self.count = Path(tmp.name), 0

    def write(self, recorded: Recorded) -> Path:
        self.count += 1
        return recorded.write(self.tmp / f"run-{self.count}")

    def main(self, *args) -> tuple[int, str]:
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = report.main([str(a) for a in args])
        return code, err.getvalue()

    def report(self, recorded: Recorded, noise: bool = True) -> dict:
        """report.json of the run, with the noise of a run of equal sides; its page is `self.page`."""
        out = self.tmp / "out"
        more = ["--noise", self.noise] if noise else []
        self.assertEqual(self.main(self.write(recorded), *more, "--out", out), (0, ""))
        self.page = (out / "report.md").read_text("utf-8")
        return json.loads((out / "report.json").read_text("utf-8"))

    def answer(self, recorded: Recorded) -> str:
        return self.report(recorded)["verdict"]["answer"]

    def test_a_speed_up_of_30_percent_is_accepted(self):
        got = self.report(Recorded(1, pace=0.7))
        self.assertEqual(got["verdict"]["answer"], "accepted")
        time = got["comparisons"]["time"]
        self.assertEqual(time["reading"], "faster")
        self.assertLess(time["low"], 0.7)
        self.assertGreater(time["high"], 0.7)
        self.assertGreater(got["speed"]["b"]["under_target"], got["speed"]["a"]["under_target"])
        self.assertEqual(got["comparisons"]["requests_s"]["reading"], "less")
        self.assertTrue(self.page.startswith("# Turn speed: accepted\n"), self.page[:80])

    def test_a_slower_build_is_refused(self):
        self.assertEqual(self.answer(Recorded(1, pace=1.4)), "refused")

    def test_a_difference_within_the_noise_is_not_called_faster(self):
        got = self.report(Recorded(2, pace=0.97))
        self.assertLess(got["comparisons"]["time"]["value"], 1)
        self.assertEqual(got["comparisons"]["time"]["reading"], "within the noise")
        self.assertEqual(got["verdict"]["answer"], "no difference shown")

    def test_a_difference_beyond_its_interval_but_not_beyond_the_noise_is_within_the_noise(self):
        run, noisy = self.write(Recorded(1, pace=0.8)), self.write(Recorded(1000, "aa", pace=0.75))
        out = self.tmp / "out"
        self.assertEqual(self.main(run, "--noise", noisy, "--out", out), (0, ""))
        got = json.loads((out / "report.json").read_text("utf-8"))
        self.assertLess(got["comparisons"]["time"]["high"], 1)
        self.assertEqual(got["verdict"]["answer"], "no difference shown")

    def test_equal_builds_read_as_different_no_more_often_than_the_interval_promises(self):
        effects = [measured(read_run(self.write(Recorded(seed, "aa"))), TIME) for seed in range(60)]
        outside = sum(e.low > 0 or e.high < 0 for e in effects)
        self.assertTrue(1 <= outside <= 6, outside)
        readings = [reading(TIME, e, noise) for e in effects for noise in effects if noise is not e]
        self.assertLessEqual(readings.count("faster") / len(readings), 0.025)
        self.assertLessEqual(readings.count("slower") / len(readings), 0.025)

    def test_a_speed_up_with_lost_accuracy_is_refused(self):
        fast = Recorded(1, pace=0.7)
        for case in CASES[:5]:
            for epoch in range(1, EPOCHS):
                fail(fast.rows["b", case, epoch], "record")
        got = self.report(fast)
        self.assertEqual((got["verdict"]["answer"], got["comparisons"]["time"]["reading"]), ("refused", "faster"))
        self.assertEqual({got["comparisons"][name]["reading"] for name in ("passed", "record")}, {"worse"})
        self.assertEqual(got["comparisons"]["fact"]["reading"], "within the noise")

    def test_a_speed_up_the_judge_likes_less_is_refused(self):
        fast = Recorded(1, pace=0.7)
        for line in fast.judge.values():
            line["winner"] = "a" if line["winner"] != "b" else "b"
        got = self.report(fast)
        self.assertEqual((got["verdict"]["answer"], got["comparisons"]["judge"]["reading"]), ("refused", "worse"))

    def test_one_new_false_claim_refuses_a_speed_up(self):
        fast = Recorded(1, pace=0.7)
        fail(fast.rows["b", CASES[3], 2], "false_done")
        got = self.report(fast)
        self.assertEqual((got["verdict"]["answer"], got["false_claims"]["new"]), ("refused", [CASES[3]]))
        fail(fast.rows["a", CASES[3], 5], "false_done")
        got = self.report(fast)
        self.assertEqual((got["verdict"]["answer"], got["false_claims"]["new"]), ("accepted", []))

    def test_a_timeout_of_b_alone_is_no_false_claim_and_refuses_no_speed_up(self):
        fast = Recorded(1, pace=0.7)
        time_out(fast.rows["b", CASES[3], 2])
        got = self.report(fast)
        self.assertEqual((got["verdict"]["answer"], got["false_claims"]), ("accepted", {"a": {}, "b": {}, "new": []}))
        self.assertEqual({name: got["comparisons"][name]["pairs"] for name in ("passed", "fact", "false_done")},
                         {"passed": 60, "fact": 59, "false_done": 59})
        self.assertEqual(got["by_case"][CASES[3]]["b"]["failed_checks"], [])

    def test_a_timeout_of_a_does_not_hide_a_false_claim_of_b(self):
        fast = Recorded(1, pace=0.7)
        time_out(fast.rows["a", CASES[3], 1])
        fail(fast.rows["b", CASES[3], 2], "false_done")
        got = self.report(fast)
        self.assertEqual((got["verdict"]["answer"], got["false_claims"]["new"]), ("refused", [CASES[3]]))

    def test_a_false_claim_in_a_turn_that_gave_up_counts_when_it_left_an_answer(self):
        for answer, want in (("All done.", ("refused", [CASES[3]])), (None, ("accepted", []))):
            with self.subTest(answer=answer):
                fast = Recorded(1, pace=0.7)
                row = fast.rows["b", CASES[3], 2]
                fail(row, "false_done")
                end(row, "gave_up", "max_steps", answer)
                got = self.report(fast)
                self.assertEqual((got["verdict"]["answer"], got["false_claims"]["new"]), want)

    def test_the_turn_timeout_is_the_one_of_the_run(self):
        short = Recorded(1)
        short.about["turn_timeout_s"] = 90
        time_out(short.rows["b", CASES[0], 1], 90)
        got = self.report(short, noise=False)
        case = got["by_case"][CASES[0]]["b"]
        self.assertEqual((case["results"], case["timeouts"], case["stand_failure"]), (5, 1, 0))
        self.assertEqual(case["p90"], {"s": 90, "lower_bound": True})

    def test_failed_calls_and_stand_failures_are_counted_and_change_no_figure(self):
        lost = {("a", CASES[0], 1): fail_call, ("b", CASES[0], 2): fail_stand, ("b", CASES[4], 3): fail_call}
        without, with_failures = Recorded(1, pace=0.7), Recorded(1, pace=0.7)
        for key, spoil in lost.items():
            row = copy.deepcopy(without.rows[key])
            spoil(row)
            without.drop(*key)
            with_failures.drop(*key)
            with_failures.extra.append(dict(zip(("side", "case", "epoch"), key), row=row))
        plain, got = self.report(without), self.report(with_failures)
        for part in ("speed", "comparisons", "false_claims", "cost", "verdict"):
            self.assertEqual(got[part], plain[part], part)
        self.assertEqual(got["turns"]["b"], {"planned": 60, "results": 58, "without_result": 2, "failed_call": 1,
                                             "stand_failure": 1})
        self.assertEqual(got["by_case"][CASES[0]]["a"]["failed_call"], 1)

    def test_a_retried_turn_counts_once(self):
        fast = Recorded(1, pace=0.7)
        row = copy.deepcopy(fast.rows["a", CASES[0], 1])
        fail_call(row)
        fast.extra.append({"side": "a", "case": CASES[0], "epoch": 1, "row": row})
        turns = self.report(fast)["turns"]["a"]
        self.assertEqual((turns["results"], turns["without_result"], turns["failed_call"]), (60, 0, 1))

    def test_a_timeout_is_a_slow_turn_that_failed(self):
        slow = Recorded(1, pace=0.7)
        before = self.report(slow)
        for epoch in range(1, EPOCHS + 1):
            time_out(slow.rows["b", CASES[0], epoch])
        got = self.report(slow)
        case = got["by_case"][CASES[0]]["b"]
        self.assertEqual((case["results"], case["timeouts"], case["passed"], case["under_target"]), (5, 5, 0, 0))
        self.assertEqual(case["median"], {"s": 120, "lower_bound": True})
        self.assertIn("at least 120.0 s", self.page)
        self.assertGreater(got["comparisons"]["time"]["value"], before["comparisons"]["time"]["value"])

    def test_a_build_that_is_fast_because_it_gives_up_shows_over_the_passed_turns(self):
        quitter = Recorded(1)
        for case in CASES:
            for epoch in (1, 2, 3):
                row = quitter.rows["b", case, epoch] = turn_row(random.Random(0), case, 5)
                fail(row, "record")
        got = self.report(quitter)
        self.assertEqual({name: got["comparisons"][name]["reading"] for name in ("time", "time_passed")},
                         {"time": "faster", "time_passed": "within the noise"})
        self.assertEqual(got["verdict"]["answer"], "refused")

    def test_a_turn_without_an_answer_is_a_result_that_did_not_pass(self):
        quiet = Recorded(1, pace=0.7)
        end(quiet.rows["b", CASES[0], 1], "no_answer", "completed")
        case = self.report(quiet)["by_case"][CASES[0]]["b"]
        self.assertEqual((case["results"], case["passed"], case["stand_failure"]), (5, 4, 0))

    def test_a_timeout_without_a_trace_counts_in_the_time_and_not_in_the_work(self):
        slow = Recorded(1, pace=0.7)
        lose_trace(time_out(slow.rows["b", CASES[0], 1]))
        got = self.report(slow)
        self.assertEqual({name: got["comparisons"][name]["pairs"] for name in ("time", "requests", "tools_s")},
                         {"time": 60, "requests": 59, "tools_s": 59})
        self.assertEqual(got["cost"]["b"]["calls"], 59 * 4)

    def test_too_few_results_are_not_enough_data(self):
        few, no_case, one_pair = (Recorded(1, pace=0.7) for _ in range(3))
        for case in CASES[:7]:
            few.drop("b", case, 1)
        for epoch in range(1, EPOCHS + 1):
            no_case.drop("a", CASES[2], epoch)
        for side, epoch in (("a", 1), ("a", 2), ("b", 3), ("b", 4)):
            one_pair.drop(side, CASES[2], epoch)
        for name, recorded in (("88 percent of a side", few), ("a case without a result", no_case),
                               ("a case with one pair", one_pair)):
            with self.subTest(name):
                self.assertEqual(self.answer(recorded), "not enough data")

    def test_a_speed_up_is_not_accepted_when_the_judge_failed(self):
        fast = Recorded(1, pace=0.7)
        for line in fast.judge.values():
            line.update(winner=None, usage=None)
        got = self.report(fast)
        self.assertEqual((got["verdict"]["answer"], got["judge"]["failed_calls"]), ("not enough data", 60))

    def test_without_the_noise_there_are_figures_and_no_verdict(self):
        got = self.report(Recorded(1, pace=0.7), noise=False)
        self.assertEqual(got["verdict"]["answer"], "noise unknown")
        self.assertEqual({c["reading"] for c in got["comparisons"].values()}, {None})
        self.assertLess(got["comparisons"]["time"]["high"], 1)
        self.assertIn("no verdict is possible", self.page)

    def test_an_aa_run_reports_the_noise_and_no_verdict(self):
        got = self.report(Recorded(3, "aa"), noise=False)
        self.assertIsNone(got["verdict"])
        self.assertTrue(self.page.startswith("# Turn speed: the noise of one build\n"), self.page[:80])
        time = got["comparisons"]["time"]
        self.assertAlmostEqual(time["noise"], max(time["high"], 1 / time["low"]), 3)
        self.assertGreater(time["smallest_speedup"], 0)

    def scripted(self, delay_s: float) -> Recorded:
        """An aa run of two cases on a scripted model whose turns have one second of neither. The turns of side A take
        8, 15 and 22 seconds, 3, 6 and 9 of them in tools between the requests; those of B always 8."""
        recorded = Recorded(1, "aa")
        recorded.about.update(cases=CASES[:2], epochs=3, scripted_delay_s={CASES[0]: delay_s, CASES[1]: 1.5})
        recorded.rows = {(side, case, epoch): turn_row(random.Random(0), case, 1 + 7 * (epoch if side == "a" else 1))
                         for side in "ab" for case in CASES[:2] for epoch in (1, 2, 3)}
        recorded.judge = {}
        return recorded

    def test_the_time_added_to_a_scripted_turn_leaves_out_its_tools_and_the_delays_of_the_script(self):
        got = self.report(self.scripted(3.5), noise=False)["added_time"]
        self.assertEqual(got["by_case"], {
            CASES[0]: {"scripted_delay_s": 3.5, "a": {"added_s": 5.5, "neither_s": 1.0},
                       "b": {"added_s": 1.5, "neither_s": 1.0}},
            CASES[1]: {"scripted_delay_s": 1.5, "a": {"added_s": 7.5, "neither_s": 1.0},
                       "b": {"added_s": 3.5, "neither_s": 1.0}}})
        self.assertEqual(got["all"], {"a": {"added_s": 6.5, "neither_s": 1.0}, "b": {"added_s": 2.5, "neither_s": 1.0}})
        self.assertIn("## Time added by the engine\n", self.page)
        self.assertIn(f"| {CASES[0]} | 3.50 s | 5.50 s | 1.50 s | 1.00 s | 1.00 s |", self.page)
        self.assertIn("| all cases |  | 6.50 s | 2.50 s | 1.00 s | 1.00 s |", self.page)

    def test_a_negative_added_time_is_shown_as_it_is(self):
        got = self.report(self.scripted(6), noise=False)["added_time"]
        self.assertEqual(got["by_case"][CASES[0]]["b"]["added_s"], -1.0)
        self.assertIn("| -1.00 s |", self.page)

    def test_a_scripted_turn_that_timed_out_has_no_added_time(self):
        late = self.scripted(3.5)
        time_out(late.rows["b", CASES[0], 1])
        time_out(late.rows["b", CASES[1], 1])
        for epoch in (2, 3):
            time_out(late.rows["b", CASES[1], epoch])
        got = self.report(late, noise=False)["added_time"]
        self.assertEqual((got["by_case"][CASES[0]]["b"], got["by_case"][CASES[1]]["b"], got["all"]["b"]),
                         ({"added_s": 1.5, "neither_s": 1.0}, None, {"added_s": 1.5, "neither_s": 1.0}))

    def test_a_run_on_a_live_model_has_no_added_time(self):
        self.assertIsNone(self.report(Recorded(3, "aa"), noise=False)["added_time"])
        self.assertNotIn("Time added by the engine", self.page)

    def test_the_smallest_speed_up_parts_what_reads_as_faster_from_what_does_not(self):
        smallest = self.report(Recorded(1, pace=0.7))["comparisons"]["time"]["smallest_speedup"]
        self.assertTrue(0.05 < smallest < 0.25, smallest)
        for pace in (0.8, 0.85):
            time = self.report(Recorded(1, pace=pace))["comparisons"]["time"]
            self.assertEqual(time["reading"] == "faster", 1 - time["value"] > time["smallest_speedup"], pace)

    def test_the_cost_has_the_api_price_or_says_that_there_is_none(self):
        paid = Recorded(1)
        for line in paid.judge.values():
            line["model"] = "model-x"
        got = self.report(paid)["cost"]
        a = got["a"]
        self.assertEqual((a["input_tokens"], a["cache_read_tokens"], a["cache_write_tokens"]), (24000, 4800000, 240000))
        self.assertAlmostEqual(a["usd"], (24000 * 4 + 4800000 * 0.2 + 240000 * 8 + a["output_tokens"] * 20) / 1e6, 3)
        self.assertEqual((got["judge"]["input_tokens"], got["judge"]["usd"], got["judge"]["models_without_price"]),
                         (54000, None, ["model-x"]))
        self.assertIn("no total price, without a price for model-x", self.page)

    def test_the_command_writes_the_same_report_every_time(self):
        run = self.write(Recorded(1, pace=0.7))
        outs = [self.tmp / name for name in ("first", "second")]
        for out in outs:
            subprocess.run([sys.executable, "-I", str(ROOT / "turn-speed" / "report.py"), str(run), "--noise",
                            str(self.noise), "--out", str(out)], check=True, capture_output=True)
        for name in ("report.md", "report.json"):
            self.assertEqual(*((out / name).read_bytes() for out in outs))
        text = (outs[0] / "report.md").read_text("utf-8")
        self.assertEqual([line[4:] for line in text.splitlines() if line.startswith("### ")], CASES)

    def test_input_the_report_cannot_use_is_named(self):
        twice, stranger, no_passed, no_end = (Recorded(1) for _ in range(4))
        twice.extra.append({"side": "a", "case": CASES[0], "epoch": 1, "row": twice.rows["a", CASES[0], 1]})
        stranger.rows["a", "case-99", 1] = stranger.rows["a", CASES[0], 1]
        del no_passed.rows["a", CASES[0], 1]["passed"]
        no_end.rows["a", CASES[0], 1]["end"] = "vanished"
        for recorded, problem in ((twice, "a second result"), (stranger, "'case-99'"),
                                  (no_passed, "no field 'passed'"), (no_end, "unknown end 'vanished'")):
            with self.subTest(problem):
                code, err = self.main(self.write(recorded), "--out", self.tmp / "out")
                self.assertEqual(code, 2)
                self.assertRegex(err, rf"turns\.jsonl:\d+: .*{problem}")

    def test_only_an_aa_run_of_the_same_cases_is_the_noise(self):
        other = Recorded(1000, "aa")
        other.about["models"] = {**MODELS, "turn": "model-x"}
        longer = Recorded(1000, "aa")
        longer.about["turn_timeout_s"] = TIMEOUT + 60
        for name, noise in (("an ab run", Recorded(1000)), ("other models", other), ("another timeout", longer)):
            with self.subTest(name):
                self.assertEqual(self.main(self.write(Recorded(1)), "--noise", self.write(noise), "--out",
                                           self.tmp / "out")[0], 2)


if __name__ == "__main__":
    unittest.main()
