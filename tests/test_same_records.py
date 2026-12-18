"""tests/same_records.py: a replayed run's metric records against the committed run's."""

import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import same_records  # noqa: E402

DATASET = {"id": "paseka-synthetic-junk", "sha256": "0" * 64, "subset": "2026-11-16+2d", "origin": "synthetic"}


def rec(metric: str, value, slice_=None, status="measured", n=1, stage="search", setting=None) -> dict:
    return {"metric": metric, "value": value, "n": n, "dataset": DATASET, "slice": slice_ or {},
            "setting": setting or {}, "stage": stage, "status": status}


def key(metric: str, stage: str, slice_=None) -> str:
    return (f'["{metric}","{DATASET["id"]}","{DATASET["sha256"]}","{DATASET["subset"]}",'
            f'{json.dumps(slice_ or {}, separators=(",", ":"))},{{}}] {stage}')


class SameRecords(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def write(self, name: str, recs: list[dict]) -> str:
        p = self.dir / name
        p.write_text("".join(json.dumps(r) + "\n" for r in recs))
        return str(p)

    def run_cli(self, replayed: list[dict], committed: list[dict], *flags: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = same_records.main([self.write("r.jsonl", replayed), self.write("c.jsonl", committed), *flags])
        return code, out.getvalue()

    def test_records_in_another_order_match_without_their_status_and_skipped_metrics(self):
        committed = [rec("cost.tokens_in", 10, {"day": "2026-11-16"}), rec("cost.tokens_in", 7),
                     rec("speed.turn_ms", 4000)]
        replayed = [rec("cost.tokens_in", 7, status="harness-only"),
                    rec("cost.tokens_in", 10, {"day": "2026-11-16"}, status="harness-only"), rec("speed.turn_ms", 3)]
        self.assertEqual(self.run_cli(replayed, committed, "--without", "status", "--skip", "speed."),
                         (0, "the records match\n"))
        self.assertEqual(self.run_cli(replayed, committed, "--skip", "speed.")[0], 1)

    def test_records_differing_only_in_stage_or_setting_are_compared_apart(self):
        committed = [rec("cost.tokens_in", 10, stage="night"), rec("cost.tokens_in", 7, stage="answer"),
                     rec("cost.tokens_in", 3, stage="answer", setting={"route": "opus"})]
        self.assertEqual(self.run_cli(list(reversed(committed)), committed), (0, "the records match\n"))
        code, out = self.run_cli([rec("cost.tokens_in", 7, stage="night"), *committed[1:]], committed)
        self.assertEqual(code, 1)
        self.assertEqual(out.splitlines(), [f"{key('cost.tokens_in', 'night')} value: 7, committed 10"])

    def test_another_value_n_or_record_set_differs_and_is_named(self):
        committed = [rec("retrieval.n", 6, n=6), rec("answer.accuracy", 0.5, n=30, stage="judge")]
        code, out = self.run_cli([rec("retrieval.n", 5, n=5), rec("retrieval.mrr", 0.1)], committed)
        self.assertEqual(code, 1)
        self.assertEqual(out.splitlines(), [f"missing {key('answer.accuracy', 'judge')}",
                                            f"unexpected {key('retrieval.mrr', 'search')}",
                                            f"{key('retrieval.n', 'search')} n: 5, committed 6",
                                            f"{key('retrieval.n', 'search')} value: 5, committed 6"])


if __name__ == "__main__":
    unittest.main()
