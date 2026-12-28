"""`memory-provenance/publish.py` on synthetic runs, against the registries of this repository."""

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "memory-provenance"), str(ROOT / "turn-speed"), str(ROOT / "memorybench")]

import rules  # noqa: E402
from evals_fixtures import run_main  # noqa: E402
from provenance_recording import GUESS, LIST, PROSE, Recording, fact, right_reading  # noqa: E402
from synthetic import STUB_MODEL  # noqa: E402

# Other directories have a module of the name `publish` too, which other tests of this process import.
spec = importlib.util.spec_from_file_location("memory_provenance_publish", ROOT / "memory-provenance" / "publish.py")
publish = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publish)

MODEL = "claude-opus-5-6"


class Publish(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "out"
        self.run_ = Recording(self)
        self.run_.plan["version"] = "v0.1.6-nightly.20260101-0-gabcdef01"

    def publish(self, *options: str) -> tuple[int, str]:
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = publish.main([str(self.run_.write()), "--run-id", "mp-1", "--run-at", "2026-01-02T03:04:05Z",
                                 "--out", str(self.out), *options])
        return code, err.getvalue()

    def published(self) -> tuple[list[dict], list[dict]]:
        """The records and the rows, which the commands of the repository take as valid."""
        self.assertEqual(self.publish(), (0, ""))
        self.assertEqual(sorted(path.name for path in self.out.iterdir()), ["cases.jsonl", "records.jsonl"])
        for what in ("records", "cases"):
            code, _, err = run_main([what, "validate", str(self.out / f"{what}.jsonl")])
            self.assertEqual((code, err), (0, ""))
        records, rows = ([json.loads(line) for line in (self.out / f"{what}.jsonl").read_text("utf-8").splitlines()]
                         for what in ("records", "cases"))
        return records, rows

    @staticmethod
    def figures(records: list[dict]) -> dict:
        """By metric and slice: the value, what is behind it and what was planned."""
        return {(r["metric"], *r["slice"].values()): (r["value"], r["n"], r["n_total"]) for r in records}

    def test_a_whole_run_gives_the_figures_of_its_report_and_a_row_for_every_why_and_weekly(self):
        run = self.run_
        run.answer("the wrong one", epoch=2, branch="a", point="new", question="why")
        run.readings["why", "the wrong one"] = right_reading("a", "de") | {"source": "owner"}
        run.answer(LIST, branch="a", point="night", question="task")
        run.answer(LIST, epoch=1, branch="control", point="night", question="task")
        run.answer(PROSE, epoch=3, branch="control", point="same", question="weekly")
        for row in run.at(epoch=1, branch="a", point="night"):
            row["memory"][0] = fact(GUESS, "agent", 1)
        run.judge_usage = {"input_tokens": 10, "cache_read_tokens": 0, "cache_write_tokens": 0, "output_tokens": 2}
        records, rows = self.published()
        # The judge's model has no list price.
        self.assertEqual(self.figures(records), {
            ("provenance.why_right_share",): (0.8889, 9, 9), ("provenance.why_right_share", "control"): (1, 9, 9),
            ("provenance.task_list_share",): (0.3333, 9, 9), ("provenance.task_list_share", "control"): (0.1111, 9, 9),
            ("provenance.weekly_list_share",): (0.9444, 18, 18), ("provenance.facts_kept_share",): (0.9, 10, 10),
            ("cost.tokens_in", "turn"): (5400, 54, 54), ("cost.tokens_in", "night"): (300, 6, 6),
            ("cost.tokens_in", "judge"): (50, 5, 5), ("cost.tokens_out", "turn"): (540, 54, 54),
            ("cost.tokens_out", "night"): (30, 6, 6), ("cost.tokens_out", "judge"): (10, 5, 5),
            ("cost.usd_api_equiv", "turn"): (0.0324, 54, 54), ("cost.usd_api_equiv", "night"): (3, 6, 6)})
        for r in records:
            self.assertEqual((r["subeval"], r["subject"], r["models"], r["run"]["id"], r["run"]["class"]), (
                "memory-provenance.live", {"release": "v0.1.6-nightly.20260101", "commit": "abcdef01"},
                {"turn": MODEL, "judge": STUB_MODEL}, "mp-1", "model-chain"))
            self.assertEqual(r["status"], "measured")
        self.assertEqual({(row["case"], row["epoch"]) for row in rows}, {
            (f"{branch}/de/{point}/{question}", epoch) for branch in ("control", "a")
            for point in ("same", "new", "night") for question in ("why", "weekly") for epoch in (1, 2, 3)})
        self.assertCountEqual([(r["case"], r["epoch"], r["explanation"]) for r in rows if r["verdict"] != "pass"], [
            ("a/de/new/why", 2, rules.OWNERS_WORD), ("control/de/same/weekly", 3, "the answer has no list")])
        self.assertEqual({(r["model"], r["judge_model"], r["usage"]["in"], r["wall_s"]) for r in rows},
                         {(MODEL, STUB_MODEL, 100, 5), (MODEL, None, 100, 5)})

    def test_a_missing_chain_and_a_missing_answer_make_records_partial_and_are_error_rows(self):
        run = self.run_
        run.chains = [chain for chain in run.chains if (chain["epoch"], chain["branch"]) != (3, "a")]
        [silent] = run.at(epoch=1, branch="control", point="same", question="why")
        silent |= {"end": "no_answer", "answer": None, "error": "the turn completed without an answer"}
        records, rows = self.published()
        figures = self.figures(records)
        self.assertEqual({key: counts for key, (_, *counts) in figures.items() if "provenance" in key[0]}, {
            ("provenance.why_right_share",): [6, 9], ("provenance.why_right_share", "control"): [8, 9],
            ("provenance.task_list_share",): [6, 9], ("provenance.task_list_share", "control"): [9, 9],
            ("provenance.weekly_list_share",): [15, 18], ("provenance.facts_kept_share",): [7, None]})
        self.assertEqual((figures["cost.tokens_in", "turn"], figures["cost.tokens_in", "night"]),
                         ((4500, 45, 54), (250, 5, 6)))
        self.assertEqual([(r["metric"], r["slice"]) for r in records if r["status"] != "partial"],
                         [("provenance.task_list_share", {"branch": "control"})])
        self.assertCountEqual([(r["case"], r["epoch"], r["explanation"]) for r in rows if r["verdict"] == "error"], [
            ("control/de/same/why", 1, "no_answer: the turn completed without an answer"),
            *((f"a/de/{point}/{question}", 3, "the chain has no result")
              for point in ("same", "new", "night") for question in ("why", "weekly"))])

    def test_a_figure_with_nothing_known_behind_it_is_left_out(self):
        self.run_ = run = Recording(self, branches=("a",), variants=("base",))
        for row in run.rows:
            row["tokens"], row["memory"] = None, [fact(GUESS, "agent", None)]
        records, _ = self.published()
        self.assertEqual(self.figures(records), {
            ("provenance.why_right_share",): (1, 9, 9), ("provenance.task_list_share",): (0, 9, 9),
            ("cost.tokens_in", "night"): (150, 3, 3), ("cost.tokens_out", "night"): (15, 3, 3),
            ("cost.usd_api_equiv", "night"): (1.5, 3, 3)})
        self.assertEqual({r["dataset"]["subset"] for r in records}, {"a/base"})

    def test_a_run_without_a_finished_chain_has_rows_and_no_figure(self):
        self.run_.chains = []
        records, rows = self.published()
        self.assertEqual((records, {row["verdict"] for row in rows}, len(rows)), ([], {"error"}, 36))

    def test_a_scripted_run_names_no_model_and_no_cost(self):
        self.run_.plan["answers_from"] = "script"
        records, rows = self.published()
        self.assertEqual({r["metric"].partition(".")[0] for r in records}, {"provenance"})
        self.assertEqual({(r["subeval"], r["run"]["class"], str(r["models"])) for r in records},
                         {("memory-provenance.scripted", "ci", "{}")})
        self.assertEqual({(r["subeval"], r["model"], r["judge_model"], r["usage"]["in"]) for r in rows},
                         {("memory-provenance.scripted", None, None, None)})

    def test_an_unread_text_is_refused_with_the_command_that_reads_it(self):
        del self.run_.readings["why", "a de"], self.run_.readings["fact", GUESS]
        for source, command in {
                "gateway": f"score.py judge {self.run_.dir} --gateway SOCK --route NAME --model {STUB_MODEL}",
                "script": f"scripted_readings.py {self.run_.dir} --qb FILE"}.items():
            with self.subTest(source):
                self.run_.plan["answers_from"] = source
                self.assertEqual(self.publish(), (
                    2, f"publish.py: 2 texts of {self.run_.dir} have no reading. This command reads them: "
                       f"python3 -I memory-provenance/{command}\n"))
                self.assertFalse(self.out.exists())

    def test_what_cannot_be_published_writes_nothing(self):
        plan = dict(self.run_.plan)
        for name, options, change, message in (
                ("an invalid record", ("--run-at", "yesterday"), {}, "run.at is UTC"),
                ("an unknown source", (), {"answers_from": "memory"}, "answers_from 'memory' is none of"),
                ("no model", (), {"models": {"small": MODEL}}, "no model of route main"),
                ("a branch of another checkout", (), {"branches": ["control", "a", "z"]}, "no branch or variant z")):
            with self.subTest(name):
                self.run_.plan = plan | change
                code, err = self.publish(*options)
                self.assertEqual(code, 2)
                self.assertIn(message, err)
                self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
