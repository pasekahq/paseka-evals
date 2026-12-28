"""`turn-speed/publish.py` on synthetic runs, against the registries of this repository."""

import contextlib
import importlib.util
import io
import json
import random
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "turn-speed"))

from evals_fixtures import run_main  # noqa: E402
from test_turn_speed_report import MODEL, fail, fail_call, fail_stand, lose_trace, time_out, turn_row  # noqa: E402

# memorybench has a module of the name `publish` too, which another test of this process imports.
spec = importlib.util.spec_from_file_location("turn_speed_publish", ROOT / "turn-speed" / "publish.py")
publish = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publish)

CASES = ["short-question", "hive-card"]
FILES = ["cases-a.jsonl", "cases-b.jsonl", "records-a.jsonl", "records-b.jsonl"]


class Publish(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run_dir, self.out = Path(tmp.name) / "run", Path(tmp.name) / "out"
        self.about = {
            "mode": "ab", "sides": {"a": {"version": "v0.1.6-nightly.20260101-0-gabcdef01", "label": "release"},
                                    "b": {"version": "v0.1.6-nightly.20260101-3-g1234567", "label": "candidate"}},
            "cases": CASES, "epochs": 2, "turn_timeout_s": 120, "answers_from": "gateway",
            "models": {"main": MODEL, "compact": "claude-sonnet-5-6", "small": "claude-sonnet-5-6"}}
        # Turns of 15 and 50 seconds on side A, 8 on side B, each with one second in neither.
        self.rows = {(side, case, epoch): turn_row(random.Random(0), case, wall if side == "a" else 8)
                     for side in "ab" for case, wall in zip(CASES, (15, 50)) for epoch in (1, 2)}
        for row in self.rows.values():
            row["checks"] = [{**check, "detail": None} for check in row["checks"]]
        self.before = []  # tries before the turns of `rows`

    def by_script(self) -> None:
        """Makes the run an aa run on a script with delays of 1.5 seconds in each turn."""
        self.about |= {"mode": "aa", "answers_from": "script", "scripted_delay_s": dict.fromkeys(CASES, 1.5)}
        self.about["sides"]["b"] = self.about["sides"]["a"]

    def publish(self, *options: str) -> tuple[int, str]:
        self.run_dir.mkdir(exist_ok=True)
        (self.run_dir / "run.json").write_text(json.dumps(self.about), "utf-8")
        lines = [*self.before, *self.rows.items()]
        (self.run_dir / "turns.jsonl").write_text("".join(
            json.dumps({"side": side, "case": case, "epoch": epoch, "row": row}) + "\n"
            for (side, case, epoch), row in lines), "utf-8")
        (self.run_dir / "judge.jsonl").touch()
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = publish.main([str(self.run_dir), "--run-id", "ts-1", "--run-at", "2026-01-02T03:04:05Z",
                                 "--out", str(self.out), *options])
        return code, err.getvalue()

    def published(self) -> dict[str, list[dict]]:
        """The lines of the four files, which the commands of the repository take as valid."""
        code, err = self.publish()
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(sorted(path.name for path in self.out.iterdir()), FILES)
        for what in ("records", "cases"):
            code, _, err = run_main([what, "validate", *(str(self.out / f"{what}-{side}.jsonl") for side in "ab")])
            self.assertEqual((code, err), (0, ""))
        return {name.removesuffix(".jsonl"): [json.loads(line) for line in
                                              (self.out / name).read_text("utf-8").splitlines()] for name in FILES}

    def values(self, records: list[dict]) -> dict:
        return {(r["metric"], r["slice"].get("percentile")): r["value"] for r in records}

    def test_a_live_run_gives_each_side_the_figures_of_its_build(self):
        fail(self.rows["b", "hive-card", 1], "false_done")
        fail(self.rows["b", "hive-card", 2], "fact")
        files = self.published()
        a, b = self.values(files["records-a"]), self.values(files["records-b"])
        self.assertEqual({key: value for key, value in a.items() if key[0] != "cost.tokens_out"}, {
            ("speed.under_share@40", None): 0.5, ("speed.turn_ms", 50): 15000, ("speed.turn_ms", 90): 50000,
            ("turn.passed_share", None): 1, ("turn.false_claims", None): 0,
            ("cost.tokens_in", None): 4 * 4 * 21100, ("cost.usd_api_equiv", None): a["cost.usd_api_equiv", None]})
        self.assertGreater(a["cost.tokens_out", None], 0)
        self.assertGreater(a["cost.usd_api_equiv", None], 0)
        self.assertEqual((b["speed.under_share@40", None], b["speed.turn_ms", 90], b["turn.passed_share", None],
                          b["turn.false_claims", None]), (1, 8000, 0.5, 1))
        for side, release, commit in (("a", "v0.1.6-nightly.20260101", "abcdef01"), ("b", None, "1234567")):
            for r in files[f"records-{side}"]:
                self.assertEqual((r["subeval"], r["subject"], r["models"], r["run"]["id"], r["status"], r["epochs"]), (
                    "turn-speed.ab", {"release": release, "commit": commit}, {"turn": MODEL}, f"ts-1-{side}",
                    "measured", 2))

    def test_only_a_build_of_exactly_a_tag_is_of_a_release(self):
        for version, subject in {
                "v0.1.6-nightly.20260101": {"release": "v0.1.6-nightly.20260101", "commit": None},
                "v0.1.6-0-gabcdef01": {"release": "v0.1.6", "commit": "abcdef01"},
                "v0.1.6-0-gabcdef01-dirty": {"release": None, "commit": None},
                "untagged-0-gabcdef01": {"release": None, "commit": "abcdef01"},
                "unreleased": {"release": None, "commit": None}}.items():
            with self.subTest(version):
                self.about["sides"]["a"]["version"] = version
                self.assertEqual([r["subject"] for r in self.published()["records-a"]], [subject] * 8)

    def test_a_scripted_run_gives_only_the_figures_of_its_sub_eval_and_names_no_model(self):
        self.by_script()
        files = self.published()
        # Of the 15, 50 and 8 seconds of a turn 6, 21 and 3 are in tools.
        self.assertEqual(self.values(files["records-a"]),
                         {("speed.turn_added_ms", None): 17500, ("turn.passed_share", None): 1})
        self.assertEqual(self.values(files["records-b"]),
                         {("speed.turn_added_ms", None): 3500, ("turn.passed_share", None): 1})
        self.assertEqual({(r["subeval"], r["run"]["class"], str(r["models"])) for r in files["records-a"]},
                         {("turn-speed.scripted", "ci", "{}")})
        self.assertEqual({(r["subeval"], r["model"], r["usage"]["out"]) for r in files["cases-a"]},
                         {("turn-speed.scripted", None, None)})

    def test_turns_without_a_result_make_the_side_partial_and_are_error_rows(self):
        fail_stand(self.rows["a", "short-question", 1])
        del self.rows["a", "short-question", 2]
        files = self.published()
        self.assertEqual({(r["status"], r["n"], r["n_total"]) for r in files["records-a"]}, {("partial", 2, 4)})
        self.assertEqual({r["status"] for r in files["records-b"]}, {"measured"})
        self.assertEqual([(r["case"], r["epoch"], r["verdict"], r["explanation"]) for r in files["cases-a"]], [
            ("short-question", 1, "error", "stand: the turn ended failed"),
            ("short-question", 2, "error", "no turn was recorded"),
            ("hive-card", 1, "pass", None), ("hive-card", 2, "pass", None)])

    def test_a_side_without_any_result_has_rows_and_no_figure(self):
        for case in CASES:
            for epoch in (1, 2):
                fail_stand(self.rows["b", case, epoch])
        files = self.published()
        self.assertEqual((files["records-b"], [r["verdict"] for r in files["cases-b"]]), ([], ["error"] * 4))

    def test_a_row_says_why_the_turn_failed_and_what_it_used(self):
        failed, late = self.rows["a", "short-question", 1], self.rows["a", "short-question", 2]
        fail(failed, "fact")
        failed["checks"][0]["detail"] = "the first line: 'hm'"
        time_out(late)
        tried = turn_row(random.Random(1), "hive-card", 5)
        fail_call(tried)
        self.before.append((("a", "hive-card", 1), tried))
        first, second, third, _ = self.published()["cases-a"]
        self.assertEqual((first["verdict"], first["answer"], first["explanation"], first["wall_s"], first["model"]),
                         ("fail", "Done.", "the date (fact): the first line: 'hm'", 15, MODEL))
        self.assertEqual({k: first["usage"][k] for k in ("in", "cache_r", "cache_w")},
                         {"in": 400, "cache_r": 80000, "cache_w": 4000})
        self.assertEqual((second["verdict"], second["wall_s"], second["explanation"]),
                         ("fail", 120, "timeout: the turn ended interrupted"))
        self.assertEqual((third["verdict"], third["explanation"]), ("pass", None))

    def test_a_turn_without_a_trace_is_missing_only_from_the_tokens(self):
        lose_trace(time_out(self.rows["a", "hive-card", 1]))
        files = self.published()
        self.assertEqual({r["metric"]: (r["status"], r["n"]) for r in files["records-a"]}, {
            "speed.under_share@40": ("measured", 4), "speed.turn_ms": ("measured", 4),
            "turn.passed_share": ("measured", 4), "turn.false_claims": ("measured", 4),
            "cost.tokens_in": ("partial", 3), "cost.tokens_out": ("partial", 3), "cost.usd_api_equiv": ("partial", 3)})

    def test_the_diff_names_the_case_and_epoch_that_passed_on_one_side(self):
        fail(self.rows["b", "hive-card", 2], "record")
        fail_stand(self.rows["a", "short-question", 1])
        self.published()
        code, out, err = run_main(["cases", "diff", *(str(self.out / f"cases-{side}.jsonl") for side in "ab")])
        self.assertEqual(code, 0, err)
        got = json.loads(out)
        self.assertEqual(got["changed"], [
            {"subeval": "turn-speed.ab", "case": "hive-card", "epoch": 2, "a": "pass", "b": "fail"},
            {"subeval": "turn-speed.ab", "case": "short-question", "epoch": 1, "a": "error", "b": "pass"}])
        self.assertTrue(got["comparable"])

    def test_what_cannot_be_published_writes_nothing(self):
        cases = {"an invalid record": (("--run-at", "yesterday"), {}, "run.at is UTC"),
                 "a case of another checkout": ((), {"cases": ["no-such-case"]}, "no scenario no-such-case"),
                 "an unknown source": ((), {"answers_from": "memory"}, "answers_from 'memory' is none of")}
        about, rows = self.about, self.rows
        for name, (options, change, message) in cases.items():
            with self.subTest(name):
                self.about = about | change
                self.rows = {} if "cases" in change else rows
                code, err = self.publish(*options)
                self.assertEqual(code, 2)
                self.assertIn(message, err)
                self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
