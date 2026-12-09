#!/usr/bin/env python3
"""English queries to Russian facts: the Russian garden messages of a labelled set translated into
English by an LLM (names transliterated), keeping each message's labels, so the same gold is
searched across languages.

    translate.py --set LABELLED.jsonl --n 40 --model haiku --out EN.jsonl [--seed 7]
LMEVAL_CLAUDE names the claude binary or wrapper (subscription token only)."""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "long-messages"))

from lmeval import llm  # noqa: E402

SYSTEM = "You translate chat messages. Output only JSON."
PROMPT = """Translate this chat message from Russian into natural English, as the same person would
write it in English. Transliterate Russian names of people and places into Latin letters; keep
product names, logins, numbers and code as they are.
<message>
{text}
</message>
Answer: {{"en": "..."}}"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", required=True)
    ap.add_argument("--n", type=int, default=40)
    ap.add_argument("--model", default="haiku")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    msgs = [json.loads(x) for x in open(a.set, encoding="utf-8") if x.strip()]
    pick = [m for m in msgs if m.get("lang") == "ru" and m.get("kind") == "garden" and m.get("critical")]
    random.Random(a.seed).shuffle(pick)
    pick = pick[:a.n]
    claude = os.environ.get("LMEVAL_CLAUDE", "claude")

    def one(m):
        c = llm.call(a.model, SYSTEM, PROMPT.format(text=m["text"]), claude=claude)
        en = c.data.get("en") if c.ok and isinstance(c.data, dict) else None
        return m | {"id": "en-" + m["id"].split("-", 1)[1], "src_id": m["id"], "lang": "en", "text": en,
                    "quote": None, "usage": c.usage} if en else None

    with ThreadPoolExecutor(3) as ex:
        rows = [r for r in ex.map(one, pick) if r]
    with open(a.out, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(len(rows), file=sys.stderr)


if __name__ == "__main__":
    main()
