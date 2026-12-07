"""Long-message harness: chunk rules, fusion, schema of the example set, metrics on the fake."""

import json
import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "long-messages")
sys.path.insert(0, ROOT)

from lmeval import fusion, metrics, textrules, variants  # noqa: E402
from lmeval.garden import Fact, LexicalFake  # noqa: E402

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


if __name__ == "__main__":
    unittest.main()
