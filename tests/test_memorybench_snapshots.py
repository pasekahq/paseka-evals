"""MemoryBench stage snapshots and their free figures (memorybench/snapshots.py, figures.py,
analyze.py --records) on a tiny synthetic run built at test time: no daemon, no model."""

import io
import json
import os
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "memorybench"))
sys.path.insert(0, str(REPO))

import analyze  # noqa: E402
import figures  # noqa: E402
import snapshots  # noqa: E402
from evals import records  # noqa: E402

DAY = 86400
T0 = 1683500000  # 2023-05-07
NIGHT = 1797084345  # 2026-12-12, the night's own time
TAG = "conv-9-run"
RUN = "run9"


def item(n: int) -> str:
    return f"conv-9-session_1/D1:{n}"


def aid(n: int) -> str:
    return f"{n:064x}"


# Questions of the fake LoCoMo dialogue conv-9: (type, evidence turns, verdict, results' turns, searched)
QUESTIONS = [
    ("single-hop", [1], 1, [1, 2], True),          # right
    ("single-hop", [3], 0, [2, 4], True),          # wrong, no fact cites turn 3: gardener_lost
    ("multi-hop", [4, 5], 0, [2, 6], True),        # wrong, turn 4 is cited by a fact, not in top: not_found
    ("temporal", [2], 0, [6, 2], True),            # wrong, turn 2 is at rank 2: model_ignored
    ("adversarial", [6], 0, [], False),            # wrong, never searched: not_searched
    ("open-domain", [], 0, [1], True),             # wrong, no evidence: no_evidence
]
# Facts of the garden: (turn cited, valid_from); turn 3 is cited by none
FACTS = [(1, T0), (2, NIGHT), (4, T0 + 3600), (5, T0 + 2 * DAY), (6, T0)]


def make_run(root: Path) -> dict:
    """A run directory shaped as pipeline.py leaves it, and its metadata."""
    mb = root / "src" / "memorybench"
    for d in ("bin", "adapter", "selection", f"snapshots/{TAG}/night/runs", "logs",
              "src/memorybench/src/providers/paseka", f"src/memorybench/data/runs/{RUN}/results",
              f"src/memorybench/data/runs/{RUN}/prompts", "src/memorybench/data/benchmarks/locomo"):
        (root / d).mkdir(parents=True, exist_ok=True)
    (root / "bin" / "SHA256SUMS").write_text("00  paseka-garden\n")
    (root / "adapter" / "harness.patch").write_text("patch\n")
    (root / "adapter" / "pstack.py").write_text("# pstack\n")
    (mb / "src" / "providers" / "paseka" / "index.ts").write_text("// provider\n")
    qa = [{"question": f"q{i}", "answer": f"a{i}", "category": 1,
           "evidence": [f"D1:{n}" for n in ev]} for i, (_, ev, *_rest) in enumerate(QUESTIONS)]
    dataset = [{"sample_id": "conv-9", "qa": qa}, {"sample_id": "conv-10", "qa": []}]
    ds_path = mb / "data" / "benchmarks" / "locomo" / "locomo10.json"
    ds_path.write_text(json.dumps(dataset))
    ids = [f"conv-9-q{i}" for i in range(len(QUESTIONS))]
    (root / "selection" / "sel.txt").write_text("\n".join(ids) + "\n")
    questions = {}
    for i, (typ, ev, score, res, searched) in enumerate(QUESTIONS):
        qid = ids[i]
        rf = f"data/runs/{RUN}/results/{qid}.json"
        phases = {"answer": {"status": "completed", "hypothesis": f"h{i}", "promptTokens": 100 + i,
                             "basePromptTokens": 50, "contextTokens": 50 + i},
                  "evaluate": {"status": "completed", "score": score, "label": "x", "explanation": ""}}
        if searched:
            phases["search"] = {"status": "completed", "resultFile": rf}
            results = [{"fact": f"fact {n}", "entity": "e", "valid_from": T0, "source_ref": f"archive:{aid(n)}",
                        "score": 0.5, "fact_id": f"f{n}", "_item": item(n), "_latency_ms": 10.0 + i}
                       for n in res]
            (mb / rf).write_text(json.dumps({"questionId": qid, "results": results}))
        (mb / "data" / "runs" / RUN / "prompts" / f"{qid}.answer.txt").write_text(f"answer prompt {i}")
        (mb / "data" / "runs" / RUN / "prompts" / f"{qid}.judge.txt").write_text(f"judge prompt {i}")
        questions[qid] = {"questionId": qid, "containerTag": TAG, "question": f"q{i}", "groundTruth": f"a{i}",
                          "questionType": typ, "phases": phases}
    (mb / "data" / "runs" / RUN / "checkpoint.json").write_text(json.dumps(
        {"benchmark": "locomo", "questions": questions, "judge": "j", "answeringModel": "m"}))
    snap = root / "snapshots" / TAG
    (snap / "paseka.toml").write_text('store = "/home/someone/x"\n')
    with open(snap / "items.jsonl", "w") as f:
        for n in range(1, 7):
            f.write(json.dumps({"external_id": item(n), "id": aid(n), "status": "stored"}) + "\n")
    con = sqlite3.connect(snap / "memory.archive")
    con.execute("CREATE TABLE entries (source TEXT, external_id TEXT, id TEXT, who TEXT, at REAL, kind TEXT, put_at REAL)")
    for n in range(1, 7):
        con.execute("INSERT INTO entries VALUES ('bench', ?, ?, 'A', ?, 'msg', 0)", (item(n), aid(n), T0 + n * 30))
    con.commit()
    con.close()
    con = sqlite3.connect(snap / "garden.sqlite3")
    con.execute("CREATE TABLE facts (seq INTEGER PRIMARY KEY, valid_from INTEGER, source_ref TEXT, "
                "observed_at INTEGER, superseded_at INTEGER)")
    for seq, (n, vf) in enumerate(FACTS, 1):
        con.execute("INSERT INTO facts VALUES (?, ?, ?, ?, NULL)", (seq, vf, f"archive:{aid(n)}", T0 + n * 30))
    # a superseded fact citing turn 3 does not count as citing it
    con.execute("INSERT INTO facts VALUES (99, ?, ?, ?, ?)", (T0, f"archive:{aid(3)}", T0, NIGHT))
    con.commit()
    con.close()
    (snap / "night" / "cursor.json").write_text("{}")
    (snap / "night" / "runs" / "1.jsonl").write_text("\n".join(json.dumps(o) for o in [
        {"type": "session", "tokens_in": 10},
        {"type": "total", "tokens_in": 1000, "tokens_out": 200, "usd": 0.1, "accepted": 4, "calls": 2,
         "waiting": 1, "given_up": 0}]) + "\n")
    (snap / "night" / "runs" / "2.jsonl").write_text(json.dumps(
        {"type": "total", "tokens_in": 500, "tokens_out": 100, "usd": 0.05, "accepted": 1, "calls": 1,
         "waiting": 0, "given_up": 0}) + "\n")
    (root / "logs" / f"latency-{RUN}.json").write_text(json.dumps(
        {"run": RUN, "repeats": 3, "host": "secret-host.example", "env": {"nproc": 3, "loadavg_before": "1"},
         "k5": {"n": 18, "p50": 20.0, "p95": 30.0}, "k30": {"n": 18, "p50": 40.0, "p95": 50.0}}))
    ctx = root / "ctx"
    ctx.mkdir()
    with open(ctx / f"{RUN}.jsonl", "w") as f:
        f.write("[INFO] a log line\n")
        for i, qid in enumerate(ids):
            for k in (5, 30):
                f.write(json.dumps({"run": RUN, "questionId": qid, "k": k, "tokens": k * 10 + i}) + "\n")
    meta = {
        "run": {"id": "fake-run", "at": "2026-12-12T00:00:00Z", "class": "model-chain", "source": "test", "url": None},
        "subject": {"release": "v0.0.1", "commit": "abcdef1", "identity": "v0.0.1-abcdef1"},
        "models": {"night": "mn", "answer": "ma", "judge": "mj"}, "night_route": "small",
        "embedder": {"id": "e5-small", "name": "e5", "sha256": "0" * 64},
        "search_setting": {"k": 30, "no_miss": True, "private": True, "method": "C7 search"},
        "memorybench": {"repo": "x", "commit": "5d50af45"},
        "datasets": {"locomo": {"format": "locomo", "file": "locomo10.json", "path": "locomo/locomo10.json",
                                "sha256": snapshots.sha256_file(ds_path), "url": "https://example.org/locomo",
                                "licence": "CC-BY-NC-4.0"}},
        "runs": {RUN: {"dataset": "locomo", "subset": "conv-9", "selection": "sel.txt"}},
        "release": {"repo": "o/r", "tag": "t"},
    }
    return meta


class SnapshotSetTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        cls.run_root = root / "run"
        cls.meta = make_run(cls.run_root)
        cls.assets = root / "assets"
        cls.index = snapshots.build(cls.run_root, cls.meta, cls.run_root / "ctx", cls.assets, "abcdef1")
        cls.set = root / "set"
        snapshots.extract(cls.assets / "index.json", cls.assets, cls.set)
        cls.snap = figures.SnapshotSet(cls.set)
        cls.data = figures.load(cls.snap)
        cls.recs, cls.per_q = figures.figures(cls.data, cls.snap, cls.meta, "abcdef1")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def find(self, metric, slice_=None, **setting):
        got = [r for r in self.recs if r["metric"] == metric and r["slice"] == (slice_ or {})
               and all(r["setting"].get(k) == v for k, v in setting.items())]
        self.assertEqual(len(got), 1, (metric, slice_, setting, got))
        return got[0]

    # --- the set ---

    def test_six_stages_named_and_chained(self):
        snaps = self.index["snapshots"]
        self.assertEqual([s["stage"] for s in snaps], ["S0", "S1", "S2", "S3", "S4", "S5"])
        self.assertEqual([s["kind"] for s in snaps], [k for _, k in snapshots.STAGES])
        for s in snaps[1:]:
            self.assertRegex(s["name"], rf"^{s['kind']}-v0\.0\.1-abcdef1-[0-9a-f]{{12}}-s1$")
        for prev, s in zip(snaps, snaps[1:]):
            self.assertEqual(s["parent"], prev["name"])
        self.assertTrue((self.assets / "NOTICE.md").read_text().count("CC BY-NC 4.0"))

    def test_the_notice_names_the_binaries_of_the_run(self):
        def paseka(**subject):
            meta = {**self.meta, "subject": {**self.meta["subject"], **subject}}
            with tempfile.TemporaryDirectory() as other:
                snapshots.build(self.run_root, meta, self.run_root / "ctx", Path(other), "abcdef1")
                return " ".join((Path(other) / "NOTICE.md").read_text().split("## Paseka\n")[1].split())
        self.assertIn("are the release v9.9.9-nightly.1 of https://", paseka(release="v9.9.9-nightly.1"))
        self.assertIn("are the build of commit abcdef1 of https://", paseka(release=None))

    def test_build_is_reproducible(self):
        with tempfile.TemporaryDirectory() as other:
            again = snapshots.build(self.run_root, self.meta, self.run_root / "ctx", Path(other), "abcdef1")
        self.assertEqual([s["sha256"] for s in again["snapshots"]], [s["sha256"] for s in self.index["snapshots"]])

    def test_no_host_config_or_host_name_in_any_snapshot(self):
        for path in self.set.rglob("*"):
            if path.is_file():
                self.assertNotEqual(path.name, "paseka.toml")
                data = path.read_bytes()
                self.assertNotIn(b"secret-host", data, path)
                self.assertNotIn(b"/home/", data, path)

    def test_sources_hold_evidence_as_archive_ids_and_only_selected_records(self):
        s0 = self.set / self.snap.name("bench-sources")
        qs = [json.loads(x) for x in (s0 / "questions.jsonl").read_text().splitlines()]
        self.assertEqual(qs[2]["evidence"], [item(4), item(5)])
        kept = json.loads((s0 / "data" / "locomo10.selected.json").read_text())
        self.assertEqual([c["sample_id"] for c in kept], ["conv-9"])

    def test_garden_without_a_cassette_names_none(self):
        snap = json.loads((self.set / self.snap.name("bench-garden") / "snapshot.json").read_text())
        self.assertIsNone(snap["cassette"])
        self.assertNotIn("cassette", snap["inputs"])

    def test_garden_carries_a_recorded_cassette_and_names_its_sha256(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            meta = make_run(d / "run")
            cassette = d / "run" / "snapshots" / TAG / "night" / "cassette.jsonl"
            cassette.write_text('{"key": "k", "request": {}, "answer": {"status": 200, "events": []}}\n')
            index = snapshots.build(d / "run", meta, d / "run" / "ctx", d / "assets", "abcdef1")
            snapshots.extract(d / "assets" / "index.json", d / "assets", d / "set")
            s2 = next(s for s in index["snapshots"] if s["stage"] == "S2")
            got = d / "set" / s2["name"]
            sha = snapshots.sha256_file(cassette)
            snap = json.loads((got / "snapshot.json").read_text())
            self.assertEqual((got / "containers" / TAG / "night" / "cassette.jsonl").read_bytes(), cassette.read_bytes())
            self.assertEqual(snap["cassette"], {TAG: sha})
            self.assertEqual(snap["inputs"]["cassette"], {TAG: sha})
        self.assertNotEqual(s2["name"], self.index["snapshots"][2]["name"])

    def test_extract_refuses_a_changed_asset(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            for p in self.assets.iterdir():
                (d / p.name).write_bytes(p.read_bytes())
            name = self.index["snapshots"][3]["asset"]
            (d / name).write_bytes((d / name).read_bytes() + b"x")
            with self.assertRaises(SystemExit):
                snapshots.extract(d / "index.json", d, d / "out")

    def test_extract_refuses_a_member_outside_its_directory_by_name(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            with tarfile.open(d / "bad.tar.gz", "w:gz") as tar:
                info = tarfile.TarInfo("../outside.txt")
                info.size = 1
                tar.addfile(info, io.BytesIO(b"x"))
            index = {"snapshots": [{"name": "s", "asset": "bad.tar.gz", "sha256": snapshots.sha256_file(d / "bad.tar.gz")}]}
            (d / "index.json").write_text(json.dumps(index))
            with self.assertRaises(SystemExit) as cm:
                snapshots.extract(d / "index.json", d, d / "out")
            self.assertIn("bad.tar.gz: refusing member '../outside.txt'", str(cm.exception))
            self.assertFalse((d / "out" / "outside.txt").exists())

    def test_build_refuses_a_run_cut_short(self):
        def cut(name, change):
            with self.subTest(name), tempfile.TemporaryDirectory() as d:
                d = Path(d)
                meta = make_run(d / "run")
                ck_path = d / "run" / "src" / "memorybench" / "data" / "runs" / RUN / "checkpoint.json"
                ck = json.loads(ck_path.read_text())
                change(ck["questions"])
                ck_path.write_text(json.dumps(ck))
                with self.assertRaises(SystemExit) as cm:
                    snapshots.build(d / "run", meta, d / "run" / "ctx", d / "assets", "abcdef1")
                self.assertIn("conv-9-q2", str(cm.exception))
                self.assertFalse((d / "assets").exists())
        cut("the judge call failed", lambda qs: qs["conv-9-q2"]["phases"].update(evaluate={"status": "failed"}))
        cut("no score", lambda qs: qs["conv-9-q2"]["phases"].update(evaluate={"status": "completed"}))
        cut("never answered", lambda qs: qs["conv-9-q2"]["phases"].update(answer={"status": "pending"}))
        cut("never asked", lambda qs: qs.pop("conv-9-q2"))

    # --- the figures ---

    def test_figures_refuse_a_question_without_a_verdict(self):
        key = (RUN, "conv-9-q2")
        data = dict(self.data, verdicts={**self.data["verdicts"], key: {"status": "failed", "score": None}})
        with self.assertRaises(SystemExit) as cm:
            figures.figures(data, self.snap, self.meta, None)
        self.assertIn("conv-9-q2", str(cm.exception))
        # a question the answer run was not given has no row, and is not in the count
        left_out = {k: v for k, v in self.data["verdicts"].items() if k != key}
        recs, _ = figures.figures(dict(self.data, verdicts=left_out), self.snap, self.meta, None)
        self.assertEqual([r["n"] for r in recs if r["metric"] == "e2e_errors.total" and r["slice"] == {}], [5])

    def test_records_are_valid(self):
        reg = records.load_registry()
        for r in self.recs:
            self.assertEqual(records.validate(r, reg), [], r)

    def test_retrieval(self):
        # scored: q0 hit@1, q1 miss, q2 miss, q3 hit at rank 2, q5 no evidence, q4 not searched
        self.assertEqual(self.find("retrieval.hit@1")["value"], 0.25)
        self.assertEqual(self.find("retrieval.hit@3")["value"], 0.5)
        self.assertEqual(self.find("retrieval.hit@1")["n"], 4)
        self.assertEqual(self.find("retrieval.recall@3", {"category": "single-hop"})["value"], 0.5)
        self.assertAlmostEqual(self.find("retrieval.mrr")["value"], (1 + 0.5) / 4)

    def test_latency_and_context(self):
        self.assertEqual(self.find("speed.search_p50_ms", measured="in-run")["n"], 5)
        iso = self.find("speed.search_p95_ms", measured="isolated", k=30)
        self.assertEqual((iso["value"], iso["n"]), (50.0, 18))
        ctx = self.find("tokens.context_per_question", k=5)
        self.assertEqual(ctx["value"], 50 + 2.5)
        self.assertEqual(ctx["setting"]["estimator"], "memorybench-count-tokens")

    def test_garden_figures(self):
        cov = self.find("gardener.evidence_coverage")
        # gold turns 1, 3, 4, 5, 2, 6; turn 3 only by a superseded fact
        self.assertEqual((cov["value"], cov["n"]), (round(5 / 6, 6), 6))
        date = self.find("gardener.fact_date_wrong_share")
        # turn 2's fact carries the night's date, turn 5's a day after its turn
        self.assertEqual((date["value"], date["n"]), (0.4, 5))
        self.assertEqual(self.find("gardener.accepted_facts")["value"], 5)
        self.assertEqual(self.find("gardener.stalled_sessions")["value"], 0)
        self.assertEqual(self.find("cost.tokens_in", {"stage": "night"})["value"], 1500)

    def test_attribution(self):
        links = {r["questionId"]: r["link"] for r in self.per_q}
        self.assertEqual(links, {"conv-9-q1": "gardener_lost", "conv-9-q2": "not_found",
                                 "conv-9-q3": "model_ignored", "conv-9-q4": "not_searched",
                                 "conv-9-q5": "no_evidence"})
        self.assertEqual(self.find("e2e_errors.total")["value"], 5)
        self.assertEqual(self.find("e2e_errors.total")["n"], 6)
        self.assertEqual(self.find("e2e_errors.gardener_lost", {"category": "single-hop"})["value"], 1)
        excl = self.find("e2e_errors.total", {"excluding": "adversarial"})
        self.assertEqual((excl["value"], excl["n"]), (4, 5))

    def test_chars_estimate_without_counted_context(self):
        data = dict(self.data, context={})
        recs, _ = figures.figures(data, self.snap, self.meta, None)
        ctx = [r for r in recs if r["metric"] == "tokens.context_per_question"]
        self.assertTrue(ctx and all(r["setting"]["estimator"] == "chars-div-4" for r in ctx))
        self.assertTrue(all(r["value"] > 0 for r in ctx))

    def test_cli_writes_records_the_validator_accepts(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "r.jsonl"
            meta = Path(d) / "meta.json"
            meta.write_text(json.dumps(self.meta))
            subprocess.run([sys.executable, "-I", str(REPO / "memorybench" / "figures.py"), "--set", str(self.set),
                            "--meta", str(meta), "--out", str(out)], check=True, capture_output=True)
            done = subprocess.run([str(REPO / "paseka-evals"), "records", "validate", str(out)],
                                  capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)


class AnalyzeRecords(unittest.TestCase):
    def test_a_run_cut_short_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "run"
            (Path(d) / "meta.json").write_text(json.dumps(make_run(root)))
            cmd = [sys.executable, "-I", str(REPO / "memorybench" / "analyze.py"), "--records", str(Path(d) / "r.jsonl"),
                   "--meta", str(Path(d) / "meta.json"), RUN]
            env = {**os.environ, "PASEKA_EVAL_ROOT": str(root)}
            self.assertEqual(subprocess.run(cmd, env=env, capture_output=True).returncode, 0)
            (Path(d) / "r.jsonl").unlink()
            ck_path = root / "src" / "memorybench" / "data" / "runs" / RUN / "checkpoint.json"
            ck = json.loads(ck_path.read_text())
            ck["questions"]["conv-9-q2"]["phases"]["evaluate"] = {"status": "failed"}
            ck_path.write_text(json.dumps(ck))
            done = subprocess.run(cmd, env=env, capture_output=True, text=True)
            self.assertEqual(done.returncode, 1)
            self.assertIn("conv-9-q2", done.stderr)
            self.assertFalse((Path(d) / "r.jsonl").exists())

    def test_accuracy_false_premise_and_answer_tokens(self):
        meta = {"run": {"id": "r", "at": "2026-12-12T00:00:00Z", "class": "model-chain", "source": None, "url": None},
                "subject": {"release": None, "commit": None}, "models": {"night": "a", "answer": "b", "judge": "c"},
                "search_setting": {"k": 30},
                "datasets": {"locomo": {"format": "locomo", "sha256": "1" * 64}},
                "runs": {"x": {"dataset": "locomo", "subset": "conv-1"}, "y": {"dataset": "locomo", "subset": "conv-2"}}}
        rows = [{"run": "x", "type": "single-hop", "score": 1, "prompt_tokens": 10},
                {"run": "x", "type": "adversarial", "score": 0, "prompt_tokens": 20},
                {"run": "y", "type": "adversarial", "score": 1, "prompt_tokens": 30},
                {"run": "y", "type": "single-hop", "score": None, "prompt_tokens": None}]
        recs = analyze.run_records(rows, meta, None, None)
        reg = records.load_registry()
        for r in recs:
            self.assertEqual(records.validate(r, reg), [], r)
        got = {(r["metric"], r["dataset"]["subset"], json.dumps(r["slice"])): (r["value"], r["n"]) for r in recs}
        self.assertEqual(got[("answer.accuracy", "conv-1+conv-2", "{}")], (round(2 / 3, 6), 3))
        self.assertEqual(got[("false_premise.honest_share", "conv-1+conv-2", '{"category": "adversarial"}')], (0.5, 2))
        self.assertEqual(got[("answer.accuracy", "conv-1", '{"excluding": "adversarial"}')], (1.0, 1))
        self.assertEqual(got[("cost.tokens_in", "conv-1+conv-2", '{"stage": "answer"}')], (60, 3))


if __name__ == "__main__":
    unittest.main()
