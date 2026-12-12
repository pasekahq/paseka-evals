"""MemoryBench provider helpers for the Paseka garden: the isolated stack's config, the archive
item bytes, and the retrieval metrics against evidence annotations (no daemon, no model)."""

import json
import os
import sys
import tempfile
import tomllib
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "memorybench")
sys.path.insert(0, ROOT)

import analyze  # noqa: E402
import pstack  # noqa: E402


class StackConfig(unittest.TestCase):
    def test_config_isolates_every_path_under_the_container(self):
        text = pstack.config("conv-26-run", "Caroline,Melanie")
        cfg = tomllib.loads(text)
        d = pstack.cdir("conv-26-run")
        r = pstack.rdir("conv-26-run")
        self.assertTrue(cfg["garden"]["store"].startswith(d))
        self.assertTrue(cfg["memory"]["archive"].startswith(d))
        self.assertTrue(cfg["night"]["state"].startswith(d))
        for sock in (cfg["garden"]["socket"], cfg["memory"]["socket"], cfg["inbox"]["socket"],
                     cfg["engine"]["c6_socket"]):
            self.assertTrue(sock.startswith(r), sock)
        self.assertEqual(cfg["night"]["roles"], "Caroline,Melanie")
        self.assertEqual(cfg["night"]["sources"], pstack.SOURCE)
        self.assertEqual(cfg["night"]["route"], "small")
        self.assertTrue(cfg["garden"]["embedder"]["enabled"])

    def test_socket_dir_is_short(self):
        # sun_path is 108 bytes on Linux
        r = pstack.rdir("x" * 300)
        self.assertLess(len(os.path.join(r, "garden.sock")), 108)

    def test_item_bytes_are_stable_and_distinct(self):
        a = {"external_id": "s/D1:1", "who": "A", "at": 1.0, "text": "Thanks!"}
        b = dict(a, external_id="s/D1:2")
        self.assertEqual(pstack.item_bytes(a), pstack.item_bytes(dict(reversed(list(a.items())))))
        # the same text in two turns makes two archive items, so a fact maps to one turn
        self.assertNotEqual(pstack.item_bytes(a), pstack.item_bytes(b))


class Metrics(unittest.TestCase):
    def test_percentile(self):
        xs = list(range(1, 101))
        self.assertAlmostEqual(analyze.pct(xs, 50), 50.5)
        self.assertAlmostEqual(analyze.pct(xs, 95), 95.05)
        self.assertIsNone(analyze.pct([], 50))

    def test_item_key(self):
        self.assertEqual(analyze.item_key("conv-26-session_3/D3:5", "locomo"), "D3:5")
        self.assertEqual(analyze.item_key("q1-session-0/m2", "longmemeval"), "q1-session-0/m2")
        self.assertIsNone(analyze.item_key(None, "locomo"))

    def test_hit_and_recall_from_evidence(self):
        with tempfile.TemporaryDirectory() as root:
            mb = os.path.join(root, "src", "memorybench")
            run = os.path.join(mb, "data", "runs", "r")
            os.makedirs(os.path.join(run, "results"))
            res = os.path.join(run, "results", "c-q0.json")
            results = [{"_item": "c-session_1/D1:9", "_latency_ms": 10.0},
                       {"_item": "c-session_2/D2:3", "_latency_ms": 10.0}]
            json.dump({"results": results}, open(res, "w"))
            ck = {"benchmark": "locomo", "questions": {"c-q0": {
                "questionType": "temporal", "containerTag": "c-r",
                "phases": {"search": {"status": "completed", "resultFile": res},
                           "answer": {"status": "completed", "contextTokens": 100, "promptTokens": 500},
                           "evaluate": {"status": "completed", "score": 1}}}}}
            json.dump(ck, open(os.path.join(run, "checkpoint.json"), "w"))
            old = analyze.MB, analyze.E
            analyze.MB, analyze.E = mb, root
            try:
                out = analyze.analyze("r", {"c-q0": {"D2:3", "D5:1"}}, {})
            finally:
                analyze.MB, analyze.E = old
        self.assertEqual(out["hit"]["temporal"]["@1"], 0.0)
        self.assertEqual(out["hit"]["temporal"]["@3"], 1.0)
        self.assertEqual(out["recall"]["temporal"]["@3"], 0.5)
        self.assertEqual(out["accuracy"]["temporal"]["acc"], 1.0)
        self.assertEqual(out["context_tokens"]["mean"], 100)
        self.assertEqual(out["search_latency_ms"]["p50"], 10.0)


if __name__ == "__main__":
    unittest.main()
