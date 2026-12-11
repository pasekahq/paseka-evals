"""Eval runner `table` command on synthetic profile reports and release metrics files."""

import copy
import tempfile
import unittest
from pathlib import Path

from evals_fixtures import profile_report, release_metrics, run_table, table_rows, write_text

FAST_NOW = {
    "retrieval": {"datasets": {"synthetic": {
        "mode": "lexical", "embedder": None, "n": 40, "recall@3": 0.75, "recall@10": 0.9, "mrr": 0.6123,
    }}},
    "speed": {"datasets": {"synthetic": {"search_p50_ms": 12.4, "search_p95_ms": 30.6}}, "turn_ms": None},
    "tokens": {"estimator": "chars4", "turns": 3, "per_turn_median": 1234.6, "per_turn_max": 2000,
               "run_cost_usd": 0},
}
FAST_BEFORE = {
    "retrieval": {"datasets": {
        "synthetic": {"mode": "lexical", "embedder": None, "n": 40, "recall@3": 0.7, "mrr": 0.6},
        "miracl-ru": {"mode": "hybrid", "embedder": "bge-m3", "n": 30, "recall@3": 0.5, "mrr": 0.375},
    }},
    "tokens": {"estimator": "chars4", "turns": 3, "per_turn_median": 1300, "per_turn_max": 2100,
               "run_cost_usd": 0},
}
LONG_BEFORE = {
    "retrieval": {"datasets": {"synthetic": {"mode": "lexical", "embedder": None, "n": 400, "recall@3": 0.81,
                                             "mrr": 0.7}}},
}


class ReleaseTable(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.fast_now = profile_report("fast", "2026-12-01T10:00:00Z", FAST_NOW)
        self.previous = release_metrics("v0.4.0", {
            "fast": ("v0.4.0", profile_report("fast", "2026-11-02T09:00:00Z", FAST_BEFORE)),
            "long": ("v0.4.0", profile_report("long", "2026-11-03T22:15:00Z", LONG_BEFORE)),
        })

    def assert_refused(self, reports, previous, message):
        code, metrics, md, stderr = run_table(self.dir, "v0.5.0", reports, previous)
        self.assertEqual(code, 2, stderr)
        self.assertIsNone(metrics)
        self.assertIsNone(md)
        self.assertIn(message, stderr)

    def test_first_release_without_previous(self):
        code, metrics, md, stderr = run_table(self.dir, "v0.1.0", [self.fast_now])
        self.assertEqual(code, 0, stderr)
        self.assertEqual(metrics, {
            "kind": "paseka-evals-release-metrics", "version": 1, "release": "v0.1.0",
            "profiles": {"fast": {"release": "v0.1.0", "run_at": "2026-12-01T10:00:00Z", "report": self.fast_now}},
        })
        heading, header, rows = table_rows(md)
        self.assertIn("v0.1.0", heading)
        self.assertIn("no earlier release to compare with", heading)
        self.assertEqual(header[4:], ["previous", "v0.1.0", "Change"])
        self.assertEqual(rows, {
            ("retrieval", "n", "synthetic", "fast"): ("-", "40", "-"),
            ("retrieval", "mrr", "synthetic", "fast"): ("-", "0.612", "-"),
            ("retrieval", "recall@3", "synthetic", "fast"): ("-", "0.750", "-"),
            ("retrieval", "recall@10", "synthetic", "fast"): ("-", "0.900", "-"),
            ("speed", "search_p50_ms", "synthetic", "fast"): ("-", "12", "-"),
            ("speed", "search_p95_ms", "synthetic", "fast"): ("-", "31", "-"),
            ("tokens", "per_turn_median", "", "fast"): ("-", "1235", "-"),
            ("tokens", "per_turn_max", "", "fast"): ("-", "2000", "-"),
            ("tokens", "run_cost_usd", "", "fast"): ("-", "0.0000", "-"),
        })

    def test_fast_now_and_long_carried_with_its_date(self):
        code, metrics, md, stderr = run_table(self.dir, "v0.5.0", [self.fast_now], self.previous)
        self.assertEqual(code, 0, stderr)
        self.assertEqual(metrics["release"], "v0.5.0")
        self.assertEqual(metrics["profiles"]["long"], self.previous["profiles"]["long"])
        self.assertEqual(metrics["profiles"]["fast"],
                         {"release": "v0.5.0", "run_at": "2026-12-01T10:00:00Z", "report": self.fast_now})
        heading, header, rows = table_rows(md)
        self.assertIn("v0.5.0", heading)
        self.assertIn("v0.4.0", heading)
        self.assertEqual(header, ["Group", "Figure", "Dataset", "Profile", "v0.4.0", "v0.5.0", "Change"])
        self.assertEqual(rows[("retrieval", "recall@3", "synthetic", "fast")], ("0.700", "0.750", "+0.050"))
        self.assertEqual(rows[("tokens", "per_turn_max", "", "fast")], ("2100", "2000", "-100"))
        carried = "last run 2026-11-03 (v0.4.0)"
        self.assertEqual(rows[("retrieval", "recall@3", "synthetic", "long")], ("0.810", "0.810", carried))
        self.assertEqual(rows[("retrieval", "n", "synthetic", "long")], ("400", "400", carried))

    def test_carried_entry_keeps_the_release_it_ran_for(self):
        code, first, _, stderr = run_table(self.dir, "v0.5.0", [self.fast_now], self.previous)
        self.assertEqual(code, 0, stderr)
        code, metrics, md, stderr = run_table(self.dir, "v0.6.0", [], first)
        self.assertEqual(code, 0, stderr)
        self.assertEqual(metrics["profiles"], first["profiles"])
        _, _, rows = table_rows(md)
        self.assertEqual(rows[("retrieval", "recall@3", "synthetic", "long")][2], "last run 2026-11-03 (v0.4.0)")
        self.assertEqual(rows[("retrieval", "recall@3", "synthetic", "fast")][2], "last run 2026-12-01 (v0.5.0)")

    def test_figure_on_one_side_shows_a_dash(self):
        code, _, md, stderr = run_table(self.dir, "v0.5.0", [self.fast_now], self.previous)
        self.assertEqual(code, 0, stderr)
        _, _, rows = table_rows(md)
        self.assertEqual(rows[("retrieval", "recall@10", "synthetic", "fast")], ("-", "0.900", "-"))
        self.assertEqual(rows[("speed", "search_p95_ms", "synthetic", "fast")], ("-", "31", "-"))
        self.assertEqual(rows[("retrieval", "recall@3", "miracl-ru", "fast")], ("0.500", "-", "-"))

    def test_two_reports_of_one_profile_exit_2(self):
        again = profile_report("fast", "2026-12-02T10:00:00Z", FAST_NOW)
        self.assert_refused([self.fast_now, again], self.previous, "two reports of profile fast")

    def test_report_of_another_kind_exits_2(self):
        self.assert_refused([self.previous], None, "expected kind paseka-evals-profile-report")

    def test_malformed_previous_file_exits_2(self):
        no_group = copy.deepcopy(self.previous)
        del no_group["profiles"]["long"]["report"]["metrics"]["speed"]
        string_figure = copy.deepcopy(self.previous)
        string_figure["profiles"]["fast"]["report"]["metrics"]["tokens"]["value"]["per_turn_max"] = "2100"
        cases = {
            "not json": (write_text(self.dir, "bad.json", "{not json"), "is not JSON"),
            "unreadable": (str(self.dir / "missing.json"), "cannot read"),
            "profile report": (self.fast_now, "expected kind paseka-evals-release-metrics"),
            "missing group": (no_group, "expected the groups"),
            "string figure": (string_figure, "per_turn_max: expected a non-negative number"),
            "same release": (release_metrics("v0.5.0", {}), "of v0.5.0 itself"),
        }
        for name, (previous, message) in cases.items():
            with self.subTest(name):
                self.assert_refused([self.fast_now], previous, message)


if __name__ == "__main__":
    unittest.main()
