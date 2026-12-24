"""`paseka-metric` v1 records: the registry, the validator, `profile --records`, `records validate`
and `records judge-eval` (paseka ADR-0180 section 6)."""

import copy
import hashlib
import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from evals_fixtures import WRAPPER, fixture  # puts the checkout root on sys.path

from evals import InputError, records  # noqa: E402
from evals.profiles import FIGURES  # noqa: E402

REGISTRY = records.load_registry()


def good() -> dict:
    return records.record(
        "retrieval.hit@5", 0.63, unit="share", n=302,
        dataset={"id": "locomo", "sha256": "a" * 64, "subset": "conv-26+conv-41", "origin": "public"},
        stage="search", slice_={"category": "single-hop"}, setting={"k": 30, "embedder": "e5-small"},
        subject={"release": "v0.1.0", "commit": "179ca2bf"}, models={"night": "claude-sonnet-5-5"},
        output_snapshot="bench-garden-x", run={"id": "r1", "at": "2026-12-12T15:04:00Z", "class": "model-chain",
                                               "source": "test", "url": None},
        producer={"name": "test", "commit": "3232b86"})


def run(*args, cwd=None):
    return subprocess.run([str(WRAPPER), *map(str, args)], capture_output=True, text=True, cwd=cwd)


class Registry(unittest.TestCase):
    def test_every_profile_figure_is_registered(self):
        # the eight groups and their figure names are kept, so thresholds.toml stays valid
        for group, (labelled, top) in FIGURES.items():
            for pattern in labelled + top:
                name = pattern.replace("[1-9][0-9]*", "7")
                self.assertIsNotNone(REGISTRY.get(f"{group}.{name}"), f"{group}.{name}")

    def test_added_groups_and_no_private_group(self):
        groups = {mid.split(".")[0] for mid in REGISTRY.metrics}
        self.assertTrue({"answer", "cost", "plugin", "release"} <= groups)
        self.assertNotIn("hive", groups)

    def test_k_pattern(self):
        self.assertIsNotNone(REGISTRY.get("retrieval.recall@30"))
        for bad in ("retrieval.recall@0", "retrieval.recall@", "retrieval.recall@k", "retrieval.hit@5x"):
            self.assertIsNone(REGISTRY.get(bad), bad)

    def test_malformed_registry_is_refused(self):
        entry = '[[metric]]\nid = "a.b"\ntitle = "t"\nunit = "{unit}"\ndirection = "higher"\nstage = "search"\nsite_check = ""\n'
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "m.toml"
            p.write_text(entry.format(unit="share"))
            self.assertIsNotNone(records.load_registry(p).get("a.b"))
            for text in (entry.format(unit="furlongs"), entry.format(unit="share") * 2, "x = 1\n"):
                p.write_text(text)
                with self.assertRaises(InputError):
                    records.load_registry(p)


class Validate(unittest.TestCase):
    def assert_bad(self, rec, fragment):
        errors = records.validate(rec, REGISTRY)
        self.assertTrue(any(fragment in e for e in errors), (fragment, errors))

    def test_good_record(self):
        self.assertEqual(records.validate(good(), REGISTRY), [])

    def test_field_errors(self):
        cases = [
            (("metric",), "retrieval.nope", "not in the registry"),
            (("value",), 1.5, "between 0 and 1"),
            (("value",), True, "finite number"),
            (("unit",), "ms", "differs from the registry"),
            (("stage",), "night", "differs from the registry"),
            (("stage",), "garden", "is not one of"),
            (("n",), -1, "non-negative integer"),
            (("dataset", "origin"), "private", "no private dataset"),
            (("dataset", "sha256"), "79fa87e9", "64 lowercase hex"),
            (("run", "at"), "2026-12-12 15:04", "UTC"),
            (("run", "class"), "nightly", "run.class"),
            (("status",), "guessed", "status"),
            (("subject", "commit"), "HEAD", "subject.commit"),
            (("slice",), {"category": ["a"]}, "slice.category"),
            (("models",), {"night": ""}, "models"),
        ]
        for path, value, fragment in cases:
            rec = good()
            target = rec
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            self.assert_bad(rec, fragment)

    @staticmethod
    def legacy(rec: dict, snapshot) -> dict:
        """`rec` as a record of the one `snapshot` field, in the pair's place."""
        out = {}
        for k, v in rec.items():
            if k == "input_snapshot":
                out["snapshot"] = snapshot
            elif k != "output_snapshot":
                out[k] = v
        return out

    def test_a_model_stage_run_names_its_input_from_the_cut_on(self):
        rec = good()
        rec["run"]["class"], rec["input_snapshot"], rec["output_snapshot"] = "model-stage", None, None
        rec["run"]["at"] = "2026-12-20T17:32:27Z"  # written before the rule: kept as it is
        self.assertEqual(records.validate(rec, REGISTRY), [])
        self.assertEqual(records.validate(self.legacy(rec, None), REGISTRY), [])
        rec["run"]["at"] = records.SNAPSHOT_REQUIRED_FROM
        self.assert_bad(rec, "input_snapshot is null: a model-stage run")
        self.assert_bad(self.legacy(rec, "bench-search-x"), "names the stage snapshot it read in input_snapshot")
        rec["input_snapshot"] = "bench-search-x"
        self.assertEqual(records.validate(rec, REGISTRY), [])
        rec["output_snapshot"] = "bench-verdicts-y"
        self.assertEqual(records.validate(rec, REGISTRY), [])
        other = good()
        other["run"]["at"] = "2027-01-01T00:00:00Z"  # a chain run needs no input
        self.assertEqual(records.validate(other, REGISTRY), [])

    def test_the_snapshot_pair_or_the_one_field(self):
        rec = good()
        self.assertEqual(list(rec)[list(rec).index("models") + 1:][:2], ["input_snapshot", "output_snapshot"])
        self.assertEqual(records.snapshots(rec), (None, "bench-garden-x"))
        old = self.legacy(rec, "bench-garden-x")
        self.assertEqual(records.validate(old, REGISTRY), [])
        self.assertEqual(records.snapshots(old), (None, "bench-garden-x"))  # a figure's own snapshot
        old["run"]["class"] = "model-stage"
        self.assertEqual(records.snapshots(old), ("bench-garden-x", None))  # the input of a model-stage run
        both = {**self.legacy(rec, "x"), "output_snapshot": "y"}
        self.assert_bad(both, "unknown fields: output_snapshot")
        half = dict(rec)
        del half["input_snapshot"]
        self.assert_bad(half, "missing fields: input_snapshot")
        for over, fragment in (({"input_snapshot": ""}, "input_snapshot and output_snapshot are null or non-empty"),
                               ({"input_snapshot": "bench-search-a-s1", "output_snapshot": "bench-garden-b-s1"},
                                "output_snapshot bench-garden-b-s1 is a stage before input_snapshot")):
            with self.subTest(over=over):
                self.assert_bad({**rec, **over}, fragment)
        rec["input_snapshot"] = "bench-garden-x"  # a figure of the input stage it carries
        self.assertEqual(records.validate(rec, REGISTRY), [])

    def test_missing_and_extra_fields(self):
        rec = good()
        del rec["status"]
        self.assert_bad(rec, "missing fields: status")
        rec = good()
        rec["comment"] = "x"
        self.assert_bad(rec, "unknown fields: comment")
        self.assert_bad([], "JSON object")

    def test_counts_and_cost_stage(self):
        rec = good()
        rec.update(metric="e2e_errors.total", unit="count", value=2.5, stage="judge")
        self.assert_bad(rec, "whole number")
        rec = good()
        rec.update(metric="cost.tokens_in", unit="tokens", value=10, stage="night")
        self.assert_bad(rec, "slice.stage")
        rec["slice"] = {"stage": "night"}
        self.assertEqual(records.validate(rec, REGISTRY), [])

    def test_comparison_key_ignores_what_changed(self):
        a, b = good(), good()
        b["subject"]["commit"] = "deadbee"
        b["run"]["id"] = "r2"
        b["value"] = 0.7
        self.assertEqual(records.comparison_key(a), records.comparison_key(b))
        b["setting"]["k"] = 5
        self.assertNotEqual(records.comparison_key(a), records.comparison_key(b))

    def test_files_report_lines_and_duplicates(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "r.jsonl"
            bad = copy.deepcopy(good())
            bad["dataset"]["origin"] = "private"
            p.write_text(records.dumps([good(), good()]) + "{oops\n" + records.dumps([bad]))
            errors = records.validate_files([str(p)], REGISTRY)
            self.assertTrue(any(re.search(r"r\.jsonl:2: same metric", e) for e in errors), errors)
            self.assertTrue(any(re.search(r"r\.jsonl:3: not JSON", e) for e in errors), errors)
            self.assertTrue(any(re.search(r"r\.jsonl:4: .*private", e) for e in errors), errors)

    def test_cli(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "r.jsonl"
            p.write_text(records.dumps([good()]))
            done = run("records", "validate", p)
            self.assertEqual(done.returncode, 0, done.stderr)
            p.write_text(records.dumps([dict(good(), metric="hive.load")]))
            done = run("records", "validate", p)
            self.assertEqual(done.returncode, 2)
            self.assertIn("not in the registry", done.stderr)
            self.assertEqual(run("records", "validate", Path(d) / "missing.jsonl").returncode, 2)


EVALS = """\
[[eval]]
id = "e1"

[[eval.subeval]]
id = "e1.answer"

[[eval]]
id = "e2"

[[eval.subeval]]
id = "e2.search"
"""


def good_v11() -> dict:
    return dict(good(), version=1.1, eval="e1", subeval="e1.answer", n_total=310, epochs=1,
                scorer={"id": "judge", "version": "2"})


class ValidateV11(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "evals.toml").write_text(EVALS, "utf-8")
            cls.registry = records.load_registry(records.REGISTRY, Path(d) / "evals.toml")

    def errors(self, **changes) -> list[str]:
        return records.validate(dict(good_v11(), **changes), self.registry)

    def test_v1_and_v11_records_are_accepted(self):
        self.assertEqual(records.validate(good(), self.registry), [])
        self.assertEqual(self.errors(), [])
        self.assertEqual(self.errors(n_total=None), [])

    def test_v11_admits_private_origin_and_partial_status(self):
        rec = good_v11()
        rec["dataset"]["origin"] = "private"
        rec["status"] = "partial"
        self.assertEqual(records.validate(rec, self.registry), [])

    def test_v1_keeps_its_origins_and_statuses(self):
        rec = good()
        rec["dataset"]["origin"] = "private"
        rec["status"] = "partial"
        errors = records.validate(rec, self.registry)
        self.assertTrue(any("no private dataset" in e for e in errors), errors)
        self.assertTrue(any("status 'partial'" in e for e in errors), errors)

    def test_v11_rejections(self):
        cases = [
            ({"eval": "e9"}, "eval 'e9' is not in evals.toml"),
            ({"subeval": "e1.night"}, "subeval 'e1.night' is not in evals.toml"),
            ({"subeval": "e2.search"}, "subeval e2.search belongs to eval e2, not e1"),
            ({"n_total": 301}, "n_total 301 is below n 302"),
            ({"epochs": 0}, "epochs"),
            ({"scorer": {"id": "judge"}}, "scorer needs exactly id, version"),
        ]
        for change, fragment in cases:
            with self.subTest(change=change):
                errors = self.errors(**change)
                self.assertTrue(any(fragment in e for e in errors), errors)

    def test_v11_fields_are_required(self):
        rec = good_v11()
        del rec["scorer"]
        self.assertIn("missing fields: scorer", records.validate(rec, self.registry))


class ProfileRecords(unittest.TestCase):
    def profile(self, d, *extra):
        return run("profile", "fast", "--input", "synthetic=" + fixture("garden-synthetic-k3.json"),
                   "--input", "synthetic=" + fixture("garden-synthetic-k10.json"),
                   "--input", "turns=" + fixture("turn-tokens.json"),
                   "--thresholds", WRAPPER.parent / "thresholds.toml",
                   "--out", Path(d) / "report.json", *extra)

    def test_report_figures_become_valid_records(self):
        with tempfile.TemporaryDirectory() as d:
            done = self.profile(d, "--records", Path(d) / "r.jsonl", "--dataset", "synthetic=synthetic",
                                "--dataset", "turns=synthetic", "--subject-commit", "abcdef1",
                                "--run-id", "ci-1", "--run-source", "paseka ci.yml evals-fast")
            self.assertEqual(done.returncode, 0, done.stderr)
            recs = [json.loads(x) for x in (Path(d) / "r.jsonl").read_text().splitlines()]
            for r in recs:
                self.assertEqual(records.validate(r, REGISTRY), [], r)
            by = {(r["metric"], json.dumps(r["slice"])): r for r in recs}
            report = json.loads((Path(d) / "report.json").read_text())
            ds = report["metrics"]["retrieval"]["value"]["datasets"]["synthetic"]
            self.assertEqual(by[("retrieval.recall@3", "{}")]["value"], ds["recall@3"])
            self.assertEqual(by[("retrieval.recall@10", "{}")]["value"], ds["recall@10"])
            self.assertIn(("retrieval.mrr", '{"category": "ru-exact-same"}'), by)
            self.assertEqual(by[("tokens.per_turn_max", "{}")]["value"], 2000)
            self.assertEqual(by[("speed.search_p50_ms", "{}")]["unit"], "ms")
            self.assertTrue(all(r["run"]["id"] == "ci-1" and r["run"]["class"] == "ci" for r in recs))
            self.assertTrue(all(r["subject"]["commit"] == "abcdef1" for r in recs))

    def test_no_record_without_an_origin(self):
        with tempfile.TemporaryDirectory() as d:
            done = self.profile(d, "--records", Path(d) / "r.jsonl", "--dataset", "turns=synthetic")
            self.assertEqual(done.returncode, 2)
            self.assertIn("synthetic=<origin>", done.stderr)
            self.assertFalse((Path(d) / "report.json").exists())
            for bad in ("synthetic=private", "synthetic=public:abc"):
                done = self.profile(d, "--records", Path(d) / "r.jsonl", "--dataset", bad)
                self.assertEqual(done.returncode, 2, bad)

    def test_without_records_nothing_changes(self):
        with tempfile.TemporaryDirectory() as d:
            done = self.profile(d)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(sorted(p.name for p in Path(d).iterdir()), ["report.json"])


JUDGE_RESULT = {
    "judge": "claude-haiku-5-5 judge-v2",
    "usage": {"calls": 2, "tokens_in": 1000, "tokens_out": 500, "cost_usd": 0.004, "model": "claude-haiku-5-5"},
    "scores": {"cases": 10, "scored": 10,
               "accuracy": {"all": 0.8, "scored": 10, "counts": {"duplicate": [3, 4], "none": [5, 6]}},
               "silent_damage_pairs": [1, 40]},
    "gate": {"passed": True, "missed": []},
}


class JudgeEvalRecords(unittest.TestCase):
    def convert(self, d, *extra):
        res = Path(d) / "judge-eval.json"
        res.write_text(json.dumps(JUDGE_RESULT))
        bank = Path(d) / "bank.jsonl"
        bank.write_text('{"case": 1}\n')
        out = Path(d) / "r.jsonl"
        done = run("records", "judge-eval", res, "--bank", bank, "--out", out, "--run-id", "je-1",
                   "--run-at", "2026-12-12T10:00:00Z", *extra)
        return done, out

    def test_records(self):
        with tempfile.TemporaryDirectory() as d:
            done, out = self.convert(d, "--subject-commit", "abcdef1")
            self.assertEqual(done.returncode, 0, done.stderr)
            recs = [json.loads(x) for x in out.read_text().splitlines()]
            for r in recs:
                self.assertEqual(records.validate(r, REGISTRY), [], r)
            by = {(r["metric"], json.dumps(r["slice"])): r for r in recs}
            acc = by[("gardener.judge_accuracy", "{}")]
            self.assertEqual((acc["value"], acc["n"], acc["status"]), (0.8, 10, "measured"))
            self.assertEqual(acc["dataset"]["origin"], "synthetic")
            self.assertEqual(acc["setting"], {"prompt": "judge-v2"})
            self.assertEqual(acc["models"], {"night_judge": "claude-haiku-5-5"})
            self.assertEqual(by[("gardener.judge_accuracy", '{"relation": "duplicate"}')]["value"], 0.75)
            self.assertEqual(by[("gardener.silent_corruptions", "{}")]["value"], 1)
            self.assertEqual(by[("cost.usd_api_equiv", '{"stage": "night", "part": "judge"}')]["value"], 0.004)

    def test_a_run_of_today_names_the_case_bank_as_its_input(self):
        with tempfile.TemporaryDirectory() as d:
            done, out = self.convert(d, "--run-at", records.SNAPSHOT_REQUIRED_FROM)
            self.assertEqual(done.returncode, 0, done.stderr)
            bank = hashlib.sha256((Path(d) / "bank.jsonl").read_bytes()).hexdigest()
            self.assertEqual({json.loads(x)["input_snapshot"] for x in out.read_text().splitlines()},
                             {f"reconcile-eval-{bank[:12]}"})

    def test_replay_is_harness_only(self):
        with tempfile.TemporaryDirectory() as d:
            done, out = self.convert(d, "--run-class", "replay")
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertTrue(all(json.loads(x)["status"] == "harness-only" for x in out.read_text().splitlines()))

    def test_bad_run_time_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            res = Path(d) / "judge-eval.json"
            res.write_text(json.dumps(JUDGE_RESULT))
            done = run("records", "judge-eval", res, "--bank", res, "--out", Path(d) / "r.jsonl",
                       "--run-id", "x", "--run-at", "yesterday")
            self.assertEqual(done.returncode, 2)
            self.assertFalse((Path(d) / "r.jsonl").exists())


class Backfill(unittest.TestCase):
    def test_committed_records_are_valid(self):
        files = sorted(str(p) for p in (WRAPPER.parent / "results" / "metrics").glob("*.jsonl"))
        self.assertTrue(files)
        self.assertEqual(records.validate_files(files, REGISTRY), [])


if __name__ == "__main__":
    unittest.main()
