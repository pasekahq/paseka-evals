#!/usr/bin/env python3
"""A synthetic long-message set from the fictional life of `synth/` (SCHEMA.md), for the slow path and the
correction judge: the owner's labelled set never leaves the owner's host.

  synthetic_set.py --synth ../synth --out DIR [--filler N] [--seed S]

Writes DIR/facts.jsonl (one fact per document of `synth/docs-*.jsonl` in its original language, and N filler
facts of `synth/filler.py`), DIR/set.jsonl and DIR/judge.jsonl. Deterministic by seed, no model call.

set.jsonl: every answerable question of `synth/questions-*.jsonl` once, three of different events to a message
(`kind` garden), and every question of the category `none` in a message of its own (`kind` empty: the store holds
nothing that answers it), wrapped in small talk that names nobody; ru and en in turn, every third message replying
to a quote. Beside the schema's fields a message has `questions`: per question its id, category and `gold`, the
facts any one of which answers it. `needed` is their union; `critical` is empty, since a synthetic question's gold
facts are alternatives.

judge.jsonl: per garden message three replies already sent, each with the facts found afterwards and `due`, whether
a correction is due by construction:
  gap        the reply says it found nothing on the questions; the gold facts were found later     due
  covered    the reply already gives the text of those same gold facts                            not due
  unrelated  the reply gives the gold facts; what was found later is filler                         not due
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import random
import subprocess
import sys
import tempfile

PER_MESSAGE = 3
OPEN = {
    "ru": ["Слушай, длинный день, сижу разбираю всё накопившееся и по пути вспоминаю хвосты.",
           "Привет! Пишу на бегу, поэтому сумбурно, но постарайся вытащить главное.",
           "Так, кофе налила, села наконец спокойно подумать. Накидаю подряд, что крутится в голове.",
           "Ох, голова кругом. Давай я просто выговорюсь, а ты потом поможешь."],
    "en": ["Okay, long day, I'm going through everything that piled up and remembering loose ends as I go.",
           "Hi! Writing this on the run, so it's messy, but try to pull out what matters.",
           "Right, coffee's poured and I can finally think. I'll just dump what's on my mind in order.",
           "Ugh, my head is spinning. Let me just talk it out and then you help me."],
}
MIDDLE = {
    "ru": ["Погода, кстати, опять испортилась, гулять совсем не хочется, хотя надо бы.",
           "Это не срочно, но раз уж вспомнила, лучше сразу спросить, а то опять забуду.",
           "Потом ещё убраться надо и ужин придумать, но это я сама.",
           "Я, может, путаю, поэтому и спрашиваю, а не утверждаю."],
    "en": ["The weather has turned again, by the way, I don't feel like going out at all, though I should.",
           "Not urgent, but now that I remember it I'd rather ask right away before I forget again.",
           "Then I still have to tidy up and think of dinner, but that's on me.",
           "I may be mixing things up, that's why I'm asking and not telling."],
}
CLOSE = {
    "ru": ["В общем, ответь по пунктам, без воды, ладно?", "Спасибо! Если чего-то не знаешь, так и скажи."],
    "en": ["Anyway, answer point by point, no fluff, okay?", "Thanks! If you don't know something, just say so."],
}
QUOTE = {"ru": "Напоминание: разобрать заметки за неделю", "en": "Reminder: go through this week's notes"}
GAP = {"ru": "Посмотрел: по этим вопросам у меня ничего не записано, ответить не могу.",
       "en": "I looked: I have nothing on record about these questions, so I can't answer them."}
FOUND = {"ru": "Вот что нашёл по твоим вопросам:", "en": "Here is what I found on your questions:"}


def jsonl(pattern: str) -> list[dict]:
    rows = []
    for path in sorted(glob.glob(pattern)):
        with open(path, encoding="utf-8") as fh:
            rows += [json.loads(line) for line in fh if line.strip()]
    return rows


def fact(doc: dict) -> dict:
    lang = doc["lang_orig"]
    return {"fact_id": doc["doc_id"], "text": f"{doc['date']} · {doc['title_' + lang]}. "
            + " ".join(doc["text_" + lang].split())}


def filler(synth: str, n: int) -> list[dict]:
    if not n:
        return []
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "filler.jsonl")
        subprocess.run([sys.executable, "-I", os.path.join(synth, "filler.py"), os.path.join(synth, "world.json"),
                        str(n), path, "7"], check=True, stdout=subprocess.DEVNULL)
        return [fact(d) for d in jsonl(path)]


def body(rng: random.Random, lang: str, asked: list[str]) -> str:
    parts = [rng.choice(OPEN[lang])]
    fill = rng.sample(MIDDLE[lang], len(asked))
    for q, m in zip(asked, fill):
        parts.append(f"{q} {m}")
    parts.append(rng.choice(CLOSE[lang]))
    return "\n\n".join(parts)


def build(synth: str, n_filler: int, seed: int) -> tuple[list[dict], list[dict], list[dict]]:
    rng = random.Random(seed)
    docs = [fact(d) for d in jsonl(os.path.join(synth, "docs-*.jsonl"))]
    noise = filler(synth, n_filler)
    text = {d["fact_id"]: d["text"] for d in docs}
    qs = jsonl(os.path.join(synth, "questions-*.jsonl"))
    answerable = [q for q in qs if q["gold"]]
    rng.shuffle(answerable)
    groups: list[list[dict]] = [[] for _ in range(-(-len(answerable) // PER_MESSAGE))]
    for q in answerable:  # the emptiest message without a question of the same event
        event = q["gold"][0].rsplit("-", 1)[0]
        free = [g for g in groups if len(g) < PER_MESSAGE
                and all(x["gold"][0].rsplit("-", 1)[0] != event for x in g)]
        min(free, key=len).append(q)
    msgs = []
    for i, g in enumerate(groups + [[q] for q in qs if not q["gold"]]):
        lang = ("ru", "en")[i % 2]
        kind = "garden" if g[0]["gold"] else "empty"
        needed = sorted({x for q in g for x in q["gold"]})
        msgs.append({"id": f"syn-{i + 1:03d}", "lang": lang, "kind": kind,
                     "text": body(rng, lang, [q["q_" + lang] for q in g]),
                     "quote": QUOTE[lang] if i % 3 == 2 else None, "needed": needed, "critical": [], "self": [],
                     "questions": [{"qid": q["qid"], "category": q["category"], "gold": q["gold"]} for q in g]})
    judged = []
    for m in msgs:
        if m["kind"] != "garden":
            continue
        gold = [{"fact_id": q["gold"][0], "text": text[q["gold"][0]]} for q in m["questions"]]
        told = FOUND[m["lang"]] + "\n" + "\n".join(f"- {f['text']}" for f in gold)
        other = rng.sample(noise or [{"fact_id": d["fact_id"], "text": d["text"]} for d in docs
                                     if d["fact_id"] not in m["needed"]], len(gold))
        for case, reply, new, due in (("gap", GAP[m["lang"]], gold, True), ("covered", told, gold, False),
                                      ("unrelated", told, other, False)):
            judged.append({"id": f"{m['id']}/{case}", "message": m["id"], "case": case, "reply": reply, "fast": [],
                           "new": new, "due": due})
    return docs + noise, msgs, judged


def main() -> None:
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--synth", default=os.path.join(here, "..", "synth"))
    ap.add_argument("--out", required=True)
    ap.add_argument("--filler", type=int, default=3000)
    ap.add_argument("--seed", type=int, default=20261224)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    for name, rows in zip(("facts", "set", "judge"), build(a.synth, a.filler, a.seed)):
        with open(os.path.join(a.out, name + ".jsonl"), "w", encoding="utf-8") as fh:
            fh.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
        print(f"{name}: {len(rows)}", file=sys.stderr)


if __name__ == "__main__":
    main()
