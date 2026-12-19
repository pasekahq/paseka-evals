"""`paseka-evals cases` build, validate and diff on a synthetic S4/S5 set and attribution file: no network."""

import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path

from evals_fixtures import main
from memorybench import snapshots

ANSWERS = [
    {"run": "bench-a", "questionId": "q1", "status": "completed", "answer": "Paris", "promptTokens": 1200,
     "basePromptTokens": 200, "contextTokens": 1000, "durationMs": 2500, "model": "answer-model-1"},
    {"run": "bench-a", "questionId": "q2", "status": "completed", "answer": "Rome", "promptTokens": 900,
     "basePromptTokens": 200, "contextTokens": 700, "durationMs": None, "model": "answer-model-1"},
    {"run": "bench-b", "questionId": "q1", "status": "failed", "answer": None, "promptTokens": None,
     "basePromptTokens": None, "contextTokens": None, "durationMs": None, "model": "answer-model-1"},
]
VERDICTS = [
    {"run": "bench-a", "questionId": "q1", "status": "completed", "score": 1, "label": "correct",
     "explanation": "", "durationMs": 900, "tokens": None, "model": "judge-model-1"},
    {"run": "bench-a", "questionId": "q2", "status": "completed", "score": 0, "label": "incorrect",
     "explanation": "Wrong city.", "durationMs": 800, "tokens": {"in": 300, "out": 40}, "model": "judge-model-1"},
    {"run": "bench-b", "questionId": "q1", "status": None, "score": None, "label": None,
     "explanation": None, "durationMs": None, "tokens": None, "model": "judge-model-1"},
]
ATTRIBUTION = [{"run": "bench-a", "questionId": "q2", "type": "single-hop", "link": "gardener_lost"}]


def jsonl(rows: list) -> str:
    return "".join(json.dumps(r) + "\n" for r in rows)


def write_set(out: Path, answers: list, verdicts: list, repo: str = "o/r", tag: str = "t") -> Path:
    """A set of an S4 and an S5 snapshot in `out` as `snapshots.py build` lays it out; its index path."""
    out.mkdir(parents=True)
    notice = out / "NOTICE.md"
    notice.write_text("# notice\n")
    entries = []
    with tempfile.TemporaryDirectory() as tmp:
        for stage, kind, file, rows in (("S4", "bench-answers", "answers.jsonl", answers),
                                        ("S5", "bench-verdicts", "verdicts.jsonl", verdicts)):
            d = Path(tmp) / stage
            d.mkdir()
            (d / file).write_text(jsonl(rows))
            name = f"{kind}-x-{stage.lower()}-s1"
            snapshots.write_snapshot_json(d, kind, name, {"stage": stage})
            asset = out / f"{name}.tar.gz"
            snapshots.write_tar(d, asset)
            entries.append({"stage": stage, "kind": kind, "name": name, "asset": asset.name,
                            "sha256": snapshots.sha256_file(asset), "bytes": asset.stat().st_size})
    index = {"kind": snapshots.SET_KIND, "version": 1, "set": "synthetic-set-1",
             "release": {"repo": repo, "tag": tag}, "notice_sha256": snapshots.sha256_file(notice),
             "snapshots": entries}
    path = out / "index.json"
    path.write_text(json.dumps(index))
    return path


def run(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


def row(case: str, verdict: str, **over) -> dict:
    r = {"kind": "paseka-case", "version": 1, "run": "r1", "subeval": "s", "case": case, "epoch": 0,
         "verdict": verdict, "answer": "a", "explanation": None,
         "usage": {"in": 10, "out": None, "cache_r": None, "cache_w": None},
         "judge_usage": {"in": None, "out": None, "cache_r": None, "cache_w": None}, "wall_s": 1.5,
         "attribution": "model_ignored" if verdict == "fail" else None, "transcript_ref": None,
         "model": "m1", "judge_model": "j1"}
    r.update(over)
    return r


class CasesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.out = self.dir / "rows.jsonl"

    def write(self, name: str, text: str) -> str:
        path = self.dir / name
        path.write_text(text)
        return str(path)

    def build(self, answers=ANSWERS, verdicts=VERDICTS, attribution=ATTRIBUTION, tamper=False):
        index = write_set(self.dir / "assets", answers, verdicts)
        if tamper:
            asset = next(index.parent.glob("bench-verdicts-*.tar.gz"))
            asset.write_bytes(asset.read_bytes() + b"\0")
        return run(["cases", "build", "--index", str(index), "--attribution",
                    self.write("attribution.jsonl", jsonl(attribution)), "--subeval", "memorybench.answer",
                    "--out", str(self.out)])

    def assert_build_refused(self, message: str, **kwargs) -> None:
        code, _, err = self.build(**kwargs)
        self.assertEqual(code, 2, err)
        self.assertIn(message, err)
        self.assertFalse(self.out.exists(), "a refused build writes no rows")

    def rows(self) -> list[dict]:
        return [json.loads(line) for line in self.out.read_text().splitlines()]


class BuildTest(CasesTest):
    def test_rows_of_each_question_with_unknowns_as_null(self):
        code, out, err = self.build()
        self.assertEqual(code, 0, err)
        self.assertIn("3 of synthetic-set-1, pass 1, fail 1, error 1", out)
        nulls = {"in": None, "out": None, "cache_r": None, "cache_w": None}
        common = {"kind": "paseka-case", "version": 1, "run": "synthetic-set-1", "subeval": "memorybench.answer",
                  "epoch": 0, "transcript_ref": None, "model": "answer-model-1", "judge_model": "judge-model-1"}
        self.assertEqual(self.rows(), [
            {**common, "case": "bench-a/q1", "verdict": "pass", "answer": "Paris", "explanation": "",
             "usage": {**nulls, "in": 1200}, "judge_usage": nulls, "wall_s": 2.5, "attribution": None},
            {**common, "case": "bench-a/q2", "verdict": "fail", "answer": "Rome", "explanation": "Wrong city.",
             "usage": {**nulls, "in": 900}, "judge_usage": {**nulls, "in": 300, "out": 40}, "wall_s": None,
             "attribution": "gardener_lost"},
            {**common, "case": "bench-b/q1", "verdict": "error", "answer": None, "explanation": None,
             "usage": nulls, "judge_usage": nulls, "wall_s": None, "attribution": None},
        ])

    def test_builds_the_same_rows_from_a_pin(self):
        index = write_set(self.dir / "served" / "o" / "r" / "releases" / "download" / "t", ANSWERS, VERDICTS)
        pin = self.write("set.pin", f"o/r t {snapshots.sha256_file(index)}\n")
        code, _, err = run(["cases", "build", "--pin", pin, "--base-url", (self.dir / "served").as_uri(),
                            "--attribution", self.write("attribution.jsonl", jsonl(ATTRIBUTION)),
                            "--subeval", "memorybench.answer", "--out", str(self.out)])
        self.assertEqual(code, 0, err)
        self.assertEqual([(r["case"], r["verdict"]) for r in self.rows()],
                         [("bench-a/q1", "pass"), ("bench-a/q2", "fail"), ("bench-b/q1", "error")])

    def test_refuses_a_pin_whose_index_differs(self):
        write_set(self.dir / "served" / "o" / "r" / "releases" / "download" / "t", ANSWERS, VERDICTS)
        pin = self.write("set.pin", f"o/r t {'0' * 64}\n")
        code, _, err = run(["cases", "build", "--pin", pin, "--base-url", (self.dir / "served").as_uri(),
                            "--attribution", self.write("attribution.jsonl", ""),
                            "--subeval", "s", "--out", str(self.out)])
        self.assertEqual(code, 2, err)
        self.assertIn("is not the pin's", err)
        self.assertFalse(self.out.exists())

    def test_refuses_an_asset_whose_sha256_differs(self):
        self.assert_build_refused("is not the index's", tamper=True)

    def test_refuses_a_verdict_without_an_answer(self):
        self.assert_build_refused("1 question(s) without an S4 row, first bench-b/q1", answers=ANSWERS[:2])

    def test_refuses_an_answer_without_a_verdict(self):
        self.assert_build_refused("1 question(s) without an S5 row, first bench-a/q1", verdicts=VERDICTS[1:])

    def test_refuses_an_attribution_line_naming_an_unknown_case(self):
        unknown = {"run": "bench-a", "questionId": "q9", "type": "single-hop", "link": "not_found"}
        self.assert_build_refused("1 line(s) name no case of the set, first bench-a/q9",
                                  attribution=ATTRIBUTION + [unknown])

    def test_refuses_an_attribution_line_of_a_passing_case(self):
        passing = {"run": "bench-a", "questionId": "q1", "type": "single-hop", "link": "not_found"}
        self.assert_build_refused("bench-a/q1 is attributed but its verdict is pass",
                                  attribution=ATTRIBUTION + [passing])

    def test_refuses_an_unknown_label_of_a_completed_verdict(self):
        verdicts = copy.deepcopy(VERDICTS)
        verdicts[0]["label"] = "partial"
        self.assert_build_refused("label 'partial'", verdicts=verdicts)


class ValidateTest(CasesTest):
    def validate(self, rows: list) -> tuple[int, str, str]:
        return run(["cases", "validate", self.write("rows.jsonl", jsonl(rows))])

    def test_accepts_built_rows(self):
        self.build()
        code, out, err = run(["cases", "validate", str(self.out)])
        self.assertEqual((code, err), (0, ""))
        self.assertIn("3 valid row(s) in 1 file(s), 0 error(s)", out)

    def test_rejects_missing_extra_and_mistyped_fields(self):
        missing = row("c1", "pass")
        del missing["judge_model"]
        bad = {
            "missing fields: judge_model": missing,
            "unknown fields: cost": row("c2", "pass", cost=0),
            "epoch is a non-negative integer": row("c3", "pass", epoch="0"),
            "verdict 'ok'": row("c4", "ok"),
            "usage values are null or non-negative integers": row(
                "c5", "pass", usage={"in": 0.5, "out": None, "cache_r": None, "cache_w": None}),
            "judge_usage needs exactly": row("c6", "pass", judge_usage={"in": None}),
            "wall_s is null or a non-negative number": row("c7", "pass", wall_s="1"),
            "attribution is null unless the verdict is fail": row("c8", "pass", attribution="not_found"),
            "kind/version is not paseka-case 1": row("c9", "pass", version=2),
            "answer is null or a string": row("c10", "pass", answer=3),
            "model is null or a non-empty string": row("c11", "pass", model=""),
        }
        for message, r in bad.items():
            with self.subTest(message):
                code, _, err = self.validate([row("ok", "pass"), r])
                self.assertEqual(code, 2)
                self.assertIn(f"rows.jsonl:2: {message}", err)

    def test_rejects_a_case_and_epoch_twice(self):
        code, _, err = self.validate([row("c1", "pass"), row("c1", "fail")])
        self.assertEqual(code, 2)
        self.assertIn("row 2: subeval, case and epoch of row 1", err)
        code, _, err = self.validate([row("c1", "pass"), row("c1", "fail", epoch=1)])
        self.assertEqual((code, err), (0, ""))


class DiffTest(CasesTest):
    def diff(self, a: list, b: list) -> tuple[int, dict | None, str]:
        code, out, err = run(["cases", "diff", self.write("a.jsonl", jsonl(a)), self.write("b.jsonl", jsonl(b))])
        return code, json.loads(out) if code == 0 else None, err

    def test_counts_pairs_and_unpaired_cases(self):
        a = [row("p2f", "pass"), row("f2p", "fail"), row("pp", "pass"), row("ff", "fail"), row("pe", "pass"),
             row("only-a", "pass"), row("e1", "pass", epoch=1)]
        b = [row("p2f", "fail", run="r2"), row("f2p", "pass", run="r2"), row("pp", "pass", run="r2"),
             row("ff", "fail", run="r2"), row("pe", "error", run="r2"), row("only-b", "fail", run="r2"),
             row("e1", "pass", run="r2", subeval="other")]
        code, result, err = self.diff(a, b)
        self.assertEqual(code, 0, err)
        self.assertEqual(result["counters"], {"pass_to_fail": 1, "fail_to_pass": 1, "both_pass": 1, "both_fail": 1,
                                              "with_error": 1, "only_a": 2, "only_b": 2})
        self.assertEqual((result["a"]["rows"], result["b"]["runs"]), (7, ["r2"]))
        self.assertEqual(result["differs"], {"model": False, "judge_model": False})
        self.assertTrue(result["comparable"])

    def test_marks_runs_of_another_model_not_comparable(self):
        code, result, _ = self.diff([row("c", "pass")], [row("c", "pass", model="m2")])
        self.assertEqual(code, 0)
        self.assertEqual(result["differs"], {"model": True, "judge_model": False})
        self.assertEqual((result["a"]["model"], result["b"]["model"]), (["m1"], ["m2"]))
        self.assertFalse(result["comparable"])
        _, result, _ = self.diff([row("c", "pass")], [row("c", "pass", judge_model="j2")])
        self.assertEqual(result["differs"], {"model": False, "judge_model": True})

    def test_refuses_an_invalid_rows_file(self):
        code, result, err = self.diff([row("c", "pass")], [row("c", "maybe")])
        self.assertEqual((code, result), (2, None))
        self.assertIn("b.jsonl:1: verdict 'maybe'", err)


if __name__ == "__main__":
    unittest.main()
