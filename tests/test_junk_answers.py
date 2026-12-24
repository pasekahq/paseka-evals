"""memorybench/junk_answers.py answers without paseka: S4 and S5 of a fake S3 set recorded against
the junk stub gateway through the pre-turn guard, replayed with no gateway, resumed after a stop,
and stopped at a cap or a reply that is not a verdict."""

import contextlib
import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "memorybench"))
sys.path.insert(0, str(REPO / "tests"))

import junk_answers  # noqa: E402
import junk_nights_stub  # noqa: E402
from snapshots import SET_KIND, finish  # noqa: E402

QUESTIONS = [json.loads(x) for x in (junk_nights_stub.FIXTURE / "out" / "questions.jsonl").read_text("utf-8").splitlines()][:3]
BENCH = json.loads(junk_nights_stub.BENCH.read_text("utf-8"))
DOCKSIDE_AT, CONCERT_AT = 1795528800.0, 1795885200.5  # 2026-11-24T14:00:00Z, 2026-11-28T17:00:00.5Z


def fact(text: str, fact_id: str | None, **more) -> dict:
    f = {"fact": text, "valid_from": DOCKSIDE_AT, "source_ref": "archive:3", "entity": "Dockside v2", "score": 0.5,
         "_item": "team/4", **more}
    return f if fact_id is None else {**f, "fact_id": fact_id}


# Per question its recall search: one over the line cap with a long and a repeated fact, one over the
# character budget, one empty.
RECALL = [[fact("x" * 301, "long"), fact("Dockside v2 kickoff  call\nwith James", "dockside-v2#1"),
           fact("Dockside v2 kickoff call with James", "dup"),
           fact("Sonya's concert", None, valid_from=CONCERT_AT, unprocessed=True, disputed=True),
           *(fact(f"short fact {n}", f"s{n}") for n in range(1, 9))],
          [*(fact(f"p{n} " + "y" * 287, f"p{n}") for n in range(1, 7)), fact("tiny", "t")],
          []]


def fake_set(root: Path, recall: list = RECALL) -> Path:
    """A set whose last snapshot is an S3 of `QUESTIONS`, each found and recalled with its `recall`."""
    set_dir, stage = root / "set", root / "S3"
    set_dir.mkdir()
    (stage / "results" / junk_answers.SET).mkdir(parents=True)
    (stage / "recall").mkdir()
    (stage / "questions.jsonl").write_text("".join(json.dumps(q, ensure_ascii=False) + "\n" for q in QUESTIONS))
    for q, found in zip(QUESTIONS, recall):
        for path in (stage / "results" / junk_answers.SET / f"{q['id']}.json", stage / "recall" / f"{q['id']}.json"):
            path.write_text(json.dumps({"questionId": q["id"], "question": q["question"], "results": found},
                                       ensure_ascii=False))
    subject = {"release": None, "commit": "0" * 40}
    info = {"identity": "paseka-00000000", "subject": subject, "stage": "S3", "parent": "bench-garden-x",
            "inputs": {"parent": "bench-garden-x"}, "window": {"start": "2026-11-16", "days": 2}}
    entry = finish(stage, "bench-search", "bench-search-fake", info, set_dir)
    (set_dir / "index.json").write_text(json.dumps({"kind": SET_KIND, "version": 1, "set": junk_answers.SET,
                                                    "subject": subject, "identity": "paseka-00000000",
                                                    "snapshots": [{"stage": "S3", **entry}]}))
    return set_dir


def stages(set_dir: Path) -> list[str]:
    return [s["stage"] for s in json.loads((set_dir / "index.json").read_text())["snapshots"]]


def member(set_dir: Path, stage: str, path: str):
    """A file of a snapshot of the set, as JSON or JSON Lines."""
    s = next(s for s in json.loads((set_dir / "index.json").read_text())["snapshots"] if s["stage"] == stage)
    with tarfile.open(set_dir / s["asset"]) as tar:
        text = tar.extractfile(path).read().decode()
    return json.loads(text) if path.endswith(".json") else [json.loads(x) for x in text.splitlines()]


class Answers(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="ja-", dir=os.environ.get("XDG_RUNTIME_DIR") or "/tmp"))
        self.addCleanup(shutil.rmtree, self.dir)
        self.cassettes = self.dir / "cassettes"
        self.tally = self.dir / "tally.jsonl"
        self.n = 0

    def fresh_set(self, recall: list = RECALL) -> Path:
        self.n += 1
        root = self.dir / f"s{self.n}"
        root.mkdir()
        return fake_set(root, recall)

    def run_cli(self, set_dir: Path, *mode: str) -> tuple[int, str]:
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = junk_answers.main(["answers", "--set", str(set_dir), "--cassettes", str(self.cassettes),
                                      "--answer-route", "main", "--judge-route", "main", *mode])
        return code, err.getvalue()

    def record(self, set_dir: Path, bench: dict = BENCH, max_in: int = 10**6) -> tuple[int, str]:
        self.n += 1
        sock = str(self.dir / f"stub{self.n}.sock")
        stub = junk_nights_stub.JunkNightStub(sock, {"facts": [], "judge": []}, bench)
        try:
            return self.run_cli(set_dir, "--record", "--gateway", sock, "--tally",
                                str(self.tally), "--run-id", "run", "--max-tokens-in", str(max_in),
                                "--max-tokens-out", str(10**6))
        finally:
            stub.__exit__()

    def tallied(self) -> list[tuple[int, str]]:
        return [(x["attempt"], x["request_id"]) for x in map(json.loads, self.tally.read_text().splitlines())]

    def test_a_record_is_replayed_from_its_cassettes_alone(self):
        recorded = self.fresh_set()
        self.assertEqual(self.record(recorded)[0], 0)
        replayed = self.fresh_set()
        code, err = self.run_cli(replayed, "--replay")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(stages(replayed), ["S3", "S4", "S5"])
        for stage, path in (("S4", "answers.jsonl"), ("S5", "verdicts.jsonl")):
            self.assertEqual(member(replayed, stage, path), member(recorded, stage, path))
            self.assertEqual(member(replayed, stage, "snapshot.json")["mode"], "replay")
        self.assertEqual([(r["questionId"], r["answer"]) for r in member(replayed, "S4", "answers.jsonl")],
                         [(q["id"], BENCH[q["id"]]["answer"]) for q in QUESTIONS])
        self.assertEqual([(r["label"], r["score"]) for r in member(replayed, "S5", "verdicts.jsonl")],
                         [(BENCH[q["id"]]["label"], int(BENCH[q["id"]]["label"] == "correct")) for q in QUESTIONS])

    def test_the_answer_turn_is_the_question_then_the_recall_block_as_the_engine_renders_it_within_its_caps(self):
        set_dir = self.fresh_set()
        self.assertEqual(self.record(set_dir)[0], 0)
        bodies = [member(set_dir, "S4", f"prompts/{q['id']}.answer.json") for q in QUESTIONS]
        texts = [[m["content"][0]["text"] for m in b["messages"]] for b in bodies]
        lines = ["- Dockside v2 kickoff call with James [dockside-v2#1, from 2026-11-24]",
                 "- Sonya's concert [from 2026-11-28] (unprocessed) (disputed)",
                 *(f"- short fact {n} [s{n}, from 2026-11-24]" for n in range(1, 7))]
        block = junk_answers.MEMORY_CONTEXT_OPEN + junk_answers.RECALL_HEADER + "".join("\n" + x for x in lines) \
            + junk_answers.MEMORY_CONTEXT_CLOSE
        self.assertEqual(texts[0], [QUESTIONS[0]["question"], block])
        self.assertEqual(texts[1][1].count("\n- "), 5)
        self.assertEqual(texts[2], [QUESTIONS[2]["question"]])
        self.assertEqual((bodies[0]["request_id"], bodies[0]["route"]), (f"answer-{QUESTIONS[0]['id']}", "main"))
        self.assertIn("2026-11-18", bodies[0]["system"])
        self.assertEqual([r["recalled"] for r in member(set_dir, "S4", "answers.jsonl")],
                         [["dockside-v2#1", None, *(f"s{n}" for n in range(1, 7))], [f"p{n}" for n in range(1, 6)], []])
        q = QUESTIONS[0]
        judge = json.loads(member(set_dir, "S5", f"prompts/{q['id']}.judge.json")["messages"][0]["content"][0]["text"])
        self.assertEqual(judge, {"question": q["question"], "type": q["type"], "today": "2026-11-18", "gold": q["gold"],
                                 "answer": BENCH[q["id"]]["answer"]})

    def test_an_answer_turn_is_served_whatever_the_version_of_a_revised_fact_id_in_its_recall(self):
        def recall(text="Lev goes to kindergarten", fact_id="f42~1797620808", at=DOCKSIDE_AT):
            return [[fact(text, fact_id, valid_from=at)], *RECALL[1:]]
        self.assertEqual(self.record(self.fresh_set(recall()))[0], 0)
        self.assertEqual(self.run_cli(self.fresh_set(recall(fact_id="f42~1797699999")), "--replay"), (0, ""))
        for changed in (recall(text="Lev goes to school"), recall(fact_id="f43~1797620808"), recall(at=CONCERT_AT)):
            code, err = self.run_cli(self.fresh_set(changed), "--replay")
            self.assertEqual(code, 3)
            self.assertIn(f"1 turn(s) not in the cassettes: answer-{QUESTIONS[0]['id']}", err)

    def test_a_replay_that_misses_a_turn_exits_3_names_it_and_writes_no_snapshot(self):
        self.assertEqual(self.record(self.fresh_set())[0], 0)
        lines = (self.cassettes / "verdicts.jsonl").read_text().splitlines()
        (self.cassettes / "verdicts.jsonl").write_text("".join(x + "\n" for x in lines[:1] + lines[2:]))
        set_dir = self.fresh_set()
        code, err = self.run_cli(set_dir, "--replay")
        self.assertEqual(code, 3)
        self.assertIn(f"1 turn(s) not in the cassettes: judge-{QUESTIONS[1]['id']}", err)
        self.assertEqual(stages(set_dir), ["S3"])

    def test_a_cap_stop_exits_4_keeps_the_accepted_turn_and_writes_no_snapshot(self):
        # the night's line of the same run id leaves one input token under the cap
        self.tally.write_text(json.dumps({"run_id": "run", "attempt": 1, "request_id": "night-extract-2026-11-16-1",
                                          "model": "stub", "tokens_in": 999, "tokens_out": 10}) + "\n")
        set_dir = self.fresh_set()
        code, err = self.record(set_dir, max_in=1000)
        self.assertEqual(code, 4)
        self.assertIn("exceed a cap", err)
        self.assertEqual(stages(set_dir), ["S3"])
        self.assertEqual(self.tallied(), [(1, "night-extract-2026-11-16-1"), (2, f"bench-answer-{QUESTIONS[0]['id']}-1")])
        self.assertEqual([json.loads(x)["request_id"] for x in (self.cassettes / "answers.jsonl").read_text().splitlines()],
                         [f"answer-{QUESTIONS[0]['id']}"])

    def test_a_record_after_a_stop_replays_the_accepted_turns_and_asks_only_the_others(self):
        self.tally.write_text(json.dumps({"run_id": "run", "attempt": 1, "request_id": "night-extract-2026-11-16-1",
                                          "model": "stub", "tokens_in": 999, "tokens_out": 10}) + "\n")
        self.assertEqual(self.record(self.fresh_set(), max_in=1000)[0], 4)
        set_dir = self.fresh_set()
        self.assertEqual(self.record(set_dir)[0], 0)
        ids = [q["id"] for q in QUESTIONS]
        self.assertEqual([r for a, r in self.tallied() if a == 3],
                         [f"bench-answer-{i}-{n}" for n, i in enumerate(ids[1:], 1)]
                         + [f"bench-verdict-{i}-{n}" for n, i in enumerate(ids, len(ids))])
        s4 = member(set_dir, "S4", "snapshot.json")
        self.assertEqual((s4["mode"], s4["turns"]), ("record", {"replayed": 1, "recorded": 2}))
        self.assertEqual([r["questionId"] for r in member(set_dir, "S4", "answers.jsonl")], ids)

    def test_a_verdict_is_read_from_a_reply_that_reasons_around_it(self):
        verdict = {"label": "correct", "explanation": "The set {Mon, Tue} matches."}
        said = json.dumps(verdict)
        for text in (said, f"```json\n{said}\n```", f"It matches {{the gold}}.\n\nSo it is correct.\n\n{said}",
                     f"{said}\n\nThe date is right.", f"First:\n```json\n{said}\n```\nAgain: {said}"):
            with self.subTest(text=text):
                self.assertEqual(junk_answers.verdict_of(text, "judge-q"), verdict)
        other = json.dumps({"label": "incorrect", "explanation": "No."})
        for text in ("It is correct.", f"{said}\n\nWait, it is wrong.\n\n{other}", 'So {"label": "partly", "explanation": ""}',
                     'So {"verdict": {"label": "correct", "explanation": ""}}'):
            with self.subTest(text=text), self.assertRaises(junk_answers.ModelError):
                junk_answers.verdict_of(text, "judge-q")

    def test_a_refused_reply_is_asked_again_at_most_three_times(self):
        qid = QUESTIONS[1]["id"]
        accept, refused = junk_answers.verdict_of, []

        def refusing(times):
            def verdict_of(text, request_id):
                if request_id == f"judge-{qid}" and len(refused) < times:
                    refused.append(request_id)
                    raise junk_answers.ModelError(f"{request_id}: refused")
                return accept(text, request_id)
            return verdict_of
        for times, exit_code, asks in ((2, 0, 3), (3, 1, 3)):
            with self.subTest(times=times), mock.patch.object(junk_answers, "verdict_of", refusing(times)):
                refused.clear()
                shutil.rmtree(self.cassettes, ignore_errors=True)
                self.tally.unlink(missing_ok=True)
                self.assertEqual(self.record(self.fresh_set())[0], exit_code)
                self.assertEqual(sum(f"-verdict-{qid}-" in r for _, r in self.tallied()), asks)

    def test_a_judge_reply_that_is_not_a_verdict_exits_1(self):
        qid = QUESTIONS[1]["id"]
        bench = {**BENCH, qid: {**BENCH[qid], "label": "partly"}}
        set_dir = self.fresh_set()
        code, err = self.record(set_dir, bench)
        self.assertEqual(code, 1)
        self.assertIn(f"judge-{qid}: the reply is not {{label: correct | incorrect, explanation}}", err)
        self.assertEqual(stages(set_dir), ["S3"])
        self.assertEqual(len((self.cassettes / "verdicts.jsonl").read_text().splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
