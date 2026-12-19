"""The live-problem case sets through `registry check`, the list-frame rule scorer, `plan` and `privacy check`."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from evals_fixtures import ROOT, run_main, write_json, write_text

LIVE = ROOT / "live-cases"
LIST_FRAME = LIVE / "list-frame.jsonl"
CATALOG = LIVE / "catalog-match.json"


def sessions() -> list[dict]:
    return [json.loads(line) for line in LIST_FRAME.read_text("utf-8").splitlines()]


def clean_facts() -> dict[str, list[str]]:
    """Every required owner fact of the set, stated in its gold text, and nothing else."""
    return {s["id"]: [f["text"] for f in s["gold"]["owner_facts"]] for s in sessions()}


class Sets(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.live = self.tmp / "live-cases"
        shutil.copytree(LIVE, self.live)
        self.records = write_text(self.tmp, "none.jsonl", "")

    def check(self) -> tuple[int, str, str]:
        return run_main(["registry", "check", "--live-cases", str(self.live), "--records", self.records])

    def write_sessions(self, rows: list[dict], name: str = "list-frame.jsonl") -> None:
        write_text(self.live, name, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))

    def write_catalog(self, change) -> None:
        data = json.loads(CATALOG.read_text("utf-8"))
        change(data)
        write_json(self.live, "catalog-match.json", data)

    def assert_refused(self, file: str, fragment: str) -> None:
        code, _, err = self.check()
        self.assertEqual(code, 2, err)
        self.assertIn(file, err)
        self.assertIn(fragment, err)

    def test_committed_sets_pass_with_their_scenario_and_size(self):
        code, out, err = run_main(["registry", "check", "--records", self.records])
        self.assertEqual(code, 0, err)
        self.assertIn("catalog-match.json: s12, 5 case(s)", out)
        self.assertIn("list-frame.jsonl: s03, 5 case(s)", out)

    def test_a_set_names_one_known_scenario(self):
        self.write_sessions([dict(s, scenario="s99") for s in sessions()])
        self.assert_refused("list-frame.jsonl", "scenario 's99' is not in scenarios.toml")
        rows = sessions()
        rows[0]["scenario"] = "s04"
        self.write_sessions(rows)
        self.assert_refused("list-frame.jsonl", "the cases name scenarios s03, s04; a set names one")

    def test_a_gold_set_names_a_known_scenario_and_its_alias(self):
        self.write_catalog(lambda d: d.update(scenario="s99"))
        self.assert_refused("catalog-match.json", "scenario 's99' is not in scenarios.toml")
        self.write_catalog(lambda d: d.update(adr_id="plugin.nutrition.photo"))
        self.assert_refused("catalog-match.json", "adr_id 'plugin.nutrition.photo' is not an ADR-0125 alias of "
                                                  "scenario s12")

    def test_a_set_holds_3_to_5_cases(self):
        self.write_sessions(sessions()[:2])
        self.assert_refused("list-frame.jsonl", "2 case(s); a set holds 3 to 5")
        extra = dict(sessions()[0], id="list-frame-extra-ru")
        self.write_sessions(sessions() + [extra])
        self.assert_refused("list-frame.jsonl", "6 case(s); a set holds 3 to 5")
        self.write_catalog(lambda d: d.update(cases=d["cases"][:2]))
        self.assert_refused("catalog-match.json", "2 case(s); a set holds 3 to 5")

    def test_case_ids_are_unique_across_sets_and_carry_the_set_stem(self):
        self.write_sessions(sessions()[:3], name="list.jsonl")
        self.assert_refused("list.jsonl", "case list-frame-jobs-ru is a case of")
        (self.live / "list.jsonl").unlink()
        self.write_sessions(sessions()[:3] + sessions()[:1])
        self.assert_refused("list-frame.jsonl", "case list-frame-jobs-ru appears twice")
        self.write_catalog(lambda d: d["cases"][0].update(id="fillet-ru"))
        self.assert_refused("catalog-match.json", "id 'fillet-ru' is not catalog-match-<part>")

    def test_a_case_without_a_required_field_is_named(self):
        def without(key: str, gold_key: str | None = None):
            rows = sessions()
            if gold_key is None:
                del rows[1][key]
            else:
                del rows[1][key][gold_key]
            return rows

        session_cases = [
            (without("gold"), "case list-frame-jobs-en: missing keys gold"),
            (without("gold", "list_items"), "case list-frame-jobs-en: gold: missing keys list_items"),
            ([dict(s, lang="de") if i == 1 else s for i, s in enumerate(sessions())],
             "case list-frame-jobs-en: lang 'de' is not one of ru, en"),
            ([dict(s, turns=[]) if i == 1 else s for i, s in enumerate(sessions())],
             "case list-frame-jobs-en: turns is a non-empty list"),
        ]
        for rows, fragment in session_cases:
            with self.subTest(fragment=fragment):
                self.write_sessions(rows)
                self.assert_refused("list-frame.jsonl", fragment)
        self.write_sessions(sessions())

        def drop(key: str):
            return lambda d: d["cases"][2].pop(key)

        gold_cases = [
            (drop("input"), "case catalog-match-jacket-ru: missing keys input"),
            (lambda d: d["cases"][2]["gold"]["items"][0].pop("product"),
             "case catalog-match-jacket-ru: gold item 1: missing keys product"),
            (lambda d: d["cases"][2]["gold"].pop("items"),
             "case catalog-match-jacket-ru: gold is an object with items"),
        ]
        for change, fragment in gold_cases:
            with self.subTest(fragment=fragment):
                self.write_catalog(change)
                self.assert_refused("catalog-match.json", fragment)

    def test_a_file_of_another_form_is_refused(self):
        write_text(self.live, "notes.txt", "x\n")
        self.assert_refused("notes.txt", "a case set is a .jsonl of sessions or a .json of ADR-0125 gold")


class ScoreListFrame(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.out = self.dir / "rows.jsonl"

    def score(self, facts: dict) -> tuple[int, str, dict]:
        code, _, err = run_main(["cases", "score-list-frame", write_json(self.dir, "facts.json", facts),
                                 "--run", "synthetic-run", "--out", str(self.out)])
        rows = {}
        if self.out.exists():
            rows = {r["case"]: r for r in map(json.loads, self.out.read_text("utf-8").splitlines())}
        return code, err, rows

    def test_a_clean_extraction_passes_every_case_as_valid_rows(self):
        code, err, rows = self.score(clean_facts())
        self.assertEqual(code, 0, err)
        self.assertEqual({c: r["verdict"] for c, r in rows.items()}, dict.fromkeys(clean_facts(), "pass"))
        first = rows["list-frame-jobs-ru"]
        self.assertEqual((first["run"], first["subeval"], first["epoch"]),
                         ("synthetic-run", "gardener-schema.list-frame", 0))
        self.assertEqual(run_main(["cases", "validate", str(self.out)])[0], 0)

    def test_a_list_item_stored_as_an_owner_fact_fails_its_case(self):
        for s in sessions():
            for item in s["gold"]["list_items"]:
                with self.subTest(case=s["id"], item=item["text"]):
                    facts = clean_facts()
                    facts[s["id"]].append(f"Owner fact: {item['text']}")
                    code, err, rows = self.score(facts)
                    self.assertEqual(code, 0, err)
                    self.assertEqual(rows[s["id"]]["verdict"], "fail")
                    self.assertIn(f"list item stored as an owner fact: {item['text']!r}",
                                  rows[s["id"]]["explanation"])
                    self.assertEqual(sum(r["verdict"] == "fail" for r in rows.values()), 1)

    def test_a_missing_owner_fact_fails_its_case(self):
        for s in sessions():
            for need in s["gold"]["owner_facts"]:
                with self.subTest(case=s["id"], fact=need["text"]):
                    facts = clean_facts()
                    facts[s["id"]].remove(need["text"])
                    code, err, rows = self.score(facts)
                    self.assertEqual(code, 0, err)
                    self.assertEqual(rows[s["id"]]["verdict"], "fail")
                    self.assertIn(f"owner fact missing: {need['text']!r}", rows[s["id"]]["explanation"])

    def test_unknown_or_missing_case_ids_are_refused_and_nothing_is_written(self):
        unknown = dict(clean_facts(), **{"list-frame-other-en": []})
        missing = clean_facts()
        del missing["list-frame-suppose-ru"]
        for facts, fragment in ((unknown, "unknown case ids ['list-frame-other-en']"),
                                (missing, "missing case ids ['list-frame-suppose-ru']")):
            with self.subTest(fragment=fragment):
                code, err, rows = self.score(facts)
                self.assertEqual(code, 2)
                self.assertIn(fragment, err)
                self.assertFalse(self.out.exists())


class Committed(unittest.TestCase):
    def test_plan_refuses_the_list_frame_subeval_without_a_command(self):
        code, out, err = run_main(["plan", "--subeval", "gardener-schema.list-frame"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("sub-eval gardener-schema.list-frame has no runner command", err)

    def test_privacy_check_passes_on_the_tree(self):
        code, _, err = run_main(["privacy", "check"])
        self.assertEqual(code, 0, err)


if __name__ == "__main__":
    unittest.main()
