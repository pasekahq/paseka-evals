"""The soak's summary (encoder/soak/soakstats.py) over made-up files of a run, and its driver (soak.py) against
a stub of the product's e2e helpers. No daemon is started."""

import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "encoder" / "soak"))

import soak  # noqa: E402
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


# What soak.py uses of paseka's ci/garden_e2e.py and ci/garden_e2e_lib.py, with their names and signatures.
STUB_E2E = """
import sqlite3
from pathlib import Path

E5 = "e5"


class Ctx:
    def __init__(self, a):
        self.work, self.daemon, self.helper = a.work.resolve(), a.bin / "paseka-garden", a.bin / "paseka-garden-embed"
        self.models = {E5: a.e5.resolve()}
        self.passages = [{"i": i, "entity": "e", "text": f"t{i}"} for i in range(20)]
        self.queries = [{"text": "q", "tokens_class": "short"}]


class Daemon:
    starts, proc = 0, None

    def __init__(self, root):
        self.root, self.sock = root, "sock"

    def start(self, ready_timeout):
        self.starts, self.proc = 1, type("P", (), {"pid": 0, "returncode": None})()

    def alive(self):
        return self.proc is not None and self.proc.returncode is None

    def stop(self):
        self.proc.returncode = 0

    def helper_pid(self):
        return None

    def health(self):
        return {"dense": "ready"}

    def stderr(self):
        return ""


def new_daemon(ctx, name, model_dir, schedule=None, prefix=None, store_from=None):
    assert (model_dir / "model.paseka-infer").read_bytes() == b"weights"
    root = ctx.work / name / "garden"
    (root / "store").mkdir(parents=True)
    with sqlite3.connect(root / "store" / "garden.sqlite3") as c:
        c.execute("CREATE TABLE fact_vectors (dim INTEGER)")
        c.execute("INSERT INTO fact_vectors VALUES (384)")
        c.execute("CREATE TABLE reconcile_queue (fact TEXT)")
        c.executemany("INSERT INTO reconcile_queue VALUES (?)", [(i,) for i in range(5)])
    d = Daemon(root)
    d.sock = str(root / "store" / "garden.sqlite3")  # the stub's judge empties the queue there
    return d


def counts(root):
    return 5, 5


def reference_check(res, ctx, root, model, label=""):
    assert (ctx.work / f"sound-{model}" / "model.paseka-infer").exists()
    return {"facts": 5, "wrong": []}
"""
STUB_LIB = """
import sqlite3


class Failure(Exception):
    pass


class Result:
    def __init__(self, name):
        self.checks = []


def propose(sock, entity, text, source_ref=""):
    return {"status": "seeded"}


def night(sock, batch=100):
    return {"accepted": 5}


def judge(sock, batch=100):
    with sqlite3.connect(sock) as c:
        return c.execute("DELETE FROM reconcile_queue").rowcount


def timed_search(sock, op, text, k=None):
    return {"lexical_only": False}, 0.001, None


def safe_sample(pid):
    return None


def meminfo():
    return {"MemAvailable": 1}
"""


class MatrixRows(unittest.TestCase):
    def test_a_sample_counts_the_current_facts_that_do_not_wait_for_the_judge(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "garden.sqlite3"
            with sqlite3.connect(db) as c:
                c.executescript("""
                    CREATE TABLE facts (seq INTEGER, id TEXT, superseded_at INTEGER, sensitivity TEXT);
                    INSERT INTO facts VALUES (1, 'in', NULL, 'private'), (2, 'closed', 9, 'private'),
                        (3, 'secret', NULL, 'secret'), (4, 'waits', NULL, 'public'), (5, 'no vector', NULL, 'public');
                    CREATE TABLE fact_vectors (fact INTEGER);
                    INSERT INTO fact_vectors VALUES (1), (2), (3), (4);
                    CREATE TABLE reconcile_queue (fact TEXT);
                    INSERT INTO reconcile_queue VALUES ('waits');
                    CREATE TABLE model_checks (passed_at INTEGER, failed_at INTEGER);""")
            counts, _ = soak.store_counts(db)
        self.assertEqual((counts["vectors"], counts["matrix_rows"]), (4, 1))

    def test_memory_is_measured_against_the_rows_the_daemon_holds(self):
        """A vector of a fact that waits for the judge is not in memory and explains no growth."""
        def explained(**store):
            samples = [{"t_rel": t, "daemon": {"rss_kb": 1000 + t, "dirty_kb": 1000, "fds": 1, "threads": 1},
                        "store": {"facts_versions": t, "vectors": t, **{k: f(t) for k, f in store.items()}}}
                       for t in range(0, 60, 5)]
            with tempfile.TemporaryDirectory() as tmp:
                got = soakstats.memory({"config": CONFIG, "out": tmp}, samples, 60, [], soakstats.Checks())
            return got["daemon"]["rss_kb"]["explained_by_matrix_kb"]
        self.assertEqual(explained(matrix_rows=lambda t: 0), 0)
        self.assertEqual(explained(), round(55 * 1.5))  # an older run's samples


class Driver(unittest.TestCase):
    def test_a_short_run_reaches_the_end_on_the_current_helpers(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            for d in ("ci", "bin"):
                (tmp / d).mkdir()
            (tmp / "ci" / "garden_e2e.py").write_text(STUB_E2E)
            (tmp / "ci" / "garden_e2e_lib.py").write_text(STUB_LIB)
            for name in ("paseka-garden", "paseka-garden-embed"):
                (tmp / "bin" / name).write_bytes(name.encode())
            (tmp / "e5").write_bytes(b"weights")
            done = subprocess.run(
                [sys.executable, "-B", str(REPO / "encoder" / "soak" / "soak.py"), "run", "--ci", str(tmp / "ci"),
                 "--bin", str(tmp / "bin"), "--e5", str(tmp / "e5"), "--texts", str(tmp / "none"), "--work",
                 str(tmp / "work"), "--out", str(tmp / "out"), "--duration", "1s", "--initial-facts", "5",
                 "--kill-every", "0", "--judge-every", "0"], capture_output=True, text=True, timeout=60)
            self.assertTrue((tmp / "out" / "final.json").exists(), done.stderr)
            self.assertTrue((tmp / "out" / "soak.json").exists(), done.stderr)
            run, fill, final = (json.loads((tmp / "out" / f"{f}.json").read_text()) for f in ("run", "fill", "final"))
        self.assertEqual({k for k, v in run["config"]["binaries_sha256"].items() if v},
                         {"paseka-garden", "paseka-garden-embed"})
        self.assertIsNotNone(fill["indexed_s"])
        self.assertEqual((fill["judged"], fill["judge_waiting"]), (5, 0))  # the seeded facts are open to search
        self.assertEqual(final["checks"], [])  # an exception in the run is a check of its own
        self.assertIsNotNone(final["indexed_after_s"])
        self.assertEqual(final["reference"]["facts"], 5)


if __name__ == "__main__":
    unittest.main()
