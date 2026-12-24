"""garden-baseline/first_load.py and firstload/: the frozen synthetic archive, the meter's reading of the night's
prompts and its answers over a socket, and the figures of a hand-made call log. No paseka, no model."""

import http.client
import json
import os
import re
import socket
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "garden-baseline"))
sys.path.insert(0, str(ROOT / "garden-baseline" / "firstload"))

import build  # noqa: E402
import first_load  # noqa: E402

LABEL = "You take stock of a personal archive."
QUEUE = "You sort a personal archive."


class Archive(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.manifest = build.write(cls.tmp.name)
        cls.items = [json.loads(x) for x in (Path(cls.tmp.name) / "items.jsonl").read_text("utf-8").splitlines()]
        cls.rows = [json.loads(x) for x in (Path(cls.tmp.name) / "put.jsonl").read_text("utf-8").splitlines()]

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_is_the_frozen_one(self):
        self.assertEqual(self.manifest, json.loads((ROOT / "garden-baseline/firstload/manifest.json").read_text("utf-8")))

    def test_every_anchor_is_in_one_entry_and_every_id_once(self):
        self.assertEqual(len({(r["source"], r["external_id"]) for r in self.rows}), len(self.rows))
        found = {}
        # a generated working file (`noun_00001.json`) holds words of the templates alone
        small = [r["text"] for r in self.rows if not re.search(r"^life/work/.*_\d{5}\.", r["external_id"])]
        joined = "\x00".join(small)
        for item in self.items:
            self.assertTrue(item["anchors"])
            for a in item["anchors"]:
                self.assertNotIn(a, found)
                found[a] = joined.count(a)
        self.assertEqual({a: n for a, n in found.items() if n != 1}, {})

    def test_known_things_cover_every_category_and_the_working_files(self):
        self.assertEqual(set(self.manifest["by_category"]), set(build.CATEGORIES))
        self.assertGreaterEqual(min(self.manifest["by_category"].values()), 5)
        share = self.manifest["work_tokens"] / sum(self.manifest["tokens_by_source"].values())
        self.assertTrue(0.7 < share < 0.8, share)
        self.assertGreaterEqual(self.manifest["important_only_in_work"], 15)


class Unix(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=10)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.connect(self.path)


class MeterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sock, self.log = os.path.join(self.tmp.name, "m"), os.path.join(self.tmp.name, "calls")
        items = [{"id": "a", "anchors": ['said "yes" to the move']}, {"id": "b", "anchors": ["паспорт до 2034"]}]
        labels = {"files:x": {"card": {"what": "x", "kind": "notes", "personal": 3, "primary": 3, "owner": 2, "lasting": 3}}}
        self.meter = first_load.Meter(self.sock, self.log, items, "order", labels)
        self.addCleanup(self.meter.stop)

    def ask(self, system, prompt):
        c = Unix(self.sock)
        body = {"system": system, "messages": [{"role": "user", "content": [{"type": "text", "text": prompt}]}]}
        c.request("POST", "/v1/model/turn", json.dumps(body))
        r = c.getresponse()
        events = [json.loads(x) for x in r.read().splitlines()]
        c.close()
        return r.status, events

    def logged(self):
        return [json.loads(x) for x in Path(self.log).read_text("utf-8").splitlines()]

    def test_a_label_call_gets_the_recorded_labels(self):
        status, events = self.ask(LABEL, "#1 files:x | sources brain | 3 entries\n  > hi\n#2 files:new | sources brain\n")
        self.assertEqual(status, 200)
        groups = json.loads(events[1]["text"])["groups"]
        self.assertEqual([(g["g"], g["lasting"]) for g in groups], [(1, 3)])
        self.assertEqual(self.meter.unknown, ["files:new"])
        self.assertEqual(self.logged()[0]["groups"], 2)

    def test_a_unit_and_a_pack_are_read_with_their_things(self):
        head = "Source: brain\nGroup: files:life/work/p\nFirst-hand: yes\n"
        one = head + "Unit: life/work/p/scan.txt\n\n[1] 2026-01-01 10:00 scan.txt: паспорт до 2034\n"
        pack = head + "Units: 2 short units of the group, each opened by its line `Unit: ...`\n\n" \
            'Unit: u1\n[1] a: {"t": "said \\"yes\\" to the move"}\nUnit: u2\n[2] b: nothing\n'
        for prompt in (one, pack):
            status, events = self.ask(QUEUE, prompt)
            self.assertEqual((status, json.loads(events[1]["text"])["candidates"]), (200, []))
        first, second = self.logged()
        self.assertEqual([(u["unit"], u["hits"]) for u in first["units"]], [("life/work/p/scan.txt", ["b"])])
        self.assertEqual([(u["unit"], u["hits"]) for u in second["units"]], [("u1", ["a"]), ("u2", [])])
        self.assertEqual(first["group"], "files:life/work/p")

    def test_an_unknown_prompt_is_refused(self):
        self.assertEqual(self.ask("Who are you?", "x")[0], 400)


def call(tokens, group, *units):
    return {"night": 1, "kind": "extract", "est": tokens, "tokens": tokens, "group": group,
            "units": [{"unit": str(n), "est": 1, "hits": list(h)} for n, h in enumerate(units)]}


class Score(unittest.TestCase):
    ITEMS = [{"id": i, "category": c, "level": lv} for i, c, lv in
             (("a", "health", "top"), ("b", "money", "main"), ("m", "money", "minor"))]
    ROWS = [{"night": 1, "kind": "label", "est": 100, "tokens": 100},
            call(300, "files:life/work/p", [], []), call(200, "files:life/raw", ["a"], ["m"]),
            call(300, "files:life/raw", []), call(100, "files:life/work/p", ["b", "a"])]

    def setUp(self):
        self.out = first_load.score(self.ROWS, self.ITEMS, tuple(first_load.SERVICE), [0.0007])

    def test_checkpoints(self):
        early, end = self.out["checkpoints"]
        self.assertEqual((early["spent"], early["sent"], early["sent_top"]), (600, 0.5, 1.0))
        self.assertEqual(early["spend"], {"labels": 0.1667, "important": 0.1667, "trivia": 0.1667, "service": 0.5})
        self.assertEqual(early["by_category"], {"health": 1.0, "money": 0.0})
        self.assertEqual((end["spent"], end["sent"]), (1000, 1.0))

    def test_budget_and_order(self):
        self.assertEqual((self.out["reach"]["0.5"]["queue"], self.out["reach"]["0.95"]["queue"]), (600, 1000))
        self.assertEqual((self.out["reach"]["0.5"]["ideal"], self.out["reach"]["0.95"]["ideal"]), (100, 100))
        order = self.out["order"]["whole"]
        self.assertLess(order["queue"], order["ideal"])
        self.assertEqual(self.out["what_if"]["service files last"]["reach"]["0.5"], 300)
        # the label call, then the call of the group's own best in the place of its first
        self.assertEqual(self.out["what_if"]["each group's best calls first"]["reach"]["0.95"], 200)
        # both groups are whole, the one with both things for the fewer tokens first
        self.assertEqual(self.out["what_if"]["best groups first"]["reach"]["0.5"], 500)
        ideal = first_load.ideal(first_load.steps_of(self.ROWS, tuple(first_load.SERVICE), {"a", "b"}))
        best = first_load.area(ideal, 2)
        self.assertAlmostEqual(best, 800 * 2 / (2 * 900))

    def test_the_table_reads_two_runs(self):
        text = first_load.markdown([{**self.out, "night_tokens": 10}, {**self.out, "night_tokens": 10}])
        self.assertIn("| whole queue | 100% | 100% |", text)

    def test_a_set_without_top_things_has_no_top_column(self):
        out = first_load.score(self.ROWS, self.ITEMS[1:], tuple(first_load.SERVICE), [0.0007])
        self.assertIn("| whole queue | 100% | - |", first_load.markdown([{**out, "night_tokens": 10}]))

    def test_records_are_valid_and_leave_out_what_no_run_reached(self):
        out = first_load.score(self.ROWS, self.ITEMS, tuple(first_load.SERVICE), [0.0007])
        out["reach"]["0.95"]["queue"] = None
        run = {"id": "t", "at": "2026-12-25T00:00:00Z", "class": "replay", "source": None, "url": None}
        dataset = {"id": "paseka-synthetic-first-load", "sha256": "0" * 64, "subset": None, "origin": "synthetic"}
        text = first_load.build_records([{**out, "night_tokens": 10}] * 2, run, None, dataset)
        got = {(r["metric"], r["slice"].get("level")): r["value"] for r in map(json.loads, text.splitlines())}
        self.assertEqual(got["gardener.tokens_to_important@50", None], 600)
        self.assertNotIn(("gardener.tokens_to_important@95", None), got)

    def test_the_vendors_count_wins(self):
        row = {**call(10, "g"), "usage": {"input": 7, "cache_read": 1, "cache_write": 2, "output": 99}}
        self.assertEqual(first_load.cost(row), 10)
        self.assertEqual(first_load.stage_c([row, {"kind": "judge", "tokens": 5}]), 10)


if __name__ == "__main__":
    unittest.main()
