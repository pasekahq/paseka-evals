#!/usr/bin/env python3
"""Pick the people subset: owner messages outside the long set that name a person the alias
dictionary knows (not the owner), at most ``--per-person`` messages per matched group, seeded.

    select_people.py --all ALL.jsonl --exclude LONG.jsonl --snap garden.sqlite3 --exclude-names F
                     --n 50 --out PEOPLE.jsonl [--seed 650]"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from fp import aliases, store  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", required=True)
    ap.add_argument("--exclude", required=True)
    ap.add_argument("--snap", required=True)
    ap.add_argument("--exclude-names", required=True)
    ap.add_argument("--n", type=int, default=50)
    ap.add_argument("--per-person", type=int, default=3)
    ap.add_argument("--min-chars", type=int, default=30)
    ap.add_argument("--seed", type=int, default=650)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    snap = store.Snapshot(a.snap)
    excl = {x.strip() for x in open(a.exclude_names, encoding="utf-8") if x.strip()}
    ai = aliases.AliasIndex(snap, aliases.Morph(), exclude=excl)
    skip = {json.loads(x)["text"] for x in open(a.exclude, encoding="utf-8")}
    cands = []
    for x in open(a.all, encoding="utf-8"):
        m = json.loads(x)
        if m["text"] in skip or len(m["text"]) < a.min_chars:
            continue
        hits = ai.match(m["text"])
        if not hits:
            continue
        groups = ai.groups(hits)
        key = tuple(sorted(groups[0]))
        m["kind"] = None
        m["id"] = "pp-" + m["id"][3:]
        m["people_groups"] = len(groups)
        m["namesakes"] = any(len(g) > 1 for g in groups)
        cands.append((key, m))
    random.Random(a.seed).shuffle(cands)
    per: dict = {}
    out = []
    for key, m in cands:
        if per.get(key, 0) >= a.per_person:
            continue
        per[key] = per.get(key, 0) + 1
        out.append(m)
        if len(out) >= a.n:
            break
    with open(a.out, "w", encoding="utf-8") as fh:
        for m in out:
            fh.write(json.dumps(m, ensure_ascii=False) + "\n")
    print(f"candidates {len(cands)}, picked {len(out)}, groups {len(per)}, with namesakes "
          f"{sum(1 for m in out if m['namesakes'])}", file=sys.stderr)


if __name__ == "__main__":
    main()
