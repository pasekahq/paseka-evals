"""The archive check of memorybench/slice_import.py: an archive that lost an item, changed its
text, time or author, or holds one more, fails against the expected listing."""

import json
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "memorybench"))

import slice_import  # noqa: E402

EXPECTED = [json.loads(x) for x in (REPO / "tests" / "slice-fixture" / "expected.jsonl").read_text().splitlines()]


def archived() -> list[dict]:
    return [{**e, "id": f"{n:064x}", "at": float(e["at"])} for n, e in enumerate(EXPECTED)]


class Mismatches(unittest.TestCase):
    def test_the_expected_items_pass(self):
        self.assertEqual(slice_import.mismatches(EXPECTED, archived()), [])

    def test_a_missing_item_fails(self):
        items = archived()
        del items[2]
        self.assertEqual(slice_import.mismatches(EXPECTED, items), ["missing slice-telegram family/103"])

    def test_an_extra_item_fails(self):
        items = archived() + [{**archived()[0], "external_id": "family/999"}]
        self.assertEqual(slice_import.mismatches(EXPECTED, items), ["unexpected slice-telegram family/999"])

    def test_changed_text_time_and_author_fail_by_field(self):
        items = archived()
        items[0]["text"] = "other"
        items[6]["at"] += 3600
        items[3]["who"] = None
        problems = slice_import.mismatches(EXPECTED, items)
        self.assertEqual(problems, [
            "slice-telegram family/101: text 'other', expected "
            "'Артём, заберёшь Лёву из садика сегодня? У меня созвон с Harbor Freight до шести.'",
            "slice-telegram gleb/2001: who None, expected 'Глеб Орлов'",
            "slice-voice v-20260302-1840: at 1772476812.0, expected 1772473212",
        ])


if __name__ == "__main__":
    unittest.main()
