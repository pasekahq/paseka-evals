"""`evals/registries.py` and `paseka-evals registry check` on synthetic scenario and eval registries."""

import subprocess
import tempfile
import unittest
from pathlib import Path

from evals_fixtures import WRAPPER  # puts the checkout root on sys.path

from evals import InputError, records, registries  # noqa: E402

METRICS = records.load_registry()

SCENARIOS = """\
[[scenario]]
id = "s01"
group = "memory"
title = "Asks about the past, gets the right answer"
kind = "capability"
primary = "e1.answer"
adr_ids = ["query.e2e-answers"]
sources = ["paseka#12", "adr:0125", "fb:turn_failed"]

[[scenario]]
id = "s02"
group = "channel"
title = "Writes, gets a fast reply"
kind = "regression"
primary = ""
adr_ids = []
sources = []
"""

EVALS = """\
[[eval]]
id = "e1"
scenarios = ["s01", "s02"]
cadence = "pr"
visibility = "public"

[[eval.subeval]]
id = "e1.answer"
stage = "answer..judge"
input = "synthetic set of 10 questions"
metrics = ["answer.accuracy", "retrieval.hit@5"]
model = "live"
scorer = {id = "judge", version = "1"}
epochs = 1
placement = "bitlaunch"
cost_estimate = 1200

[[eval]]
id = "e2"
scenarios = ["s02"]
cadence = "once"
visibility = "private"
"""


class Load(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def load(self, scenarios: str = SCENARIOS, evals: str = EVALS) -> registries.Registries:
        s, e = Path(self.tmp.name) / "scenarios.toml", Path(self.tmp.name) / "evals.toml"
        s.write_text(scenarios, "utf-8")
        e.write_text(evals, "utf-8")
        return registries.load(s, e, METRICS)

    def rejects(self, pattern: str, scenarios: str = SCENARIOS, evals: str = EVALS) -> None:
        with self.assertRaisesRegex(InputError, pattern):
            self.load(scenarios, evals)

    def test_valid_registries_load_in_file_order(self):
        regs = self.load()
        self.assertEqual([s["id"] for s in regs.scenarios], ["s01", "s02"])
        self.assertEqual([e["id"] for e in regs.evals], ["e1", "e2"])
        self.assertEqual(regs.evals[0]["subeval"][0]["scorer"], {"id": "judge", "version": "1"})

    def test_cost_estimate_may_be_absent_and_replay_may_cost_zero(self):
        self.load(evals=EVALS.replace("cost_estimate = 1200\n", ""))
        self.load(evals=EVALS.replace('model = "live"', 'model = "replay"').replace("1200", "0"))

    def test_unknown_key_is_rejected(self):
        self.rejects(r"scenario 2: unknown keys owner",
                     scenarios=SCENARIOS + 'owner = "x"\n')
        self.rejects(r"eval 2: unknown keys title", evals=EVALS + 'title = "x"\n')
        self.rejects(r"eval 1 subeval 1: unknown keys notes",
                     evals=EVALS.replace("epochs = 1\n", "epochs = 1\nnotes = \"x\"\n"))
        self.rejects(r"eval 1 subeval 1 scorer: unknown keys calibrated",
                     evals=EVALS.replace('version = "1"}', 'version = "1", calibrated = true}'))

    def test_missing_key_is_rejected(self):
        self.rejects(r"scenario 1: missing keys kind",
                     scenarios=SCENARIOS.replace('kind = "capability"\n', "", 1))
        self.rejects(r"eval 2: missing keys cadence", evals=EVALS.replace('cadence = "once"\n', ""))
        self.rejects(r"eval 1 subeval 1: missing keys placement",
                     evals=EVALS.replace('placement = "bitlaunch"\n', ""))
        self.rejects(r"eval 1 subeval 1 scorer: missing keys version",
                     evals=EVALS.replace(', version = "1"', ""))

    def test_source_outside_the_three_forms_is_rejected(self):
        for source in ("bug-log:some-slug", "PQ 16.12", "ulei#5", "paseka#", "paseka#0", "adr:x", "fb:Slow",
                       "GH#12"):
            with self.subTest(source=source):
                self.rejects(r"scenario 1: source .* is not paseka#<issue>, adr:<number> or fb:<signal>",
                             scenarios=SCENARIOS.replace('"fb:turn_failed"', f'"{source}"'))

    def test_primary_naming_no_subeval_is_rejected(self):
        self.rejects(r"scenario 1: primary 'e1.search' is not a sub-eval",
                     scenarios=SCENARIOS.replace('primary = "e1.answer"', 'primary = "e1.search"'))

    def test_primary_of_an_eval_not_listing_the_scenario_is_rejected(self):
        self.rejects(r"scenario 1: primary e1.answer belongs to eval e1, whose scenarios do not list s01",
                     evals=EVALS.replace('scenarios = ["s01", "s02"]', 'scenarios = ["s02"]'))

    def test_eval_scenario_naming_nothing_is_rejected(self):
        self.rejects(r"eval 2: scenario 's03' is not in the scenario registry",
                     evals=EVALS.replace('scenarios = ["s02"]', 'scenarios = ["s02", "s03"]'))

    def test_metric_not_in_the_metric_registry_is_rejected(self):
        self.rejects(r"eval 1 subeval 1: metric 'answer.speed' is not in metrics.toml",
                     evals=EVALS.replace('"retrieval.hit@5"', '"answer.speed"'))

    def test_duplicate_ids_are_rejected(self):
        self.rejects(r"scenario 2: duplicate id s01 \(scenario 1\)",
                     scenarios=SCENARIOS.replace('id = "s02"', 'id = "s01"'))
        self.rejects(r"eval 2: duplicate id e1 \(eval 1\)", evals=EVALS.replace('id = "e2"', 'id = "e1"'))
        second = EVALS.split("[[eval.subeval]]")[1].split("[[eval]]")[0]
        self.rejects(r"eval 2 subeval 1: duplicate id e1.answer \(eval 1 subeval 1\)",
                     evals=EVALS + "\n[[eval.subeval]]" + second)

    def test_value_outside_its_enum_is_rejected(self):
        cases = [
            ("scenarios", 'kind = "capability"', 'kind = "C"', r"scenario 1: kind 'C' is not one of"),
            ("scenarios", 'group = "memory"', 'group = "plugin"', r"scenario 1: group 'plugin' is not one of"),
            ("evals", 'cadence = "pr"', 'cadence = "nightly"', r"eval 1: cadence 'nightly' is not one of"),
            ("evals", 'visibility = "public"', 'visibility = "internal"',
             r"eval 1: visibility 'internal' is not one of"),
            ("evals", 'model = "live"', 'model = "cheap"', r"eval 1 subeval 1: model 'cheap' is not one of"),
            ("evals", 'placement = "bitlaunch"', 'placement = "mac"',
             r"eval 1 subeval 1: placement 'mac' is not one of"),
            ("evals", 'stage = "answer..judge"', 'stage = "answer..ui"', r"eval 1 subeval 1: stage 'answer..ui'"),
        ]
        for file, old, new, pattern in cases:
            with self.subTest(new=new):
                if file == "scenarios":
                    self.rejects(pattern, scenarios=SCENARIOS.replace(old, new, 1))
                else:
                    self.rejects(pattern, evals=EVALS.replace(old, new, 1))

    def test_zero_cost_estimate_of_a_live_model_is_rejected(self):
        self.rejects(r"eval 1 subeval 1: cost_estimate 0 with a live model",
                     evals=EVALS.replace("cost_estimate = 1200", "cost_estimate = 0"))


class Committed(unittest.TestCase):
    def test_committed_registries_pass_the_check(self):
        out = subprocess.run([str(WRAPPER), "registry", "check"], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("scenario(s)", out.stdout)


if __name__ == "__main__":
    unittest.main()
