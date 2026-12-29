"""The soak's summary (encoder/soak/soakstats.py) over made-up files of a run, no daemon started."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "encoder" / "soak"))

import soakstats  # noqa: E402

NAME = "end-of-run checks ran (reference bytes, integrity)"
CONFIG = {"duration_s": 60, "query_every_s": 5, "fact_every_s": 60, "no_facts": None, "kill_every_s": 0,
          "kills_from": 0.5, "recovery_timeout_s": 60, "verify_every_s": 3600, "judge_every_s": 0, "warmup_s": 0,
          "settle_s": 0, "bucket_s": 60, "drift_limit": 0.5, "mem_kb_per_h": 1024, "index_timeout_s": 600}
CHECK = {"name": "reference bytes", "pass": True, "value": 0, "limit": 0, "informational": False}


class FinalChecks(unittest.TestCase):
    def check(self, final: dict | None, argv: list[str] = [], **config) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / "run.json").write_text(json.dumps({"config": {**CONFIG, **config}, "argv": argv}))
            (out / "stop.json").write_text(json.dumps({"reason": "SIGTERM", "load_seconds": 60, "daemon_alive": True,
                                                       "daemon_starts": 1}))
            if final is not None:
                (out / "final.json").write_text(json.dumps(final))
            doc = soakstats.summarize(out)
        row, = [c for c in doc["checks"] if c["name"] == NAME]
        self.assertFalse(row["informational"])
        if not row["pass"]:
            self.assertFalse(doc["pass"])
        return row

    def test_checks_that_a_second_signal_skipped_fail_the_run(self):
        for name, final in (("during them", {"checks": [], "aborted": "second SIGTERM"}),
                            ("before them", {"checks": [], "daemon_exit": 0}), ("no file", None)):
            with self.subTest(name):
                self.assertFalse(self.check(final)["pass"])

    def test_checks_that_ran_or_were_switched_off_pass(self):
        self.assertTrue(self.check({"checks": [CHECK], "reference": {}})["pass"])
        self.assertTrue(self.check({"checks": []}, no_reference=True)["pass"])
        self.assertTrue(self.check({"checks": []}, argv=["run", "--no-reference"])["pass"])  # an older run.json


if __name__ == "__main__":
    unittest.main()
