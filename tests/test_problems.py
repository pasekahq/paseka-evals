"""`paseka-evals problems` validate and project, and `paseka-evals privacy check`, on synthetic data."""

import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from evals_fixtures import main  # puts the checkout root on sys.path

from evals import records  # noqa: E402

SALT = "synthetic-host-salt-0123456789\n"


def run(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


def problem(pid: str, **over) -> dict:
    p = {"id": pid, "scenario": "s01", "failure_class": "list_frame", "kind": "bug-log", "decision": None,
         "cases": [], "origin": "private", "note": "a host field"}
    p.update(over)
    return p


def case_row(case: str, verdict: str, run_id: str = "r1", epoch: int = 0) -> dict:
    return {"kind": "paseka-case", "version": 1, "run": run_id, "subeval": "memorybench.answer", "case": case,
            "epoch": epoch, "verdict": verdict, "answer": None, "explanation": None,
            "usage": {"in": None, "out": None, "cache_r": None, "cache_w": None},
            "judge_usage": {"in": None, "out": None, "cache_r": None, "cache_w": None}, "wall_s": None,
            "attribution": None, "transcript_ref": None, "model": None, "judge_model": None}


def jsonl(rows: list) -> str:
    return "".join(json.dumps(r) + "\n" for r in rows)


class ProblemsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.public = self.dir / "public.jsonl"
        self.aggregates = self.dir / "aggregates.json"
        self.salt = self.write("salt", SALT)

    def write(self, name: str, text: str) -> str:
        path = self.dir / name
        path.write_text(text, "utf-8")
        return str(path)

    def project(self, rows: list, *case_files: list, salt: str | None = None) -> tuple[int, str]:
        argv = ["problems", "project", self.write("problems.jsonl", jsonl(rows)),
                "--salt-file", salt or self.salt, "--public", str(self.public), "--aggregates", str(self.aggregates)]
        for i, rows_ in enumerate(case_files):
            argv += ["--cases", self.write(f"cases-{i}.jsonl", jsonl(rows_))]
        code, _, err = run(argv)
        return code, err

    def projected(self) -> list[dict]:
        return [json.loads(line) for line in self.public.read_text().splitlines()]

    def assert_refused(self, code: int, err: str, fragment: str) -> None:
        self.assertEqual(code, 2, err)
        self.assertIn(fragment, err)
        self.assertFalse(self.public.exists() or self.aggregates.exists(), "a refused projection writes nothing")


class Validate(ProblemsTest):
    def test_accepts_valid_rows_with_host_fields(self):
        rows = [problem("p-one"), problem("p-two", kind="feedback", occurrences=12, decision="case-in",
                                           cases=["c1", "c2"])]
        code, out, err = run(["problems", "validate", self.write("p.jsonl", jsonl(rows))])
        self.assertEqual(code, 0, err)
        self.assertIn("2 valid problem(s) in 1 file(s), 0 error(s)", out)

    def test_rejections_name_file_and_line(self):
        def without(field):
            p = problem("p-x")
            del p[field]
            return p
        cases = [
            (without("scenario"), "missing fields: scenario"),
            (without("decision"), "missing fields: decision"),
            (without("cases"), "missing fields: cases"),
            (problem("p-x", kind="feedback"), "missing fields: occurrences"),
            (problem("P x"), "id is a slug"),
            (problem("p-x", scenario="s99"), "scenario 's99' is not in scenarios.toml"),
            (problem("p-x", failure_class="List-frame"), "failure_class is [a-z][a-z0-9_]*"),
            (problem("p-x", failure_class="a" * 33), "at most 32 characters"),
            (problem("frame", failure_class="frame"), "failure_class equals or contains the id"),
            (problem("list-job", failure_class="wrong_list_job_frame"), "equals or contains the id"),
            (problem("p-x", kind="issue"), "kind 'issue' is not one of bug-log, feedback"),
            (problem("p-x", kind="feedback", occurrences=0), "occurrences is a positive integer"),
            (problem("p-x", occurrences=True), "occurrences is a positive integer"),
            (problem("p-x", decision="fix"), "decision 'fix' is not null or one of"),
            (problem("p-x", cases="c1"), "cases is a list of case ids"),
            (problem("p-x", cases=["c1", "c1"]), "cases repeats a case id"),
            (problem("p-x", origin="public"), "origin is private"),
            ("[1, 2]", "a problem is a JSON object"),
        ]
        for bad, fragment in cases:
            with self.subTest(fragment=fragment):
                text = jsonl([problem("p-ok")]) + (bad + "\n" if isinstance(bad, str) else jsonl([bad]))
                path = self.write("p.jsonl", text)
                code, _, err = run(["problems", "validate", path])
                self.assertEqual(code, 2, err)
                self.assertIn(f"{path}:2: ", err)
                self.assertIn(fragment, err)

    def test_rejects_a_repeated_id(self):
        path = self.write("p.jsonl", jsonl([problem("p-x"), problem("p-x", scenario="s02")]))
        code, _, err = run(["problems", "validate", path])
        self.assertEqual(code, 2, err)
        self.assertIn(f"{path}:2: id of line 1", err)


class Project(ProblemsTest):
    def test_public_rows_carry_exactly_the_four_fields_and_statuses(self):
        rows = [problem("p-none"), problem("p-unrun", cases=["c-unrun"]),
                problem("p-fails", cases=["c-pass", "c-fail"]), problem("p-passes", cases=["c-pass"]),
                problem("p-error", cases=["c-error"])]
        cases = [case_row("c-pass", "pass"), case_row("c-fail", "fail"), case_row("c-error", "error")]
        code, err = self.project(rows, cases)
        self.assertEqual(code, 0, err)
        public = self.projected()
        self.assertEqual({tuple(p) for p in public}, {("id", "scenario", "failure_class", "status")})
        self.assertEqual(sorted(p["status"] for p in public),
                         ["case", "case", "case_fails", "case_passes", "no_case"])
        text = self.public.read_text()
        for pid in ("p-none", "p-unrun", "p-fails", "p-passes", "c-pass", "a host field"):
            self.assertNotIn(pid, text)

    def test_status_follows_the_newest_run_of_each_case(self):
        older = [case_row("c1", "fail", "r1"), case_row("c2", "pass", "r1")]
        newer = [case_row("c1", "pass", "r2"), case_row("c1", "pass", "r2", epoch=1), case_row("c2", "fail", "r2")]
        rows = [problem("p-a", cases=["c1"]), problem("p-b", scenario="s02", cases=["c2"])]
        self.assertEqual(self.project(rows, older, newer)[0], 0)
        self.assertEqual([p["status"] for p in self.projected()], ["case_passes", "case_fails"])
        self.assertEqual(self.project(rows, newer, older)[0], 0)
        self.assertEqual([p["status"] for p in self.projected()], ["case_fails", "case_passes"])

    def test_one_failing_epoch_of_the_newest_run_fails_the_case(self):
        cases = [case_row("c1", "pass", "r2"), case_row("c1", "fail", "r2", epoch=1)]
        self.assertEqual(self.project([problem("p-a", cases=["c1"])], cases)[0], 0)
        self.assertEqual(self.projected()[0]["status"], "case_fails")

    def test_opaque_ids_are_stable_and_keyed_by_the_salt(self):
        rows = [problem("p-a"), problem("p-b", scenario="s02")]
        self.assertEqual(self.project(rows)[0], 0)
        first = self.public.read_text()
        self.assertEqual(self.project(list(reversed(rows)))[0], 0)
        self.assertEqual(self.public.read_text(), first)
        ids = [p["id"] for p in self.projected()]
        self.assertEqual(len(set(ids)), 2)
        self.assertTrue(all(len(i) == 16 and set(i) <= set("0123456789abcdef") for i in ids), ids)
        self.assertEqual(self.project(rows, salt=self.write("other-salt", "another-synthetic-salt-9876543210"))[0], 0)
        self.assertTrue(set(ids).isdisjoint(p["id"] for p in self.projected()))

    def test_aggregates_per_scenario(self):
        rows = [problem("p-a", cases=["c1", "c2"]), problem("p-b", kind="feedback", occurrences=40, cases=["c2"]),
                problem("p-c", occurrences=3), problem("p-d", scenario="s02", kind="feedback", occurrences=5)]
        code, err = self.project(rows)
        self.assertEqual(code, 0, err)
        aggregates = json.loads(self.aggregates.read_text())
        self.assertEqual(aggregates["s01"], {"problems": 3, "with_case": 2, "occurrences": 44, "live_cases": 2})
        self.assertEqual(aggregates["s02"], {"problems": 1, "with_case": 0, "occurrences": 5, "live_cases": 0})
        self.assertEqual(aggregates["s03"], {"problems": 0, "with_case": 0, "occurrences": 0, "live_cases": 0})

    def test_refuses_without_a_usable_salt_file(self):
        self.assert_refused(*self.project([problem("p-a")], salt=str(self.dir / "absent")),
                            "cannot read the salt file")
        self.assert_refused(*self.project([problem("p-a")], salt=self.write("short", "short\n")),
                            "at least 16 bytes")
        code, _, err = run(["problems", "project", self.write("p.jsonl", jsonl([problem("p-a")])),
                            "--public", str(self.public), "--aggregates", str(self.aggregates)])
        self.assertEqual(code, 2, err)
        self.assertIn("--salt-file", err)
        self.assertFalse(self.public.exists() or self.aggregates.exists())

    def test_refuses_invalid_input_and_writes_nothing(self):
        self.assert_refused(*self.project([problem("p-a"), problem("p-b", origin="public")]),
                            "problems.jsonl:2: origin is private")
        bad_rows = [dict(case_row("c1", "pass"), verdict="maybe")]
        self.assert_refused(*self.project([problem("p-a", cases=["c1"])], bad_rows), "cases-0.jsonl:1: verdict")


def metric(**over) -> dict:
    rec = records.record("answer.accuracy", 0.8, unit="share", n=40,
                         dataset={"id": "private-set", "sha256": "b" * 64, "subset": None, "origin": "private"},
                         stage="judge", run={"id": "run-1", "at": "2026-01-02T03:04:05Z", "class": "model-chain",
                                             "source": None, "url": None},
                         producer={"name": "paseka-evals export", "commit": None},
                         models={"answer": "model-1"})
    rec.update(version=1.1, eval="memorybench", subeval="memorybench.answer", n_total=40, epochs=1,
               scorer={"id": "judge", "version": "1"})
    for path, value in over.items():
        *parents, last = path.split("__")
        target = rec
        for p in parents:
            target = target[p]
        target[last] = value
    return rec


PUBLIC = {"id": "0123456789abcdef", "scenario": "s01", "failure_class": "list_frame", "status": "case"}


class PrivacyCheck(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)

    def check(self, files: dict[str, str]) -> tuple[int, str]:
        for name, text in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, "utf-8")
        subprocess.run(["git", "-C", str(self.root), "add", "-A"], check=True)
        code, _, err = run(["privacy", "check", "--root", str(self.root)])
        return code, err

    def test_a_clean_tree_passes(self):
        files = {"results/problems/p.jsonl": jsonl([PUBLIC]),
                 "results/problems/aggregates.json": json.dumps(
                     {"s01": {"problems": 1, "with_case": 1, "occurrences": 3, "live_cases": 1}}),
                 "results/metrics/m.jsonl": jsonl([metric(), records.record(
                     "answer.accuracy", 0.5, unit="share", n=1, stage="judge", producer={"name": "t", "commit": None},
                     dataset={"id": "d", "sha256": None, "subset": "first 1", "origin": "public"},
                     run={"id": "r", "at": "2026-01-02T03:04:05Z", "class": "ci", "source": "ci", "url": None})]),
                 "notes.jsonl": "not json\n"}
        code, err = self.check(files)
        self.assertEqual(code, 0, err)

    def test_an_uncommitted_file_is_not_read(self):
        (self.root / "host.jsonl").write_text(jsonl([problem("p-a")]))
        code, _, err = run(["privacy", "check", "--root", str(self.root)])
        self.assertEqual(code, 0, err)

    def assert_fails(self, files: dict[str, str], where: str, fragment: str) -> None:
        code, err = self.check(files)
        self.assertEqual(code, 2, err)
        self.assertIn(where, err)
        self.assertIn(fragment, err)

    def test_projection_failures(self):
        cases = [
            (dict(PUBLIC, note="x"), "exactly the fields id, scenario, failure_class, status"),
            ({k: v for k, v in PUBLIC.items() if k != "status"}, "exactly the fields"),
            (dict(PUBLIC, id="p-a"), "id is 16 lowercase hex digits"),
            (dict(PUBLIC, scenario="s99"), "scenario 's99' is not in scenarios.toml"),
            (dict(PUBLIC, failure_class="List frame"), "failure_class is"),
            (dict(PUBLIC, status="fixed"), "status 'fixed' is not one of"),
        ]
        for bad, fragment in cases:
            with self.subTest(fragment=fragment):
                self.assert_fails({"results/problems/p.jsonl": jsonl([PUBLIC, bad])},
                                  "results/problems/p.jsonl:2: ", fragment)

    def test_problems_directory_failures(self):
        self.assert_fails({"results/problems/notes.md": "x"}, "results/problems/notes.md:1: ", "holds only")
        self.assert_fails({"results/problems/a.json": json.dumps({"s01": {"problems": 1}})},
                          "results/problems/a.json:1: ", "s01: exactly problems, with_case")
        self.assert_fails({"results/problems/a.json": json.dumps({"p-a": {}})},
                          "results/problems/a.json:1: ", "'p-a' is not a scenario")

    def test_a_committed_private_problem_fails(self):
        self.assert_fails({"data/problems.jsonl": jsonl([PUBLIC, problem("p-a")])},
                          "data/problems.jsonl:2: ", "a record of origin private is committed")

    def test_a_private_record_committed_as_json_fails(self):
        self.assert_fails({"data/one.json": json.dumps(problem("p-a")), "data/notes.json": "{not json"},
                          "data/one.json:1: ", "a record of origin private is committed")
        self.assert_fails({"data/list.json": json.dumps([PUBLIC, problem("p-b")])},
                          "data/list.json:1: item 2: ", "a record of origin private is committed")

    def test_private_metric_record_failures(self):
        cases = [
            ({"dataset__subset": "first 10"}, "dataset.subset of a private record is null"),
            ({"slice": {"category": "x"}}, "slice of a private record is {}"),
            ({"setting": {"k": 5}}, "setting of a private record is {}"),
            ({"subject__release": "v1.0.0"}, "subject of a private record is"),
            ({"snapshot": "snap-1"}, "snapshot of a private record is null"),
            ({"run__source": "a person's card"}, "run.source of a private record is null"),
            ({"run__url": "https://example.invalid/run"}, "run.url of a private record is null"),
            ({"dataset__id": "a private set"}, "dataset.id of a private record is a name"),
            ({"run__id": "r" * 65}, "run.id of a private record is a name"),
            ({"models": {"answer": "model 1"}}, "models.answer of a private record is a name"),
            ({"producer__name": "export, by hand"}, "producer.name of a private record"),
            ({"note": "x"}, "unknown fields: note"),
            ({"version": 1}, "no private dataset in v1"),
        ]
        for over, fragment in cases:
            with self.subTest(fragment=fragment):
                self.assert_fails({"results/metrics/m.jsonl": jsonl([metric(), metric(**over)])},
                                  "results/metrics/m.jsonl:2: ", fragment)


if __name__ == "__main__":
    unittest.main()
