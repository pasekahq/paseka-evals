"""garden-baseline/firstload/priority.py and heldout.py: the reading of a unit's text, the orders on a hand-made log, and
the pinned held-out archive. No paseka, no model."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "garden-baseline"))
sys.path.insert(0, str(ROOT / "garden-baseline" / "firstload"))

import heldout  # noqa: E402
import priority  # noqa: E402


class HeldOut(unittest.TestCase):
    def test_is_the_pinned_one_and_every_anchor_is_in_one_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = heldout.write(tmp)
            items = [json.loads(x) for x in (Path(tmp) / "items.jsonl").read_text("utf-8").splitlines()]
            rows = [json.loads(x) for x in (Path(tmp) / "put.jsonl").read_text("utf-8").splitlines()]
        self.assertEqual(manifest, json.loads((ROOT / "garden-baseline/firstload/heldout-manifest.json").read_text("utf-8")))
        self.assertEqual(len({(r["source"], r["external_id"]) for r in rows}), len(rows))
        texts = [r["text"] for r in rows if not (r["external_id"].startswith("agents/") and len(r["text"]) > 5000)]
        for item in items:
            for a in item["anchors"]:
                quoted = json.dumps(a, ensure_ascii=False)[1:-1]
                self.assertEqual(sum(a in t or quoted in t for t in texts), 1, item["id"])


class Lines(unittest.TestCase):
    def test_a_chat_is_read_compact_and_as_raw_json(self):
        compact = "[1] 2024-05-28 12:00 2024-05-02T10:15 Марина (owner): привет\n[2] 2024-05-28 12:00 2024-05-02T10:16 Ann: hi\n"
        raw = '{"id": 7, "d": "2024-05-02T10:15:00", "from": "Марина", "me": true, "t": "привет"}\n' \
              '{"id": 8, "d": "2024-05-02T10:16:00", "from": "Ann", "me": false, "t": "hi"}\n'
        want = [("2024-05-02", "Марина (owner)", "привет", True), ("2024-05-02", "Ann", "hi", True)]
        for text in (compact, raw):
            lines = priority.lines_of(text)
            self.assertEqual(lines, want)
            self.assertEqual(priority.shape({"unit": "a.jsonl", "group": "files:x", "lines": lines}), "chat")

    def test_a_log_is_no_chat(self):
        lines = priority.lines_of("2026-05-03 12:11:10 INFO tax.parse: merge the table, 4 rows in 9 ms\n" * 5)
        self.assertEqual(priority.shape({"unit": "a.txt", "group": "files:x", "lines": lines}), "file")


def data(groups):
    """A drained log's units: {group: [(tokens, hits, marks that are on)]}."""
    units = []
    for g, members in groups.items():
        for n, (tokens, hits, on) in enumerate(members):
            marks = {k: 0.0 for f in priority.FAMILIES.values() for k in f}
            marks.update(on)
            units.append({"source": "s", "group": g, "unit": f"{g}/{n:03d}", "tokens": tokens, "est": tokens, "hits": hits, "at": "",
                          "marks": marks, "remember": False, "g_size": sum(m[0] for m in members), "shape": "file"})
    ids = sorted({h for u in units for h in u["hits"]})
    return {"units": units, "groups": {g: {"score": 0.5} for g in groups}, "labels": [10], "fixed": 100, "service": ("files:work",),
            "items": [{"id": i, "category": "people", "level": "main", "places": ["tg"], "lang": "ru"} for i in ids]}


class Orders(unittest.TestCase):
    def setUp(self):
        dull = [(4000, [], {})] * 30
        self.d = data({"files:a": dull + [(4000, ["x"], {"w_health": 1.0, "peak": 1.0})] + dull, "files:work/b": dull * 2})

    def sent(self, steps):
        return [i for s in steps for i in s.get("units", [])]

    def test_every_order_sends_every_unit_once(self):
        for name in ("queue", "chosen", "chosen, noisy", "chosen + 10% random", "queue, small first, agents last", "marks + labels",
                     "marks + learning + 10% random"):
            self.assertEqual(sorted(self.sent(priority.ARMS[name](self.d))), list(range(len(self.d["units"]))), name)

    def test_the_marked_unit_of_a_group_goes_first(self):
        first = next(i for i in self.sent(priority.ARMS["queue, best units of a group first"](self.d)) if i < 61)
        self.assertEqual(first, 30)

    def test_learning_moves_the_spend_to_the_group_that_gives(self):
        rich = data({"files:a": [(4000, [f"a{n}"], {}) for n in range(40)], "files:b": [(4000, [], {})] * 40})
        plain, learnt = priority.walk(rich), priority.walk(rich, learn=4)
        share = lambda steps: sum(i < 40 for i in self.sent(steps)[:40])  # noqa: E731
        self.assertGreater(share(learnt), share(plain) + 5)

    def test_an_order_is_the_same_twice(self):
        run = lambda: self.sent(priority.ARMS["chosen + 10% random"](self.d))  # noqa: E731
        self.assertEqual(run(), run())


if __name__ == "__main__":
    unittest.main()
