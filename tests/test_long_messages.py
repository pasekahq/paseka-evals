"""Long-message harness: chunk rules, fusion, schema of the example set, metrics on the fake."""

import json
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "long-messages")
SYNTH = os.path.join(ROOT, "..", "synth")
sys.path.insert(0, ROOT)

from lmeval import fusion, llm, metrics, slow, textrules, variants  # noqa: E402
from lmeval.garden import Fact, LexicalFake  # noqa: E402
import synthetic_set  # noqa: E402

RU = ("Давай вообще прикинем, как устроить полив теплицы на даче. Ну короче рассада приезжает в апреле, "
      "а на даче я бываю только по выходным.\n\n"
      "- Капельная лента от бочки на сорок литров\n"
      "- Ок\n\n"
      "Какой таймер для крана выбрать? Нужен ли датчик влажности почвы?")
EN = ("So basically the bike trip in spring is still on.\n\n"
      "Can you check which campsites near the lake take bookings for April? "
      "We should book before the prices go up. Thanks!")


def load(name):
    with open(os.path.join(ROOT, "example", name), encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


class ChunkRules(unittest.TestCase):
    def test_first_chunk_kept_and_short_dropped(self):
        chunks = textrules.rule_chunks(RU)
        self.assertEqual(chunks[0].position, 0)
        self.assertTrue(all(len(textrules.content_words(c.text)) >= textrules.MIN_CONTENT for c in chunks))
        self.assertNotIn("Ок", [c.text for c in chunks])
        self.assertLessEqual(len(chunks), textrules.TOP)

    def test_fillers_removed_inside_chunk(self):
        q = textrules.rule_chunks(RU)[0].query.lower().split()
        for filler in ("давай", "вообще", "ну", "короче"):
            self.assertNotIn(filler, q)
        self.assertIn("полив", q)
        self.assertIn("теплицы", q)

    def test_question_outranks_plain_sentence(self):
        chunks = textrules.candidates(EN)
        question = [c for c in chunks if "?" in c.text][0]
        plain = [c for c in chunks if "?" not in c.text and c.position > 0]
        self.assertTrue(all(question.score > p.score for p in plain))

    def test_sentences_respect_abbreviations(self):
        self.assertEqual(len(textrules.sentences("Это т.е. пример. Второе предложение.")), 2)

    def test_stems(self):
        self.assertEqual(textrules.stem("серверами"), textrules.stem("сервер"))
        self.assertEqual(textrules.stem("releases"), "releas")


class Fusion(unittest.TestCase):
    def test_rrf_and_mmr(self):
        a = [Fact("1", "Марта живёт в Порту", 1), Fact("2", "Марта живёт в Порту, Португалия", 1)]
        b = [Fact("3", "Сервер hx-7 оплачен до марта", 1), Fact("1", "Марта живёт в Порту", 1)]
        ranked = fusion.rrf([a, b])
        self.assertEqual(ranked[0][0].fact_id, "1")
        top2 = [f.fact_id for f in fusion.mmr(ranked, 2)]
        self.assertEqual(top2, ["1", "3"])


class ExampleSet(unittest.TestCase):
    def test_schema(self):
        facts = {f["fact_id"] for f in load("facts.jsonl")}
        for m in load("set.jsonl"):
            self.assertIn(m["kind"], ("garden", "empty"))
            self.assertIn(m["lang"], ("ru", "en"))
            self.assertTrue(set(m["critical"]) <= set(m["needed"]) <= facts)
            if m["kind"] == "garden":
                self.assertTrue(1 <= len(m["critical"]) <= 2)
            else:
                self.assertEqual(m["needed"], [])

    def test_metrics_on_fake(self):
        msgs = load("set.jsonl")
        pool = [LexicalFake(load("facts.jsonl"))]
        rows = []
        for v in variants.VARIANTS:
            for m in msgs:
                r = variants.run(m, v, "batch", pool)
                rows.append({"id": m["id"], "tag": "t", "variant": v, "mode": "batch", "ms": r.ms,
                             "searches": r.searches, "gate": r.gate,
                             "facts": [{"fact_id": f.fact_id, "text": f.text} for f in r.facts]})
        out = metrics.compute(msgs, rows, [], [], [0.99])
        for row in out["fast"]:
            self.assertGreaterEqual(row["q"]["none"]["hit@3"], 0.8, row["variant"])
            self.assertEqual(row["q"]["none"]["n_empty"], 2)
        self.assertIn("| t | v1_full |", metrics.markdown(out))


class CorrectionJudge(unittest.TestCase):
    MSG = {"id": "m", "text": "question", "kind": "garden", "needed": ["f1"], "critical": ["f1"]}

    def judge(self, call):
        with mock.patch.object(slow.llm, "call", lambda *a, **k: call):
            return slow.judge(self.MSG, "reply", [], [{"fact_id": "f2", "text": "t"}], "x")

    def test_a_failed_call_is_no_verdict(self):
        good = {"id": "m", "model": "x", "slow_model": "x", "fast_variant": "v", "new": ["f2"], "ok": True}
        rows = [{**good, "correct": True}, {**good, "correct": False}, {**good, "correct": False, "ok": False}]
        out = metrics.compute([self.MSG], [], [], rows, [])
        r, = out["judge"]
        self.assertEqual((r["n"], r["failed"], r["judge_calls"], r["false_share_of_messages"]), (2, 1, 3, 0.5))
        self.assertIn("| x | x | v | 2 | 1 | 3 | 1 | 1 | 0.50 | 0 | 0 |", metrics.markdown(out))

    def test_an_answer_without_a_verdict_is_a_failed_call(self):
        for data, want in (({"correct": True}, (True, True)), ({"correct": False}, (True, False)),
                           ({"reason": "unsure"}, (False, False)), ([], (False, False))):
            with self.subTest(data=data):
                r = self.judge(llm.Call(True, data, json.dumps(data), 1.0, 1.0))
                self.assertEqual((r["ok"], r["correct"]), want)
                self.assertEqual(bool(r["error"]), not r["ok"])


class SyntheticSet(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.facts, cls.msgs, cls.judged = synthetic_set.build(SYNTH, 40, 20261224)

    def test_deterministic_and_every_question_once(self):
        self.assertEqual(synthetic_set.build(SYNTH, 40, 20261224), (self.facts, self.msgs, self.judged))
        asked = [q["qid"] for m in self.msgs for q in m["questions"]]
        self.assertEqual(len(asked), len(set(asked)))
        self.assertEqual(sorted(asked),
                         sorted(q["qid"] for q in synthetic_set.jsonl(os.path.join(SYNTH, "questions-*.jsonl"))))

    def test_gold_is_in_the_store_and_empty_messages_have_none(self):
        ids = {f["fact_id"] for f in self.facts}
        for m in self.msgs:
            self.assertEqual(m["kind"] == "garden", bool(m["needed"]))
            self.assertLessEqual(set(m["needed"]), ids)
            if m["kind"] == "garden":
                self.assertTrue(all(q["gold"] for q in m["questions"]))

    def test_the_verdict_of_a_judge_case_follows_from_its_reply_and_facts(self):
        by = {m["id"]: m for m in self.msgs}
        for c in self.judged:
            gold = set(by[c["message"]]["needed"])
            told = all(f["text"] in c["reply"] for f in c["new"])
            answers = {f["fact_id"] for f in c["new"]} <= gold
            self.assertEqual(c["due"], answers and not told, c["id"])

    def test_question_metrics(self):
        m = next(x for x in self.msgs if x["kind"] == "garden" and len(x["questions"]) == 3)
        e = next(x for x in self.msgs if x["kind"] == "empty")
        got = [q["gold"][0] for q in m["questions"][:2]]
        rows = [{"id": m["id"], "model": "x", "ok": True, "selected": [got[0], "noise"],
                 "candidates": [{"fact_id": i} for i in got]},
                {"id": e["id"], "model": "x", "ok": True, "selected": ["noise"], "candidates": []}]
        r, = metrics.questions(self.msgs, rows)
        self.assertAlmostEqual(r["selected"], 1 / 3)
        self.assertAlmostEqual(r["in_candidates"], 2 / 3)
        self.assertEqual((r["n"], r["selected_precision"], r["junk_empty"]), (3, 0.5, 1.0))

    def test_judge_set_metrics(self):
        row = {"model": "x", "ok": True}
        r, = metrics.judge_set([{**row, "case": "gap", "due": True, "correct": True},
                                {**row, "case": "gap", "due": True, "correct": False},
                                {**row, "case": "covered", "due": False, "correct": True},
                                {**row, "case": "covered", "due": False, "correct": False, "ok": False}])
        self.assertEqual((r["n"], r["failed"], r["caught"], r["false"]), (3, 1, 0.5, 1.0))


if __name__ == "__main__":
    unittest.main()
