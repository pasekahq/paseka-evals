"""garden-baseline/firstload/dense.py and likeness.py: the pinned archive, and the comparison on hand-made labels. No paseka, no
model."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "garden-baseline"))
sys.path.insert(0, str(ROOT / "garden-baseline" / "firstload"))
sys.path.insert(0, str(ROOT / "tests"))

import dense  # noqa: E402
import likeness  # noqa: E402
import priority  # noqa: E402
from test_first_load_priority import data  # noqa: E402


class Dense(unittest.TestCase):
    def test_is_the_pinned_one_and_holds_every_thing(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = dense.write(tmp)
            items = [json.loads(x) for x in (Path(tmp) / "items.jsonl").read_text("utf-8").splitlines()]
            rows = [json.loads(x) for x in (Path(tmp) / "put.jsonl").read_text("utf-8").splitlines()]
        self.assertEqual(manifest, json.loads((ROOT / "garden-baseline/firstload/dense-manifest.json").read_text("utf-8")))
        self.assertEqual(len({(r["source"], r["external_id"]) for r in rows}), len(rows))
        whole = "\n".join(r["text"] for r in rows)
        for item in items[::500]:
            self.assertIn(item["anchors"][0], whole)

    def test_no_phrase_has_an_unknown_slot(self):
        self.assertNotIn("{", "".join(i["fact"] for i in dense.make(scale=0.1)[1]))


class Likeness(unittest.TestCase):
    def test_only_labelled_things_count_and_the_rest_answer_by_their_group(self):
        d = data({"files:a": [(1000, [], {})] * 4, "files:b": [(1000, [], {})] * 4})
        thing = {"level": "top", "category": "people"}
        labels = {("s", "files:a/000"): [thing, {"level": "minor"}], ("s", "files:b/000"): []}
        known = likeness.install(d, labels, ("top",))
        self.assertEqual(known, {"0"})
        self.assertEqual([len(u["hits"]) for u in d["units"] if u["known"]], [1, 0])
        self.assertTrue(all(u["hits"] in ([], ["~"]) for u in d["units"] if not u["known"]))
        steps = priority.ARMS["queue"](d)
        self.assertLessEqual(likeness.reached(steps), sum(s["cost"] for s in steps))
        self.assertIsNone(likeness.inside_groups(d))


if __name__ == "__main__":
    unittest.main()
