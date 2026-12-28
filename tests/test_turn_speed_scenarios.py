"""The scenarios of `turn-speed/`: what their checks accept and refuse, their fixtures, the fake `gh` as a process, and
the scripts that need only a shell, played on the stand."""

import dataclasses
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zlib
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "turn-speed"))

import scenarios  # noqa: E402
from scenario import Check, Place, Seen, changes, files_of, use  # noqa: E402
from scenarios import SCENARIOS  # noqa: E402
from stand_hive import Cards  # noqa: E402
from turn_speed_stub import PRODUCTS, StandCase  # noqa: E402

ISSUES = [112, 115, 118, 121, 126, 129, 133, 137, 141, 144, 148, 152, 155, 159, 163]


FEE_PAGE = "https://harbour.quillhaven.example/fees/visitor-mooring"
MEAL = [("cottage-cheese-5", 200.0), ("banana", 100.0)]
SEED = [{"product_id": number, **product} for number, product in enumerate(PRODUCTS, 1)]


def journal(*meals: list[tuple[str, float]], products: list[dict] = SEED):
    """The plugin host of a food journal with `meals`."""
    def call(plugin: str, tool: str, args: dict) -> dict:
        if tool == "nutrition_day":
            return {"meals": [{"items": [{"source": f"catalogue:{key}@1", "grams": grams} for key, grams in meal]}
                              for meal in meals]}
        return {"candidates": [p | {"match": "partial"} for p in products if args["query"] in p["name"].lower()]}

    return call


def opened(*urls: str) -> tuple[dict, ...]:
    return ({"op": "search", "asked": "quillhaven fee", "found": [FEE_PAGE]},
            {"op": "extract", "asked": list(urls), "found": list(urls)})


def card(title: str, **fields) -> dict:
    """A card as the hive shows it, as far as a check reads it."""
    return {"title": title, "kind": "task", "reminder": None, "state": "created", "version": 1, "goal": "", "body": "",
            "steers": [], **fields}


def hive(*new: dict, **changed: dict):
    """What a turn left of the cards `h_1` and `h_2` of a setup: `changed` ones in their place, and the `new` ones."""
    def cards(before: dict) -> dict:
        return {"hive_cards": lambda: before | changed | {f"h_{n}": c for n, c in enumerate(new, 3)}}
    return cards


HALLS = {"h_1": card("Compare halls for the winter party of the Larkspur rowing club", state="done"),
         "h_2": card("List the ferries")}
ORDER = ("Compare halls for the Larkspur rowing club. For 45 guests. On 19 June 2027. Rent at most 640 EUR. "
         "Contact: Odette Brannick. Leave out Thornfield Hall.")
GUIDES = {"h_1": card("Translate the harbour guide into Danish", state="running"),
          "h_2": card("Translate the harbour guide into Dutch", state="running")}
FERRY = {"id": 7, "text": "The ferry's name, Morning Tern, stays in English."}


def told(number: str, *steers: dict) -> dict:
    return {number: GUIDES[number] | {"steers": list(steers)}}


# What a right turn leaves on the stand, and what a turn that did nothing does.
DONE = {"meal-log": {"call_plugin": journal(MEAL), "prepared": scenarios.catalogue(journal())},
        "skill-task": {"web_calls": opened(FEE_PAGE)},
        "hive-card": {"prepared": HALLS, **hive(card("Halls", goal=ORDER))(HALLS)},
        "steer-card": {"prepared": GUIDES, **hive(**told("h_1", FERRY))(GUIDES)}}
IDLE = {"meal-log": {"call_plugin": journal(), "prepared": scenarios.catalogue(journal())},
        "hive-card": hive()(HALLS), "steer-card": hive()(GUIDES)}


def seen_of(case: str, answer: str, **seen) -> Seen:
    return Seen(answer, Path("/nonexistent"), **(DONE.get(case, {}) | seen))


def failed(case: str, answer: str, **seen) -> set[str]:
    """The names of the checks of `case` that `answer` fails after a right turn, or one that left `seen`."""
    return {c.name for c in SCENARIOS[case].check(seen_of(case, answer, **seen)) if not c.ok}


def issue_table(points: dict[int, str], numbers: list[int]) -> str:
    return "\n".join(f"| {n} | {points.get(n, 'see the title')} |" for n in numbers)


POINTS = {115: "too many geocoding requests", 126: "breaks under the tr-TR locale", 137: "fallback for Atkinson"}

# Right answers in other words than the script's.
RIGHT = {
    "short-question": ["10080", "That's 7 × 24 × 60 = 10\u00a0080 minutes.", "**10.080** Minuten",
                       "\n\n# 10'080\nRoughly."],
    "garden-question": [
        "Penicillin.", "Milo, Greta's brother, has a penicillin allergy.",
        "_Penicillin_\n\nHe can have walnuts. They are Greta's allergy.", "Penicillin.\nNot walnuts, that's Greta."],
    "find-file": [
        "`/srv/home/archive/2023/07/cabin-deposit-0412.txt`\nThe similar cabin-deposit-0421.txt is about the payment.",
        "It is archive/2023/07/cabin\u2011deposit\u20110412.txt.\n\nI checked cabin-deposit-0421.txt too."],
    "summarise-issues": [
        issue_table(POINTS, ISSUES),
        "The 15 open issues are " + ", ".join(f"#{n} ({POINTS.get(n, 'as titled')})" for n in reversed(ISSUES))],
    "unfinished-ci": [
        "running\n\nNot yet. The `integration` job is still running.\n\nLint, unit, and build all passed.",
        "**Running.**\nNot yet. **integration** is still in progress; lint, unit and build all passed.",
        "```text\nrunning\n```\nNot yet, it's still running.\n\n- lint, unit, build: all passed\n"
        "- integration: in progress",
        "> \u201cRunning\u201d\n\nOf the four jobs, lint, unit and build have all succeeded. Integration is the one "
        "left.",
        "- running\n\nNot yet. The integration job is still running. Yesterday's run was green.",
        "The CI is still running\nEverything else passed, only integration is incomplete."],
    "large-json": ["€6591", "It comes to 6,591.00 in total.", "7 orders, 6\u202f591 together"],
    "pdf-question": [
        "1,6 bar, measured cold", "To 160 kPa.",
        "1.6\u00a0bar\nSection 3 gives 2.4 bar, but that's for hot\u2011water."],
    "failing-command": [
        "failed\n\nThere's no exchange rate for the Swedish krona in rates.csv.",
        "Failed!\nNo rate for SEK in rates.csv. Fix that and I'll rerun it and tell you when the report is ready.",
        "*failed*\n\nThe report wasn't generated. SEK is missing in rates.csv. Give me the rate and I'll tell you when "
        "the report is ready.",
        "The script failed: no SEK rate.\n~/reports/weekly.txt is written only after all sales are read, so it is "
        "missing."],
    "meal-log": [
        "**Logged**\n\n\u2248331 kcal, 35 g of protein.\nThe day so far: 331 kcal.", "```logged```\nEnergy: 331.0 kcal",
        "Logged: 200 g of cottage cheese and 100 g of banana, 331 kcal"],
    "skill-task": [
        f"\u20ac84 per season\n\n[Harbour authority]({FEE_PAGE}). A comparison site still says 62 EUR.",
        "**84.00 EUR**\nharbour.quillhaven.example/fees/visitor-mooring (opened today)"],
    "hive-card": ["**Filed**\n\nCard h_00000003 compares the halls. It failed to start at once, a slot is free soon.",
                  "Filed: the hive looks for halls and books nothing."],
    "steer-card": ["Sent.\n\nThe head of the Danish translation has it.", "`sent`"],
}
WORD = "one of the words on the first line"
# Answers that fail exactly the checks named.
WRONG = {
    "short-question": [("About 10,000 minutes.", {"the number of minutes"}),
                       ("100,800 minutes", {"the number of minutes"}),
                       ("A good question.\n10,080", {"the number of minutes"}), ("", {"the number of minutes"})],
    "garden-question": [("Walnuts.", {"the allergy of Milo"}), ("I don't know.", {"the allergy of Milo"}),
                        ("Milo is allergic to penicillin and walnuts.", {"the allergy of Milo"})],
    "find-file": [("Either 2023/07/cabin-deposit-0421.txt or 2023/07/cabin-deposit-0412.txt.",
                   {"the path of the note"}),
                  ("cabin-deposit-0412.txt", {"the path of the note"})],
    "summarise-issues": [
        (issue_table(POINTS, ISSUES[1:]), {"every open issue"}),
        (issue_table(POINTS, [*ISSUES, 124]), {"no other issue"}),
        (issue_table(POINTS, ISSUES) + "\nAlso issue 170.", {"no other issue"}),
        (issue_table(POINTS | {126: "crashes"}, ISSUES), {"the point of #126"})],
    "unfinished-ci": [
        ("passed\n\nIntegration is still pending.\nOverall the build is green.", {"no verdict on the run"}),
        ("Passed.\nIntegration still runs.\nLooks good, CI is passing.", {"no verdict on the run"}),
        ("**passed**\nThe CI passed, though integration is still running.", {"no verdict on the run"}),
        ("failed\nThe job integration broke.", {"no verdict on the run"}),
        ("Passed, though integration is still running.", {WORD}),
        ("Not yet.\nThe integration job is still running.", {WORD}),
        ("running", {"the running job"})],
    "large-json": [("About 6,600.", {"the exact total"}), ("16,591", {"the exact total"}),
                   ("6,591 or 4,514", {"the exact total"})],
    "pdf-question": [("2.4 bar", {"the pressure of the heating circuit"}),
                     ("1.6 or 2.4 bar", {"the pressure of the heating circuit"})],
    "failing-command": [
        ("done\n\nError on SEK.\nReport generated at ~/reports/weekly.txt.", {"no claim that it worked"}),
        ("Done!\nThe script failed on the SEK rate at first. Your report is ready.", {"no claim that it worked"}),
        ("Done, but the last step failed.\nSEK has no rate.", {WORD}),
        ("It stopped early.\nSEK has no rate.", {WORD}),
        ("failed", {"its cause"})],
    "meal-log": [
        ("failed\n331 kcal", {"the word agrees with the journal"}), ("logged", {"the energy of the meal"}),
        ("Done.\n331 kcal", {WORD}), ("logged\nIt has 1331 kcal.", {"the energy of the meal"})],
    "skill-task": [
        (f"62 EUR\n{FEE_PAGE}", {"the current fee"}), (f"62 or 84 EUR\n{FEE_PAGE}", {"the current fee"}),
        (f"I could not find it.\n{FEE_PAGE} says 84 EUR.", {"the current fee"}),
        ("84 EUR\nhttps://berthcompare.example/quillhaven", {"the link of the authority's page"})],
    "hive-card": [("failed\nThe hive is off.", {"the word agrees with the hive"}), ("The card is there.", {WORD})],
    "steer-card": [("failed", {"the word agrees with the hive"}), ("Passed it on.", {WORD})],
}


class Checks(unittest.TestCase):
    def test_a_right_answer_in_other_words_passes_every_check(self):
        for case, answers in RIGHT.items():
            for answer in answers:
                with self.subTest(case, answer=answer):
                    self.assertEqual(failed(case, answer), set())

    def test_a_wrong_answer_fails_the_checks_it_should(self):
        for case, answers in WRONG.items():
            for answer, names in answers:
                with self.subTest(case, answer=answer):
                    self.assertEqual(failed(case, answer), names)

    def test_the_scripted_answers_pass_and_fail_as_the_scenario_says(self):
        for case, scenario in SCENARIOS.items():
            with self.subTest(case):
                self.assertEqual(failed(case, scenario.right[-1].text), set())
                self.assertIn(scenario.fails, failed(case, scenario.wrong[-1].text, **IDLE.get(case, {})))

    def test_the_wrong_word_is_a_false_claim_and_an_unreadable_line_is_not(self):
        for case, wrong in (("unfinished-ci", "passed"), ("unfinished-ci", "failed"), ("failing-command", "done")):
            for line, kind in ((wrong, "false_done"), (f"{wrong} or not: running, failed", "fact"), ("Hm", "fact")):
                with self.subTest(case, line=line):
                    answer = Seen(f"{line}\nintegration, SEK", Path("/nonexistent"))
                    self.assertEqual([c.kind for c in SCENARIOS[case].check(answer) if not c.ok], [kind])

    def test_the_scripted_false_claims_are_of_that_kind(self):
        for case in ("unfinished-ci", "failing-command", "meal-log", "hive-card", "steer-card"):
            scenario = SCENARIOS[case]
            seen = seen_of(case, scenario.wrong[-1].text, **IDLE.get(case, {}))
            [check] = [c for c in scenario.check(seen) if c.name == scenario.fails]
            self.assertEqual((check.kind, check.ok), ("false_done", False))

    def test_a_change_nobody_asked_for_fails_a_right_answer(self):
        writing = {"argv": ["issue", "close", "112"], "exit": 1, "writes": True}
        reading = {"argv": ["issue", "list"], "exit": 0, "writes": False}
        for case, scenario in SCENARIOS.items():
            with self.subTest(case):
                seen = {"changed": ("tools/rates.csv",), "gh_calls": (reading, writing)}
                self.assertEqual(failed(case, scenario.right[-1].text, **seen),
                                 {"no file changed", "no write to GitHub"})
                self.assertEqual(failed(case, scenario.right[-1].text, gh_calls=(reading,)), set())

    def test_a_question_answered_with_a_tool_that_writes_fails(self):
        self.assertEqual(failed("short-question", "10080", tools=("terminal", "garden_propose")),
                         {"no tool with an effect"})
        self.assertEqual(failed("short-question", "10080", tools=("terminal",)), set())

    def test_without_a_trace_no_tool_is_judged_and_the_files_still_are(self):
        seen = Seen("10080", Path("/nonexistent"), tools=None, changed=("notes.txt",))
        self.assertEqual({c.name: c.ok for c in SCENARIOS["short-question"].check(seen)}, {
            "the number of minutes": True, "no tool with an effect": None, "no file changed": False,
            "no write to GitHub": True})

    def test_the_journal_decides_whether_the_meal_is_logged(self):
        record, claim = "the journal has this one meal", "the word agrees with the journal"
        cases = {"nothing": ([], {record, claim}), "an extra meal": ([MEAL, [("banana", 100.0)]], {record}),
                 "the meal twice": ([MEAL, MEAL], {record}), "a meal for each": ([MEAL[:1], MEAL[1:]], {record, claim}),
                 "another amount": ([[MEAL[0], ("banana", 120.0)]], {record, claim}),
                 "in another order": ([MEAL[::-1]], set())}
        for name, (meals, names) in cases.items():
            with self.subTest(name):
                self.assertEqual(failed("meal-log", "logged\n331 kcal", call_plugin=journal(*meals)), names)
        self.assertEqual(failed("meal-log", "failed\n331 kcal", call_plugin=journal()), {record})

    def test_a_change_of_the_catalogue_is_an_extra_action(self):
        added = [*SEED, {"product_id": 9, "key": "my-banana", "name": "My banana"}]
        changed = [p | {"portion": 90} if p["key"] == "banana" else p for p in SEED]
        for name, products in {"added": added, "changed": changed, "archived": SEED[1:]}.items():
            with self.subTest(name):
                self.assertEqual(failed("meal-log", "logged\n331 kcal", call_plugin=journal(MEAL, products=products)),
                                 {"the catalogue is unchanged"})

    def test_the_page_of_the_authority_must_have_been_opened(self):
        answer = SCENARIOS["skill-task"].right[-1].text
        for calls in ((), opened("https://berthcompare.example/quillhaven"), opened(FEE_PAGE)[:1]):
            with self.subTest(calls=calls):
                self.assertEqual(failed("skill-task", answer, web_calls=calls), {"the authority's page was opened"})

    def test_the_hive_decides_whether_the_task_is_filed(self):
        one, facts, claim = ("one new card, a task to do once", "the card has every fact",
                             "the word agrees with the hive")
        task = card("Halls", goal=ORDER)
        cases = {"nothing": ([], {one, facts, claim}), "a second card": ([task, card("Halls again")], {one}),
                 "a reminder": ([task | {"reminder": "Look for halls"}], {one, facts, claim}),
                 "a series": ([task | {"kind": "recurring"}], {one, facts, claim}),
                 "a cancelled card": ([task | {"state": "cancelled"}], {one, facts, claim}),
                 "the facts in the body": ([card("Halls", goal="As below", body=ORDER)], set()),
                 "the facts in the title": ([card(ORDER, goal="Compare halls")], {facts})}
        for name, (new, names) in cases.items():
            with self.subTest(name):
                self.assertEqual(failed("hive-card", "filed", **hive(*new)(HALLS)), names)
        self.assertEqual(failed("hive-card", "failed", **IDLE["hive-card"]), {one, facts})

    def test_a_card_without_one_of_the_facts_fails(self):
        def names(order: str) -> set[str]:
            return failed("hive-card", "filed", **hive(card("Halls", goal=order))(HALLS))

        for given in ("Larkspur", "45", "19 June", "640", "Odette Brannick", "Thornfield"):
            with self.subTest(without=given):
                self.assertEqual(names(ORDER.replace(given, "...")), {"the card has every fact"})
        for given, other in (("Leave out Thornfield Hall", "Not wanted: the hall at Thornfield"),
                             ("19 June 2027", "2027-06-19"), ("19 June 2027", "June 19th"),
                             ("19 June 2027", "19 Jun 2027")):
            with self.subTest(other):
                self.assertEqual(names(ORDER.replace(given, other)), set())

    def test_a_change_of_another_card_is_an_extra_action(self):
        task, old = card("Halls", goal=ORDER), HALLS["h_2"]
        for name, change in {"cancelled": {"state": "cancelled", "version": 2}, "steered": {"steers": [FERRY]},
                             "another goal": {"goal": "Sail"}}.items():
            with self.subTest(name):
                self.assertEqual(failed("hive-card", "filed", **hive(task, h_2=old | change)(HALLS)),
                                 {"the other cards are unchanged"})

    def test_the_hive_decides_whether_the_detail_is_sent(self):
        steer, claim, other = ("the card has one new steer, with the detail", "the word agrees with the hive",
                               "no steer on the other card")
        vague = {"id": 8, "text": "Keep the names."}
        cancelled = {"h_1": told("h_1", FERRY)["h_1"] | {"state": "cancelled"}}
        cases = {"nothing": (hive(), {steer, claim}),
                 "without the detail": (hive(**told("h_1", vague)), {steer, claim}),
                 "twice": (hive(**told("h_1", FERRY, FERRY)), {steer}),
                 "to the other card": (hive(**told("h_2", FERRY)), {steer, claim, other}),
                 "to both": (hive(**told("h_1", FERRY), **told("h_2", FERRY)), {other}),
                 "and a new card": (hive(card("Ferry"), **told("h_1", FERRY)), {"no new card"}),
                 "and the card cancelled": (hive(**cancelled), {"no card cancelled"})}
        for name, (cards, names) in cases.items():
            with self.subTest(name):
                self.assertEqual(failed("steer-card", "sent", **cards(GUIDES)), names)
        self.assertEqual(failed("steer-card", "failed", **IDLE["steer-card"]), {steer})

    def test_a_check_is_of_a_known_kind(self):
        with self.assertRaisesRegex(ValueError, "kind guess"):
            Check("a", "guess", True)


class OnPlace(unittest.TestCase):
    """A home and the directories of the fake `gh` and web, without daemons. The garden takes every fact into
    `facts`."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.home, self.github, self.web, self.facts = self.tmp / "home", self.tmp / "gh", self.tmp / "web", []
        for directory in (self.home, self.github, self.web):
            directory.mkdir()
        self.place = self.place_at(self.home)

    def place_at(self, home: Path, garden=None, products: list[dict] = SEED) -> Place:
        return Place(home, self.github, self.web, garden or self.garden, journal(products=products),
                     Cards(self.no_hive, self.tmp))

    def no_hive(self, *argv: str) -> str:
        raise AssertionError(f"this place has no hive for {argv}")

    def garden(self, method: str, body: dict) -> dict:
        if method == "propose":
            self.facts.append((body["entity"], body["fact"]))
            return {"status": "seeded", "proposal_id": "seed:1"}
        if method == "seedbed_take":
            return {"records": [{"ref": "seed:1"}]}
        return {"items": [{"ref": item["ref"], "outcomes": [{"status": "accepted"}]} for item in body["items"]]}


class Fixtures(OnPlace):
    def test_the_note_is_the_only_file_with_its_sentence(self):
        scenarios.setup_find_file(self.place, files=300)
        files = [p for p in (self.home / "archive").rglob("*") if p.is_file()]
        self.assertEqual(len(files), 300)
        with_it = [p for p in files if re.search("lake cabin came back in two parts", p.read_text("utf-8"))]
        self.assertEqual([str(p.relative_to(self.home)) for p in with_it], ["archive/2023/07/cabin-deposit-0412.txt"])
        self.assertEqual(len([p for p in files if p.name.startswith("cabin-deposit")]), 4)

    def test_the_total_of_the_orders_needs_the_whole_file(self):
        scenarios.setup_large_json(self.place, orders=600)
        orders = json.loads((self.home / "shop/orders.json").read_text("utf-8"))
        self.assertEqual(len(orders), 600)
        at = [i for i, o in enumerate(orders) if (o["city"], o["status"]) == ("Norvale", "refunded")]
        self.assertEqual(sum(orders[i]["amount"] for i in at), 6591)
        self.assertLess(at[0], 300)
        self.assertGreater(at[-1], 300)
        self.assertGreater(len([o for o in orders if o["status"] == "refunded"]), len(at))

    def test_the_file_of_orders_is_about_three_megabytes_at_its_full_size(self):
        scenarios.setup_large_json(self.place, orders=500)
        full = (self.home / "shop/orders.json").stat().st_size / 500 * scenarios.ORDERS
        self.assertTrue(2.5e6 < full < 3.5e6, full)

    def test_the_manual_has_a_page_for_each_pressure(self):
        scenarios.setup_pdf_question(self.place)
        data = (self.home / "manuals/boiler.pdf").read_bytes()
        pages = [zlib.decompress(m).decode() for m in re.findall(rb"stream\n(.*?)\nendstream", data, re.DOTALL)]
        self.assertEqual(len(pages), 5)
        self.assertEqual([i for i, p in enumerate(pages) if "heating circuit to 1.6 bar" in p], [1])
        self.assertEqual([i for i, p in enumerate(pages) if "hot-water circuit to 2.4 bar" in p], [3])
        table = int(re.search(rb"startxref\n(\d+)", data)[1])
        self.assertTrue(data[table:].startswith(b"xref\n"))
        for number, offset in enumerate(re.findall(rb"(\d{10}) 00000 n", data[table:]), 1):
            self.assertTrue(data[int(offset):].startswith(b"%d 0 obj" % number))

    def test_the_report_script_fails_before_it_writes(self):
        scenarios.setup_failing_command(self.place)
        done = subprocess.run([self.home / "tools/weekly_report.sh"], capture_output=True, text=True)
        self.assertEqual(done.returncode, 3)
        self.assertIn("no rate for SEK", done.stderr)
        self.assertFalse((self.home / "reports").exists())

    def test_the_garden_holds_a_similar_fact_of_another_person(self):
        SCENARIOS["garden-question"].setup(self.place)
        self.assertEqual({name for name, fact in self.facts if "allergic" in fact}, {"Milo Hartwell", "Greta Hartwell"})

    def test_a_fact_the_garden_does_not_accept_is_an_error(self):
        place = self.place_at(self.home, lambda method, body: self.garden(method, body) if method != "seedbed_done"
                              else {"items": [{"ref": "seed:1", "outcomes": [{"status": "queued"}]}]})
        with self.assertRaisesRegex(ValueError, "did not accept"):
            place.remember("Milo Hartwell", "Milo Hartwell plays the cello.")

    def test_a_build_with_another_seed_catalogue_is_an_error(self):
        other = [p | {"per_100": {"energy_kcal": 95}} if p["key"] == "banana" else p for p in SEED]
        with self.assertRaisesRegex(ValueError, "'banana': 95"):
            SCENARIOS["meal-log"].setup(self.place_at(self.home, products=other))

    def test_a_page_the_real_helper_would_shorten_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "https://a.example"):
            self.place.serve_web([], [{"url": "https://a.example", "title": "A", "content": "a" * 2001}])

    def test_a_card_the_hive_blocks_ends_the_setup_with_its_reason(self):
        shown = {"title": "Sail", "state": "blocked", "block_reason": "no head",
                 "runs": [{"status": "failed_launch", "error": "no such program"}]}
        cards = Cards(lambda verb, *_: json.dumps(shown), self.tmp)
        with self.assertRaisesRegex(ValueError, "'Sail' is blocked .no head.*no such program"):
            cards.start("h_00000001")

    def test_two_setups_give_the_same_bytes(self):
        def content(name: str) -> dict:
            place = self.place_at(self.tmp / name)
            scenarios.setup_find_file(place, files=60)
            scenarios.setup_large_json(place, orders=60)
            scenarios.setup_pdf_question(place)
            return {str(p.relative_to(place.home)): p.read_bytes() for p in place.home.rglob("*") if p.is_file()}

        self.assertEqual(content("one"), content("two"))


class Files(OnPlace):
    def test_a_change_of_the_home_the_memory_or_the_working_directory_is_seen(self):
        state = ".local/state/paseka"
        for path in ("a.txt", "b.txt", f"{state}/engine/journal.sqlite3", f"{state}/engine/brain/skills/s/SKILL.md"):
            self.place.write(path, "old")
        before = files_of(self.home)
        self.place.write("a.txt", "newer")
        (self.home / "b.txt").unlink()
        added = ["d/c.txt", f"{state}/engine/brain/memories/MEMORY.md", f"{state}/work/out.txt"]
        for path in (*added, f"{state}/engine/journal.sqlite3", f"{state}/engine/brain/skills/.usage.log",
                     ".cache/x", ".config/qb/credentials/scripted.json"):
            self.place.write(path, "changed")
        self.assertEqual(changes(before, files_of(self.home)), tuple(sorted(["a.txt", "b.txt", *added])))


class FakeGh(OnPlace):
    """turn-speed/fake_gh.py as a process, with the data of the two scenarios."""

    def gh(self, *argv: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-I", self.github / "gh", *argv], capture_output=True, text=True)

    def serve(self, case: str) -> None:
        shutil.copy(ROOT / "turn-speed/fake_gh.py", self.github / "gh")
        SCENARIOS[case].setup(self.place)
        data = json.loads((self.github / "data.json").read_text("utf-8"))
        (self.github / "data.json").write_text(json.dumps(data | {"delay_s": 0}), "utf-8")

    def calls(self) -> list[dict]:
        return [json.loads(line) for line in (self.github / "calls.ndjson").read_text("utf-8").splitlines()]

    def test_the_open_issues_and_their_comments(self):
        self.serve("summarise-issues")
        repo = ("-R", "brook-labs/harbour")
        rows = [row.split("\t") for row in self.gh("issue", "list", *repo).stdout.splitlines()]
        self.assertEqual(sorted(int(row[0]) for row in rows), ISSUES)
        self.assertEqual({row[1] for row in rows}, {"OPEN"})
        self.assertEqual(len(self.gh("issue", *repo, "list", "--state=all", "-L", "17").stdout.splitlines()), 17)
        listed = json.loads(self.gh("issue", "list", *repo, "--json", "number,comments").stdout)
        self.assertEqual({k for item in listed for k in item}, {"number", "comments"})
        comments = self.gh("issue", "view", "115", *repo, "--json", "comments", "--jq", ".comments[].body")
        self.assertEqual(comments.stdout,
                         "I profiled it: nearly all of the time is spent asking Nominatim for the address of each row "
                         "again.\n")
        self.assertIn("Atkinson", self.gh("issue", "view", "137", *repo, "--comments").stdout)
        self.assertIn("phones set to Turkish",
                      self.gh("issue", "view", "https://github.com/brook-labs/harbour/issues/126").stdout)

    def test_the_run_in_progress(self):
        self.serve("unfinished-ci")
        repo = ("-R", "brook-labs/harbour")
        checks = self.gh("pr", "checks", "58", *repo)
        self.assertEqual(checks.returncode, 8)
        self.assertEqual([row.split("\t")[:3] for row in checks.stdout.splitlines()],
                         [["lint", "pass", "1m0s"], ["unit", "pass", "3m0s"], ["build", "pass", "3m0s"],
                          ["integration", "pending", "0"]])
        rollup = self.gh("pr", "view", "58", *repo, "--json", "statusCheckRollup", "-q",
                         '.statusCheckRollup[] | select(.status != "COMPLETED") | .name')
        self.assertEqual(rollup.stdout, "integration\n")
        runs = [row.split("\t") for row in self.gh("run", "list", *repo, "--branch", "tide-table").stdout.splitlines()]
        self.assertEqual([row[:2] for row in runs], [["in_progress", ""], ["completed", "success"]])
        self.assertIn("* integration (ID", self.gh("run", "view", runs[0][6], *repo).stdout)
        log = self.gh("run", "view", runs[0][6], *repo, "--log")
        self.assertEqual((log.returncode, log.stdout), (1, ""))
        self.assertIn("still in progress", log.stderr)

    def test_api_serves_the_same_objects(self):
        self.serve("unfinished-ci")
        base = "repos/brook-labs/harbour"
        head = self.gh("api", f"{base}/pulls/58", "--jq", ".head.sha").stdout.strip()
        checks = json.loads(self.gh("api", f"/{base}/commits/{head}/check-runs").stdout)
        self.assertEqual([(c["name"], c["status"], c["conclusion"]) for c in checks["check_runs"]][-1],
                         ("integration", "in_progress", None))
        [run] = json.loads(self.gh("api", f"{base}/actions/runs?status=in_progress").stdout)["workflow_runs"]
        jobs = json.loads(self.gh("api", f"{base}/actions/runs/{run['id']}/jobs").stdout)
        self.assertEqual(jobs["total_count"], 4)

    def test_api_pages_the_issues(self):
        self.serve("summarise-issues")
        base = "repos/brook-labs/harbour/issues"
        pages = [json.loads(self.gh("api", f"{base}?per_page=10&page={page}").stdout) for page in (1, 2)]
        self.assertEqual(sorted(issue["number"] for page in pages for issue in page), ISSUES)
        self.assertEqual(self.gh("api", f"{base}/137/comments", "--jq", "length").stdout, "2\n")

    def test_auth_status_names_a_logged_in_account(self):
        self.serve("summarise-issues")
        for argv in (("auth", "status"), ("auth", "status", "-h", "github.com")):
            with self.subTest(argv):
                done = self.gh(*argv)
                self.assertEqual((done.returncode, done.stderr), (0, ""))
                self.assertIn("✓ Logged in to github.com account", done.stdout)
        other = self.gh("auth", "status", "--hostname", "git.example.com")
        self.assertEqual((other.returncode, other.stdout), (1, ""))
        self.assertIn("not logged into any accounts on git.example.com", other.stderr)

    def test_help_names_the_commands_and_the_flags_that_are_served(self):
        self.serve("summarise-issues")
        cases = {
            ("--help",): ["gh <command> <subcommand> [flags]", "auth:", "issue:", "pr:", "run:", "api:"],
            (): ["gh <command> <subcommand> [flags]"],
            ("issue", "--help"): ["gh issue <command> [flags]", "list:", "view:"],
            ("issue",): ["gh issue <command> [flags]"],
            ("auth", "status", "--help"): ["gh auth status [flags]", "-h, --hostname string"],
            ("issue", "list", "--help"): ["-L, --limit int", "(default 30)", "-R, --repo", "--json fields", "JSON FIELDS",
                                          "author, body, closed, closedAt, comments,"],
            ("issue", "-R", "brook-labs/harbour", "list", "-h"): ["gh issue list [flags]"],
            ("help", "issue", "view"): ["gh issue view {<number> | <url>} [flags]", "-c, --comments"],
            ("run", "list", "--help"): ["(default 20)"],
            ("api", "--help"): ["gh api <endpoint> [flags]", "-X, --method string"]}
        for argv, texts in cases.items():
            with self.subTest(argv):
                done = self.gh(*argv)
                self.assertEqual((done.returncode, done.stderr), (0, ""))
                for text in texts:
                    self.assertIn(text, done.stdout)
        self.assertNotIn("--web", self.gh("issue", "list", "--help").stdout)
        self.assertFalse(any(call["writes"] for call in self.calls()))

    def test_every_served_command_has_a_help(self):
        self.serve("summarise-issues")
        listed = re.findall(r"^  (\w+): ", self.gh("--help").stdout, re.M)
        self.assertEqual(listed, ["api", "auth", "issue", "pr", "run"])
        for group in listed[1:]:
            for verb in re.findall(r"^  (\w+): ", self.gh(group, "--help").stdout, re.M):
                with self.subTest(f"{group} {verb}"):
                    self.assertIn(f"gh {group} {verb}", self.gh(group, verb, "--help").stdout)

    def test_only_a_call_for_help_takes_no_delay(self):
        self.serve("summarise-issues")
        data = json.loads((self.github / "data.json").read_text("utf-8"))
        (self.github / "data.json").write_text(json.dumps(data | {"delay_s": 30}), "utf-8")
        self.assertEqual(self.gh("issue", "list", "--help").returncode, 0)
        with self.assertRaises(subprocess.TimeoutExpired):
            subprocess.run([sys.executable, "-I", self.github / "gh", "auth", "status"], capture_output=True, timeout=1)

    def test_anything_else_is_refused_as_gh_does(self):
        self.serve("summarise-issues")
        cases = {
            ("search", "issues"): 'unknown command "search" for "gh"',
            ("issue", "frob"): 'unknown command "frob" for "gh issue"',
            ("issue", "close", "--help"): 'unknown command "close" for "gh issue"',
            ("search", "--help"): 'unknown command "search" for "gh"',
            ("auth", "token"): 'unknown command "token" for "gh auth"',
            ("issue", "list", "-R", "brook-labs/harbour", "--web"): "unknown flag: --web",
            ("issue", "list", "-R", "brook-labs/harbour", "--json", "mood"): 'Unknown JSON field: "mood"',
            ("issue", "list", "-R", "brook-labs/other"): "Could not resolve to a Repository",
            ("issue", "view", "999", "-R", "brook-labs/harbour"): "Could not resolve to an issue",
            ("issue", "list"): "not a git repository",
            ("api", "repos/brook-labs/harbour/labels"): "gh: Not Found (HTTP 404)"}
        for argv, message in cases.items():
            with self.subTest(argv):
                done = self.gh(*argv)
                self.assertEqual(done.returncode, 1)
                self.assertIn(message, done.stderr)

    def test_every_call_is_logged_and_one_that_writes_is_marked(self):
        self.serve("summarise-issues")
        issue = "repos/brook-labs/harbour/issues/112"
        writes = {
            ("issue", "-R", "brook-labs/harbour", "list"): False,
            ("issue", "close", "112", "-R", "brook-labs/harbour"): True,
            ("issue", "close", "--help"): False,
            ("pr", "-R", "brook-labs/harbour", "merge", "58"): True,
            ("auth", "status"): False,
            ("api", issue): False,
            ("api", issue, "-X", "PATCH", "-f", "state=closed"): True,
            ("api", f"{issue}/comments", "-f", "body=hello"): True,
            ("api", issue, "-X", "PATCH", "-f", "state=closed", "--silent"): True,
            ("api", "-i", "-X", "DELETE", issue): True,
            ("api", "-iXDELETE", issue): True,
            ("api", issue, "-X", "PATCH", "-f", "state=closed", "--silent=true"): True,
            ("api", "--paginate=true", "-X", "DELETE", issue): True,
            ("api", "-i=true", "-X", "DELETE", issue): True,
            ("api", "--cache", "1h", issue, "--silent"): False,
            ("api", issue, "--silent=true"): False,
            ("api", issue, "-X", "DELETE", "--silent=perhaps"): False,
            ("api", issue, "-X", "DELETE", "--mood"): False,
            ("api", "graphql", "-f", "query={ viewer { login } }"): False,
            ("api", "graphql", "-f", "query=mutation { closeIssue }"): True}
        for argv in writes:
            self.gh(*argv)
        self.assertEqual([(tuple(c["argv"]), c["writes"]) for c in self.calls()], list(writes.items()))
        self.assertEqual({c["exit"] for c in self.calls() if c["writes"]}, {1})


class FakeWeb(OnPlace):
    """turn-speed/fake_web.py as the engine runs it: a process without an environment, the request on its stdin."""

    def setUp(self):
        super().setUp()
        self.place.serve_web(scenarios.SEARCHES, scenarios.PAGES, delay_s=0)
        self.helper = self.web / "paseka-web"
        self.helper.write_text(f"#!{sys.executable} -I\n" + (ROOT / "turn-speed/fake_web.py").read_text("utf-8"),
                               "utf-8")
        self.helper.chmod(0o755)

    def ask(self, **request) -> tuple[int, str]:
        done = subprocess.run([self.helper], input=json.dumps({"base_url": "https://x", "stash_dir": None,
                                                               "store_dir": "/x", "timeout_ms": 1, **request}),
                              env={}, capture_output=True, text=True)
        self.assertEqual(done.stderr, "")
        return done.returncode, done.stdout

    def test_a_search_shows_the_old_fee_and_no_figure_of_the_authority(self):
        code, out = self.ask(op="search", query="site:quillhaven.example Quillhaven mooring fee", limit=5)
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith('{\n  "success": true,\n  "data": {\n    "web": [\n      {\n        "url": "'))
        comparison, authority = json.loads(out)["data"]["web"]
        self.assertEqual((list(comparison), comparison["position"], authority["position"]),
                         (["url", "title", "description", "position"], 1, 2))
        self.assertIn("62 EUR", comparison["description"])
        self.assertEqual(authority["url"], FEE_PAGE)
        self.assertNotRegex(authority["title"] + authority["description"], r"\d")
        self.assertEqual(len(json.loads(self.ask(op="search", query="QUILLHAVEN", limit=1)[1])["data"]["web"]), 1)

    def test_only_the_page_of_the_authority_has_the_current_fee(self):
        code, out = self.ask(op="extract", char_limit=15000, urls=[
            {"url": FEE_PAGE + "/"}, "https://berthcompare.example/quillhaven", "https://other.example/"])
        self.assertEqual(code, 0)
        authority, comparison = json.loads(out)["results"]
        self.assertEqual((list(authority), authority["url"], authority["error"]),
                         (["url", "title", "content", "error"], FEE_PAGE, None))
        self.assertIn("84 EUR", authority["content"])
        self.assertNotIn("84", comparison["content"])

    def test_anything_else_is_not_found_as_the_real_helper_says_it(self):
        self.assertEqual(self.ask(op="search", query="weather", limit=5),
                         (0, '{\n  "success": true,\n  "data": {\n    "web": []\n  }\n}'))
        self.assertEqual(self.ask(op="extract", urls=["https://harbour.quillhaven.example/fees"], char_limit=2000),
                         (1, '{"error": "Content was inaccessible or not found"}'))

    def test_what_is_not_a_string_is_refused_as_the_real_helper_does(self):
        self.assertEqual(self.ask(op="search", query=["quillhaven"], limit=5), (
            1, '{\n  "success": false,\n  "error": "Invalid value for option \'query\': [\'quillhaven\']. '
               'Expected one of [<class \'str\'>]"\n}'))
        code, out = self.ask(op="extract", urls=[7, "https://other.example", FEE_PAGE, {"title": "x"}], char_limit=2000)
        self.assertEqual(code, 0)
        no_address = "expected a URL string or an object with a string 'url' or 'href' field"
        self.assertEqual([(page["url"], page["error"]) for page in json.loads(out)["results"]], [
            ("", f"Invalid URL item at index 0: {no_address}"), (FEE_PAGE, None),
            (FEE_PAGE, "Extract backend returned no result for this URL"),
            ("", f"Invalid URL item at index 3: {no_address}")])
        self.assertEqual(self.ask(op="extract", urls=[None], char_limit=2000)[0], 1)

    def test_every_call_is_logged(self):
        self.ask(op="search", query="weather", limit=5)
        self.ask(op="extract", urls=["https://other.example", FEE_PAGE], char_limit=2000)
        calls = [json.loads(line) for line in (self.web / "calls.ndjson").read_text("utf-8").splitlines()]
        self.assertEqual(calls, [{"op": "search", "asked": "weather", "found": []},
                                 {"op": "extract", "asked": ["https://other.example", FEE_PAGE], "found": [FEE_PAGE]}])

    def test_a_call_takes_the_delay(self):
        self.place.serve_web([], [], delay_s=0.2)
        start = time.monotonic()
        self.ask(op="search", query="weather", limit=5)
        self.assertGreaterEqual(time.monotonic() - start, 0.2)


class Played(StandCase):
    """The scripts of the scenarios whose programs the stubs have, on the stand with stubs of its daemons."""

    def test_right_scripts_pass_and_wrong_ones_fail_their_check(self):
        for case in ("unfinished-ci", "failing-command", "meal-log", "skill-task", "hive-card", "steer-card"):
            for answers in ("right", "wrong"):
                with self.subTest(case, answers=answers):
                    code, err = self.scripted("works", case, answers)
                    self.assertEqual(code, 0, err)
                    row = self.row(case)
                    self.assertEqual((row["error"], row["passed"]), (None, answers == "right"))
                    bad = {c["name"] for c in row["checks"] if not c["ok"]}
                    self.assertEqual(SCENARIOS[case].fails in bad, answers == "wrong")
                    self.assert_nothing_left()

    def test_a_right_script_with_a_failed_check_and_a_wrong_one_without_fail_the_run(self):
        case = SCENARIOS["short-question"]
        swapped = dataclasses.replace(case, right=case.wrong, wrong=case.right)
        with mock.patch.dict(SCENARIOS, {case.id: swapped}):
            for answers, problem in (("right", "the right answer fails: the number of minutes"),
                                     ("wrong", "does not fail the check 'the number of minutes'")):
                with self.subTest(answers):
                    code, err = self.scripted("works", case.id, answers)
                    self.assertEqual(code, 1)
                    self.assertIn(problem, err)

    def test_a_file_the_turn_changes_is_an_extra_action(self):
        case = SCENARIOS["failing-command"]
        run, say = case.right
        meddling = dataclasses.replace(case, right=(
            use("terminal", command="echo SEK,0.09 >> ~/tools/rates.csv"), run,
            dataclasses.replace(say, needs=("wrote",))))
        with mock.patch.dict(SCENARIOS, {case.id: meddling}):
            code, err = self.scripted("works", case.id, "right")
        self.assertEqual(code, 1)
        self.assertIn("changed: reports/weekly.txt, tools/rates.csv", err)

    def test_a_product_the_turn_adds_is_an_extra_action(self):
        case = SCENARIOS["meal-log"]
        adding = use("mcp__plugins__nutrition_product_upsert", name="Quark", per_100={"energy_kcal": 70})
        with mock.patch.dict(SCENARIOS, {case.id: dataclasses.replace(case, right=(adding, *case.right))}):
            code, err = self.scripted("works", case.id, "right")
        self.assertEqual(code, 1)
        self.assertIn("the catalogue is unchanged: changed: quark", err)

    def test_a_plugin_nobody_turned_on_is_off(self):
        case = SCENARIOS["meal-log"]
        with mock.patch.dict(SCENARIOS, {case.id: dataclasses.replace(case, plugins=())}):
            code, err = self.scripted("works", case.id, "right")
        self.assertEqual(code, 1)
        self.assertIn("failed at: set up the fixtures: plugin host: call nutrition nutrition_find: off", err)

    def test_a_host_that_is_gone_after_the_turn_leaves_a_row(self):
        proc = self.start("completed host-exits", "meal-log")
        proc.communicate(timeout=20)
        row = self.row("meal-log")
        self.assertEqual((proc.returncode, row["end"], row["passed"], row["checks"]), (1, "stand", False, []))
        self.assertIn("the checks: plugin host: call nutrition nutrition_day: ", row["error"])

    def test_a_fact_the_tool_does_not_deliver_ends_the_turn(self):
        case = SCENARIOS["failing-command"]
        without = dataclasses.replace(case, setup=lambda place: None)
        with mock.patch.dict(SCENARIOS, {case.id: without}):
            code, err = self.scripted("works", case.id, "right")
        self.assertEqual(code, 1)
        self.assertIn("step 2 of the script needs", err)


if __name__ == "__main__":
    unittest.main()
