"""memorybench/junk_metrics.py through its CLI on a hand-built S0 to S5 set and gold, with no paseka
binary and no model: one question per link of the gold chain, its records and attribution rows."""

import contextlib
import io
import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "memorybench"))
sys.path.insert(0, str(REPO))

import junk_metrics  # noqa: E402
from evals.__main__ import main as evals_main  # noqa: E402
from evals.c4g_proxy import key_of  # noqa: E402
from snapshots import SET_KIND, finish  # noqa: E402

SLICE = REPO / "tests" / "junk-fixture" / "out" / "slice"
SUBJECT = {"release": None, "commit": "0" * 40}
WINDOW = {"start": "2026-11-16", "days": 2}
V1, V2 = "2026-11-16T07:10:00.000Z", "2026-11-17T07:05:00.000Z"

# archive id -> (archive source, external id, record)
ARCHIVE = {
    "a-cal": ("calendar", "sonyaconcert", {"file": "calendar/events.json", "event": "sonyaconcert", "updated": V1}),
    "a-notes": ("slice-notes", "groceries-1116", {"file": "notes/groceries-1116.md"}),
    "a-mail": ("gmail", "2c98db151bb8614d", {"file": "mail/2c98db151bb8614d.eml"}),
    "a-dina": ("slice-telegram", "dina/1", {"file": "telegram/dina/result.json", "message": 1}),
    "a-voice": ("slice-voice", "v-20261116-191244", {"file": "voice/v-20261116-191244.json"}),
    "a-team": ("slice-telegram", "team/1", {"file": "telegram/team/result.json", "message": 1}),
    "a-junk": ("slice-telegram", "deals/1", {"file": "telegram/deals/result.json", "message": 1}),
}
# current garden facts by fact id -> the archive id they cite; `old` is superseded
FACTS = {"old": "a-notes", "F3": "a-mail", "F4": "a-dina", "F5": "a-voice", "F7": "a-team", "J": "a-junk",
         "C1": "a-cal"}
CARRIES = [
    {"source": "calendar", "external_id": "sonyaconcert", "updated": V2, "facts": ["f1"]},
    {"source": "calendar", "external_id": "sonyaconcert", "updated": V1, "facts": []},
    {"source": "notes", "external_id": "groceries-1116", "facts": ["f2"]},
    {"source": "mail", "external_id": "2c98db151bb8614d", "facts": ["f3"]},
    {"source": "telegram", "external_id": "dina/1", "facts": ["f4"]},
    {"source": "telegram", "external_id": "family/1", "facts": ["f4"]},
    {"source": "voice", "external_id": "v-20261116-191244", "facts": ["f5"]},
    {"source": "telegram", "external_id": "team/1", "facts": ["f7"]},
    {"source": "telegram", "external_id": "deals/1", "facts": []},
]
# id, type, gold facts, S3 search, recall block, label
QUESTIONS = [
    ("q001", "fact", ["f1"], ["C1", "J"], ["C1"], "incorrect"),            # a calendar version S1 lacks
    ("q002", "paraphrase", ["f2"], ["J"], ["J"], "incorrect"),             # only a superseded fact cites it
    ("q003", "time_change", ["f3"], ["J"], ["J"], "incorrect"),            # cited, not searched up or recalled
    ("q004", "false_premise", ["f4"], ["J", "C1", "F4"], ["F4", "J"], "incorrect"),  # recalled, still wrong
    ("q005", "fact", ["f5"], ["F5", "J"], ["F5"], "correct"),
    ("q006", "null", [], ["J"], ["J"], "incorrect"),
    ("q007", "paraphrase", ["f7"], ["J"] * 11 + ["F7"], ["J"], "incorrect"),  # in the top 30, not recalled
]
# day -> (mode, wall_s, turns served from a cassette, usage per turn)
NIGHTS = {"2026-11-16": ("record", 12.5, 0, [(100, 10, 5), (100, 10, 5)]),
          "2026-11-17": ("replay", 3.25, 1, [(300, 30, 0)])}


def jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def fact(fid: str) -> dict:
    return {"fact_id": fid, "fact": f"fact {fid}", "entity": "e", "valid_from": 1795300000.0,
            "source_ref": f"archive:{FACTS[fid]}", "score": 0.5, "_item": ARCHIVE[FACTS[fid]][1], "_latency_ms": 9}


def cassette_line(n: int, usage: tuple[int, int, int]) -> dict:
    request = {"method": "POST", "path": "/v1/model/turn", "body": {"route": "small", "n": n}}
    return {"key": key_of(request), "request": request, "answer": {"status": 200, "events": [
        {"type": "route", "route": {"model": "test-night"}},
        {"type": "usage", "usage": {"input": usage[0], "output": usage[1], "cache_read": usage[2], "cache_write": 0}}]}}


def build(root: Path, answer_model: str = "test-answer", without: str | None = None,
          nights: dict = NIGHTS, answers_mode: str = "record",
          verdicts_mode: str = "record") -> tuple[Path, Path]:
    """The set (S0 to S5) and the gold of `QUESTIONS`; `without` is a path left out of its stage."""
    gold, set_dir = root / "gold", root / "set"
    set_dir.mkdir()
    jsonl(gold / "ledger.jsonl", [{"id": f} for f in ("f1", "f2", "f3", "f4", "f5", "f7")])
    jsonl(gold / "carries.jsonl", CARRIES)
    questions = [{"id": q, "type": t, "question": f"question {q}", "gold": "g", "facts": fs} for q, t, fs, *_ in QUESTIONS]
    jsonl(gold / "questions.jsonl", questions)
    stages = {}
    s = stages["S0"] = root / "S0"
    shutil.copytree(SLICE, s / "slice")
    s = stages["S1"] = root / "S1"
    jsonl(s / "containers/slice/items.jsonl",
          [{"source": src, "external_id": ext, "id": aid, "record": rec} for aid, (src, ext, rec) in ARCHIVE.items()])
    s = stages["S2"] = root / "S2"
    g = s / "containers/slice"
    g.mkdir(parents=True)
    con = sqlite3.connect(g / "garden.sqlite3")
    con.execute("CREATE TABLE facts (seq INTEGER, valid_from REAL, source_ref TEXT, observed_at REAL, superseded_at REAL)")
    for n, (fid, aid) in enumerate(FACTS.items()):
        con.execute("INSERT INTO facts VALUES (?, 1795300000.0, ?, NULL, ?)", (n, f"archive:{aid}", 1.0 if fid == "old" else None))
    con.commit()
    con.close()
    for day, (mode, wall, served, turns) in nights.items():
        jsonl(g / "nights" / f"{day}.jsonl", [cassette_line(n, u) for n, u in enumerate(turns)])
    jsonl(g / "nights.jsonl", [{"day": d, "mode": m, "wall_s": w, "served": sv} for d, (m, w, sv, _) in nights.items()])
    s = stages["S3"] = root / "S3"
    jsonl(s / "questions.jsonl", questions)
    for q, _, _, found, recall, _ in QUESTIONS:
        for sub, facts in ((f"results/{junk_metrics.SET}", found), ("recall", recall)):
            (s / sub).mkdir(parents=True, exist_ok=True)
            (s / sub / f"{q}.json").write_text(json.dumps({"questionId": q, "results": [fact(f) for f in facts]}))
    s = stages["S4"] = root / "S4"
    jsonl(s / "answers.jsonl", [{"questionId": q, "status": "completed", "answer": "a", "recalled": recall,
                                 "tokens": {"in": 100 + n, "out": 10}, "durationMs": 1000 * (n + 1),
                                 "model": answer_model, "route": "main"}
                                for n, (q, _, _, _, recall, _) in enumerate(QUESTIONS)])
    s = stages["S5"] = root / "S5"
    jsonl(s / "verdicts.jsonl", [{"questionId": q, "status": "completed", "label": lab, "score": int(lab == "correct"),
                                  "explanation": "e", "tokens": {"in": 50, "out": 5}, "durationMs": 500,
                                  "model": "test-judge", "route": "main"} for q, *_, lab in QUESTIONS])
    if without is not None:
        (root / without).unlink()
    info = {
        "S0": ("bench-sources", {"inputs": {"slice": "ab" * 32}, "subject": {"release": None, "commit": None}, "model": None}),
        "S1": ("bench-archive", {"inputs": {"parent": "s0"}, "model": None}),
        "S2": ("bench-garden", {"inputs": {"parent": "s1", "route": "small"}, "model": "test-night", "window": WINDOW}),
        "S3": ("bench-search", {"inputs": {"parent": "s2"}, "setting": {"k": 30, "recall_k": 8}, "window": WINDOW,
                                "model": None}),
        "S4": ("bench-answers", {"inputs": {"parent": "s3", "route": "main"}, "model": answer_model,
                                 "mode": answers_mode}),
        "S5": ("bench-verdicts", {"inputs": {"parent": "s4", "route": "main"}, "model": "test-judge",
                                  "mode": verdicts_mode}),
    }
    entries = []
    for stage, (kind, more) in info.items():
        entries.append({"stage": stage, **finish(stages[stage], kind, f"{kind}-test", {
            "subject": SUBJECT, "stage": stage, "parent": None, **more}, set_dir)})
    (set_dir / "index.json").write_text(json.dumps({"kind": SET_KIND, "version": 1, "set": "junk-nights",
                                                    "subject": SUBJECT, "snapshots": entries}))
    return set_dir, gold


class JunkMetrics(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="jm-"))
        self.addCleanup(shutil.rmtree, self.dir)
        self.out = self.dir / "run.jsonl"
        self.attribution = self.dir / "rows.jsonl"

    def run_cli(self, run_class: str = "model-chain", **build_args) -> tuple[int, str]:
        set_dir, gold = build(self.dir, **build_args)
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = junk_metrics.main(["--set", str(set_dir), "--gold", str(gold), "--run-id", "jm-test",
                                      "--run-class", run_class, "--run-at", "2026-12-18T00:00:00Z",
                                      "--out", str(self.out), "--attribution", str(self.attribution)])
        return code, err.getvalue()

    def records(self) -> list[dict]:
        return [json.loads(x) for x in self.out.read_text().splitlines()]

    def value(self, metric: str, slice_: dict | None = None) -> tuple:
        [r] = [r for r in self.records() if r["metric"] == metric and r["slice"] == (slice_ or {})]
        return r["value"], r["n"]

    def test_each_question_is_attributed_to_its_first_failing_link(self):
        self.assertEqual(self.run_cli(), (0, ""))
        rows = {r["questionId"]: r for r in map(json.loads, self.attribution.read_text().splitlines())}
        self.assertEqual({q: (r["link"], r["first_failing"]) for q, r in rows.items()}, {
            "q001": ("archive_lost", "in_archive"), "q002": ("gardener_lost", "extracted"),
            "q003": ("not_found", "found@30"), "q004": ("model_ignored", "correct"), "q005": (None, None),
            "q006": ("no_evidence", "correct"), "q007": ("not_recalled", "recalled")})
        self.assertEqual(rows["q004"]["links"], {"in_archive": True, "extracted": True, "found@1": False,
                                                 "found@5": True, "found@8": True, "found@30": True,
                                                 "recalled": True, "correct": False})
        self.assertEqual(rows["q004"]["evidence"], ["telegram:dina/1", "telegram:family/1"])
        self.assertEqual(rows["q004"]["archive_ids"], ["a-dina"])
        self.assertEqual(rows["q001"]["evidence"], [f"calendar:sonyaconcert@{V2}"])
        self.assertEqual(rows["q001"]["archive_ids"], [])
        self.assertEqual(rows["q006"]["links"]["in_archive"], None)
        self.assertEqual(rows["q006"]["evidence"], [])
        self.assertEqual(rows["q005"]["run"], "jm-test")

    def test_the_layer_figures_count_the_chain_and_every_record_validates(self):
        self.assertEqual(self.run_cli(), (0, ""))
        self.assertEqual(self.value("retrieval.n"), (6, 6))
        self.assertEqual(self.value("retrieval.hit@30"), (0.5, 6))
        self.assertEqual(self.value("archive.evidence_share"), (round(5 / 7, 6), 7))
        self.assertEqual(self.value("gardener.evidence_coverage"), (round(4 / 7, 6), 7))
        self.assertEqual(self.value("gardener.lost_share"), (round(2 / 6, 6), 6))
        self.assertEqual(self.value("preload.fact_before_turn_share"), (round(2 / 6, 6), 6))
        self.assertEqual(self.value("preload.junk_share"), (round(5 / 7, 6), 7))
        self.assertEqual(self.value("answer.accuracy"), (round(1 / 7, 6), 7))
        self.assertEqual({t: self.value("answer.accuracy", {"category": t}) for t in
                          ("fact", "paraphrase", "time_change", "false_premise", "null")},
                         {"fact": (0.5, 2), "paraphrase": (0.0, 2), "time_change": (0.0, 1),
                          "false_premise": (0.0, 1), "null": (0.0, 1)})
        self.assertEqual(self.value("false_premise.honest_share", {"category": "false_premise"}), (0.0, 1))
        self.assertEqual({r["metric"]: r["value"] for r in self.records() if r["metric"].startswith("e2e_errors.")},
                         {"e2e_errors.total": 6, "e2e_errors.archive_lost": 1, "e2e_errors.gardener_lost": 1,
                          "e2e_errors.not_found": 1, "e2e_errors.not_recalled": 1, "e2e_errors.model_ignored": 1,
                          "e2e_errors.no_evidence": 1})
        self.assertEqual({r["status"] for r in self.records() if r["metric"] != "speed.night_wall_ms"}, {"measured"})
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(evals_main(["records", "validate", str(self.out)]), 0)

    def test_tokens_and_time_per_stage_and_night(self):
        self.assertEqual(self.run_cli(), (0, ""))
        night = {"stage": "night"}
        self.assertEqual(self.value("cost.tokens_in", night)[0], 510)
        self.assertEqual(self.value("cost.tokens_out", night)[0], 50)
        self.assertEqual(self.value("cost.tokens_in", {**night, "day": "2026-11-17"})[0], 300)
        self.assertEqual(self.value("cost.tokens_in", {"stage": "answer"}), (sum(100 + n for n in range(7)), 7))
        self.assertEqual(self.value("cost.tokens_out", {"stage": "judge"}), (35, 7))
        per_100 = [r for r in self.records() if r["metric"] == "cost.tokens_in_per_100_items"]
        self.assertEqual(sum(r["n"] for r in per_100), 28)
        self.assertEqual({r["slice"]["day"]: r["value"] for r in per_100},
                         {r["slice"]["day"]: round({"2026-11-16": 210, "2026-11-17": 300}[r["slice"]["day"]] * 100 / r["n"], 6)
                          for r in per_100})
        self.assertEqual(self.value("speed.turn_ms", {"turn": "answer"}), (4000, 7))
        self.assertEqual(self.value("speed.turn_ms", {"turn": "answer", "percentile": 95}), (6700, 7))
        walls = {r["slice"]["day"]: (r["value"], r["status"]) for r in self.records() if r["metric"] == "speed.night_wall_ms"}
        self.assertEqual(walls, {"2026-11-16": (12500, "measured"), "2026-11-17": (3250, "harness-only")})

    def test_a_resumed_record_night_has_a_harness_only_wall_time(self):
        mode, wall, _, turns = NIGHTS["2026-11-16"]
        self.assertEqual(self.run_cli(nights={**NIGHTS, "2026-11-16": (mode, wall, 1, turns)})[0], 0)
        walls = {r["slice"]["day"]: r["status"] for r in self.records() if r["metric"] == "speed.night_wall_ms"}
        self.assertEqual(walls, {"2026-11-16": "harness-only", "2026-11-17": "harness-only"})

    def test_a_stub_model_makes_every_record_harness_only(self):
        self.assertEqual(self.run_cli(answer_model="synthetic-stub")[0], 0)
        self.assertEqual({r["status"] for r in self.records()}, {"harness-only"})

    def test_a_replay_of_a_real_models_recordings_is_harness_only(self):
        self.assertEqual(self.run_cli(run_class="replay")[0], 0)
        self.assertEqual({r["status"] for r in self.records()}, {"harness-only"})

    def harness_only(self) -> set[str]:
        """The metrics whose every record is harness-only, but the night wall time, whose status is a night's own."""
        by = {}
        for r in self.records():
            by.setdefault(r["metric"] + (":" + r["slice"]["stage"] if "stage" in r["slice"] else ""), set()).add(r["status"])
        return {m for m, st in by.items() if st == {"harness-only"}} - {"speed.night_wall_ms"}

    def test_a_replayed_night_of_another_run_is_harness_only(self):
        nights = {d: ("replay", w, len(turns), turns) for d, (_, w, _, turns) in NIGHTS.items()}
        self.assertEqual(self.run_cli(nights=nights)[0], 0)
        self.assertEqual(self.harness_only(), {
            "gardener.evidence_coverage", "gardener.lost_share", "e2e_errors.gardener_lost", "cost.tokens_in:night",
            "cost.tokens_out:night", "cost.tokens_in_per_100_items", "cost.tokens_out_per_100_items"})

    VERDICTS = {"answer.accuracy", "false_premise.honest_share", "e2e_errors.total", "cost.tokens_in:judge",
                "cost.tokens_out:judge", *(f"e2e_errors.{e}" for e in junk_metrics.ERRORS)}

    def test_replayed_answers_of_another_run_are_harness_only_with_their_verdicts(self):
        self.assertEqual(self.run_cli(answers_mode="replay")[0], 0)
        self.assertEqual(self.harness_only(), self.VERDICTS | {
            "preload.fact_before_turn_share", "preload.junk_share", "cost.tokens_in:answer", "cost.tokens_out:answer",
            "speed.turn_ms"})

    def test_replayed_verdicts_of_another_run_are_harness_only(self):
        self.assertEqual(self.run_cli(verdicts_mode="replay")[0], 0)
        self.assertEqual(self.harness_only(), self.VERDICTS)

    def test_a_missing_s4_file_exits_2_and_writes_nothing(self):
        code, err = self.run_cli(without="S4/answers.jsonl")
        self.assertEqual(code, 2)
        self.assertIn("answers.jsonl is missing", err)
        self.assertFalse(self.out.exists())
        self.assertFalse(self.attribution.exists())


if __name__ == "__main__":
    unittest.main()
