"""`same-person/same_person.py`: the committed set, the scoring and the records, without a garden or a model."""

import copy
import hashlib
import importlib.util
import json
import socketserver
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler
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
            if c["class"] in ("namesake-mixed", "two-in-one", "two-in-one-soft", *sp.OUT_OF_SIGHT):
                self.assertGreater(len(sp.names_of(c["a"])), 1, c["id"])

    def test_the_kept_cases_of_the_second_set_open_this_one_unchanged(self):
        # 118 cases without undecidable-ru-04, which was dropped, and the two whose class and id changed
        with open(sp.CASES, "rb") as f:
            kept = b"".join(line for line in (f.readline() for _ in range(117)) if b'-hidden-new-' not in line)
        self.assertEqual(hashlib.sha256(kept).hexdigest(), "74ea435597601f94ac9b2c4bd4108a786c55cef2e72d7770d1d79671adc001b5")

    def test_both_people_of_a_soft_case_are_in_sight(self):
        for c in self.cases:
            if c["class"] == "two-in-one-soft":
                self.assertEqual({f.get("as") for f in sp.newest(c["a"])}, {f.get("as") for f in c["a"]["facts"]}, c["id"])
                self.assertLessEqual(len(c["a"]["facts"]), sp.SHOWN_FACTS, c["id"])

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


class Order(unittest.TestCase):
    ITEMS = [{"a": {"entity": f"a{n}"}, "b": {"entity": f"b{n}"}} for n in range(30)]

    def test_a_seed_fixes_the_order_whatever_the_garden_s_was(self):
        first = sp.reordered(self.ITEMS, 1)
        self.assertEqual(first, sp.reordered(self.ITEMS[::-1], 1))
        self.assertNotEqual(first, sp.reordered(self.ITEMS, 2))
        self.assertNotEqual(first, self.ITEMS)
        self.assertCountEqual([i["a"]["entity"] for i in first], [i["a"]["entity"] for i in self.ITEMS])

    def test_the_relay_reorders_merge_take_and_passes_the_rest(self):
        class Garden(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                known = self.path == "/v1/merge_take"
                data = json.dumps({"items": Order.ITEMS} if known else {"error": self.path}).encode()
                self.send_response(200 if known else 404)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass
        with tempfile.TemporaryDirectory() as tmp:
            servers = [socketserver.ThreadingUnixStreamServer(f"{tmp}/g", Garden), sp.Reorder(f"{tmp}/r", f"{tmp}/g", 7)]
            for s in servers:
                s.daemon_threads = True
                threading.Thread(target=s.serve_forever, daemon=True).start()
            try:
                got = []
                for path in ("/v1/merge_take", "/v1/other"):
                    conn = sp.UnixHTTP(f"{tmp}/r", 10)
                    conn.request("POST", path, "{}", {"Content-Type": "application/json"})
                    answer = conn.getresponse()
                    got.append((answer.version, answer.status, json.loads(answer.read())))
                    conn.close()
            finally:
                for s in servers:
                    s.shutdown()
                    s.server_close()
        self.assertEqual(got, [(11, 200, {"items": sp.reordered(self.ITEMS, 7)}),
                               (11, 404, {"error": "/v1/other"})])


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
        separate = sum(c["gold"] == "separate" and c["class"] not in sp.OUT_OF_SIGHT for c in self.cases)
        mixed = sum(c["class"] == "two-in-one" for c in self.cases)
        self.assertEqual(value["gardener.false_merge_share", "{}"], (round(mixed / (2 * separate), 6), 2 * separate))
        self.assertEqual(value["gardener.false_merge_share", '{"class": "two-in-one"}'], (0.5, 2 * mixed))
        self.assertEqual(value["gardener.false_merge_share", '{"class": "two-in-one-hidden"}'][0], 1.0)
        self.assertEqual(value["gardener.false_merge_share", '{"class": "two-in-one-hidden-new"}'][0], 0.0)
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
