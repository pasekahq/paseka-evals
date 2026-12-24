"""gardener-schema/night.py, records.py and the prompt check: no paseka, no model, no network."""

import contextlib
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "gardener-schema"))

import night  # noqa: E402
import prompt  # noqa: E402
import records as writer  # noqa: E402

from evals import records, registries  # noqa: E402


class Prompt(unittest.TestCase):
    def test_a_rust_literal_is_read_as_rust_reads_it(self):
        source = 'pub const A: &str = "x";\npub const Q: &str = "One \\\n    line, \\"quoted\\".\\nTwo.";\n'
        self.assertEqual(prompt.rust_const(source, "Q"), 'One line, "quoted".\nTwo.')
        with self.assertRaises(SystemExit):
            prompt.rust_const(source, "GONE")


def write_night(work, models=("claude-x", "claude-x")):
    """A night.py work directory of two sessions: one sorted into two facts, one lost by its answers."""
    rd = Path(work) / "containers" / night.TAG
    (rd / "night" / "runs").mkdir(parents=True)
    lines = [{"type": "session", "outcome": "done", "candidates": 3, "dropped": [{"key": "message"}]},
             {"type": "session", "outcome": "left", "candidates": 0},
             {"type": "total", "accepted": 2, "proposed": 2, "refused": 0, "digest": 0, "screened_minor": 1}]
    (rd / "night" / "runs" / "1.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
    (rd / "night" / "queue-units.tsv").write_text("place\trank\tsource\tunit\ttokens\n1\t1\tdialogue\tb\t9\n")
    (rd / "items.jsonl").write_text('{"id": "i1", "external_id": "a/1"}\n{"id": "i2", "external_id": "b/1"}\n')
    with contextlib.closing(sqlite3.connect(rd / "garden.sqlite3")) as db, db:
        db.execute("CREATE TABLE facts (id)")
        db.execute("CREATE TABLE fact_sources (source_ref)")
        db.executemany("INSERT INTO facts VALUES (?)", [(1,), (2,)])
        db.executemany("INSERT INTO fact_sources VALUES (?)", [("archive:i1",)] * 2)
    (Path(work) / "picked.json").write_text(json.dumps(
        [{"id": x, "source": "dialogue", "session": x, "shape": "notes2"} for x in "ab"]))
    (Path(work) / "runs.json").write_text(json.dumps(
        {"route": "small", "runs": [{"exit": 0, "seconds": 5.0, "gateway_error": None}]}))
    (Path(work) / "cassette.jsonl").write_text("".join(json.dumps({"answer": {"events": [
        {"type": "usage", "usage": {"input": 100, "cache_read": 10, "cache_write": 0, "output": 20}},
        {"type": "stop", "reason": "end", "model": m}]}}) + "\n" for m in models))


class RealNight(unittest.TestCase):
    def test_a_repeated_session_key_becomes_two_units(self):
        rows = [{"id": i, "source": "s", "session": k} for i, k in (("1", "a"), ("2", "b"), ("3", "a"))]
        self.assertEqual([r["session"] for r in night.pick(rows)], ["a~1", "b", "a~3"])
        self.assertEqual([r["id"] for r in night.pick(rows, 2)], ["1", "3"])

    def test_only_a_gateway_failure_resumes_the_night(self):
        self.assertTrue(night.gateway_error({"error": "gateway overloaded: qbd rate-limits the gateway"}))
        for total in ({}, {"error": None}, {"error": "garden: disk full"}):
            self.assertIsNone(night.gateway_error(total))

    def test_score(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_night(tmp)
            s = night.score(tmp)
        self.assertEqual((s["model"], s["sessions"], s["units_left"], s["units_failed"], s["sessions_without_facts"]),
                         ("claude-x", 2, 1, 1, 1))
        self.assertEqual((s["candidates"], s["dropped"], s["accepted"], s["facts_in_garden"], s["screened"]["minor"]),
                         (3, 1, 2, 2, 1))
        self.assertEqual((s["turns"], s["tokens_in"], s["tokens_out"], s["stops"]), (2, 220, 40, {"end": 2}))

    def test_answers_of_two_models_are_refused(self):
        for models in (("claude-x", "claude-y"), ("claude-x", None)):
            with tempfile.TemporaryDirectory() as tmp:
                write_night(tmp, models)
                with self.assertRaises(SystemExit):
                    night.score(tmp)


class Records(unittest.TestCase):
    ARGS = ["--run-id", "r", "--run-at", "2026-12-24T00:00:00Z", "--run-source", "test",
            "--subject-commit", "a" * 40, "--producer-commit", "b" * 40]

    def write(self, tmp, rows):
        nights, out = Path(tmp) / "nights.json", Path(tmp) / "records.jsonl"
        nights.write_text(json.dumps(rows))
        with contextlib.redirect_stdout(io.StringIO()):
            writer.main(["--nights", str(nights), "--out", str(out), *self.ARGS])
        return [json.loads(x) for x in out.read_text().splitlines()]

    def night(self, **extra):
        return {"model": "claude-x", "route": "small", "sessions": 418, "exit": 0, "units_left": 0,
                "units_failed": 0, "candidates": 100, "dropped": 1, "accepted": 90, "tokens_in": 1000,
                "tokens_out": 500, **extra}

    def test_the_records_are_valid_and_map_to_the_sub_eval(self):
        registry, regs = records.load_registry(), registries.load()
        with tempfile.TemporaryDirectory() as tmp:
            rows = self.write(tmp, [self.night(), self.night(units_left=2)])
        for r in rows:
            self.assertEqual(records.validate(r, registry), [])
            self.assertEqual(registries.subeval_of(r, regs), "gardener-schema.parse")
            v1 = {k: v for k, v in r.items() if k not in ("eval", "subeval", "n_total", "epochs", "scorer")}
            self.assertEqual(registries.subeval_of({**v1, "version": 1}, regs), "gardener-schema.parse")
        self.assertEqual((rows[0]["value"], rows[0]["epochs"], rows[0]["status"], rows[0]["models"]),
                         (round(2 / 836, 6), 2, "measured", {"night": "claude-x"}))

    def test_nights_of_two_models_are_refused_and_a_part_is_partial(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit):
                self.write(tmp, [self.night(), self.night(model="claude-y")])
            rows = self.write(tmp, [self.night(sessions=70)])
        self.assertEqual({r["status"] for r in rows}, {"partial"})


if __name__ == "__main__":
    unittest.main()
