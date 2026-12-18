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


def rec(metric: str, value, slice_=None, status="measured", n=1) -> dict:
    return {"metric": metric, "value": value, "n": n, "slice": slice_ or {}, "status": status}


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

    def test_another_value_n_or_record_set_differs_and_is_named(self):
        committed = [rec("retrieval.n", 6, n=6), rec("answer.accuracy", 0.5, n=30)]
        code, out = self.run_cli([rec("retrieval.n", 5, n=5), rec("retrieval.mrr", 0.1)], committed)
        self.assertEqual(code, 1)
        self.assertEqual(out.splitlines(), ["missing answer.accuracy {}", "unexpected retrieval.mrr {}",
                                            "retrieval.n {} n: 5, committed 6",
                                            "retrieval.n {} value: 5, committed 6"])


if __name__ == "__main__":
    unittest.main()
