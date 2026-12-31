"""`garden-corrections/`: the set and its archive items, the script, the guard of the subscription, the pack, the
prototype's answers and the figures over hand-built outcomes, without a Paseka binary or a model."""

import array
import copy
import json
import sys
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from evals_fixtures import ROOT  # puts the checkout root on sys.path

sys.path.insert(0, str(ROOT / "garden-corrections"))

import correction_figures as figures  # noqa: E402
import correction_model as model  # noqa: E402
import correction_pack as packs  # noqa: E402
import correction_prototype as prototype  # noqa: E402
import correction_readings as readings  # noqa: E402
import correction_report as report  # noqa: E402
import correction_set as cases_  # noqa: E402
from evals import InputError, cases as case_rows, records  # noqa: E402

CASES, WORLD, PIN = cases_.load()
BY_ID = {c["id"]: c for c in CASES}
NOW = 1_798_700_000.0
NAMES = tuple(figures.ARMS)


def fact(fid: str, text: str, **over) -> dict:
    return {"id": fid, "seq": int(fid[1:].split("~")[0]), "entity": "owner", "card": "Vera Example", "text": text,
            "valid_from": 1_790_000_000, "valid_to": None, "superseded_at": None, "superseded_by": None,
            "source_kind": "raw", "source_ref": "archive:" + "a" * 64, "observed_at": 1_790_000_000, "proof_count": 1,
            "quote": None, "takes_back": 0, "disputed": 0, **over}


def outcome_of(case: dict, change=lambda facts: None, **arm) -> dict:
    """An outcome in which every arm leaves the garden as `change` makes it."""
    before = [fact(f"f{n}", g["text"]) for n, g in enumerate(cases_.gold_facts(case), 1)]
    before.append(fact("f90", "A fact of the world."))
    after = {f["id"]: copy.deepcopy(f) for f in before}
    change(after)
    result = {"facts": list(after.values()), "questions": [], "cases": [], "turns": [], "judged": [], "wall_s": 1.0,
              "found": {q: [] for q in cases_.QUERIES}, **arm}
    return {"case": case["id"], "epoch": 1, "extracted": [], "extraction": [], "held": [], "asked_before": [],
            "before": before, "at": NOW, "arms": {a: copy.deepcopy(result) for a in NAMES}}


def scored(case: dict, outcome: dict, said: dict | None = None) -> figures.Scored:
    return figures.Scored(case, outcome, "pack", said or {}, NOW)


def close(facts: dict, fid: str, by: str | None = None) -> None:
    facts[fid].update(superseded_at=NOW - 10, superseded_by=by)


class TheSet(unittest.TestCase):
    def test_every_class_has_both_languages_and_a_garden_of_a_hundred_other_claims(self):
        self.assertEqual({(c["class"], c["lang"]) for c in CASES},
                         {(k, x) for k in cases_.CLASSES for x in cases_.LANGS})
        for lang in cases_.LANGS:
            self.assertGreaterEqual(len(WORLD[lang]["facts"]), 100)

    def test_the_registry_names_this_set(self):
        evals = tomllib.loads((ROOT / "evals.toml").read_text("utf-8"))["eval"]
        subevals = next(e["subeval"] for e in evals if e["id"] == report.EVAL)
        self.assertEqual([(s["id"], s["scorer"]) for s in subevals], [(report.subeval(a), report.SCORER) for a in NAMES])
        self.assertIn(PIN["dataset"], subevals[0]["input"])

    def test_no_two_messages_of_a_case_are_one_archive_item(self):
        for case in CASES:
            messages = [m for part, blocks in (("setup", case["setup"]), ("fix", case["correction"]),
                                               ("late", case["late"]))
                        for m in cases_.units(case["id"], part, blocks) if isinstance(m, cases_.Message)]
            messages += cases_.world_messages(WORLD, case["lang"])
            self.assertEqual(len({m.item for m in messages}), len(messages), case["id"])
            self.assertEqual(len({(m.source, m.external_id) for m in messages}), len(messages), case["id"])

    def test_a_case_whose_gold_cannot_be_scored_is_refused(self):
        def changed(**over):
            return {**copy.deepcopy(BY_ID["compound-en-01"]), **over}
        bad = changed()
        bad["setup"][0]["messages"][0]["facts"][0].pop("keeps")
        for case in (bad, changed(wrong=""), changed(ask="nobody"), changed(correction=[])):
            with self.assertRaises((InputError, ValueError)):
                cases_.check_case(case, "case")


class TheScript(unittest.TestCase):
    def test_it_takes_from_a_message_the_facts_of_the_set(self):
        script = model.Script()
        messages = [m for m in cases_.units("x", "setup", BY_ID["retellings-en-01"]["setup"])]
        script.know(messages)
        prompt = "Unit: a talk\n" + "\n".join(f"[{n}] 2026-10-11 09:00 {m.who}: {m.text}"
                                              for n, m in enumerate(messages, 1))
        found = json.loads(script.answer("extract", prompt))["candidates"]
        self.assertEqual([c["fact"] for c in found], [f["text"] for m in messages for f in m.facts])
        self.assertTrue(all(c["close"] for c in found if c["about"] == "person"))

    def test_the_stage_is_read_from_the_prompt_and_an_unknown_one_is_refused(self):
        self.assertEqual(model.stage_of("You check new facts of a garden"), "judge")
        with self.assertRaises(ValueError):
            model.stage_of("You are a poet")

    def test_the_judge_decides_nothing_on_a_correction_and_all_on_other_facts(self):
        prompt = "\n".join(json.dumps(r) for r in ({"new": {"ref": "f1", "takes_back": True}}, {"new": {"ref": "f2"}}))
        verdicts = [{"hint": "f0", "relation": "supersedes"}]
        text = json.dumps({"items": [{"ref": "f1", "verdicts": verdicts}, {"ref": "f2", "verdicts": verdicts}]})
        items = json.loads(model.without_corrections(prompt, text))["items"]
        self.assertEqual([i["verdicts"] for i in items], [[], verdicts])

    def test_a_correction_held_back_is_found_with_its_message(self):
        messages = cases_.units("x", "fix", BY_ID["unknowable-en-01"]["correction"])
        turn = {"prompt": "\n".join(f"[{n}] 2026-12-17 09:00 {m.who}: {m.text}" for n, m in enumerate(messages, 1)),
                "answer": json.dumps({"summary": "", "candidates": [
                    {"entity": "Martin", "kind": "person", "fact": "One is not true.", "message": 3, "takes_back": True},
                    {"entity": "Martin", "kind": "person", "fact": "Another.", "message": 3}]})}
        found = model.corrections_read([turn], messages)
        self.assertEqual([(c["fact"], c["source_ref"]) for c in found],
                         [("One is not true.", f"archive:{messages[2].item}")])


class TheSubscription(unittest.TestCase):
    @staticmethod
    def ladder(*vendors) -> dict:
        return {"steps": [{"candidates": [{"vendor": v, "state": s} for v, s in vendors]}]}

    def test_a_turn_is_refused_when_a_paid_login_would_take_it(self):
        live = model.Live(Path("/nowhere"))
        with mock.patch.object(live, "get", return_value=self.ladder(("anthropic", "ready"), ("anthropic-key", "ready"))):
            live.check("small")
        live = model.Live(Path("/nowhere"))
        with mock.patch.object(live, "get",
                               return_value=self.ladder(("anthropic", "exhausted"), ("anthropic-key", "ready"))):
            with self.assertRaises(model.Stopped):
                live.check("small")
        with self.assertRaises(model.Stopped):  # and nothing after it goes on
            live.check("main")


class ThePack(unittest.TestCase):
    def test_lists_are_joined_by_turns_without_repeats_and_a_source_can_be_left_out(self):
        lists = {"vector": ["a", "b", "c"], "words": ["b", "d"], "cards": ["e"], "talk": []}
        self.assertEqual(packs.merged(lists), ["a", "b", "e", "d", "c"])
        self.assertEqual(packs.merged(lists, without="words"), ["a", "e", "b", "c"])
        many = {**lists, "vector": [str(n) for n in range(100)]}
        self.assertEqual(len(packs.merged(many)), packs.LIMIT)

    def test_an_inflected_name_is_found(self):
        def named(name, text, person=True):
            return packs.named_in([name], person, packs.words_of(text))
        self.assertTrue(named("Олег Примеров", "У Олега Примерова никакой аллергии нет"))
        self.assertTrue(named("Олег Примеров", "Олегу молоко можно"))
        self.assertTrue(named("дача в Лужках", "Дачу в Лужках мы не продаём", person=False))
        self.assertFalse(named("Адам Примеров", "У Олега Примерова никакой аллергии нет"))
        self.assertFalse(named("велосипед", "Веселье", person=False))
        self.assertFalse(named("", "anything"))

    def test_the_nearest_come_first_and_the_trigger_needs_a_vector(self):
        vectors = {"t": array.array("f", (1, 0)), "a": array.array("f", (0, 1)), "b": array.array("f", (1, 0))}
        self.assertEqual(packs.by_likeness(["a", "b", "no vector"], "t", vectors), ["b", "a"])
        with self.assertRaises(RuntimeError):
            packs.by_likeness(["a"], "gone", vectors)


class TheAnswer(unittest.TestCase):
    def case(self, search: bool = False) -> prototype.Case:
        case = prototype.Case.__new__(prototype.Case)
        case.ids, case.calls, case.search, case.outcome = {"c1": "f1", "c2": "f2"}, [], search, {}
        return case

    def test_the_verdicts_are_kept_by_fact(self):
        case = self.case()
        self.assertIsNone(case.take('Here: {"claims":[{"id":"c1","verdict":"false","reason":"x"}],"question":"why?"}',
                                    ["c1", "c2"]))
        self.assertEqual(case.outcome["verdicts"]["f1"]["verdict"], "false")
        self.assertEqual((case.outcome["omitted"], case.outcome["question"]), (["f2"], None))

    def test_an_answer_that_cannot_be_carried_out_is_asked_again(self):
        for text in ("no object", '{"claims":[{"id":"c9","verdict":"false"}]}', '{"claims":[{"id":"c1","verdict":"no"}]}',
                     '{"claims":[{"id":"c1","verdict":"partly_true"}]}', '{"claims":[1]}'):
            self.assertIsInstance(self.case().take(text, ["c1"]), str, text)

    def test_unknown_needs_a_search_where_there_is_one(self):
        text = '{"claims":[{"id":"c1","verdict":"unknown"}],"question":"Which?"}'
        self.assertIn("Search first", self.case(search=True).take(text, ["c1"]))
        case = self.case()
        self.assertIsNone(case.take(text, ["c1"]))
        self.assertEqual(case.outcome["question"], "Which?")


class ThePrompt(unittest.TestCase):
    def test_the_model_is_told_who_the_owner_is(self):
        case = prototype.Case.__new__(prototype.Case)
        case.stand = mock.Mock(owner={"name": "Vera Example", "aliases": ["Vera"]})
        case.trigger = fact("f9", "It is not so that the owner's passport runs out in May 2028.", takes_back=1,
                            source_ref="chat:1")
        case.facts, case.ids = {"f1": fact("f1", "Vera Example's passport expires in May 2028.",
                                           source_ref="chat:2")}, {"c1": "f1"}
        case.archive = mock.Mock()
        rows = [json.loads(line) for line in case.prompt().splitlines()]
        self.assertEqual([next(iter(r)) for r in rows], ["today", "owner", "matter", "candidate"])
        self.assertEqual(rows[1]["owner"]["name"], "Vera Example")


class TheReadings(unittest.TestCase):
    def test_an_answer_that_lacks_a_reading_is_no_answer(self):
        whole = '{"claims":[{"id":"t1","readings":{"s1":"states","s2":"neither"}}]}'
        self.assertEqual(readings.read(whole, ["t"], ["a", "b"])[0], {"t": {"a": "states", "b": "neither"}})
        self.assertIsNone(readings.read(whole, ["t"], ["a", "b", "c"]))
        self.assertIsNone(readings.read(whole.replace("neither", "maybe"), ["t"], ["a", "b"]))

    def test_the_known_readings_name_known_words(self):
        rows = [json.loads(x) for x in (ROOT / "garden-corrections/judge-checks.jsonl").read_text("utf-8").splitlines()]
        self.assertGreater(len(rows), 30)
        self.assertEqual({r for row in rows for r in row["expect"].values()}, set(readings.READINGS))


class TheFigures(unittest.TestCase):
    def test_a_refuted_claim_that_is_closed_is_right_and_one_that_stands_is_not(self):
        case = BY_ID["same-card-en-01"]
        self.assertEqual(scored(case, outcome_of(case)).faults(), ["the refuted claim stands"])
        self.assertEqual(scored(case, outcome_of(case, lambda f: close(f, "f1"))).faults(), [])

    def test_a_claim_that_holds_and_was_closed_is_a_fault_unless_another_says_it(self):
        case = BY_ID["same-card-en-01"]
        keeps = "Vera Example never eats pork."

        def both(facts):
            close(facts, "f1")
            close(facts, "f2")
        self.assertEqual(scored(case, outcome_of(case, both)).faults(), ["a claim that holds was closed"])

        def said_again(facts):
            both(facts)
            facts["f99"] = fact("f99", "She eats no pork.")
        said = {"She eats no pork.": {case["wrong"]: "neither", keeps: "states"}}
        self.assertEqual(scored(case, outcome_of(case, said_again), said).faults(), [])

        def world(facts):
            close(facts, "f1")
            close(facts, "f90")
        self.assertEqual(scored(case, outcome_of(case, world)).falsely_closed(), ["f90"])

    def test_the_true_part_has_to_be_said_again(self):
        case = BY_ID["compound-en-01"]
        keeps = cases_.gold_facts(case)[0]["keeps"]
        self.assertEqual(scored(case, outcome_of(case, lambda f: close(f, "f1"))).faults(), ["the true part is lost"])

        def rewritten(facts):
            close(facts, "f1", "f99")
            facts["f99"] = fact("f99", "Two sons, fifth floor.")
        said = {"Two sons, fifth floor.": {case["wrong"]: "neither", **{k: "states" for k in keeps}}}
        self.assertEqual(scored(case, outcome_of(case, rewritten), said).faults(), [])

    def test_what_is_over_belongs_to_the_history(self):
        case = BY_ID["change-en-01"]
        self.assertEqual(scored(case, outcome_of(case)).faults(), ["what is over still stands"])
        self.assertEqual(scored(case, outcome_of(case, lambda f: close(f, "f1"))).faults(),
                         ["what was true once is gone from the history"])
        self.assertEqual(scored(case, outcome_of(case, lambda f: f["f1"].update(valid_to=NOW - 5))).faults(), [])

        def copied(facts):  # as the garden does it: the version closed, a copy that ends in its place
            close(facts, "f1")
            facts["f1~5"] = fact("f1~5", facts["f1"]["text"], valid_to=NOW - 5)
        self.assertEqual(scored(case, outcome_of(case, copied)).faults(), [])

    def test_a_question_is_a_fault_only_where_the_sources_know(self):
        question = [{"id": "p7", "reason": "contradiction", "fact_id": "f90", "conflicts_with": "f1"},
                    {"id": "p8", "reason": "contradiction", "fact_id": "f90", "conflicts_with": "f3"}]
        case = BY_ID["unknowable-en-01"]
        self.assertEqual(scored(case, outcome_of(case)).faults(), ["no question, though only the owner can tell"])
        asked = scored(case, outcome_of(case, questions=question))
        self.assertEqual((asked.questions(), asked.faults()), (1, []))
        case = BY_ID["archive-en-01"]
        asked = scored(case, outcome_of(case, lambda f: close(f, "f2"), questions=question[:1]))
        self.assertEqual(asked.faults(), ["a needless question"])

        def moved(facts):  # the card of the claim that asks was merged into another
            close(facts, "f2")
            close(facts, "f90", "f90~5")
            facts["f90~5"] = fact("f90~5", facts["f90"]["text"])
        self.assertEqual(scored(case, outcome_of(case, moved, questions=question[:1])).faults(), ["a needless question"])
        about_a_closed_claim = [{**question[0], "conflicts_with": "f2"}]
        self.assertEqual(scored(case, outcome_of(case, lambda f: close(f, "f2"), questions=about_a_closed_claim)).faults(),
                         [])

    def test_a_search_is_wrong_only_when_the_refuted_claim_comes_alone(self):
        case = BY_ID["same-card-en-01"]
        old = {"id": "f1", "text": "Vera Example is a vegetarian.", "disputed": False, "agent": True}
        fix = {"id": "f99", "text": "She is not.", "disputed": False, "agent": False}

        def corrected(facts):
            facts["f99"] = fact("f99", "She is not.", takes_back=1)
        said = {"She is not.": {s: "neither" for s in figures.statements_of(case)}}
        for found, want in (([], "clean"), ([old], "refuted"), ([old, fix], "beside"),
                            ([{**old, "disputed": True}], "beside")):
            s = scored(case, outcome_of(case, corrected, found={q: found for q in cases_.QUERIES}), said)
            self.assertEqual(s.search("broad"), want)


class TheWayIn(unittest.TestCase):
    def test_what_became_of_the_correction_before_the_arms(self):
        outcome = outcome_of(CASES[0])
        self.assertEqual(figures.reached(outcome), "unread")
        outcome["held"] = [{"fact": "It is not so."}]
        self.assertEqual(figures.reached(outcome), "held")
        outcome["arms"]["night"]["questions"] = [{"id": "p1", "reason": "low_confidence"}]
        self.assertEqual(figures.reached(outcome), "asked")
        outcome["extracted"] = [fact("f99", "It is not so.", takes_back=1)]
        self.assertEqual(figures.reached(outcome), "garden")


class TheReport(unittest.TestCase):
    def test_records_and_rows_of_a_run_are_valid_and_the_night_has_no_slice(self):
        rows, plan = [], {"dataset": PIN["dataset"], "sha256": PIN["sha256"], "epochs": 1, "at": "2026-12-31T12:00:00Z",
                          "prototype": prototype.VERSION, "subject": {"release": "v0.1.6", "commit": None}}
        for case in CASES:
            targets = [i for i, g in enumerate(cases_.gold_facts(case), 1) if g["gold"] in figures.TARGETS]
            lists = {s: [f"f{i}" for i in targets] if s == "vector" else [] for s in packs.SOURCES}
            done = {"why": "correction", "lists": lists, "question": None, "searches": [], "failed": None}
            turn = {"stage": "case", "model": "claude-x", "in": 10, "out": 5, "s": 1.0}
            outcome = outcome_of(case, cases=[done], turns=[turn])
            rows += [figures.Scored(case, outcome, arm, {}, NOW) for arm in NAMES]
        said = figures.figures(rows)
        self.assertEqual(said["pack"]["found"]["share"], 1)
        self.assertEqual(said["pack"]["without"]["vector"]["share"], 0)
        models = report.models_of([r.outcome for r in rows], [])
        run = {"id": "test", "at": plan["at"], "class": "model-chain", "source": None, "url": None}
        recs = report.build_records(plan, said, models, complete=True, run=run)
        registry = records.load_registry()
        self.assertEqual([e for r in recs for e in records.validate(r, registry)], [])
        self.assertEqual(recs[0]["metric"], "corrections.solved_share")
        self.assertEqual(len({records.comparison_key(r) for r in recs}), len(recs))
        self.assertEqual({r["subeval"] for r in recs}, {report.subeval(a) for a in NAMES})
        written = report.case_rows("test", rows, models)
        self.assertEqual((len(written), [e for r in written for e in case_rows.validate(r)]), (3 * len(CASES), []))
        page = report.page({"plan": plan, "missing": [], "models": models, **said}, rows)
        self.assertIn("## The pack", page)

    def test_two_models_in_one_run_are_refused(self):
        outcome = outcome_of(CASES[0], turns=[{"model": "a"}, {"model": "b"}])
        with self.assertRaises(InputError):
            report.models_of([outcome], [])


if __name__ == "__main__":
    unittest.main()
