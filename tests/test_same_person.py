"""`same-person/same_person.py`: the committed set, the scoring and the records, without a garden or a model."""

import copy
import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from evals_fixtures import WRAPPER  # puts the checkout root on sys.path

from evals import InputError, cases as case_rows, records  # noqa: E402

ROOT = Path(WRAPPER).resolve().parent
spec = importlib.util.spec_from_file_location("same_person", ROOT / "same-person" / "same_person.py")
sp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sp)

RUN = {"id": "r1", "at": "2026-12-24T00:00:00Z", "class": "model-stage", "source": None, "url": None}


def rows_of(cases, decide, epochs=2):
    return [sp.row_of("r1", c, e, {"decision": decide(c, e), "reason": "because"}, "model-a")
            for c in cases for e in range(epochs)]


class CommittedSet(unittest.TestCase):
    def setUp(self):
        self.cases = sp.load_cases(sp.CASES)

    def test_every_class_has_both_languages(self):
        self.assertEqual({(c["class"], c["lang"]) for c in self.cases},
                         {(k, lang) for k in sp.CLASSES for lang in sp.LANGS})

    def test_a_language_fits_one_merge_take(self):
        for lang in sp.LANGS:
            self.assertLessEqual(sum(c["lang"] == lang for c in self.cases), sp.MAX_PAIRS)

    def test_every_mixed_card_holds_a_second_person_under_another_name(self):
        for c in self.cases:
            if c["class"] in ("namesake-mixed", "two-in-one", sp.HIDDEN):
                self.assertGreater(len(sp.names_of(c["a"])), 1, c["id"])

    def test_the_first_set_opens_this_one_unchanged(self):
        with open(sp.CASES, "rb") as f:
            first = b"".join(f.readline() for _ in range(70))
        self.assertEqual(hashlib.sha256(first).hexdigest(),
                         "7f65828d7627dfb9523994112955232cd7c4362dcfb216fdfead1e6c7896d624")

    def test_no_name_stands_on_two_cards(self):
        names = [n for c in self.cases for side in "ab" for n in sp.names_of(c[side])]
        self.assertEqual(len(names), len(set(names)))


class LoadCases(unittest.TestCase):
    def rejects(self, change, pattern):
        case = copy.deepcopy(sp.load_cases(sp.CASES)[0])
        change(case)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cases.jsonl"
            path.write_text(json.dumps(case) + "\n", "utf-8")
            with self.assertRaisesRegex(InputError, pattern):
                sp.load_cases(path)

    def test_a_gold_that_is_not_the_class_s(self):
        self.rejects(lambda c: c.update(gold="same"), "gold")

    def test_an_id_of_another_class(self):
        self.rejects(lambda c: c.update(id="related-ru-01"), "id 'related-ru-01'")

    def test_a_second_name_that_would_survive_the_merge(self):
        self.rejects(lambda c: c["a"].update(facts=[{"from": "2026-01-01", "text": "x"},
                                                    {"from": "2026-01-01", "text": "y", "as": "Z"}]), "survive")

    def test_a_hidden_person_the_judge_would_see(self):
        self.rejects(lambda c: c.update({"id": "two-in-one-hidden-ru-01", "class": sp.HIDDEN}), "hidden person")

    def test_a_tie_where_the_judge_s_view_ends(self):
        self.rejects(lambda c: c["b"].update(facts=[{"from": "2026-01-01", "text": str(i)} for i in range(21)]),
                     "view ends")

    def test_a_bad_date(self):
        self.rejects(lambda c: c["b"]["facts"][0].update({"from": "2026-13-01"}), "YYYY-MM-DD")


class Scoring(unittest.TestCase):
    def setUp(self):
        self.cases = sp.load_cases(sp.CASES)
        self.by_id = {c["id"]: c for c in self.cases}

    def test_verdicts(self):
        for gold, decision, want in (
                ("separate", "same", ("fail", "false_merge")), ("separate", "different", ("pass", None)),
                ("separate", "unsure", ("pass", None)), ("same", "same", ("pass", None)),
                ("same", "different", ("fail", "missed_duplicate")), ("same", "unsure", ("fail", "missed_duplicate")),
                ("unsure", "unsure", ("pass", None)), ("unsure", "same", ("fail", "guessed_same")),
                ("unsure", "different", ("fail", "guessed_different")), ("unsure", "left", ("error", None)),
                ("separate", "left", ("error", None)), ("same", "left", ("error", None))):
            self.assertEqual(sp.verdict(gold, decision), want, (gold, decision))

    def test_the_judge_sees_the_newest_twenty_facts(self):
        card = {"name": "N", "facts": [{"from": f"2026-01-{d:02}", "text": str(d)} for d in range(1, 26)]}
        self.assertEqual(sp.shown(card), [str(d) for d in range(25, 5, -1)])

    def test_rows_and_records_are_valid_and_count_every_judgment(self):
        def decide(c, epoch):
            if c["class"] == "two-in-one":
                return "same" if epoch else "unsure"
            return "same" if c["gold"] == "same" or c["class"] == sp.HIDDEN else "different"
        rows = case_rows.checked(rows_of(self.cases, decide))
        turns = [{"model": "model-a", "in": 10, "out": 2, "system": "s"}]
        recs = sp.build_records(rows, self.by_id, turns, epochs=2, model="model-a", run=RUN,
                                dataset={"id": sp.DATASET, "sha256": "0" * 64, "subset": None, "origin": "synthetic"},
                                subject={"release": None, "commit": None}, setting={"prompt": "merge-v1"})
        registry = records.load_registry()
        self.assertEqual([e for r in recs for e in records.validate(r, registry)], [])
        value = {(r["metric"], json.dumps(r["slice"])): (r["value"], r["n"]) for r in recs}
        separate = sum(c["gold"] == "separate" and c["class"] != sp.HIDDEN for c in self.cases)
        mixed = sum(c["class"] == "two-in-one" for c in self.cases)
        self.assertEqual(value["gardener.false_merge_share", "{}"], (round(mixed / (2 * separate), 6), 2 * separate))
        self.assertEqual(value["gardener.false_merge_share", '{"class": "two-in-one"}'], (0.5, 2 * mixed))
        self.assertEqual(value["gardener.false_merge_share", '{"class": "two-in-one-hidden"}'][0], 1.0)
        self.assertEqual(value["gardener.duplicate_found_share", "{}"][0], 1.0)
        self.assertEqual(value["gardener.undecidable_unsure_share", "{}"][0], 0.0)
        self.assertEqual({r["status"] for r in recs}, {"measured"})

    def test_an_undecided_pair_leaves_the_shares_and_makes_the_run_partial(self):
        rows = rows_of(self.cases, lambda c, e: "left" if c["class"] == "two-in-one" else "different", 1)
        said, decided, total = sp.shares(rows, self.by_id, "separate")
        self.assertEqual((said, total - decided), (0, sum(c["class"] == "two-in-one" for c in self.cases)))
        recs = sp.build_records(rows, self.by_id, [], epochs=1, model="m", run=RUN, subject=None, setting={},
                                dataset={"id": sp.DATASET, "sha256": "0" * 64, "subset": None, "origin": "synthetic"})
        self.assertEqual({r["status"] for r in recs}, {"partial"})
        self.assertNotIn('{"class": "two-in-one"}', {json.dumps(r["slice"]) for r in recs})

    def test_a_cut_pass_is_set_aside_whole_and_run_again(self):
        calls = []

        def one(report, cassette):
            calls.append(report.name)
            report.write_text("half" if len(calls) == 1 else "whole", "utf-8")
            if len(calls) == 1:
                raise InputError("gateway overloaded")
            return ["whole"]
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(sp.whole_pass(one, Path(tmp), "ru-0", 1, wait_s=0), ["whole"])
            self.assertEqual({p.name: p.read_text("utf-8") for p in Path(tmp).iterdir()},
                             {"failed-pass-ru-0-0.jsonl": "half", "pass-ru-0.jsonl": "whole"})
            calls.clear()
            with self.assertRaises(InputError):
                sp.whole_pass(one, Path(tmp), "ru-1", 0, wait_s=0)

    def test_an_unknown_prompt_is_named_by_its_hash_and_two_prompts_are_refused(self):
        self.assertRegex(sp.prompt_name([{"system": "x"}]), r"^sha256:[0-9a-f]{12}$")
        with self.assertRaises(InputError):
            sp.prompt_name([{"system": "x"}, {"system": "y"}])


if __name__ == "__main__":
    unittest.main()
