"""S3 search rerun (memorybench/search_rerun.py) against a fake `paseka-garden` written at test time,
the figures' selection filter, and the selection generator (memorybench/selection.py)."""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "memorybench"))
sys.path.insert(0, str(REPO))

import figures  # noqa: E402
import search_rerun  # noqa: E402
import snapshots  # noqa: E402
from evals import records  # noqa: E402
from test_memorybench_snapshots import TAG, make_run  # noqa: E402

VERSION = "paseka-garden v9.9.9-0-gabcdef12"

# Serves health and the C7 search over the configured Unix socket: every current fact of the
# store, by seq, top k. MODE "exit" dies at start, "search-fails" answers 500 to question q2,
# "no-facts" answers q2 with a reply that has no facts, "embedding" lacks 5 vectors for the first
# three healths and finds nothing meanwhile, "no-vectors" lacks them for good, "gave-up"
# skips them, "no-count" has no such field, "dies-embedding" exits at the third health,
# "dips" reports the dense side down without a missing vector and "skips" one fact given up of the 5
# missing, both for the second to fourth health.
FAKE_GARDEN = '''#!{python}
import json, os, socketserver, sqlite3, sys, tomllib
from http.server import BaseHTTPRequestHandler
from pathlib import Path
MODE = {mode!r}
if sys.argv[1:] == ["--version"]:
    print({version!r})
    sys.exit(0)
cfg = tomllib.load(open(sys.argv[3], "rb"))
store = cfg["garden"]["store"]
with open(Path(__file__).parent / "started", "a") as f:
    f.write(json.dumps({{"pid": os.getpid(), "store": store, "mode": os.stat(store).st_mode & 0o777}}) + "\\n")
for section in ("inbox", "qb", "engine", "memory"):
    cfg[section]
assert (Path(cfg["garden"]["embedder"]["model_dir"]) / "model.paseka-infer").is_file()
if MODE == "exit":
    sys.exit(3)
con = sqlite3.connect(store)
FACTS = [{{"fact": f"fact {{seq}}", "entity": "e", "valid_from": vf, "source_ref": ref, "score": 1 / seq,
          "fact_id": f"f{{seq}}"}}
         for seq, vf, ref in con.execute(
             "SELECT seq, valid_from, source_ref FROM facts WHERE superseded_at IS NULL ORDER BY seq")]

LEFT = {{"embedding": 3, "no-vectors": 10**9, "gave-up": 10**9, "no-count": 10**9, "dies-embedding": 10**9, "dips": 4, "skips": 4}}.get(MODE, 0)


class H(BaseHTTPRequestHandler):
    def do_POST(self):
        global LEFT
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        status, out = 200, None
        if self.path == "/v1/health":
            out = {{"version": {version!r}, "dense": "ready", "vectors_missing": 5 if LEFT else 0}}
            LEFT = max(0, LEFT - 1)
            if MODE == "gave-up":
                out["passages_skipped"] = 5
            if MODE == "skips":
                out["passages_skipped"] = 1 if LEFT else 0
            if MODE == "dips" and LEFT < 3:
                out.update(vectors_missing=0, dense="down" if LEFT else "ready")
            if MODE == "no-count":
                del out["vectors_missing"]
            if MODE == "dies-embedding" and LEFT < 10**9 - 2:
                os._exit(4)
        elif self.path == "/v1/search" and body["private"] and body["no_miss"]:
            if MODE == "search-fails" and body["q"] == "q2":
                status, out = 500, {{"error": "boom"}}
            elif MODE == "no-facts" and body["q"] == "q2":
                out = {{"hits": FACTS[:body["k"]]}}
            else:
                out = {{"facts": [] if LEFT else FACTS[:body["k"]]}}
        else:
            status, out = 404, {{}}
        data = json.dumps(out).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


socketserver.UnixStreamServer(cfg["garden"]["socket"], H).serve_forever()
'''


def fake_bin(root: Path, mode: str) -> Path:
    d = root / f"bin-{mode}"
    d.mkdir()
    garden = d / "paseka-garden"
    garden.write_text(FAKE_GARDEN.format(python=sys.executable, mode=mode, version=VERSION))
    garden.chmod(0o755)
    (d / "paseka-garden-embed").write_text("#!/bin/sh\nexit 0\n")
    return d


def started(bin_dir: Path) -> list[dict]:
    return [json.loads(x) for x in (bin_dir / "started").read_text().splitlines()]


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class SearchRerunTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        cls.meta = make_run(root / "run")
        cls.meta_file = root / "meta.json"
        cls.meta_file.write_text(json.dumps(cls.meta))
        snapshots.build(root / "run", cls.meta, root / "run" / "ctx", root / "assets", None)
        cls.set = root / "set"
        snapshots.extract(root / "assets" / "index.json", root / "assets", cls.set)
        cls.index = json.loads((cls.set / "index.json").read_text())
        cls.s2 = next(s["name"] for s in cls.index["snapshots"] if s["kind"] == "bench-garden")
        cls.model = root / "e5.paseka-infer"
        cls.model.write_bytes(b"model")
        cls.selection = root / "sel.txt"
        cls.selection.write_text("conv-9-q1\nconv-9-q2\n\nconv-9-q4\n")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.root = Path(self.work.name)

    def tearDown(self):
        self.work.cleanup()

    def garden_bytes(self) -> bytes:
        return (self.set / self.s2 / "containers" / TAG / "garden.sqlite3").read_bytes()

    def figures(self, set_dir: Path, *extra: str) -> tuple[list[dict], dict]:
        out, per_q = self.root / "records.jsonl", self.root / "per-q.jsonl"
        subprocess.run([sys.executable, "-I", str(REPO / "memorybench" / "figures.py"), "--set", str(set_dir),
                        "--meta", str(self.meta_file), "--out", str(out), "--per-question", str(per_q), *extra],
                       check=True, capture_output=True)
        done = subprocess.run([str(REPO / "paseka-evals"), "records", "validate", str(out)],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        links = {(o := json.loads(x))["questionId"]: o["link"] for x in per_q.read_text().splitlines()}
        return [json.loads(x) for x in out.read_text().splitlines()], links

    @staticmethod
    def overall(recs: list[dict], metric: str) -> dict:
        """The record of every selected question, not of one category."""
        return next(r for r in recs if r["metric"] == metric and set(r["slice"]) <= {"selection"})

    def test_rerun_of_a_selection_feeds_the_figures_with_the_rerun_subject(self):
        bin_dir, before = fake_bin(self.root, "ok"), self.garden_bytes()
        out = self.root / "rerun"
        snap = search_rerun.rerun(self.set, bin_dir, self.model, self.selection, 30, out)
        results = sorted(p.name for p in (out / snap["name"] / "results").rglob("*.json"))
        self.assertEqual(results, ["conv-9-q1.json", "conv-9-q2.json", "conv-9-q4.json"])
        q2 = json.loads((out / snap["name"] / "results" / "run9" / "conv-9-q2.json").read_text())
        self.assertEqual([f["_item"] for f in q2["results"]], [f"conv-9-session_1/D1:{n}" for n in (1, 2, 4, 5, 6)])
        self.assertEqual({f["_latency_ms"] for f in q2["results"]}, {q2["latencyMs"]})
        # one garden, on a 0600 copy, stopped, its directory gone, the extracted garden unchanged
        (run,) = started(bin_dir)
        self.assertEqual(run["mode"], 0o600)
        self.assertFalse(alive(run["pid"]))
        self.assertFalse(Path(run["store"]).parent.exists())
        self.assertEqual(self.garden_bytes(), before)

        recs, links = self.figures(out, "--selection", str(self.selection))
        rerun_subject = {"release": "v9.9.9", "commit": "abcdef12"}
        for r in recs:
            if r["metric"].startswith(("retrieval.", "e2e_errors.")):
                self.assertEqual(r["subject"], rerun_subject, r["metric"])
            if r["metric"].startswith("retrieval."):
                self.assertEqual(r["output_snapshot"], snap["name"])
        # the recorded answers' total and the links before the search are no figures of the rerun
        self.assertEqual({r["metric"] for r in recs if r["metric"].startswith("e2e_errors.")},
                         {"e2e_errors.not_searched", "e2e_errors.not_found", "e2e_errors.model_ignored"})
        hit1 = self.overall(recs, "retrieval.hit@1")
        # q1 (gold turn 3), q2 (gold 4 and 5, first at rank 3), q4 (gold 6 at rank 5)
        self.assertEqual((hit1["value"], hit1["n"]), (0.0, 3))
        # the published S3 had q2 not found and q4 never searched
        self.assertEqual(links, {"conv-9-q1": "gardener_lost", "conv-9-q2": "model_ignored",
                                 "conv-9-q4": "model_ignored"})

    def test_snapshot_json_names_parent_binaries_setting_and_selection(self):
        bin_dir = fake_bin(self.root, "ok")
        snap = search_rerun.rerun(self.set, bin_dir, self.model, None, 3, self.root / "all")
        self.assertEqual((snap["kind"], snap["stage"], snap["parent"]), ("bench-search", "S3", self.s2))
        self.assertRegex(snap["name"], r"^bench-search-v9\.9\.9-abcdef12-[0-9a-f]{12}-s1$")
        self.assertEqual(snap["subject"], {"release": "v9.9.9", "commit": "abcdef12"})
        self.assertEqual(snap["binaries"]["version"], VERSION)
        self.assertEqual(snap["binaries"]["paseka-garden"], snapshots.sha256_file(bin_dir / "paseka-garden"))
        self.assertEqual(snap["inputs"]["setting"], {"k": 3, "no_miss": True, "private": True, "method": "C7 search"})
        self.assertEqual(snap["inputs"]["embedder"], snapshots.sha256_file(self.model))
        self.assertIsNone(snap["selection"])
        self.assertEqual(snap["containers"], {TAG: {"questions": 6, "dense": "ready", "vectors_missing": 0}})
        index = json.loads((self.root / "all" / "index.json").read_text())
        self.assertEqual([s["kind"] for s in index["snapshots"]], [k for _, k in snapshots.STAGES])
        self.assertEqual(index["snapshots"][3]["name"], snap["name"])

        with_sel = search_rerun.rerun(self.set, bin_dir, self.model, self.selection, 3, self.root / "sel")
        self.assertEqual(with_sel["selection"], {"file": "sel.txt", "sha256": snapshots.sha256_file(self.selection)})
        self.assertEqual(with_sel["inputs"]["selection"], with_sel["selection"]["sha256"])
        self.assertNotEqual(with_sel["name"], snap["name"])

    def test_garden_exiting_at_start_is_an_error_naming_the_container(self):
        bin_dir = fake_bin(self.root, "exit")
        with self.assertRaises(SystemExit) as cm:
            search_rerun.rerun(self.set, bin_dir, self.model, self.selection, 30, self.root / "out")
        self.assertIn(f"container {TAG}: paseka-garden exited 3", str(cm.exception))
        self.assertEqual(list(self.root.iterdir()), [bin_dir])
        (run,) = started(bin_dir)
        self.assertFalse(Path(run["store"]).parent.exists())

    def test_the_search_waits_until_every_fact_has_a_vector(self):
        snap = search_rerun.rerun(self.set, fake_bin(self.root, "embedding"), self.model, self.selection, 30,
                                  self.root / "out")
        self.assertEqual(snap["containers"][TAG]["vectors_missing"], 0)
        q2 = json.loads((self.root / "out" / snap["name"] / "results" / "run9" / "conv-9-q2.json").read_text())
        self.assertEqual(len(q2["results"]), 5)

    def test_a_garden_whose_dense_side_dips_or_that_skipped_one_of_several_facts_is_waited_for(self):
        for mode in ("dips", "skips"):
            with self.subTest(mode):
                out = self.root / mode
                snap = search_rerun.rerun(self.set, fake_bin(self.root, mode), self.model, self.selection, 30, out)
                self.assertEqual(snap["containers"][TAG], {"questions": 3, "dense": "ready", "vectors_missing": 0})

    def test_a_garden_that_keeps_lacking_vectors_is_not_measured(self):
        bin_dir = fake_bin(self.root, "no-vectors")
        with mock.patch.object(search_rerun, "SETTLE_TIMEOUT_S", 0.2), self.assertRaises(SystemExit) as cm:
            search_rerun.rerun(self.set, bin_dir, self.model, self.selection, 30, self.root / "out")
        self.assertIn(f"container {TAG}: not ready with a vector of every fact after 0.2 s", str(cm.exception))
        self.assertIn("'vectors_missing': 5", str(cm.exception))
        (run,) = started(bin_dir)
        self.assertFalse(alive(run["pid"]))
        self.assertFalse((self.root / "out").exists())

    def test_a_garden_that_will_never_have_every_vector_fails_at_once_naming_the_container(self):
        for mode, why in (("gave-up", "5 facts it gave up on have no vector"),
                          ("no-count", "its health has no vectors_missing"),
                          ("dies-embedding", "no health while it embeds its facts")):
            with self.subTest(mode):
                bin_dir, t0 = fake_bin(self.root, mode), time.monotonic()
                with self.assertRaises(SystemExit) as cm:
                    search_rerun.rerun(self.set, bin_dir, self.model, self.selection, 30, self.root / "out")
                self.assertIn(f"container {TAG}: {why}", str(cm.exception))
                self.assertLess(time.monotonic() - t0, 30)
                self.assertFalse(alive(started(bin_dir)[0]["pid"]))

    def test_records_name_the_embedder_the_rerun_searched_with(self):
        def embedders(meta):
            self.meta_file.write_text(json.dumps(meta))
            self.addCleanup(self.meta_file.write_text, json.dumps(self.meta))
            recs, _ = self.figures(out, "--selection", str(self.selection))
            self.assertEqual({"embedder" in r["setting"] for r in recs if r["metric"].startswith("e2e_errors.")},
                             {meta is self.meta})
            return {r["setting"]["embedder"] for r in recs if "embedder" in r["setting"]}
        out, sha = self.root / "rerun", snapshots.sha256_file(self.model)
        search_rerun.rerun(self.set, fake_bin(self.root, "ok"), self.model, self.selection, 30, out)
        self.assertEqual(embedders(self.meta), {f"sha256:{sha[:12]}"})
        same = {**self.meta, "embedder": {**self.meta["embedder"], "sha256": sha}}
        self.assertEqual(embedders(same), {"e5-small"})

    def test_failed_search_is_an_error_naming_the_container_and_stops_the_garden(self):
        bin_dir = fake_bin(self.root, "search-fails")
        with self.assertRaises(SystemExit) as cm:
            search_rerun.rerun(self.set, bin_dir, self.model, self.selection, 30, self.root / "out")
        self.assertIn(f"container {TAG}: search of conv-9-q2 failed", str(cm.exception))
        (run,) = started(bin_dir)
        self.assertFalse(alive(run["pid"]))
        self.assertFalse((self.root / "out").exists())

    def rerun_cli(self, bin_dir: Path, out: Path) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-I", str(REPO / "memorybench" / "search_rerun.py"),
                               "--set", str(self.set), "--bin", str(bin_dir), "--model", str(self.model),
                               "--selection", str(self.selection), "--out", str(out)],
                              capture_output=True, text=True)

    def test_search_reply_without_facts_is_an_error_naming_container_and_question(self):
        bin_dir, out = fake_bin(self.root, "no-facts"), self.root / "out"
        done = self.rerun_cli(bin_dir, out)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(f"container {TAG}: search of conv-9-q2 replied without facts", done.stderr)
        (run,) = started(bin_dir)
        self.assertFalse(alive(run["pid"]))
        self.assertFalse(Path(run["store"]).parent.exists())
        self.assertFalse(out.exists())

    def test_rerun_records_under_a_ci_run_of_their_own_carry_no_night_cost(self):
        out = self.root / "rerun"
        done = self.rerun_cli(fake_bin(self.root, "ok"), out)
        self.assertEqual(done.returncode, 0, done.stderr)
        ci_run = {"id": "ci-run-7-1", "at": "2030-01-02T03:04:05Z", "class": "ci",
                  "source": "owner/repo ci", "url": "https://ci.example/runs/7/attempts/1"}
        recs, _ = self.figures(out, "--selection", str(self.selection),
                               *(a for f, v in ci_run.items() for a in (f"--run-{f}", v)))
        self.assertTrue(all(r["run"] == ci_run for r in recs))
        metrics = {r["metric"] for r in recs}
        self.assertFalse({m for m in metrics if m.startswith("cost.")})
        self.assertTrue({"retrieval.mrr", "gardener.accepted_facts", "e2e_errors.not_found"} <= metrics)
        self.assertEqual(next(r for r in recs if r["metric"] == "retrieval.mrr")["subject"],
                         {"release": "v9.9.9", "commit": "abcdef12"})

        meta_recs, _ = self.figures(out, "--selection", str(self.selection))
        cost = [r for r in meta_recs if r["metric"].startswith("cost.")]
        self.assertEqual({r["metric"] for r in cost}, {"cost.tokens_in", "cost.tokens_out"})
        self.assertTrue(all(r["run"]["id"] == self.meta["run"]["id"] for r in cost))

    def test_figures_run_of_its_own_without_class_or_time_is_an_error(self):
        done = subprocess.run([sys.executable, "-I", str(REPO / "memorybench" / "figures.py"), "--set", str(self.set),
                               "--meta", str(self.meta_file), "--out", str(self.root / "r.jsonl"),
                               "--run-id", "ci-1"], capture_output=True, text=True)
        self.assertEqual(done.returncode, 2)
        self.assertIn("--run-class, --run-at", done.stderr)
        self.assertFalse((self.root / "r.jsonl").exists())

    def test_figures_selection_restricts_figures_and_attribution(self):
        recs, links = self.figures(self.set, "--selection", str(self.selection))
        self.assertEqual(links, {"conv-9-q1": "gardener_lost", "conv-9-q2": "not_found",
                                 "conv-9-q4": "not_searched"})
        total = self.overall(recs, "e2e_errors.total")
        self.assertEqual((total["value"], total["n"]), (3, 3))
        hit = self.overall(recs, "retrieval.hit@30")
        self.assertEqual((hit["value"], hit["n"]), (0.0, 2))
        cov = next(r for r in recs if r["metric"] == "gardener.evidence_coverage")
        # gold turns 3, 4, 5, 6 of the three questions; turn 3 only by a superseded fact
        self.assertEqual((cov["value"], cov["n"]), (0.75, 4))
        self.assertTrue(all(r["subject"] == {"release": "v0.0.1", "commit": "abcdef1"} for r in recs))

    def test_a_strict_selection_shares_no_comparison_key_with_the_whole_run(self):
        def keys(*extra):
            return {records.comparison_key(r) for r in self.figures(self.set, *extra)[0]}

        def selection(name, ids):
            (self.root / name).write_text("\n".join(ids))
            return "--selection", str(self.root / name)
        whole = keys()
        part = keys("--selection", str(self.selection))
        self.assertTrue(part)
        self.assertFalse(part & whole)
        # the same questions from another file, in another order: the same keys; other questions: other keys
        self.assertEqual(keys(*selection("again.txt", ["conv-9-q4", "", "conv-9-q1", "conv-9-q2"])), part)
        self.assertFalse(keys(*selection("other.txt", ["conv-9-q1", "conv-9-q2"])) & part)
        # a selection that leaves nothing out is the whole run
        ids = [q["questionId"] for q in figures.load(figures.SnapshotSet(self.set))["questions"]]
        self.assertEqual(keys(*selection("all.txt", ids)), whole)

    def test_a_selection_of_one_whole_subset_keeps_its_keys(self):
        snap = figures.SnapshotSet(self.set)
        data = figures.load(snap)
        # a second subset whose questions the selection leaves out
        data["all_questions"] = data["questions"] + [{**q, "subset": "other"} for q in data["questions"]]
        recs, _ = figures.figures(data, snap, self.meta, None)
        self.assertFalse([r for r in recs if "selection" in r["slice"]])

    def test_figures_selection_with_an_unknown_id_is_an_error(self):
        sel = self.root / "bad.txt"
        sel.write_text("conv-9-q1\nconv-9-q99\n")
        done = subprocess.run([sys.executable, "-I", str(REPO / "memorybench" / "figures.py"), "--set", str(self.set),
                               "--meta", str(self.meta_file), "--out", str(self.root / "r.jsonl"),
                               "--selection", str(sel)], capture_output=True, text=True)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("conv-9-q99", done.stderr)


class SelectionTest(unittest.TestCase):
    def run_cli(self, *args: str) -> list[str]:
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "sel.txt"
            data = Path(d) / "data.json"
            data.write_text(json.dumps(self.data))
            done = subprocess.run([sys.executable, "-I", str(REPO / "memorybench" / "selection.py"), args[0],
                                   str(data), *args[1:], "--out", str(out)], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn(snapshots.sha256_file(out), done.stdout)
            return out.read_text().splitlines()

    def test_locomo_selects_every_question_of_one_dialogue(self):
        self.data = [{"sample_id": "conv-1", "qa": [{}] * 2}, {"sample_id": "conv-2", "qa": [{}] * 3}]
        self.assertEqual(self.run_cli("locomo", "--sample", "conv-2"), ["conv-2-q0", "conv-2-q1", "conv-2-q2"])

    def test_longmemeval_takes_the_first_n_of_each_type_in_file_order(self):
        types = ["temporal-reasoning", "knowledge-update", "temporal-reasoning", "multi-session",
                 "knowledge-update", "temporal-reasoning", "knowledge-update"]
        self.data = [{"question_id": f"id{i}", "question_type": t} for i, t in enumerate(types)]
        got = self.run_cli("longmemeval", "--type", "knowledge-update:2", "--type", "temporal-reasoning:2")
        self.assertEqual(got, ["id1", "id4", "id0", "id2"])

    def test_longmemeval_with_too_few_questions_of_a_type_is_an_error(self):
        self.data = [{"question_id": "a", "question_type": "knowledge-update"}]
        with tempfile.TemporaryDirectory() as d:
            data = Path(d) / "data.json"
            data.write_text(json.dumps(self.data))
            done = subprocess.run([sys.executable, "-I", str(REPO / "memorybench" / "selection.py"), "longmemeval",
                                   str(data), "--type", "knowledge-update:2", "--out", str(Path(d) / "o.txt")],
                                  capture_output=True, text=True)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("knowledge-update", done.stderr)


if __name__ == "__main__":
    unittest.main()
