"""garden-baseline/baseline.py on the synthetic fixture: the stack config's token budget, coverage of
the archive by the night's reports, the facts sample, the junk judge, gold search and its judge, and
the report table, against a stub model front and a stub garden socket: no paseka, no model, no
owner data."""

import contextlib
import io
import json
import os
import shutil
import socketserver
import sqlite3
import sys
import tempfile
import threading
import tomllib
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SYN = ROOT / "garden-baseline" / "synthetic"
sys.path.insert(0, str(ROOT / "garden-baseline"))

import baseline  # noqa: E402

MESSAGE_CHARS = 40


def build_archive(path):
    """A C10 archive with the tables coverage reads, one entry per line of archive.jsonl."""
    db = sqlite3.connect(path)
    db.executescript(
        "CREATE TABLE blobs (id TEXT PRIMARY KEY, row INTEGER, len INTEGER);"
        "CREATE TABLE entries (source TEXT, external_id TEXT, id TEXT, who TEXT, at REAL, kind TEXT, put_at REAL,"
        " UNIQUE (source, external_id));"
        "CREATE TABLE entry_seq (seq INTEGER PRIMARY KEY, source TEXT, external_id TEXT);"
        "CREATE TABLE item_fts_content (id INTEGER PRIMARY KEY, c0 TEXT);")
    items = [json.loads(x) for x in (SYN / "archive.jsonl").read_text().splitlines()]
    for i, it in enumerate(items, 1):
        bid = f"blob{i}"
        db.execute("INSERT INTO blobs VALUES (?, ?, ?)", (bid, i, len(it["text"].encode())))
        db.execute("INSERT INTO item_fts_content VALUES (?, ?)", (i, it["text"]))
        db.execute("INSERT INTO entries VALUES (?, ?, ?, ?, ?, 'text/plain', 0)",
                   (it["source"], it["external_id"], bid, it.get("who"), it.get("at")))
        db.execute("INSERT INTO entry_seq VALUES (?, ?, ?)", (i, it["source"], it["external_id"]))
    db.commit()
    db.close()
    return items


def build_garden(path):
    db = sqlite3.connect(path)
    db.executescript(
        "CREATE TABLE entities (id TEXT PRIMARY KEY, kind TEXT, name TEXT);"
        "CREATE TABLE facts (seq INTEGER PRIMARY KEY, id TEXT, entity TEXT, text TEXT, attribute TEXT,"
        " source_kind TEXT, source_ref TEXT, valid_from INTEGER, superseded_at INTEGER);")
    facts = [json.loads(x) for x in (SYN / "garden-facts.jsonl").read_text().splitlines()]
    for i, f in enumerate(facts, 1):
        db.execute("INSERT OR IGNORE INTO entities VALUES (?, ?, ?)", (f["entity"], f["kind"], f["entity"]))
        db.execute("INSERT INTO facts VALUES (?, ?, ?, ?, NULL, 'night', ?, ?, NULL)",
                   (i, f"f{i}", f["entity"], f["fact"], f"archive:blob{i}", f["valid_from"]))
    # a superseded fact is not live and never sampled
    db.execute("INSERT INTO facts VALUES (99, 'old', 'owner', 'Владелица живёт в Казани', NULL, 'night', '', 0, 5)")
    db.commit()
    db.close()
    return facts


def est(text, cap=None):
    """The engine's estimate of a message cut to `cap` characters, as coverage computes it."""
    w = baseline.weight(text)
    if cap is not None and len(text) > cap:
        w = w * cap / len(text)
    return w


class StubModel(BaseHTTPRequestHandler):
    """The Messages front: answers the junk judge and the gold judge by simple rules; `lapse` makes each
    judge miss one verdict."""

    lapse = False

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        system, user = body["system"], body["messages"][0]["content"]
        if system == baseline.JUNK_SYSTEM:
            lines = [x for x in user.split("\n") if x[:1].isdigit()]
            text = json.dumps([{"i": i + 1, "verdict": "junk" if "Погода" in x else "ok",
                                "reason": "ephemeral" if "Погода" in x else ""} for i, x in enumerate(lines)
                               if not (self.lapse and i == 0)])
        elif system == baseline.GOLD_JUDGE_SYSTEM:
            answer = user.split("Эталонный ответ: ")[1].split("\n")[0]
            facts = user.split("Факты из сада:")[1]
            key = answer.split(",")[0].replace("В ", "").replace("Дизайнером в студию ", "").strip()
            verdict = "yes" if key in facts else ("partial" if "дизайн" in facts and "Orbita" in answer else "no")
            if self.lapse and verdict == "no":
                verdict = ""
            text = "```json\n" + json.dumps({"verdict": verdict, "facts": [1], "note": "stub"}) + "\n```"
        else:
            text = "[]"
        out = json.dumps({"content": [{"type": "text", "text": text}],
                          "usage": {"input_tokens": 1000, "output_tokens": 100}}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *args):
        pass


class StubGarden(BaseHTTPRequestHandler):
    """C7 `search` over the fixture's facts: every fact that shares a word of 4+ letters with q."""

    facts = []

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        words = {w.strip("?,.").lower()[:5] for w in body["q"].split() if len(w) >= 4}
        hits = [{"fact": f["fact"], "entity": f["entity"], "valid_from": f["valid_from"], "score": 1.0}
                for f in self.facts if words & {w.strip("?,.—").lower()[:5] for w in f["fact"].split()}]
        out = json.dumps({"facts": hits[: body["k"]]}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *args):
        pass


class UnixHTTPServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def get_request(self):
        req, _ = super().get_request()
        return req, ("local", 0)


def run(*argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        baseline.main(list(argv))
    return json.loads(buf.getvalue())


class GardenBaseline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gb-")
        self.d = os.path.join(self.tmp, "stack")
        os.makedirs(self.d)
        self.items = build_archive(os.path.join(self.d, "memory.archive"))
        self.facts = build_garden(os.path.join(self.d, "garden.sqlite3"))
        os.environ["BASELINE_RUN"] = self.tmp
        run("config", "--dir", self.d, "--archive", os.path.join(self.d, "memory.archive"),
            "--bin", self.tmp, "--gateway", "/nonexistent/gateway.sock", "--sources", "dialogue,notes",
            "--message-chars", str(MESSAGE_CHARS), "--budget-tokens", "3000000")
        # The night's report: sessions s1 and s2 of dialogue sorted, its cursor after s2's last entry
        # (seq 5); s3 and the notes were not reached.
        runs = os.path.join(self.d, "night", "runs")
        os.makedirs(runs)
        with open(os.path.join(runs, "1-1.jsonl"), "w") as f:
            for s, tin in (("s1", 900), ("s2", 800)):
                f.write(json.dumps({"type": "session", "source": "dialogue", "session": s, "outcome": "done",
                                    "tokens_in": tin, "tokens_out": 100}) + "\n")
            f.write(json.dumps({"type": "judge", "tokens_in": 300, "tokens_out": 20}) + "\n")
            f.write(json.dumps({"type": "total", "tokens_in": 2000, "tokens_out": 220, "usd": 0.002,
                                "judge_usd": 0.0003, "merge_usd": 0, "accepted": 4, "proposed": 5,
                                "sessions": 2, "stop": "budget"}) + "\n")
        baseline.write_json(os.path.join(self.d, "night", "cursor.json"),
                            {"sources": {"dialogue": {"after": 5, "done": [], "failed": [], "retry": [],
                                                      "window_end": None}}, "version": 1})

    def tearDown(self):
        os.environ.pop("BASELINE_RUN", None)
        shutil.rmtree(self.tmp)

    def test_config_turns_the_token_budget_into_the_nights_usd_limits(self):
        toml = Path(self.d, "paseka.toml").read_text()
        self.assertIn('max_usd = "2.500000"', toml)
        self.assertIn('judge_max_usd = "0.250000"', toml)
        for k in ("price_input", "price_cache_read", "price_cache_write"):
            self.assertIn(f'{k} = "1.0"', toml)
        self.assertIn('price_output = "0.0"', toml)
        self.assertIn('sources = "dialogue,notes"', toml)
        self.assertNotIn("[garden.embedder]", toml)

    def test_config_refuses_an_archive_outside_the_stack(self):
        outside = os.path.join(self.tmp, "live.archive")
        shutil.copy(os.path.join(self.d, "memory.archive"), outside)
        with self.assertRaises(SystemExit) as cm, contextlib.redirect_stderr(io.StringIO()):
            baseline.main(["config", "--dir", self.d, "--archive", outside, "--bin", self.tmp,
                           "--gateway", "/nonexistent/gateway.sock", "--sources", "dialogue,notes",
                           "--message-chars", str(MESSAGE_CHARS), "--budget-tokens", "3000000"])
        self.assertIn("not under --dir", str(cm.exception.code))

    def test_model_calls_go_only_to_a_loopback_front(self):
        baseline.check_api("http://127.0.0.1:18790/v1/messages")
        baseline.check_api("http://localhost:1/v1/messages")
        with self.assertRaises(SystemExit):
            baseline.check_api("https://api.example.com/v1/messages")
        baseline.check_api("https://api.example.com/v1/messages", allow_remote=True)

    def test_parse_json_keeps_a_one_element_array(self):
        self.assertEqual(baseline.parse_json('[{"question": "q", "answer": "a"}]'),
                         [{"question": "q", "answer": "a"}])
        self.assertEqual(baseline.parse_json('ok:\n```json\n[{"i": 1}]\n```'), [{"i": 1}])
        self.assertEqual(baseline.parse_json('{"verdict": "yes", "facts": [1]} trailing'),
                         {"verdict": "yes", "facts": [1]})
        with self.assertRaises(ValueError):
            baseline.parse_json("no json here")

    def test_weight_sql_matches_the_engine_estimate(self):
        # ASCII and two-byte (Cyrillic) characters exactly as night/spend.rs weighs them
        db = sqlite3.connect(":memory:")
        for text in ("abc", "привет, мир", "Mixed текст 42", ""):
            self.assertEqual(db.execute(f"SELECT {baseline.weight_sql(':t')}", {"t": text}).fetchone()[0],
                             baseline.weight(text))
            self.assertAlmostEqual(db.execute(f"SELECT {baseline.weight_sql(':t', 5)}", {"t": text}).fetchone()[0],
                                   est(text, 5))

    def test_coverage_splits_the_archive_by_what_the_night_did(self):
        cov = run("coverage", "--dir", self.d, "--archive-total")
        by = {(i["source"], i["external_id"]): i for i in self.items}
        dia = cov["sources"]["dialogue"]
        sent = [by["dialogue", x]["text"] for x in ("s1/0", "s1/1", "s2/0", "s2/1")]
        self.assertEqual(dia["entries_by"], {"sent": 4, "cut": 0, "screened": 1, "not_reached": 2})
        self.assertEqual(dia["tokens"]["sent"], baseline.est_tokens(sum(est(t, MESSAGE_CHARS) for t in sent)))
        self.assertEqual(dia["tokens"]["cut"],
                         baseline.est_tokens(sum(est(t) - est(t, MESSAGE_CHARS) for t in sent)))
        self.assertEqual(dia["tokens"]["screened"], baseline.est_tokens(est(by["dialogue", "s1/2"]["text"])))
        self.assertGreater(dia["tokens"]["cut"], 0)
        self.assertEqual(cov["sources"]["notes"]["entries_by"]["not_reached"], 1)
        self.assertEqual(set(cov["archive_tokens_by_source"]), {"dialogue", "notes", "files"})
        self.assertEqual(cov["archive_tokens"], sum(cov["archive_tokens_by_source"].values()))

    def test_coverage_of_a_queue_night_reads_its_entries_and_queue(self):
        d = os.path.join(self.tmp, "queue")
        os.makedirs(d)
        shutil.copy(os.path.join(self.d, "memory.archive"), os.path.join(d, "memory.archive"))
        run("config", "--dir", d, "--archive", os.path.join(d, "memory.archive"), "--bin", self.tmp,
            "--gateway", "/nonexistent/gateway.sock", "--sources", "*",
            "--message-chars", str(MESSAGE_CHARS), "--budget-tokens", "3000000")
        self.assertIn('sources = "*"', Path(d, "paseka.toml").read_text())
        states = ["sent", "sent", "service", "sent", "sent", "pending", "failed", "duplicate", "sent"]
        with open(os.path.join(d, "night", "entries.tsv"), "w") as f:
            f.write("source\tseq\tstate\trank\n")
            for i, (it, st) in enumerate(zip(self.items, states), 1):
                f.write(f"{it['source']}\t{i}\t{st}\t1\textra\n")
        baseline.write_json(os.path.join(d, "night", "queue.json"), {
            "units": 4, "units_done": 3, "groups": [
                {"group": "chat:dialogue", "tokens": 90, "units_done": 2, "label": {"what": "x"}},
                {"group": "files:chat", "tokens": 10, "units_done": 1}]})
        cov = run("coverage", "--dir", d, "--archive-total")
        self.assertEqual(cov["mode"], "queue")
        self.assertEqual(cov["stock_share"], 1.0)
        self.assertEqual(cov["entries_by_state"], {"sent": 5, "service": 1, "pending": 1, "failed": 1, "duplicate": 1})
        by = {(i["source"], i["external_id"]): i for i in self.items}
        msgs = [by["dialogue", x]["text"] for x in ("s1/0", "s1/1", "s2/0", "s2/1")]
        whole = by["files", "chat/2025-12.jsonl"]["text"]
        self.assertEqual(cov["configured"]["sent"],
                         baseline.est_tokens(sum(est(t, MESSAGE_CHARS) for t in msgs) + est(whole)))
        self.assertEqual(cov["configured"]["not_reached"], baseline.est_tokens(est(by["dialogue", "s3/0"]["text"])))
        # a failed unit is screened, as a failed session is in the per-source coverage
        self.assertEqual(cov["configured"]["screened"], baseline.est_tokens(
            sum(est(by[k]["text"]) for k in (("dialogue", "s1/2"), ("dialogue", "s3/1"), ("notes", "n/0")))))
        self.assertEqual(cov["queue"]["labelled_token_share"], 0.9)
        self.assertEqual(cov["queue"]["groups_touched"], 2)

    def test_coverage_of_listed_sources_counts_packed_units_and_files(self):
        # one call packed the units s1, s2 and s3: its report line names only s1 (issue #82)
        runs = os.path.join(self.d, "night", "runs")
        with open(os.path.join(runs, "1-1.jsonl"), "w") as f:
            f.write(json.dumps({"type": "session", "source": "dialogue", "session": "s1", "units": 3,
                                "outcome": "done", "tokens_in": 900, "tokens_out": 100}) + "\n")
            f.write(json.dumps({"type": "session", "source": "files", "session": "chat/2025-12.jsonl",
                                "outcome": "done", "tokens_in": 500, "tokens_out": 50}) + "\n")
        os.remove(os.path.join(self.d, "night", "cursor.json"))
        states = ["sent", "sent", "service", "sent", "sent", "sent", "sent", None, "sent"]
        with open(os.path.join(self.d, "night", "entries.tsv"), "w") as f:
            f.write("source\tseq\tstate\trank\n")
            for i, (it, st) in enumerate(zip(self.items, states), 1):
                if st:
                    f.write(f"{it['source']}\t{i}\t{st}\t1\n")
        cov = run("coverage", "--dir", self.d, "--archive-total")
        self.assertEqual(cov["sources"]["dialogue"]["entries_by"],
                         {"sent": 6, "partial": 0, "cut": 0, "screened": 1, "not_reached": 0})
        self.assertEqual(cov["sources"]["files"]["entries_by"]["sent"], 1)
        self.assertEqual(cov["configured"]["not_reached"], 0)
        self.assertNotIn("notes", cov["sources"])

    def config(self, archive, *extra):
        return ["config", "--dir", self.d, "--archive", archive, "--bin", self.tmp, "--gateway",
                "/nonexistent/gateway.sock", "--sources", "dialogue,notes", *extra]

    def test_config_takes_the_release_embedder_file_and_never_writes_an_empty_ort_library(self):
        model = os.path.join(self.tmp, "e5.paseka-infer")
        Path(model).write_text("weights")
        run(*self.config(os.path.join(self.d, "memory.archive"), "--embed-model", model))
        embedder = tomllib.loads(Path(self.d, "paseka.toml").read_text())["garden"]["embedder"]
        self.assertTrue(embedder["ort_library"])
        self.assertEqual(Path(embedder["model_dir"], "model.paseka-infer").read_text(), "weights")
        run(*self.config(os.path.join(self.d, "memory.archive"), "--embed-model", self.tmp, "--ort", "/x/ort.so"))
        embedder = tomllib.loads(Path(self.d, "paseka.toml").read_text())["garden"]["embedder"]
        self.assertEqual((embedder["model_dir"], embedder["ort_library"]), (self.tmp, "/x/ort.so"))

    def test_config_refuses_a_copy_whose_rows_stayed_in_the_wal_and_closes_the_copys_mode(self):
        archive = os.path.join(self.d, "memory.archive")
        os.chmod(archive, 0o664)
        run(*self.config(archive))
        self.assertEqual(os.stat(archive).st_mode & 0o777, 0o600)
        for sql in ("DELETE FROM entries", "DROP TABLE entries"):
            with contextlib.closing(sqlite3.connect(archive)) as db, db:
                db.execute(sql)
            with self.assertRaises(SystemExit) as cm:
                baseline.main(self.config(archive))
            self.assertIn(".backup", str(cm.exception.code))

    def test_file_ids_are_told_from_message_ids(self):
        for xid in ("chat/2025-12.jsonl", "docs/report.pdf/3", "notes/plan.md#todo", "a.tar.gz"):
            self.assertTrue(baseline.FILE_ID.search(xid), xid)
        for xid in ("s1/0", "chat.123/45", "2025.12.01/3", "msg/v1.2", ".hidden"):
            self.assertFalse(baseline.FILE_ID.search(xid), xid)

    def night(self, code):
        """`baseline.py night` with an engine that exits `code`."""
        engine = Path(self.tmp, "paseka-engine")
        engine.write_text(f"#!/bin/sh\necho stub night >&2\nexit {code}\n")
        engine.chmod(0o755)
        return run("night", "--dir", self.d)

    def test_a_failed_night_fails_the_command_and_shows_in_the_report(self):
        self.assertEqual(self.night(0)["exit"], 0)
        self.assertIn("| Код выхода ночи (0: дошла до конца или лимита) | 0 |",
                      baseline.render_md([run("report", "--dir", self.d)]))
        with self.assertRaises(SystemExit) as cm:
            self.night(2)
        self.assertIn("the night failed (exit 2)", str(cm.exception.code))
        rep = run("report", "--dir", self.d)
        self.assertEqual(rep["night_exit"], 2)
        self.assertIn("| 2: ночь упала, сад неполный |", Path(self.d, "report.md").read_text())

    def test_the_judge_sees_the_dates_the_engine_prints(self):
        shown = baseline.render_fact({"fact": "f", "entity": "owner", "valid_from": 1764115200.0, "valid_to": -0.5,
                                      "source_kind": "night", "score": 1.0})
        self.assertEqual(shown, {"fact": "f", "entity": "owner", "valid_from": "2025-11-26T00:00:00Z",
                                 "valid_to": "1969-12-31T23:59:59Z", "source_kind": "night"})
        self.assertNotIn("valid_to", baseline.render_fact({"fact": "f", "entity": "owner", "valid_from": 0}))
        self.assertEqual(baseline.rfc3339(1.8e12), 1.8e12)

    def judge(self):
        """judge-facts and gold-eval against the stubs."""
        model = HTTPServer(("127.0.0.1", 0), StubModel)
        threading.Thread(target=model.serve_forever, daemon=True).start()
        StubGarden.facts = self.facts
        os.makedirs(baseline.rdir(self.d), exist_ok=True)
        garden = UnixHTTPServer(os.path.join(baseline.rdir(self.d), "garden.sock"), StubGarden)
        threading.Thread(target=garden.serve_forever, daemon=True).start()
        token = os.path.join(self.tmp, "token")
        Path(token).write_text("t")
        api = ["--api", f"http://127.0.0.1:{model.server_address[1]}/v1/messages", "--token-file", token]
        try:
            return (run("judge-facts", "--dir", self.d, *api),
                    run("gold-eval", "--dir", self.d, "--gold", str(SYN / "gold.jsonl"), "--k", "10", *api))
        finally:
            model.shutdown()
            model.server_close()
            garden.shutdown()
            garden.server_close()

    def test_a_missing_verdict_is_no_answer_and_shows_in_the_report(self):
        run("facts", "--dir", self.d, "--n", "30")
        StubModel.lapse = True
        self.addCleanup(setattr, StubModel, "lapse", False)
        junk, gold = self.judge()
        self.assertEqual((junk["n"], junk["judged"], junk["junk"], junk["junk_share"], junk["missing"]),
                         (5, 4, 1, 0.25, 1))
        self.assertEqual((gold["n"], gold["yes"], gold["partial"], gold["no"], gold["unjudged"], gold["score"]),
                         (4, 2, 1, 0, 1, 0.833))
        self.assertEqual(sum(c["unjudged"] for c in gold["by_category"].values()), 1)
        run("report", "--dir", self.d)
        md = Path(self.d, "report.md").read_text()
        self.assertIn("1/4 (25%), без вердикта судьи: 1", md)
        self.assertIn("2 / 1 / 0 из 4, без вердикта судьи: 1", md)

    def test_nothing_judged_gives_no_share_and_no_score(self):
        gold = baseline.summarize_gold([{"verdict": None}, {"verdict": "maybe"}])
        self.assertEqual((gold["n"], gold["no"], gold["unjudged"], gold["score"]), (2, 0, 2, None))
        self.assertEqual(baseline.junk_cell({"n": 5, "junk": 0, "junk_share": None, "missing": 5}),
                         "0/0 (—), без вердикта судьи: 5")

    def test_facts_judge_gold_and_report(self):
        res = run("facts", "--dir", self.d, "--n", "30")
        self.assertEqual(res["live_facts"], len(self.facts))
        self.assertEqual(res["sample"], len(self.facts))
        junk, gold = self.judge()
        self.assertEqual((junk["n"], junk["junk"]), (5, 1))
        self.assertEqual(junk["reasons"], {"ephemeral": 1})
        # q01 Тбилиси and q02 Тимур are in the garden, q03 only in part (no studio name), q04 (the
        # cat in a file the night never reads) is not.
        verdicts = {json.loads(x)["id"]: json.loads(x)["verdict"]
                    for x in Path(self.d, "gold-eval.jsonl").read_text().splitlines()}
        self.assertEqual(verdicts, {"q01": "yes", "q02": "yes", "q03": "partial", "q04": "no"})
        self.assertEqual((gold["yes"], gold["partial"], gold["no"], gold["score"]), (2, 1, 1, 0.625))

        self.night(0)
        run("coverage", "--dir", self.d, "--archive-total")
        rep = run("report", "--dir", self.d, "--label", "synthetic")
        self.assertEqual(rep["night"]["tokens_in"], 2000)
        self.assertEqual(rep["night"]["by_type"]["session"], {"calls": 2, "tokens_in": 1700, "tokens_out": 200})
        self.assertAlmostEqual(rep["night_usd_list_price"], (2000 * 2.0 + 220 * 10.0) / 1e6, places=6)
        self.assertEqual(rep["eval_calls"]["judge-facts"]["calls"], 1)
        md = Path(self.d, "report.md").read_text()
        self.assertIn("| Метрика | synthetic |", md)
        self.assertIn("1/5 (20%)", md)
        self.assertIn("2 / 1 / 1 из 4", md)
        self.assertNotIn("| — |", md.split("Стоимость замера")[0])


if __name__ == "__main__":
    unittest.main()
