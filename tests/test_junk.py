"""memorybench/junk.py over the committed two-day fixture: its cassette replays to the committed
files, a record against the stub gateway writes the same cassette, a resumed record serves only
recorded accepted turns, the files pass the slice parsers, the cost records match the recorded
usage, a changed prompt misses, and the ledger, render and questions checks refuse what breaks
them; the committed week's cassette replays to its files. No network, no model."""

import copy

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "memorybench"))
sys.path.insert(0, str(REPO))

import junk  # noqa: E402
import junk_stub  # noqa: E402
import slice_export  # noqa: E402
import slice_google  # noqa: E402
from evals import records  # noqa: E402

OUT = junk_stub.OUT
WORLD = json.loads((REPO / "synth" / "world.json").read_text("utf-8"))
START = date(2026, 11, 16)
ANSWERS = json.loads((junk_stub.FIXTURE / "answers.json").read_text("utf-8"))


def tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def slice_files(root: Path) -> dict[str, bytes]:
    """The files a replay reproduces: the slice, the ledger, the side file and the questions."""
    return {k: v for k, v in tree(root).items() if k not in ("meta.json", "metrics.jsonl")}


class Fixture(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="junk-test-"))
        self.addCleanup(shutil.rmtree, self.dir)

    def test_replay_of_the_committed_cassette_writes_the_committed_files(self):
        p = junk_stub.run(self.dir / "out", junk_stub.CASSETTE, "--replay")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual((self.dir / "out" / "questions.jsonl").read_bytes(), (OUT / "questions.jsonl").read_bytes())
        self.assertEqual(slice_files(self.dir / "out"), slice_files(OUT))
        meta = json.loads((self.dir / "out" / "meta.json").read_text("utf-8"))
        self.assertEqual(meta["run"]["class"], "replay")
        self.assertEqual(meta["models"], {"plan": "synthetic-stub", "render": "synthetic-stub",
                                          "questions": "synthetic-stub"})
        self.assertEqual(meta["routes"], {"plan": "main", "render": "small", "questions": "main"})

    def test_a_record_against_the_stub_writes_the_committed_cassette_and_files(self):
        cassette = self.dir / "cassette.jsonl"
        p = junk_stub.record(self.dir / "out", cassette)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(cassette.read_bytes(), junk_stub.CASSETTE.read_bytes())
        self.assertEqual(tree(self.dir / "out"), tree(OUT))

    def test_a_changed_prompt_is_a_replay_miss_that_exits_3(self):
        prompts = self.dir / "prompts"
        shutil.copytree(junk.PROMPTS, prompts)
        with open(prompts / "render.md", "a") as f:
            f.write("Write more spam.\n")
        p = junk_stub.run(self.dir / "out", junk_stub.CASSETTE, "--replay", prompts=prompts)
        self.assertEqual(p.returncode, 3)
        self.assertIn("miss", p.stderr)
        self.assertIn("Write more spam.", p.stderr)
        self.assertFalse((self.dir / "out").exists())


def turn_tokens() -> list[tuple[str, int, int]]:
    """Per turn of the fixture's cassette, in order: its request id, input and output tokens."""
    out = []
    for line in junk_stub.CASSETTE.read_text("utf-8").splitlines():
        entry = json.loads(line)
        (u,) = [e["usage"] for e in entry["answer"]["events"] if e["type"] == "usage"]
        user = json.loads(entry["request"]["body"]["messages"][0]["content"][0]["text"])
        rid = "junk-questions" if "ledger" in user else f"junk-render-{user['day']}" if "day" in user else "junk-plan"
        out.append((rid, u["input"] + u["cache_read"] + u["cache_write"], u["output"]))
    return out


class Caps(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="junk-test-"))
        self.addCleanup(shutil.rmtree, self.dir)
        self.turns = turn_tokens()

    def test_a_record_over_a_cap_exits_4_after_the_turn_that_crosses_it_and_writes_nothing(self):
        (plan, plan_in, _), (render, render_in, _) = self.turns[:2]
        tally = self.dir / "tally.jsonl"
        p = junk_stub.record(self.dir / "out", self.dir / "cassette.jsonl", tally, plan_in + render_in - 1)
        self.assertEqual(p.returncode, 4, p.stderr)
        self.assertFalse((self.dir / "out").exists())
        self.assertIn("exceed a cap", p.stderr)
        self.assertEqual(json.loads(tally.read_text("utf-8").splitlines()[-1])["request_id"], render)
        self.assertIn(f"attempt 1 seed 7 {plan} synthetic-stub: in {plan_in}", p.stderr)

    def test_a_record_whose_output_left_is_short_of_the_turns_to_ask_exits_4_before_asking(self):
        unmeasured = 4 * junk.MAX_TOKENS
        asked = []
        p = junk_stub.record(self.dir / "out-0", self.dir / "cassette-0.jsonl", self.dir / "tally-0.jsonl",
                             max_out=unmeasured - 1, asked=asked)
        self.assertEqual(p.returncode, 4, p.stderr)
        self.assertIn(f"{unmeasured - 1} output tokens left under the cap, the 4 turns still to ask need {unmeasured}",
                      p.stderr)
        self.assertEqual(asked, [])
        self.assertFalse((self.dir / "tally-0.jsonl").exists())
        self.assertFalse((self.dir / "out-0").exists())

        measured = [("junk-plan", 300), ("junk-render-2026-11-16", 1000), ("junk-render-2026-11-17", 400),
                    ("junk-questions", 300)]
        spent = sum(out for _, out in measured)
        need = 300 + 2 * 1000 + 300
        for max_out, code in ((spent + need - 1, 4), (spent + need, 0)):
            with self.subTest(max_out=max_out):
                tally = self.dir / f"tally-{max_out}.jsonl"
                tally.write_text("".join(json.dumps({"run_id": "junk-fixture", "attempt": 1, "seed": 7,
                                                     "request_id": rid, "model": "synthetic-stub", "tokens_in": 1,
                                                     "tokens_out": out}) + "\n" for rid, out in measured), "utf-8")
                p = junk_stub.record(self.dir / f"out-{max_out}", self.dir / f"cassette-{max_out}.jsonl", tally,
                                     max_out=max_out)
                self.assertEqual(p.returncode, code, p.stderr)

    def test_the_totals_of_a_run_id_carry_over_its_reruns(self):
        total_in = sum(t[1] for t in self.turns)
        cap = total_in + self.turns[0][1] + self.turns[1][1]
        tally = self.dir / "tally.jsonl"
        first = junk_stub.record(self.dir / "out-1", self.dir / "cassette-1.jsonl", tally, cap)
        self.assertEqual(first.returncode, 0, first.stderr)
        for rid, tokens_in, tokens_out in self.turns:
            self.assertIn(f"{rid} synthetic-stub: in {tokens_in} out {tokens_out}", first.stderr)
        self.assertIn(f"run junk-fixture: in {total_in}/{cap}", first.stderr)

        second = junk_stub.record(self.dir / "out-2", self.dir / "cassette-2.jsonl", tally, cap)
        self.assertEqual(second.returncode, 4, second.stderr)
        self.assertFalse((self.dir / "out-2").exists())
        lines = [json.loads(x) for x in tally.read_text("utf-8").splitlines()]
        self.assertEqual([(x["attempt"], x["request_id"]) for x in lines],
                         [(1, t[0]) for t in self.turns] + [(2, t[0]) for t in self.turns[:3]])
        for attempt, (rid, tokens_in, _) in [(1, t) for t in self.turns] + [(2, t) for t in self.turns[:3]]:
            self.assertIn(f"attempt {attempt} seed 7 {rid} synthetic-stub: in {tokens_in}", second.stderr)

        third = junk_stub.record(self.dir / "out-3", self.dir / "cassette-3.jsonl", tally, cap)
        self.assertEqual(third.returncode, 4, third.stderr)
        self.assertIn("already exceed a cap", third.stderr)
        self.assertFalse((self.dir / "cassette-3.jsonl").exists())

    def test_another_run_id_in_the_same_tally_starts_from_zero(self):
        tally = self.dir / "tally.jsonl"
        tally.write_text(json.dumps({"run_id": "other", "attempt": 1, "seed": 1, "request_id": "junk-plan",
                                     "model": "synthetic-stub", "tokens_in": junk_stub.CAP,
                                     "tokens_out": 0}) + "\n", "utf-8")
        p = junk_stub.record(self.dir / "out", self.dir / "cassette.jsonl", tally)
        self.assertEqual(p.returncode, 0, p.stderr)


def lines(path: Path) -> list[str]:
    return path.read_text("utf-8").splitlines()


class Resume(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="junk-test-"))
        self.addCleanup(shutil.rmtree, self.dir)

    def test_a_resume_serves_every_recorded_accepted_turn_without_the_gateway_or_a_tally_line(self):
        tally = self.dir / "tally.jsonl"
        first = junk_stub.record(self.dir / "out-1", self.dir / "cassette-1.jsonl", tally)
        self.assertEqual(first.returncode, 0, first.stderr)
        tallied = lines(tally)
        asked = []
        second = junk_stub.record(self.dir / "out-2", self.dir / "cassette-2.jsonl", tally,
                                  resume=self.dir / "cassette-1.jsonl", asked=asked)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(asked, [])
        self.assertEqual(lines(tally), tallied)
        self.assertEqual((self.dir / "cassette-2.jsonl").read_bytes(), junk_stub.CASSETTE.read_bytes())
        self.assertEqual(tree(self.dir / "out-2"), tree(OUT))

    def test_a_request_that_differs_from_the_recorded_one_goes_to_the_gateway_and_the_tally(self):
        prompts = self.dir / "prompts"
        shutil.copytree(junk.PROMPTS, prompts)
        with open(prompts / "render.md", "a") as f:
            f.write("Write more spam.\n")
        tally, asked = self.dir / "tally.jsonl", []
        p = junk_stub.record(self.dir / "out", self.dir / "cassette.jsonl", tally, resume=junk_stub.CASSETTE,
                             prompts=prompts, asked=asked)
        self.assertEqual(p.returncode, 0, p.stderr)
        live = ["junk-render-2026-11-16", "junk-render-2026-11-17"]
        self.assertEqual(asked, live)
        self.assertEqual([json.loads(x)["request_id"] for x in lines(tally)], live)
        served = [lines(junk_stub.CASSETTE)[i] for i in (0, 3)]
        self.assertEqual([lines(self.dir / "cassette.jsonl")[i] for i in (0, 3)], served)

    def test_an_answer_a_check_refused_is_not_served_on_the_next_resume(self):
        bad = copy.deepcopy(ANSWERS)
        bad["render"]["2026-11-17"]["telegram"][0]["from"] = "Борис Бритва"
        tally, asked = self.dir / "tally.jsonl", []
        failed = junk_stub.record(self.dir / "out-1", self.dir / "cassette-1.jsonl", tally, answers=bad, asked=asked)
        self.assertEqual(failed.returncode, 2, failed.stderr)
        self.assertIn("neither in the world nor in names", failed.stderr)
        self.assertEqual(asked, ["junk-plan", "junk-render-2026-11-16", "junk-render-2026-11-17"])
        self.assertEqual(lines(self.dir / "cassette-1.jsonl"), lines(junk_stub.CASSETTE)[:2])

        refused = json.loads(lines(junk_stub.CASSETTE)[2])
        for event in refused["answer"]["events"]:
            if event["type"] == "text_delta":
                event["text"] = json.dumps(bad["render"]["2026-11-17"], ensure_ascii=False)
        resume = self.dir / "resume.jsonl"
        resume.write_text("".join(x + "\n" for x in lines(self.dir / "cassette-1.jsonl"))
                          + json.dumps(refused, ensure_ascii=False) + "\n", "utf-8")
        asked.clear()
        p = junk_stub.record(self.dir / "out-2", self.dir / "cassette-2.jsonl", tally, resume=resume, asked=asked)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(asked, ["junk-render-2026-11-17", "junk-questions"])
        self.assertEqual((self.dir / "cassette-2.jsonl").read_bytes(), junk_stub.CASSETTE.read_bytes())
        self.assertEqual(slice_files(self.dir / "out-2"), slice_files(OUT))


WEEK = REPO / "synth" / "junk" / "junk-week-2026-10-30"


class CommittedWeek(unittest.TestCase):
    def test_a_replay_of_the_committed_cassette_writes_the_committed_slice_byte_for_byte(self):
        meta = json.loads((WEEK / "meta.json").read_text("utf-8"))
        out = Path(tempfile.mkdtemp(prefix="junk-test-")) / "out"
        self.addCleanup(shutil.rmtree, out.parent)
        argv = [sys.executable, "-I", str(junk_stub.JUNK), "--world", str(REPO / "synth" / meta["world"]["file"]),
                "--start", meta["window"]["start"], "--days", str(meta["window"]["days"]),
                "--seed", str(meta["seed"]), "--out", str(out), "--cassette", str(WEEK / "cassette.jsonl"),
                "--replay", "--prices", str(WEEK / "prices.json"), "--run-id", meta["run"]["id"],
                "--run-at", meta["run"]["at"], "--min-noise", str(meta["min_noise"]),
                "--questions-per-type", str(meta["questions_per_type"])]
        argv += [x for stage, route in meta["routes"].items() for x in (f"--{stage}-route", route)]
        p = subprocess.run(argv, capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        committed = {k: v for k, v in tree(WEEK).items() if k.startswith("slice/")
                     or k in ("ledger.jsonl", "carries.jsonl", "questions.jsonl")}
        self.assertEqual({k: v for k, v in tree(out).items() if k in committed or k.startswith("slice/")}, committed)


class SliceParsers(unittest.TestCase):
    def test_every_item_of_the_side_file_is_an_item_of_the_parsers(self):
        root = OUT / "slice"
        carries = [json.loads(x) for x in (OUT / "carries.jsonl").read_text("utf-8").splitlines()]

        def ids(source):
            return sorted(c["external_id"] for c in carries if c["source"] == source)

        for kind in slice_export.KINDS:
            with self.subTest(kind=kind):
                self.assertEqual(sorted(e["id"] for e in slice_export.export(root, kind)["entries"]), ids(kind))
        self.assertEqual(sorted(m["id"] for m in slice_google.messages(root)), ids("mail"))
        versions = sorted((c["external_id"], c["updated"]) for c in carries if c["source"] == "calendar")
        self.assertEqual(sorted((e["id"], e["updated"]) for e in slice_google.changes(root)), versions)

    def test_every_ledger_fact_is_carried_and_a_mistake_is_corrected_later(self):
        ledger = [json.loads(x) for x in (OUT / "ledger.jsonl").read_text("utf-8").splitlines()]
        carries = [json.loads(x) for x in (OUT / "carries.jsonl").read_text("utf-8").splitlines()]
        self.assertEqual({f["id"] for f in ledger}, {fid for c in carries for fid in c["facts"]})
        self.assertEqual([fid for c in carries for fid in c["mistakes"]], ["f004"])
        self.assertEqual([f["supersedes"] for f in ledger if "supersedes" in f], ["f001"])


class CostRecords(unittest.TestCase):
    def test_the_records_validate_and_sum_the_recorded_usage_per_stage(self):
        self.assertEqual(records.validate_files([str(OUT / "metrics.jsonl")], records.load_registry()), [])
        usage = {"plan": [0, 0], "render": [0, 0], "questions": [0, 0]}
        for line in junk_stub.CASSETTE.read_text("utf-8").splitlines():
            entry = json.loads(line)
            user = json.loads(entry["request"]["body"]["messages"][0]["content"][0]["text"])
            stage = "questions" if "ledger" in user else "render" if "day" in user else "plan"
            (u,) = [e["usage"] for e in entry["answer"]["events"] if e["type"] == "usage"]
            usage[stage][0] += u["input"] + u["cache_read"] + u["cache_write"]
            usage[stage][1] += u["output"]
        got = {}
        for r in (json.loads(x) for x in (OUT / "metrics.jsonl").read_text("utf-8").splitlines()):
            got.setdefault(r["slice"]["part"], {})[r["metric"]] = r["value"]
        for stage, (tokens_in, tokens_out) in usage.items():
            with self.subTest(stage=stage):
                self.assertEqual(got[stage]["cost.tokens_in"], tokens_in)
                self.assertEqual(got[stage]["cost.tokens_out"], tokens_out)
                self.assertAlmostEqual(got[stage]["cost.usd_api_equiv"], (tokens_in * 1.0 + tokens_out * 5.0) / 1e6)


def fact(**over) -> dict:
    f = {"id": "f001", "day": "2026-11-16", "valid_from": "2026-11-16", "people": ["artem"], "places": ["flat_bg"],
         "projects": ["dockside"], "lang": "ru", "text": "факт"}
    f.update(over)
    return f


class LedgerCheck(unittest.TestCase):
    def check(self, *facts):
        return junk.check_ledger(WORLD, START, 2, {"facts": list(facts)})

    def test_a_ledger_of_world_ids_inside_the_window_passes_in_day_order(self):
        got = self.check(fact(id="f002", day="2026-11-17", supersedes="f001"), fact(valid_until="2026-11-17"))
        self.assertEqual([f["id"] for f in got], ["f001", "f002"])

    def test_an_unknown_person_place_or_project_is_refused(self):
        for kind, value in (("people", "boris"), ("places", "flat_paris"), ("projects", "moonshot")):
            with self.subTest(kind=kind):
                with self.assertRaisesRegex(junk.CheckError, f"{kind} {value} not in the world"):
                    self.check(fact(**{kind: [value]}))

    def test_a_fact_dated_outside_the_window_is_refused(self):
        for day in ("2026-11-15", "2026-11-18"):
            with self.subTest(day=day):
                with self.assertRaisesRegex(junk.CheckError, "outside the window"):
                    self.check(fact(day=day))


class RenderCheck(unittest.TestCase):
    def add(self, **over) -> None:
        answer = {"names": [], "chats": {"family": {"name": "Семья", "type": "private_group"}},
                  "telegram": [{"chat": "family", "id": 1, "time": "08:00", "from": "Артём Ковалёв", "text": "привет",
                                "facts": []}]}
        answer["telegram"][0].update(over)
        answer["telegram"][0] = {k: v for k, v in answer["telegram"][0].items() if v is not None}
        junk.Slice(WORLD, junk.check_ledger(WORLD, START, 1, {"facts": [fact()]})).add_day("2026-11-16", answer)

    def test_a_message_from_a_world_person_passes(self):
        self.add()

    def test_a_telegram_message_without_from_or_without_text_and_sticker_is_refused(self):
        for over, error in (({"from": None}, "no name"), ({"text": None}, "no text")):
            with self.subTest(over=over):
                with self.assertRaisesRegex(junk.CheckError, error):
                    self.add(**over)

    def test_a_name_from_a_world_event_or_place_note_passes(self):
        for name in ("Raiffeisen Srbija", "Агентство «Уют»"):
            with self.subTest(name=name):
                self.add(**{"from": name})

    def test_a_name_neither_in_the_world_nor_declared_is_refused(self):
        with self.assertRaisesRegex(junk.CheckError, "neither in the world nor in names"):
            self.add(**{"from": "Борис Бритва"})

    def test_a_link_outside_the_reserved_domains_is_refused(self):
        with self.assertRaisesRegex(junk.CheckError, "not on a .example or .test domain"):
            self.add(text="смотри https://shop.com/sale")


def telegram_day(*messages: dict) -> dict:
    """A render answer of the family chat: each of `messages` over a text message from Artem."""
    base = {"chat": "family", "from": "Артём Ковалёв", "text": "привет", "facts": []}
    return {"names": [], "chats": {"family": {"name": "Семья", "type": "private_group"}},
            "telegram": [{**base, **m} for m in messages]}


def first_day() -> junk.Slice:
    """A slice whose first day holds family messages 1 at 08:00 and 2 at 09:00."""
    s = junk.Slice(WORLD, junk.check_ledger(WORLD, START, 2, {"facts": [fact()]}))
    s.add_day("2026-11-16", telegram_day({"id": 1, "time": "08:00"}, {"id": 2, "time": "09:00"}))
    return s


class TelegramIds(unittest.TestCase):
    def setUp(self):
        self.slice = first_day()

    def test_a_reply_to_an_earlier_days_message_is_exported_with_that_message_id(self):
        self.assertEqual(self.slice.context()["chats"]["family"]["last_id"], 2)
        self.slice.add_day("2026-11-17", telegram_day({"id": 4, "time": "07:00", "reply_to": 3},
                                                      {"id": 3, "time": "06:00", "reply_to": 1}))
        export = json.loads(self.slice.files()["telegram/family/result.json"])
        self.assertEqual([(m["id"], m.get("reply_to_message_id")) for m in export["messages"]],
                         [(1, None), (2, None), (3, 1), (4, 3)])
        self.assertEqual(self.slice.context()["chats"]["family"]["last_id"], 4)

    def test_an_id_not_a_new_positive_integer_of_its_chat_is_refused(self):
        for bad in (2, 0, "3", None):
            with self.subTest(id=bad):
                with self.assertRaisesRegex(junk.CheckError, "is not a positive integer new in chat family"):
                    self.slice.add_day("2026-11-17", telegram_day({"id": bad, "time": "07:00"}))

    def test_a_reply_to_an_id_of_no_earlier_message_of_the_chat_is_refused(self):
        later = {"id": 4, "time": "07:30"}
        for reply_to in (5, 0, True, 4):
            with self.subTest(reply_to=reply_to):
                with self.assertRaisesRegex(junk.CheckError, f"reply_to {reply_to!r} is not the id of an earlier"):
                    first_day().add_day("2026-11-17", telegram_day({"id": 3, "time": "07:00", "reply_to": reply_to},
                                                                   later))


def fixture_slice(render: dict) -> junk.Slice:
    """The fixture's slice from the render answers `render`, before the window's checks."""
    s = junk.Slice(WORLD, junk.check_ledger(WORLD, START, 2, ANSWERS["plan"]))
    for day, answer in render.items():
        s.add_day(day, answer)
    return s


class QuestionsCheck(unittest.TestCase):
    def check(self, *mutations, render=None):
        """The check of the fixture's questions after each `(id, changes)` of `mutations`."""
        answer = copy.deepcopy(ANSWERS["questions"])
        by_id = {q["id"]: q for q in answer["questions"]}
        for qid, changes in mutations:
            by_id[qid].update(changes)
        return junk.check_questions(WORLD, fixture_slice(render or ANSWERS["render"]), 2, answer)

    def test_the_fixture_questions_pass_and_are_the_committed_file(self):
        committed = [json.loads(x) for x in (OUT / "questions.jsonl").read_text("utf-8").splitlines()]
        self.assertEqual(self.check(), committed)
        self.assertEqual(sorted({q["type"] for q in committed}), sorted(junk.QUESTION_TYPES))

    def test_an_unknown_type_is_refused(self):
        with self.assertRaisesRegex(junk.CheckError, "q001: type 'trivia' is not one of"):
            self.check(("q001", {"type": "trivia"}))

    def test_a_count_per_type_other_than_the_flag_is_refused(self):
        with self.assertRaisesRegex(junk.CheckError, "3 fact questions, not 2"):
            self.check(("q003", {"type": "fact"}))

    def test_a_fact_id_outside_the_ledger_is_refused(self):
        with self.assertRaisesRegex(junk.CheckError, "q001: facts f099 not in the ledger"):
            self.check(("q001", {"facts": ["f099"]}))

    def test_a_world_id_outside_the_world_is_refused(self):
        with self.assertRaisesRegex(junk.CheckError, "q002: world e999 not in the world"):
            self.check(("q002", {"world": ["e999"]}))

    def test_a_fact_or_paraphrase_question_on_a_fact_no_archived_item_tells_is_refused(self):
        render = copy.deepcopy(ANSWERS["render"])
        render["2026-11-16"]["mail"][0]["facts"] = []
        render["2026-11-16"]["calendar"].append({"event": "rent", "time": "09:20:00", "summary": "Аренда",
                                                 "start": "2027-01-01", "end": "2027-01-02",
                                                 "status": "confirmed", "facts": ["f002"]})
        render["2026-11-17"]["calendar"].append({"event": "rent", "time": "09:00:00", "summary": "Аренда",
                                                 "start": "2027-01-01", "end": "2027-01-02",
                                                 "status": "cancelled", "facts": []})
        for qid, mutations in (("q002", ()), ("q003", (("q002", {"facts": ["f003"]}),))):
            with self.subTest(qid=qid):
                with self.assertRaisesRegex(junk.CheckError, f"{qid}: no item that reaches the archive tells f002"):
                    self.check(*mutations, render=render)

    def test_a_time_change_question_without_a_changing_fact_is_refused(self):
        with self.assertRaisesRegex(junk.CheckError, "q005: no fact of a time_change question has supersedes"):
            self.check(("q005", {"facts": ["f003"]}))

    def test_a_false_premise_question_naming_nothing_it_contradicts_is_refused(self):
        for contradicts in ([], ["e999"], None):
            with self.subTest(contradicts=contradicts):
                with self.assertRaisesRegex(junk.CheckError, "q008: contradicts names no ledger fact or world event"):
                    self.check(("q008", {"contradicts": contradicts}))

    def test_a_null_question_with_facts_is_refused(self):
        with self.assertRaisesRegex(junk.CheckError, "q009: a null question has facts"):
            self.check(("q009", {"facts": ["f001"]}))

    def test_a_paraphrase_sharing_a_content_word_with_its_items_is_refused(self):
        with self.assertRaisesRegex(junk.CheckError, "q003: the paraphrase shares rent with the items"):
            self.check(("q003", {"question": "How much is the RENT after New Year?"}))

    def test_a_paraphrase_sharing_only_stop_words_and_short_words_passes(self):
        self.check(("q003", {"question": "What will we pay for the apartment from now on?"}))

    def test_a_paraphrase_sharing_a_word_of_a_telling_notes_name_is_refused(self):
        render = copy.deepcopy(ANSWERS["render"])
        render["2026-11-16"]["notes"].append({"name": "landlady-apartment", "time": "21:00:00",
                                              "text": "1300 с января", "facts": ["f002"]})
        with self.assertRaisesRegex(junk.CheckError, "q003: the paraphrase shares apartment, landlady with"):
            self.check(render=render)

    def test_every_told_word_the_questions_turn_carries_is_one_the_check_refuses(self):
        users = [json.loads(json.loads(x)["request"]["body"]["messages"][0]["content"][0]["text"])
                 for x in junk_stub.CASSETTE.read_text("utf-8").splitlines()]
        (questions,) = [u for u in users if "ledger" in u]
        told = questions["told_words"]
        self.assertEqual(sorted(told), ["f001", "f002", "f003", "f004"])
        for fid, words in told.items():
            self.assertTrue(words)
            for word in words:
                with self.subTest(fact=fid, word=word):
                    with self.assertRaisesRegex(junk.CheckError, f"q003: the paraphrase shares {word} with"):
                        self.check(("q003", {"facts": [fid], "question": f"{word.upper()}?"}))


if __name__ == "__main__":
    unittest.main()
