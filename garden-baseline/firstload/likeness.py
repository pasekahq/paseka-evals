#!/usr/bin/env python3
"""Whether a synthetic archive behaves as a real one under orders of the queue (../README.md, "The dense archive"): the same
model labels a random sample of the units of each, and the orders of priority.py are compared by those labels.

  likeness.py label --set SET --calls C --texts T --queue Q --out LABELS.jsonl [--n 240] [--api URL] [--model M]
  likeness.py table --set SET --calls C --texts T --queue Q --labels LABELS.jsonl [--level top|main] [--half 0|1 --salt N]

C, T and Q are of a drained `first_load.py run --mode order --texts`, as for priority.py. `label` sends whole units to the
model, so on an owner's slice it runs on the owner's host only and its --api is a loopback gateway; LABELS holds the owner's
words and stays there. The token is read from ANTHROPIC_AUTH_TOKEN. `table` prints numbers alone. The units not labelled answer an
order that learns by a hidden draw from the rate of their group, and count for nothing else. --half keeps the things of one
half of the groups: set a generator by one half, compare on the other.
"""
import argparse
import collections
import concurrent.futures
import hashlib
import json
import os
import random
import sys
import threading
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import priority  # noqa: E402  (it puts the parent directory on the path)
import baseline  # noqa: E402
import first_load  # noqa: E402

SYSTEM = """You read one piece of a person's private archive (the owner's): a month of a chat, a mail, a calendar day, a document, a talk with an assistant, or a working file of an AI agent. A memory of the owner's life is being built. List what in this piece an assistant should still know about the owner a year later.

A thing counts when it is a lasting fact, stated in the piece itself, about the owner, the owner's family or close people:
documents (identity papers, contracts, their numbers and terms), people (births, deaths, weddings, breakups, who is who), work (jobs, roles, pay, companies, big projects and decisions on them), health (diagnoses, allergies, operations, regular medicine), money (loans, debts, large purchases, taxes, savings), moves (homes, addresses, cities, countries), preferences (lasting likes, dislikes, rules and habits the owner states).

Levels:
- top: one of the first things a new assistant should know about the owner;
- main: a definite lasting fact, still useful in a year;
- minor: true but of little use later: errands, plans for a day, small purchases, passing moods, someone else's news, status of a task.

Not things at all: news and posts of channels, adverts, facts about strangers, facts about code, tools, runs and logs, examples, test data, made-up personas, an agent's plans. A file of an agent counts only for the lasting facts about the owner's life that it holds.

Be strict: most pieces hold nothing of level top or main. Judge by meaning, not by the presence of sums, dates or words about work or money.

Answer with JSON only:
{"things":[{"quote":"a verbatim piece of one line, 20 to 80 characters, exactly as in the text","category":"documents|people|work|health|money|moves|preferences","level":"top|main|minor","passing":true or false}]}
passing: the fact is dropped in a sentence whose subject is something else. At most 8 things, the most important first; an empty list when there is nothing."""
API = "http://127.0.0.1:18790/v1/messages"
ARMS = ["queue, pack 16", "queue, small folders first", "queue, agents last", "queue + learning", "queue + 10% random",
        "queue, best units of a group first", "chosen", "chosen + 10% random", "marks", "marks + learning"]
DOUBT = 3  # labelled units' worth of the rate of a unit's kind, against the labels of its own group


def ask(text, a, tries=6):
    body = json.dumps({"model": a.model, "max_tokens": 6000, "system": SYSTEM, "messages": [{"role": "user", "content": text}]}).encode()
    head = {"content-type": "application/json", "authorization": "Bearer " + os.environ["ANTHROPIC_AUTH_TOKEN"], "anthropic-version": "2023-06-01"}
    for n in range(tries):
        try:
            got = json.load(urllib.request.urlopen(urllib.request.Request(a.api, body, head), timeout=600))
            return baseline.parse_json("".join(b.get("text", "") for b in got["content"] if b.get("type") == "text"))["things"]
        except (OSError, ValueError, KeyError, TypeError) as e:
            if n == tries - 1:
                raise RuntimeError(f"no labels after {tries} tries: {e!r}") from e
            time.sleep(8 * (n + 1))


def cmd_label(a):
    baseline.check_api(a.api)
    units = {}
    with open(a.texts, encoding="utf-8") as f:
        for line in f:
            u = json.loads(line)
            units.setdefault((u["source"], u["unit"]), u["text"])
    known = {(u["source"], u["unit"]): u for u in priority.cached(a.set, a.calls, a.texts, a.queue)["units"]}
    keys = sorted(known)
    random.Random(a.seed).shuffle(keys)
    done = {(r["source"], r["unit"]) for r in baseline.read_jsonl(a.out)} if os.path.exists(a.out) else set()
    lock = threading.Lock()

    def one(key):
        note = 'In chats the owner\'s lines carry "me": true or (owner); in talks with an assistant the owner is `user`.'
        things = ask(f"Kind of piece: {known[key]['shape']}. {note}\n\n<piece>\n{units[key]}\n</piece>", a)
        with lock, open(a.out, "a", encoding="utf-8") as f:
            f.write(json.dumps({"source": key[0], "unit": key[1], "things": things}, ensure_ascii=False) + "\n")

    with concurrent.futures.ThreadPoolExecutor(a.width) as pool:
        list(pool.map(one, [k for k in keys[:a.n] if k not in done]))


def install(d, labels, levels, inside=lambda g: True, seed=1):
    """The labelled units' things as the known ones of `d`, its units' own forgotten; the ids of the things."""
    r, service = random.Random(seed), d["service"]
    group, kind = collections.defaultdict(lambda: [0, 0]), collections.defaultdict(lambda: [0, 0])
    kind_of = lambda u: (u["shape"], u["group"].startswith(service))  # noqa: E731
    items = []
    for u in d["units"]:
        things = labels.get((u["source"], u["unit"])) if inside(u["group"]) else None
        u["known"], u["hits"] = things is not None, []
        for t in things or []:
            if t.get("level") in levels:
                u["hits"].append(str(len(items)))
                items.append({"id": u["hits"][-1], "category": t.get("category", "?"), "level": t["level"], "places": []})
        if u["known"]:
            for c in (group[u["group"]], kind[kind_of(u)]):
                c[0] += 1
                c[1] += bool(u["hits"])
    for u in d["units"]:
        if not u["known"]:
            n, good = group[u["group"]]
            of, some = kind[kind_of(u)]
            if r.random() < (good + DOUBT * (some + 0.5) / (of + 1)) / (n + DOUBT):
                u["hits"] = ["~"]
    d["items"] = items
    return {i["id"] for i in items}


def reached(steps, share=0.8):
    """What is spent when `share` of the labelled things is sent."""
    at = {}
    for spent, new in first_load.curve(steps):
        for h in new - {"~"}:
            at.setdefault(h, spent)
    return sorted(at.values())[-(-int(share * 100) * len(at) // 100) - 1]


def inside_groups(d):
    """How often the marks put a unit with a thing over one without, inside a group (AUC), over the labelled units."""
    value, of = priority.Arm(d).value, collections.defaultdict(lambda: ([], []))
    for v, u in zip(value, d["units"]):
        if u["known"]:
            of[u["group"]][0 if u["hits"] else 1].append(v)
    pairs = [(sum((x > y) + 0.5 * (x == y) for x in h for y in n) / len(n), len(h)) for h, n in of.values() if h and n]
    return sum(x for x, _ in pairs) / sum(n for _, n in pairs) if pairs else None


def cmd_table(a):
    d = priority.cached(a.set, a.calls, a.texts, a.queue)
    d["service"] = first_load.service_of(a.set)
    labels = {(r["source"], r["unit"]): r["things"] for r in baseline.read_jsonl(a.labels)}
    half = lambda g: int(hashlib.sha256(f"{a.salt}|{g}".encode()).hexdigest()[:8], 16) % 2  # noqa: E731
    known = install(d, labels, ("top",) if a.level == "top" else ("top", "main"), (lambda g: half(g) == a.half) if a.half in (0, 1) else lambda g: True)
    seen = [u for u in d["units"] if u["known"]]
    steps = priority.ARMS["queue"](d)
    base, total, auc = reached(steps), sum(s["cost"] for s in steps), inside_groups(d)
    short = sum(len(u["hits"]) for u in seen if u["tokens"] < 1000) / max(1, len(known))
    print(f"labelled units {len(seen)}, with a thing {sum(bool(u['hits']) for u in seen) / len(seen):.0%}, things {len(known)}, "
          f"of them in units under 1,000 tokens {short:.0%}, AUC inside groups {'-' if auc is None else f'{auc:.2f}'}\n")
    print("| Order | 80% at | of the queue | to main's queue |\n|---|---|---|---|")
    print(f"| queue | {base / 1e6:.1f}M | {base / total:.0%} | 1.00 |")
    for name in ARMS:
        x = reached(priority.ARMS[name](d))
        print(f"| {name} | {x / 1e6:.1f}M | {x / total:.0%} | {x / base:.2f} |", flush=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("label", cmd_label), ("table", cmd_table)):
        s = sub.add_parser(name)
        s.set_defaults(fn=fn)
        for x in ("--set", "--calls", "--texts", "--queue"):
            s.add_argument(x, required=True)
    s = sub.choices["label"]
    s.add_argument("--out", required=True)
    s.add_argument("--n", type=int, default=240)
    s.add_argument("--seed", type=int, default=5)
    s.add_argument("--width", type=int, default=5)
    s.add_argument("--api", default=API)
    s.add_argument("--model", default="claude-sonnet-5-5")
    s = sub.choices["table"]
    s.add_argument("--labels", required=True)
    s.add_argument("--level", choices=("top", "main"), default="main")
    s.add_argument("--half", type=int, choices=(0, 1))
    s.add_argument("--salt", type=int, default=0)
    a = ap.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
