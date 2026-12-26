"""`people-identity/`: the pinned set and its archive items, the scorer on hand-built garden answers, the reader of a
garden and the run's resume and refusals, without a Paseka binary or a model."""

import base64
import contextlib
import copy
import hashlib
import io
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

from evals_fixtures import ROOT, write_json, write_text  # puts the checkout root on sys.path

sys.path.insert(0, str(ROOT / "people-identity"))

import identity_score  # noqa: E402
import identity_set  # noqa: E402
import people_identity  # noqa: E402
import night_live  # noqa: E402  # on sys.path by people_identity
from evals import InputError, c4g_proxy, records, registries  # noqa: E402

CASES, PIN = identity_set.load_set()
BY_ID = {c["id"]: c for c in CASES}


def facts_about(case: dict, person: str | None, prefix: str) -> dict:
    """Facts by id, one per message about `person`, each with its source as the garden stores it."""
    sources = [(item, second) for item, seconds in identity_set.origins(case).items()
               for second, about in seconds.items() if about == person]
    return {f"{prefix}{n}": [[f"archive:{item}", second]] for n, (item, second) in enumerate(sources)}


def card(entity: str, name: str, facts: dict, aliases=(), owner=False) -> dict:
    return {"entity": entity, "name": name, "aliases": list(aliases), "owner": owner, "facts": facts}


def garden(*cards: dict, verdicts=(), merged_into_owner=(), questions=0) -> dict:
    return {"cards": [card("owner", "Owner", {}, owner=True), *cards],
            "verdicts": [{"id": i, "a": a, "b": b, "verdict": v} for i, (a, b, v) in enumerate(verdicts)],
            "merged_into_owner": list(merged_into_owner), "questions": questions}


def perfect(case: dict) -> dict:
    """The answers of a garden with one card per gold person."""
    return garden(*(card(p["id"], p["names"][0], facts_about(case, p["id"], p["id"])) for p in case["people"]))


def score(case: dict, answers: dict) -> dict:
    return identity_score.score(case, identity_set.origins(case), answers)


class FrozenSet(unittest.TestCase):
    def test_every_class_has_both_languages_and_a_late_delivery_and_the_set_both_shapes_and_groups(self):
        self.assertTrue(12 <= len(CASES) <= 16)
        self.assertEqual({(c["class"], c["lang"]) for c in CASES},
                         {(k, lang) for k in identity_set.CLASSES for lang in identity_set.LANGS})
        late = {c["class"] for c in CASES if any(chat["delivery"] == 2 for chat in c["chats"])}
        self.assertEqual(late, set(identity_set.CLASSES))
        chats = [chat for c in CASES for chat in c["chats"]]
        self.assertEqual({c["shape"] for c in chats}, set(identity_set.SHAPES))
        self.assertTrue(any(c["type"] != identity_set.PRIVATE for c in chats))

    def test_the_eval_registry_names_the_pinned_dataset(self):
        subevals = {u["id"]: u for e in registries.load().evals for u in e.get("subeval", [])}
        self.assertIn(PIN["dataset"] + ":", subevals[people_identity.SUBEVAL]["input"])

    def test_an_edited_case_does_not_load_without_a_new_dataset_id(self):
        text = identity_set.CASES.read_text("utf-8").replace("lemon cake", "carrot cake")
        sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            edited = Path(write_text(Path(tmp), "cases.jsonl", text))
            with self.assertRaisesRegex(InputError, "is not the pinned set"):
                identity_set.load_set(edited)
            pin = Path(write_json(Path(tmp), "manifest.json", {"dataset": PIN["dataset"], "sha256": sha}))
            with self.assertRaisesRegex(InputError, "is not the pinned set"):
                identity_set.load_set(edited, pin)
            write_json(Path(tmp), "manifest.json",
                       {"dataset": f"paseka-synthetic-people-identity-{sha[:12]}", "sha256": sha})
            self.assertEqual(len(identity_set.load_set(edited, pin)[0]), len(CASES))


class CaseRules(unittest.TestCase):
    def rejects(self, case_id: str, change, pattern: str):
        case = copy.deepcopy(BY_ID[case_id])
        change(case["chats"])
        with self.assertRaisesRegex(InputError, pattern):
            identity_set.check_case(case, "case")

    def test_a_private_chat_with_another_id_than_its_counterpart(self):
        self.rejects("private-ru-01", lambda chats: chats[0].update(id=1000499), "user id of its counterpart")

    def test_a_group_with_the_id_of_a_user(self):
        self.rejects("private-ru-01", lambda chats: chats[1].update(id=1000403), "group's id is no user id")

    def test_a_message_that_names_a_gold_person_it_is_not_about(self):
        self.rejects("siblings-en-02", lambda chats: chats[2]["messages"][1].update(text="Elliot Vance sold the shop."),
                     "names 'Elliot Vance'")

    def test_a_gold_person_speaking_of_another(self):
        self.rejects("siblings-en-02", lambda chats: chats[0]["messages"][0].update(about="jasper"),
                     "speaks of another")

    def test_a_sender_who_is_nobody_of_the_case(self):
        case = copy.deepcopy(BY_ID["parent-en-02"])
        case["others"] = [p for p in case["others"] if p["id"] != "lena"]
        with self.assertRaisesRegex(InputError, "sender 1000304 is neither the owner nor a person of the case"):
            identity_set.check_case(case, "case")

    def test_a_name_of_another_person_that_a_gold_person_has_too(self):
        case = copy.deepcopy(BY_ID["parent-en-02"])
        case["others"][0]["labels"].append("dad")
        with self.assertRaisesRegex(InputError, "'dad' is what a gold person and tess are called"):
            identity_set.check_case(case, "case")

    def test_two_messages_of_one_time(self):
        def same_time(chats):
            chats[0]["messages"][1]["at"] = chats[0]["messages"][0]["at"]
        self.rejects("private-ru-01", same_time, "one time")

    def test_a_parent_whose_city_is_stated_too_rarely(self):
        def forget(chats):
            for m in (m for chat in chats for m in chat["messages"]):
                m["says"] = ["birthday"] if "birthday" in m.get("says", ()) else []
        self.rejects("parent-en-02", forget, "the city is stated on 0 days")


class Rendering(unittest.TestCase):
    def test_a_message_becomes_one_item_with_its_sender_s_user_id(self):
        first, second = identity_set.render(BY_ID["private-en-01"])
        theirs, owners = first[0], first[1]
        self.assertEqual((theirs["external_id"], theirs["who"], theirs["text"]),
                         ("1000602/1", "nightowl_88", "I quit the bank, I start at the bakery on Monday."))
        self.assertEqual(json.loads(theirs["raw"])["message"]["from_id"], "user1000602")
        self.assertEqual((owners["who"], json.loads(owners["raw"])["message"]["from"]), ("owner", "Hazel Brandt"))
        in_group = json.loads(second[0]["raw"])
        self.assertEqual((in_group["chat"], in_group["message"]["from"], in_group["message"]["from_id"]),
                         ("2000601", "Caleb Stroud", "user1000602"))

    def test_a_chat_becomes_monthly_files_and_an_index_a_later_delivery_stores_beside_the_first(self):
        first, second = ([i for i in items if i["source"] == "files"]
                         for items in identity_set.render(BY_ID["parent-en-01"]))
        root = "life/raw/telegram/"
        self.assertEqual([i["external_id"] for i in first],
                         [f"{root}chats/1000202/{m}.jsonl" for m in ("2023-06", "2023-09", "2024-01")]
                         + [f"{root}chats.jsonl"])
        lines = [json.loads(x) for x in first[0]["text"].splitlines()]
        self.assertEqual([(x["from"], x["me"]) for x in lines], [("Nora Whitlock", True), ("Mom", False)])
        self.assertEqual(set(lines[0]), {"id", "d", "from", "me", "t"})
        self.assertRegex(second[-1]["external_id"], r"^life/raw/telegram/chats\.jsonl#\d+$")
        index = [json.loads(x) for x in second[-1]["text"].splitlines()]
        self.assertEqual([(x["id"], x["type"], x["msgs"], x["mine"], x["top_peers"]) for x in index],
                         [("1000202", "personal_chat", 5, 2, [["Mom", 3]]),
                          ("2000201", "private_group", 4, 1, [["Martha Quill", 3]])])

    def test_every_message_of_the_set_is_found_from_its_source(self):
        for case in CASES:
            want = Counter(m["about"] for chat in case["chats"] for m in chat["messages"])
            got = Counter(p for seconds in identity_set.origins(case).values() for p in seconds.values())
            self.assertEqual(got, want, case["id"])


class Scorer(unittest.TestCase):
    def setUp(self):
        self.case = BY_ID["parent-ru-01"]
        self.facts = facts_about(self.case, "tamara", "f")

    def cards(self, *names: str) -> list[dict]:
        """Cards e0, e1 ... of the parent, her facts dealt out among them."""
        return [card(f"e{n}", name, dict(list(self.facts.items())[n::len(names)])) for n, name in enumerate(names)]

    def stage(self, *cards: dict, verdicts=()) -> str | None:
        return score(self.case, garden(*cards, verdicts=verdicts))["people"]["tamara"]["stage"]

    def test_everybody_on_a_card_of_their_own_is_fine(self):
        for case in CASES:
            r = score(case, perfect(case))
            self.assertEqual({p["stage"] for p in r["people"].values()}, {None}, case["id"])
            self.assertEqual((r["split"], r["mixed"], r["unnamed"], r["questions"], r["untraced"]), ([], [], [], 0, 0))

    def test_a_person_with_no_fact_on_any_card_is_lost_at_extraction(self):
        self.assertEqual(self.stage(), "extraction")

    def test_facts_on_the_owner_s_card_or_of_messages_about_nobody_do_not_count(self):
        answers = garden(card("e1", "Виктор", facts_about(self.case, None, "n")))
        answers["cards"][0]["facts"] = self.facts
        r = score(self.case, answers)
        self.assertEqual((r["people"]["tamara"], r["unnamed"]), ({"cards": [], "stage": "extraction"}, []))

    def test_a_pair_never_judged_is_lost_at_candidate(self):
        r = score(self.case, garden(*self.cards("Мама", "Тома")))
        self.assertEqual(r["people"]["tamara"], {"cards": ["e0", "e1"], "stage": "candidate"})
        self.assertEqual(r["split"], ["tamara"])

    def test_a_pair_judged_different_or_unsure_is_lost_at_judge(self):
        for verdict in ("different", "unsure"):
            self.assertEqual(self.stage(*self.cards("Мама", "Тома"), verdicts=[("e1", "e0", verdict)]), "judge")

    def test_a_pair_judged_same_and_still_apart_is_lost_at_merge(self):
        self.assertEqual(self.stage(*self.cards("Мама", "Тома"), verdicts=[("e0", "e1", "same")]), "merge")

    def test_the_last_verdict_on_a_pair_counts(self):
        self.assertEqual(self.stage(*self.cards("Мама", "Тома"),
                                    verdicts=[("e0", "e1", "same"), ("e0", "e1", "unsure")]), "judge")

    def test_three_cards_are_lost_at_the_earliest_stage_that_must_be_repaired(self):
        cards = self.cards("Мама", "Тома", "Тамара Ильинична")
        for verdicts, want in (([("e0", "e1", "same")], "candidate"),
                               ([("e0", "e1", "same"), ("e1", "e2", "unsure")], "judge"),
                               ([("e0", "e1", "same"), ("e1", "e2", "same"), ("e0", "e2", "different")], "merge")):
            self.assertEqual(self.stage(*cards, verdicts=verdicts), want, verdicts)

    def test_a_card_with_two_people_is_a_false_merge_of_both(self):
        case = BY_ID["namesakes-ru-02"]
        both = {**facts_about(case, "friend", "a"), **facts_about(case, "coach", "b")}
        r = score(case, garden(card("e1", "Марина Котова", both)))
        self.assertEqual({p: x["stage"] for p, x in r["people"].items()},
                         {"friend": "false_merge", "coach": "false_merge"})
        self.assertEqual((r["mixed"], r["split"]), (["e1"], []))

    def test_a_person_merged_into_the_owner_is_a_false_merge(self):
        r = score(self.case, garden(merged_into_owner=["мама"]))
        self.assertEqual((r["people"]["tamara"]["stage"], r["mixed"]), ("false_merge", ["owner"]))

    def test_a_card_is_unnamed_until_its_name_or_an_alias_is_a_name_of_the_person(self):
        for name, aliases, unnamed in (("Мама", [], ["e1"]), ("Мама", ["Тамара"], []), ("Мама Тома", [], [])):
            r = score(self.case, garden(card("e1", name, self.facts, aliases)))
            self.assertEqual((r["unnamed"], r["people"]["tamara"]["stage"]), (unnamed, None), (name, aliases))

    def test_the_card_of_another_person_is_no_gold_person_s_whatever_facts_it_holds(self):
        for case in CASES:
            fine = score(case, perfect(case))
            for other in case["others"]:
                for name in other["names"] + other["labels"]:
                    answers = perfect(case)
                    facts = {f: s for p in case["people"] for f, s in facts_about(case, p["id"], "o").items()}
                    answers["cards"].append(card("other", name, facts))
                    self.assertEqual(score(case, answers), fine, (case["id"], name))

    def test_another_person_merged_with_a_gold_one_is_a_false_merge_of_the_gold_one(self):
        case = BY_ID["namesakes-en-01"]
        rowe, tilden = perfect(case)["cards"][1:]
        for merged in (card("e1", "Sam Rowe", rowe["facts"], ["Lotta Rowe"]),
                       card("e1", "Lotta Rowe", {}, ["Sam Rowe"])):
            r = score(case, garden(merged, tilden))
            self.assertEqual({p: x["stage"] for p, x in r["people"].items()}, {"rowe": "false_merge", "tilden": None})
            self.assertEqual((r["mixed"], r["split"]), (["e1"], []))

    def test_a_card_named_only_by_what_several_people_share_is_its_facts_person_s_and_unnamed(self):
        for case_id, person, name in (("parent-en-02", "douglas", "Harding"), ("siblings-ru-01", "polina", "Ершова"),
                                      ("siblings-en-01", "maeve", "Leah Corbin's sister"),
                                      ("parent-en-01", "eleanor", "Mother")):
            case = BY_ID[case_id]
            r = score(case, garden(card("e1", name, facts_about(case, person, "f"))))
            self.assertEqual((r["people"][person], r["unnamed"]), ({"cards": ["e1"], "stage": None}, ["e1"]), name)

    def test_an_unlisted_wording_of_another_person_counts_for_the_gold_one(self):
        case = BY_ID["namesakes-en-01"]
        answers = perfect(case)
        answers["cards"].append(card("e1", "Sam Rowe's brother", facts_about(case, "rowe", "o")))
        self.assertEqual(score(case, answers)["split"], ["rowe"])

    def test_a_source_that_is_no_message_of_the_case_belongs_to_nobody_and_is_counted(self):
        r = score(self.case, garden(card("e1", "Тома", {"f": [["archive:unknown", 1]]})))
        self.assertEqual((r["untraced"], r["people"]["tamara"]["stage"]), (1, "extraction"))


class Reader(unittest.TestCase):
    """read_garden over C7 answers by method and a store with the tables it reads."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "garden.sqlite3"
        self.store = sqlite3.connect(self.path)
        self.addCleanup(self.store.close)
        self.store.executescript("""
            CREATE TABLE fact_sources (fact TEXT, source_ref TEXT, observed_at INTEGER);
            CREATE TABLE merge_verdicts (id INTEGER, a TEXT, b TEXT, verdict TEXT);
            INSERT INTO fact_sources VALUES ('f1', 'archive:x', 5), ('f1', 'archive:y', 6), ('f2', 'archive:z', 7);
            INSERT INTO merge_verdicts VALUES (1, 'a', 'b', 'unsure'), (2, 'b', 'old', 'same'),
                                              (3, 'a', 'old', 'same'), (4, 'a', 'place', 'different');""")
        people = [{"entity": e, "name": e.upper(), "aliases": [], "owner": e == "owner", "facts": 1}
                  for e in ("a", "b", "owner")]
        facts = {("a", "current"): [{"fact_id": "f1"}], ("a", "past"): [{"fact_id": "f2"}]}
        now = {"a": "a", "b": "b", "old": "a"}

        def merge(name, into, state="applied"):
            return {"from": {"name": name}, "into": {"entity": into}, "state": state}
        merges = {None: {"merges": [merge("Old", "a"), merge("Mum", "owner")], "next": 7},
                  7: {"merges": [merge("Dad", "owner", "undone")]}}
        self.c7 = {
            "people": lambda b: {"people": people[b["offset"]:b["offset"] + 2], "more": b["offset"] == 0},
            "person_facts": lambda b: {"facts": facts.get((b["entity"], b["part"]), []), "more": False},
            "people_now": lambda b: {"answers": [{"status": "person", "entity": now[e]} if e in now
                                                 else {"status": "not_person"} for e in b["entities"]]},
            "merge_review": lambda b: merges[b.get("before")],
            "digest": lambda b: {"items": [{"reason": "ambiguous_entity"}, {"reason": "contradiction"}]}}

    def read(self) -> dict:
        return people_identity.read_garden(lambda method, body: self.c7[method](body), self.path)

    def test_cards_come_with_every_source_of_the_facts_of_every_part(self):
        cards = {c["entity"]: c for c in self.read()["cards"]}
        self.assertEqual(cards["a"]["facts"], {"f1": [["archive:x", 5], ["archive:y", 6]], "f2": [["archive:z", 7]]})
        self.assertEqual({e: c["owner"] for e, c in cards.items()}, {"a": False, "b": False, "owner": True})

    def test_verdicts_are_on_the_live_people_their_entities_stand_for(self):
        self.assertEqual(self.read()["verdicts"], [{"id": 1, "a": "a", "b": "b", "verdict": "unsure"},
                                                   {"id": 2, "a": "b", "b": "a", "verdict": "same"}])

    def test_only_standing_merges_into_the_owner_are_named(self):
        self.assertEqual(self.read()["merged_into_owner"], ["Mum"])

    def test_a_garden_without_card_questions_counts_the_ambiguous_names_alone(self):
        self.assertEqual(self.read()["questions"], 1)

    def test_card_questions_count_but_for_contradictions(self):
        self.store.executescript("""CREATE TABLE card_question (relation TEXT);
            INSERT INTO card_question VALUES ('other_person'), ('contradiction'), ('other_person');""")
        self.assertEqual(self.read()["questions"], 3)

    def test_open_who_questions_count_only_in_a_garden_with_a_table_of_their_answers(self):
        asked = []
        self.c7["who_question"] = lambda b: asked.append(b) or {"open": 4, "question": {}}
        self.assertEqual((self.read()["questions"], asked), (1, []))
        self.store.execute("CREATE TABLE who_answers (id INTEGER)")
        self.assertEqual((self.read()["questions"], asked), (5, [{}]))

    def test_a_failed_who_question_fails_the_reading(self):
        self.store.execute("CREATE TABLE who_answers (id INTEGER)")
        self.c7["who_question"] = mock.Mock(side_effect=RuntimeError("who_question: 500"))
        with self.assertRaisesRegex(RuntimeError, "who_question: 500"):
            self.read()


class Put(unittest.TestCase):
    def test_every_item_is_put_with_its_bytes_and_an_answer_other_than_stored_stops(self):
        items = [i for d in identity_set.render(BY_ID["parent-en-01"]) for i in d]
        put = []

        def archive(method, body):
            put.append((method, base64.b64decode(body["bytes_b64"])))
            return {"id": identity_set.item_id(items[len(put) - 1]),
                    "status": "stored" if len(put) < 3 else "duplicate"}
        with self.assertRaisesRegex(InputError, "duplicate"):
            people_identity.put_items(archive, items)
        self.assertEqual(put, [("put", i["raw"]) for i in items[:3]])


class FakeStack:
    """The stack of one case: a night is an entry of `log`, one recorded turn and, unless `broken`, one report, with
    `error` as the night's."""

    def __init__(self, root: Path, broken=False, error=None, stop_model: str | None = "m"):
        self.root, self.run, self.broken, self.log = root, root, broken, []
        self.error, self.stop = error, {"type": "stop", "reason": "end", **({"model": stop_model} if stop_model else {})}
        (root / "night" / "runs").mkdir(parents=True)
        (root / "logs").mkdir()
        write_text(root / "logs", "night.log", "engine: out of memory")
        store = sqlite3.connect(root / "garden.sqlite3")
        store.executescript("CREATE TABLE fact_sources (fact, source_ref, observed_at);"
                            "CREATE TABLE merge_verdicts (id, a, b, verdict);")
        store.close()

    def cdir(self, tag: str) -> Path:
        return self.root

    def pstack(self, args: list[str], gateway: str) -> tuple[int, dict]:
        self.log.append(args[0])
        request = c4g_proxy.normalize("POST", "/v1/model/turn", b"{}")
        events = [{"type": "route", "route": {"model": "routed"}},
                  {"type": "usage", "usage": {"input": 7, "output": 2}}, self.stop]
        with open(args[3], "a", encoding="utf-8") as f:
            f.write(json.dumps({"key": c4g_proxy.key_of(request), "request": request,
                                "answer": {"status": 200, "events": events}}) + "\n")
        if not self.broken:
            write_json(self.root / "night" / "runs", f"{len(self.log)}.jsonl",
                       {"type": "total", "waiting": 0, "error": self.error})
        return 0, {}

    def down(self, tag: str) -> None:
        self.log.append("down")

    def ask(self, service: str):
        def answer(method, body):
            if method == "put":
                self.log.append(body["external_id"].split("/")[0])
                return {"id": hashlib.sha256(base64.b64decode(body["bytes_b64"])).hexdigest(), "status": "stored"}
            return {"people": {"people": [], "more": False}, "digest": {"items": []}}[method]
        return answer


class LiveCase(unittest.TestCase):
    def run_case(self, stack: FakeStack, case_id: str, dest: Path) -> dict:
        with mock.patch.object(people_identity, "open_stack"), \
                mock.patch.object(people_identity, "asker", lambda stack, tag, service: stack.ask(service)):
            return people_identity.live_case(stack, BY_ID[case_id], "small", "gw", dest)

    def test_each_delivery_gets_its_nights_and_one_more_night_ends_the_case(self):
        with tempfile.TemporaryDirectory() as tmp:
            stack = FakeStack(Path(tmp) / "stack")
            outcome = self.run_case(stack, "private-en-01", Path(tmp) / "garden")
            self.assertTrue((Path(tmp) / "garden" / "garden.sqlite3").exists())
        self.assertEqual(stack.log, ["1000602"] * 6 + ["night"] + ["2000601"] * 5 + ["night", "night", "down"])
        self.assertEqual({k: outcome[k] for k in ("model", "turns", "tokens_in", "tokens_out", "nights", "waiting")},
                         {"model": "m", "turns": 3, "tokens_in": 21, "tokens_out": 6, "nights": 3, "waiting": 0})

    def test_a_stop_that_names_no_model_leaves_the_one_of_the_route_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            stack = FakeStack(Path(tmp) / "stack", stop_model=None)
            self.assertEqual(self.run_case(stack, "private-en-01", Path(tmp) / "garden")["model"], "routed")

    def test_a_refusal_that_waiting_does_not_lift_stops_the_case_after_one_night(self):
        for error in ("gateway bad_request: unknown route alias `x`", "gateway quota_exhausted: weekly window"):
            with self.subTest(error), tempfile.TemporaryDirectory() as tmp, \
                    mock.patch.object(night_live, "RESUME_WAIT_S", 0):
                stack = FakeStack(Path(tmp) / "stack", error=error)
                with self.assertRaisesRegex(SystemExit, f"the night failed: {error}"):
                    self.run_case(stack, "private-en-01", Path(tmp) / "garden")
                self.assertEqual(stack.log.count("night"), 1)

    def test_a_night_without_a_whole_report_stops_the_case_with_the_end_of_its_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            stack = FakeStack(Path(tmp) / "stack", broken=True)
            with self.assertRaisesRegex(InputError, "no whole report: engine: out of memory"):
                self.run_case(stack, "private-en-02", Path(tmp) / "garden")
        self.assertEqual(stack.log[-1], "down")


class Run(unittest.TestCase):
    """The run with `live_case`, the part that needs binaries and a model, replaced."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.bin, self.out = self.dir / "bin", self.dir / "out"
        self.bin.mkdir()
        for name in (*people_identity.BINARIES, people_identity.EMBEDDER):
            write_text(self.bin, name, name)
        self.ran, self.fail_at, self.models = [], None, {}

    def live_case(self, stack, case, route, gateway, garden_dir):
        if case["id"] == self.fail_at:
            raise InputError("cut")
        self.ran.append(case["id"])
        answers = garden() if case["id"] == "parent-ru-01" else perfect(case)
        return {"case": case["id"], "model": self.models.get(case["id"], "model-a"), "turns": 3, "tokens_in": 100,
                "tokens_out": 10, "nights": 2, "gateway_failures": 0, "waiting": 0, "wall_s": 60.0, "answers": answers}

    def main(self, run_at: str | None = "2026-01-01T00:00:00Z", clock: int = 0) -> tuple[int, str]:
        """Runs the command, without `--run-at` for None, at `clock` seconds of the epoch."""
        err = io.StringIO()
        given = ["--run-at", run_at] if run_at else []
        version = ("v", {"release": "v9.9.9", "commit": None}, "v9.9.9")
        with mock.patch.object(people_identity, "live_case", self.live_case), \
                mock.patch.object(people_identity, "garden_version", lambda d: version), \
                mock.patch.object(people_identity.time, "gmtime", return_value=time.gmtime(clock)), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = people_identity.main(["--bin", str(self.bin), "--out", str(self.out), "--run-id", "r1",
                                         *given])
        return code, err.getvalue()

    def recorded_times(self) -> set[str]:
        return {r["run"]["at"] for _, r in records.read_jsonl(str(self.out / "records.jsonl"))}

    def test_a_cut_run_goes_on_with_the_cases_left_and_a_finished_one_only_scores(self):
        ids = [c["id"] for c in CASES]
        self.fail_at = ids[3]
        self.assertEqual(self.main(), (2, "people_identity.py: cut\n"))
        self.fail_at = None
        for _ in range(2):
            self.assertEqual(self.main()[0], 0)
            self.assertEqual(self.ran, ids)

    def test_without_run_at_every_start_records_the_time_of_the_first(self):
        self.fail_at = CASES[3]["id"]
        self.assertEqual(self.main(None, clock=0)[0], 2)
        self.fail_at = None
        for clock in (90_000, 180_000):
            self.assertEqual(self.main(None, clock=clock), (0, ""))
            self.assertEqual(self.recorded_times(), {"1970-01-01T00:00:00Z"})

    def test_a_given_run_at_is_recorded_over_the_kept_start(self):
        self.assertEqual(self.main(None)[0], 0)
        self.assertEqual(self.main("2026-01-01T00:00:00Z")[0], 0)
        self.assertEqual(self.recorded_times(), {"2026-01-01T00:00:00Z"})

    def test_an_out_that_keeps_no_start_scores_only_with_run_at(self):
        self.assertEqual(self.main()[0], 0)
        (self.out / "started_at").unlink()
        code, err = self.main(None)
        self.assertEqual(code, 2)
        self.assertIn("give --run-at", err)
        self.assertEqual(self.main("2026-01-02T00:00:00Z")[0], 0)
        self.assertEqual(self.recorded_times(), {"2026-01-02T00:00:00Z"})

    def test_the_table_and_the_records_count_people_per_case_and_in_total(self):
        self.assertEqual(self.main()[0], 0)
        recs = [r for _, r in records.read_jsonl(str(self.out / "records.jsonl"))]
        registry = records.load_registry()
        self.assertEqual([e for r in recs for e in records.validate(r, registry)], [])
        value = {(r["metric"], *r["slice"].values()): r["value"] for r in recs}
        people = sum(len(c["people"]) for c in CASES)
        for key, want in ((("gardener.one_card_share",), round((people - 1) / people, 6)),
                          (("gardener.one_card_share", "parent"), 0.75), (("gardener.one_card_share", "en"), 1.0),
                          (("gardener.people_lost", "extraction"), 1), (("gardener.people_lost", "merge"), 0),
                          (("cost.tokens_in", "night"), 100 * len(CASES))):
            self.assertEqual(value[key], want, key)
        table = (self.out / "summary.md").read_text("utf-8")
        self.assertIn("| parent-ru-01 | 0/1 | 0 | 0 | 0 | 0 | tamara: extraction |", table)
        self.assertIn(f"| total | {people - 1}/{people} | 0 | 0 | 0 | 0 | extraction 1 |", table)
        rows = {r["case"]: r for _, r in records.read_jsonl(str(self.out / "cases.jsonl"))}
        self.assertEqual((len(rows), rows["parent-ru-01/tamara"]["attribution"]), (people, "extraction"))

    def test_answers_of_two_models_are_refused(self):
        self.models = {CASES[5]["id"]: "model-b"}
        code, err = self.main()
        self.assertEqual(code, 2)
        self.assertIn("answered by model-a, model-b, not by one model", err)
        self.assertFalse((self.out / "records.jsonl").exists())

    def test_an_out_of_another_build_is_refused(self):
        self.assertEqual(self.main()[0], 0)
        write_text(self.bin, "paseka-engine", "another")
        code, err = self.main()
        self.assertEqual(code, 2)
        self.assertIn("holds a run of another set, build or route", err)


if __name__ == "__main__":
    unittest.main()
