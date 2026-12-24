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


MAPPINGS = """
[[mapping]]
subeval = "e1.answer"
dataset = ["d1"]
run_class = ["model-chain"]
stage = ["answer", "judge"]
"""


def rec(dataset: str, run_class: str, metric: str = "answer.accuracy", stage: str = "judge", **v11) -> dict:
    r = records.record(metric, 0.5, unit="share", n=10,
                       dataset={"id": dataset, "sha256": None, "subset": None, "origin": "synthetic"},
                       stage=stage, run={"id": f"r-{run_class}", "at": "2026-01-02T03:04:05Z", "class": run_class,
                                         "source": None, "url": None},
                       producer={"name": "test", "commit": None})
    return dict(r, version=1.1, **v11) if v11 else r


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
        for source in ("bug-log:some-slug", "note:x", "ulei#5", "paseka#", "paseka#0", "adr:x", "fb:Slow",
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

    def test_runner_command_is_allowed_only_with_runner_placement(self):
        command = "cost_estimate = 1200\ncommand = 'python3 run.py --out \"$OUT/r.json\"'\n"
        runner = EVALS.replace('placement = "bitlaunch"', 'placement = "runner"').replace("cost_estimate = 1200\n",
                                                                                         command)
        self.assertIn("command", self.load(evals=runner).evals[0]["subeval"][0])
        self.rejects(r"eval 1 subeval 1: command with placement bitlaunch",
                     evals=EVALS.replace("cost_estimate = 1200\n", command))
        self.rejects(r"eval 1 subeval 1: command is a non-empty string",
                     evals=runner.replace("command = 'python3", "command = ''\n#'"))
        self.rejects(r"eval 1 subeval 1: command is one line without tabs",
                     evals=runner.replace("run.py ", "run.py\t"))


class Mapping(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        (self.dir / "scenarios.toml").write_text(SCENARIOS, "utf-8")

    def write_evals(self, text: str) -> Path:
        path = self.dir / "evals.toml"
        path.write_text(text, "utf-8")
        return path

    def load(self, mappings: str = MAPPINGS) -> registries.Registries:
        return registries.load(self.dir / "scenarios.toml", self.write_evals(EVALS + mappings), METRICS)

    def check(self, *recs: dict, evals: str = EVALS) -> subprocess.CompletedProcess:
        self.write_evals(evals + MAPPINGS)
        path = self.dir / "r.jsonl"
        path.write_text(records.dumps(list(recs)), "utf-8")
        (self.dir / "live-cases").mkdir(exist_ok=True)
        return subprocess.run([str(WRAPPER), "registry", "check", "--scenarios", self.dir / "scenarios.toml",
                               "--evals", self.dir / "evals.toml", "--records", path,
                               "--live-cases", self.dir / "live-cases"],
                              capture_output=True, text=True)

    def test_mapping_naming_no_subeval_is_rejected(self):
        with self.assertRaisesRegex(InputError, r"mapping 1: subeval 'e1.night' is not a sub-eval"):
            self.load(MAPPINGS.replace('subeval = "e1.answer"', 'subeval = "e1.night"'))

    def test_two_entries_matching_one_record_are_rejected(self):
        second = '\n[[mapping]]\nsubeval = "e1.answer"\ndataset = ["d1", "d2"]\nstage = ["judge"]\n'
        with self.assertRaisesRegex(InputError, r"mapping 2: a record of dataset d1, run_class model-chain, "
                                                r"stage judge, metric any matches mapping 1 too"):
            self.load(MAPPINGS + second)
        self.assertEqual(len(self.load(MAPPINGS + second.replace('"d1", "d2"', '"d2"')).mappings), 2)

    def test_an_entry_of_a_metric_takes_that_metric_alone(self):
        entry = ('\n[[mapping]]\nsubeval = "e1.answer"\ndataset = ["d1"]\nrun_class = ["model-stage"]\n'
                 'metric = ["e2e_errors.not_found"]\n')
        regs = self.load(MAPPINGS + entry)
        self.assertEqual(registries.subeval_of(rec("d1", "model-stage", "e2e_errors.not_found", "search"), regs), "e1.answer")
        self.assertIsNone(registries.subeval_of(rec("d1", "model-stage", "retrieval.mrr", "search"), regs))
        with self.assertRaisesRegex(InputError, r"mapping 2: metric 'e2e_errors.lost' is not in metrics.toml"):
            self.load(MAPPINGS + entry.replace("not_found", "lost"))

    def test_subeval_of_v1_v11_and_unmatched_records(self):
        regs = self.load()
        self.assertEqual(registries.subeval_of(rec("d1", "model-chain"), regs), "e1.answer")
        self.assertIsNone(registries.subeval_of(rec("d1", "ci"), regs))
        self.assertIsNone(registries.subeval_of(rec("d2", "model-chain"), regs))
        own = rec("d2", "ci", eval="e9", subeval="e9.part", n_total=10, epochs=1, scorer={"id": "x", "version": "1"})
        self.assertEqual(registries.subeval_of(own, regs), "e9.part")

    def test_check_counts_records_per_subeval(self):
        v11 = rec("d2", "ci", eval="e1", subeval="e1.answer", n_total=12, epochs=1,
                  scorer={"id": "judge", "version": "1"})
        search = rec("d1", "ci", metric="retrieval.hit@5", stage="search")
        out = self.check(rec("d1", "model-chain"), v11, search)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("r.jsonl: e1.answer 2, none 1", out.stdout)

    def test_unmapped_record_of_a_measured_stage_fails_the_check(self):
        out = self.check(rec("d1", "model-chain"), rec("d1", "ci"))
        self.assertEqual(out.returncode, 2)
        self.assertIn("r.jsonl: e1.answer 1, none 1", out.stdout)
        self.assertRegex(out.stderr, r"r\.jsonl:2: answer\.accuracy .* maps to no sub-eval")

    def test_the_input_snapshot_is_a_snapshot_of_the_subevals_input_stage(self):
        evals = EVALS.replace("cost_estimate = 1200\n", 'cost_estimate = 1200\ninput_stage = "S3"\noutput_stages = ["S4", "S5"]\n')

        def run_of(r: dict, i: int) -> dict:
            return {**r, "run": {**r["run"], "id": f"r{i}"}}

        good = dict(rec("d1", "model-chain"), input_snapshot="bench-search-a-s1", output_snapshot="bench-verdicts-b-s1")
        chain = run_of(rec("d1", "model-chain"), 2)  # a run from the sources reads no snapshot
        legacy = {}
        for k, v in run_of(good, 3).items():  # a record of the one field is read as written
            if k == "input_snapshot":
                legacy["snapshot"] = "bench-garden-z-s1"
            elif k != "output_snapshot":
                legacy[k] = v
        out = self.check(good, chain, legacy, evals=evals)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("r.jsonl: e1.answer 3, none 0", out.stdout)
        wrong = run_of(dict(good, input_snapshot="bench-garden-a-s1"), 4)
        out = self.check(good, wrong, evals=evals)
        self.assertEqual(out.returncode, 2)
        self.assertIn("r.jsonl:2: answer.accuracy: input_snapshot bench-garden-a-s1 is no S3 snapshot", out.stderr)

    def test_invalid_record_fails_the_check(self):
        out = self.check(rec("d1", "model-chain", eval="e2", subeval="e1.answer", n_total=5, epochs=1,
                             scorer={"id": "judge", "version": "1"}))
        self.assertEqual(out.returncode, 2)
        self.assertIn("n_total 5 is below n 10", out.stderr)


class Committed(unittest.TestCase):
    def test_every_link_of_an_answer_rerun_maps_to_the_answer_eval(self):
        regs = registries.load()
        for link, stage in (("total", "judge"), ("no_evidence", "judge"), ("model_ignored", "answer"),
                            ("not_searched", "search"), ("not_found", "search"), ("gardener_lost", "night")):
            with self.subTest(link=link):
                r = rec("locomo", "model-stage", f"e2e_errors.{link}", stage)
                self.assertEqual(registries.subeval_of(r, regs), "memorybench.answer")
        self.assertIsNone(registries.subeval_of(rec("locomo", "model-stage", "retrieval.mrr", "search"), regs))

    def test_committed_registries_pass_the_check(self):
        out = subprocess.run([str(WRAPPER), "registry", "check"], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("scenario(s)", out.stdout)


if __name__ == "__main__":
    unittest.main()
