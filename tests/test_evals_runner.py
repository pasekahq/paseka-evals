"""Eval runner `profile` command on synthetic garden-eval and token-count inputs."""

import hashlib
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from evals_fixtures import (
    FIXTURES,
    GROUP_IDS,
    WRAPPER,
    fixture,
    fixture_json,
    run_profile,
    write_json,
    write_text,
    write_thresholds,
)

GARDEN_INPUTS = [
    "synthetic=" + fixture("garden-synthetic-k3.json"),
    "synthetic=" + fixture("garden-synthetic-k10.json"),
]
TOKENS_INPUT = "turns=" + fixture("turn-tokens.json")
FAST_INPUTS = GARDEN_INPUTS + [TOKENS_INPUT]


class Runner(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def assert_refused(self, profile, inputs, message, thresholds=None):
        args = (self.dir, profile, inputs) + ((thresholds,) if thresholds else ())
        code, report, stderr = run_profile(*args)
        self.assertEqual(code, 2, stderr)
        self.assertIsNone(report)
        self.assertIn(message, stderr)

    def test_fast_fills_retrieval_speed_and_tokens(self):
        code, report, stderr = run_profile(self.dir, "fast", FAST_INPUTS)
        self.assertEqual(code, 0, stderr)
        self.assertEqual(report["profile"], "fast")
        self.assertRegex(report["run_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(list(report["metrics"]), GROUP_IDS)
        sha = hashlib.sha256((FIXTURES / "turn-tokens.json").read_bytes()).hexdigest()
        self.assertEqual(report["inputs"][2], {
            "label": "turns", "kind": "turn-context-tokens",
            "path": fixture("turn-tokens.json"), "sha256": sha,
        })
        self.assertEqual([i["kind"] for i in report["inputs"]], ["garden-eval"] * 2 + ["turn-context-tokens"])

        m = report["metrics"]
        synthetic = m["retrieval"]["value"]["datasets"]["synthetic"]
        self.assertEqual(synthetic["mode"], "lexical")
        self.assertEqual((synthetic["recall@3"], synthetic["recall@10"], synthetic["mrr"]), (0.75, 1.0, 0.625))
        self.assertEqual(synthetic["per_category"]["en-paraphrase-xlang"],
                         {"n": 2, "recall@3": 0.5, "recall@10": 1.0, "mrr": 0.5})
        self.assertIsNone(m["retrieval"]["reason"])
        self.assertEqual(m["speed"]["value"]["datasets"],
                         {"synthetic": {"search_p50_ms": 1.5, "search_p95_ms": 4.25}})
        self.assertIsNone(m["speed"]["value"]["turn_ms"])
        self.assertIn("turn_ms", m["speed"]["reason"])

        tokens = m["tokens"]["value"]
        self.assertEqual((tokens["per_turn_median"], tokens["per_turn_max"], tokens["turns"]), (1200, 2000, 3))
        self.assertEqual(tokens["by_input"]["turn-plan-trip"]["parts"]["system"], 800)
        self.assertEqual(tokens["run_cost_usd"], 0)

        for group in ("e2e_errors", "preload", "gardener", "false_premise", "zero_violations"):
            self.assertEqual(m[group], {"value": None, "reason": "not produced by profile fast"})

    def test_committed_thresholds_report_without_gating(self):
        # the labels paseka's CI job `evals-fast` gives its two languages
        inputs = [s.replace("synthetic=", f"synthetic-{lang}=") for lang in ("en", "ru") for s in GARDEN_INPUTS]
        code, report, stderr = run_profile(self.dir, "fast", inputs + [TOKENS_INPUT])
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(report["thresholds"], [
            {"metric": "retrieval.recall@3", "label": "synthetic-en", "op": ">=", "value": 0.5,
             "mode": "report", "observed": 0.75, "outcome": "pass"},
            {"metric": "retrieval.recall@3", "label": "synthetic-ru", "op": ">=", "value": 0.53,
             "mode": "report", "observed": 0.75, "outcome": "pass"},
            {"metric": "zero_violations.count", "label": None, "op": "==", "value": 0,
             "mode": "report", "observed": None, "outcome": "no data"},
        ])

    def test_long_with_two_retrieval_datasets_and_no_token_file(self):
        inputs = GARDEN_INPUTS + ["miracl-ru=" + fixture("garden-miracl-ru-k3.json")]
        code, report, stderr = run_profile(self.dir, "long", inputs)
        self.assertEqual(code, 0, stderr)
        self.assertEqual({i["kind"] for i in report["inputs"]}, {"garden-eval"})
        datasets = report["metrics"]["retrieval"]["value"]["datasets"]
        self.assertEqual(sorted(datasets), ["miracl-ru", "synthetic"])
        ru = datasets["miracl-ru"]
        self.assertEqual((ru["mode"], ru["embedder"], ru["recall@3"], ru["mrr"]),
                         ("hybrid", "bge-m3-int8-onnx-cls-512", 0.5, 0.375))
        self.assertNotIn("recall@10", ru)
        self.assertEqual(report["metrics"]["speed"]["value"]["datasets"]["miracl-ru"],
                         {"search_p50_ms": 88.0, "search_p95_ms": 110.0})
        self.assertEqual(sorted(report["metrics"]["speed"]["value"]["datasets"]), ["miracl-ru", "synthetic"])
        for group in ("e2e_errors", "tokens"):
            self.assertEqual(report["metrics"][group], {"value": None, "reason": "not produced by profile long"})

    def test_long_refuses_a_token_file(self):
        self.assert_refused("long", GARDEN_INPUTS + [TOKENS_INPUT],
                            "profile long does not take input kind turn-context-tokens")

    def test_cheap_and_full_report_every_group_null(self):
        for profile in ("cheap", "full"):
            with self.subTest(profile=profile):
                code, report, stderr = run_profile(self.dir, profile, [])
                self.assertEqual(code, 0, stderr)
                self.assertEqual(report["inputs"], [])
                reason = f"profile {profile} needs an LLM and has no producer yet"
                self.assertEqual(report["metrics"], {g: {"value": None, "reason": reason} for g in GROUP_IDS})
                self.assertEqual({r["outcome"] for r in report["thresholds"]}, {"no data"})

    def test_cheap_refuses_any_input(self):
        self.assert_refused("cheap", [TOKENS_INPUT],
                            "profile cheap does not take input kind turn-context-tokens")

    def test_failing_gate_exits_1_with_the_report(self):
        thresholds = write_thresholds(self.dir, [
            {"metric": "retrieval.recall@3", "label": "synthetic", "op": ">=", "value": 0.9, "mode": "gate"},
            {"metric": "tokens.per_turn_max", "op": "<=", "value": 4000, "mode": "gate"},
        ])
        code, report, _ = run_profile(self.dir, "fast", FAST_INPUTS, thresholds)
        self.assertEqual(code, 1)
        self.assertEqual([(r["observed"], r["outcome"]) for r in report["thresholds"]],
                         [(0.75, "fail"), (2000, "pass")])

    def test_passing_gate_exits_0(self):
        thresholds = write_thresholds(self.dir, [
            {"metric": "speed.search_p95_ms", "label": "synthetic", "op": "<", "value": 10, "mode": "gate"},
        ])
        code, report, _ = run_profile(self.dir, "fast", FAST_INPUTS, thresholds)
        self.assertEqual(code, 0)
        self.assertEqual(report["thresholds"][0]["outcome"], "pass")

    def test_a_label_the_report_does_not_have_warns_and_fails_a_gate(self):
        entry = {"metric": "retrieval.recall@3", "label": "synthetic-en", "op": ">=", "value": 0.5}
        other_k = {**entry, "metric": "retrieval.recall@7", "label": "synthetic"}
        for mode, bad, want in (("report", entry, (0, "no data")), ("gate", entry, (1, "fail")),
                                ("gate", other_k, (1, "fail"))):
            with self.subTest(mode, metric=bad["metric"]):
                thresholds = write_thresholds(self.dir, [{**bad, "mode": mode}])
                code, report, stderr = run_profile(self.dir, "fast", FAST_INPUTS, thresholds)
                self.assertEqual((code, report["thresholds"][0]["outcome"]), want)
                self.assertIn(f"{bad['metric']}[{bad['label']}] checks nothing", stderr)
                self.assertIn("its datasets are synthetic", stderr)
        # a profile without the group has no data for the entry, which is no mistake
        code, report, stderr = run_profile(self.dir, "full", [], write_thresholds(self.dir, [{**entry, "mode": "gate"}]))
        self.assertEqual((code, stderr, report["thresholds"][0]["outcome"]), (0, "", "no data"))

    def test_an_entry_for_another_profile_is_left_out(self):
        entry = {"metric": "retrieval.recall@3", "label": "synthetic-en", "op": ">=", "value": 0.5, "mode": "gate"}
        thresholds = write_thresholds(self.dir, [{**entry, "profile": "fast"}])
        code, report, stderr = run_profile(self.dir, "long", GARDEN_INPUTS, thresholds)
        self.assertEqual((code, stderr, report["thresholds"]), (0, "", []))
        self.assertEqual(run_profile(self.dir, "fast", FAST_INPUTS, thresholds)[0], 1)

    def test_malformed_inputs_exit_2(self):
        tokens = fixture_json("turn-tokens.json")
        garden = fixture_json("garden-synthetic-k3.json")
        no_recall = {**garden, "lexical": {**garden["lexical"]}}
        del no_recall["lexical"]["recall@3"]
        cases = {
            "not json": ("synthetic", write_text(self.dir, "bad.json", "{not json"), "is not JSON"),
            "unreadable": ("synthetic", str(self.dir / "missing.json"), "cannot read"),
            "unknown kind": ("synthetic", write_json(self.dir, "kind.json", {"kind": "quota-probe"}), "unknown kind"),
            "no recall": ("synthetic", write_json(self.dir, "recall.json", no_recall), "missing 'recall@3'"),
            "no turns": ("turns", write_json(self.dir, "turns.json", {**tokens, "inputs": []}), "inputs: empty"),
            "string tokens": (
                "turns",
                write_json(self.dir, "str.json", {**tokens, "inputs": [{"id": "a", "tokens": "9", "parts": {}}]}),
                "tokens: expected int",
            ),
        }
        for name, (label, path, message) in cases.items():
            with self.subTest(name):
                inputs = [f"{label}={path}"] + [s for s in FAST_INPUTS if not s.startswith(label + "=")]
                self.assert_refused("fast", inputs, message)

    def test_missing_expected_kind_exits_2(self):
        self.assert_refused("fast", FAST_INPUTS[:2],
                            "profile fast takes 1 input(s) of kind turn-context-tokens, got 0")

    def test_same_dataset_and_k_twice_exits_2(self):
        self.assert_refused("fast", FAST_INPUTS + [FAST_INPUTS[0]], "two garden-eval reports with the same k")

    def test_unknown_profile_exits_2(self):
        code, report, stderr = run_profile(self.dir, "medium", [])
        self.assertEqual(code, 2)
        self.assertIsNone(report)
        self.assertIn("invalid choice: 'medium'", stderr)

    def test_bad_threshold_entries_exit_2(self):
        cases = {
            "unknown figure": ({"metric": "retrieval.recal@3", "label": "synthetic", "op": ">=", "value": 1,
                                "mode": "report"}, "is not a figure per dataset label"),
            "label missing": ({"metric": "retrieval.mrr", "op": ">=", "value": 1, "mode": "report"},
                              "is not a figure without a dataset label"),
            "bad op": ({"metric": "zero_violations.count", "op": "=", "value": 0, "mode": "report"}, "op '='"),
            "bad mode": ({"metric": "zero_violations.count", "op": "==", "value": 0, "mode": "warn"}, "mode 'warn'"),
            "bad profile": ({"metric": "zero_violations.count", "op": "==", "value": 0, "mode": "report",
                             "profile": "quick"}, "profile 'quick' is not one of"),
        }
        for name, (entry, message) in cases.items():
            with self.subTest(name):
                self.assert_refused("fast", FAST_INPUTS, message, write_thresholds(self.dir, [entry]))

    def test_wrapper_runs_isolated(self):
        out = self.dir / "report.json"
        done = subprocess.run(
            ["sh", str(WRAPPER), "profile", "full", "--thresholds", str(WRAPPER.parent / "thresholds.toml"),
             "--out", str(out)],
            cwd=self.dir, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(re.search(r"profile full, 0 gate threshold\(s\) failed", done.stdout))
        self.assertTrue(out.exists())


if __name__ == "__main__":
    unittest.main()
