#!/usr/bin/env python3
"""A slice of an owner's archive as a set of first_load.py, on the owner's host only (garden-baseline/README.md,
"First load"). It reads a copy of the archive and the night's `queue.json` and `entries.tsv` of the same archive,
which name the group of every entry and what the screen made of it; it never opens a live file, and what it writes
(put.jsonl, items.jsonl) is the owner's data: it stays in the stack directory.

  slice.py --archive COPY --night DIR --gold gold.jsonl --out DIR [--share 0.1] [--seed 1]

A slice holds one group of the queue in 1/share, whole, so the slice has the archive's folders and chats in their own
sizes; of a group over a twentieth of the slice, one session or file in 1/share instead. The groups that hold a gold
quote are always in. The things of known importance are the gold questions, each anchored by its verbatim quote: a
prompt that holds the quote sent it. A question whose quote the archive's copy does not hold is left out and counted.
"""
import argparse
import collections
import hashlib
import json
import os
import re
import sqlite3

KEPT = ("sent", "partial", "pending", "failed")


def draw(seed, *key):
    """A number of [0, 1) that depends on the key alone."""
    return int(hashlib.sha256("\x1f".join(map(str, (seed, *key))).encode()).hexdigest()[:13], 16) / 16 ** 13


def pieces(quote):
    """The quote's lines and, of each, the text after a `who:` or a time a chat's line opens with."""
    out = []
    for line in quote.split("\n"):
        line = re.sub(r"^[\[(]?[\d\s:.,T-]*[\])]?\s*", "", line.strip())
        out.append(line)
        if ": " in line[:40]:
            out.append(line.split(": ", 1)[1])
    return sorted((x.strip() for x in out if len(x.strip()) >= 12), key=len, reverse=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    for name in ("--archive", "--night", "--gold", "--out"):
        ap.add_argument(name, required=True)
    ap.add_argument("--share", type=float, default=0.1)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args(argv)
    os.umask(0o077)
    os.makedirs(a.out, exist_ok=True)
    db = sqlite3.connect(f"file:{os.path.abspath(a.archive)}?mode=ro&immutable=1", uri=True)
    groups = {g["rank"]: g for g in json.load(open(os.path.join(a.night, "queue.json"), encoding="utf-8"))["groups"]}
    entries = collections.defaultdict(list)
    with open(os.path.join(a.night, "entries.tsv"), encoding="utf-8") as f:
        next(f)
        for line in f:
            source, seq, state, rank = line.rstrip("\n").split("\t")
            if state in KEPT:
                entries[int(rank)].append((source, int(seq)))
    whole = sum(groups[r]["tokens_by"]["kept"] for r in entries)
    large = {r for r in entries if groups[r]["tokens_by"]["kept"] > whole * a.share / 20}

    def entry(seq):
        return db.execute("SELECT s.external_id, e.id, e.who, e.at, e.kind FROM entry_seq s JOIN entries e"
                          " ON e.source = s.source AND e.external_id = s.external_id WHERE s.seq = ?", (seq,)).fetchone()

    def text(blob):
        row = db.execute("SELECT c.c0 FROM blobs b JOIN item_fts_content c ON c.id = b.row WHERE b.id = ?", (blob,)).fetchone()
        return (row or ("",))[0] or ""

    gold = [json.loads(x) for x in open(a.gold, encoding="utf-8") if x.strip()]
    # a gold question's reference is `<source>:<id>` or `<source>:<first id>..<last id>` of a run of messages
    must, items, lost = set(), [], collections.Counter()
    rank_of = {seq: r for r, rows in entries.items() for _, seq in rows}
    for q in gold:
        source, ref = q["ref"].split(":", 1)
        seqs = []
        if ".." in ref:
            first = re.match(r"(.*)/(\d+)$", ref.split("..")[0])
            for s in ("dialogue",):
                got = db.execute("SELECT seq FROM entry_seq WHERE source = ? AND external_id >= ? AND external_id < ?",
                                 (s, first.group(1) + "/", first.group(1) + "0")).fetchall() if first else []
                seqs += [x for (x,) in got]
        elif "," in ref or source.startswith("gmail"):
            for xid in ref.split(":")[-1].split(","):
                for s in ("gmail", source):
                    seqs += [x for (x,) in db.execute("SELECT seq FROM entry_seq WHERE source = ? AND external_id = ?", (s, xid))]
        else:
            for s in ("brain", "legacy-library", source):
                seqs += [x for (x,) in db.execute("SELECT seq FROM entry_seq WHERE source = ? AND external_id = ?", (s, ref))]
        found = None
        for seq in seqs:
            if seq not in rank_of:
                continue
            body = text(entry(seq)[1])
            plain = body.replace('\\"', '"').replace("\\n", "\n")
            found = next((p for p in pieces(q["quote"]) if p in body or p in plain), None)
            if found:
                must.add((rank_of[seq], seq))
                items.append({"id": q["id"], "category": q["category"], "level": "main", "fact": q["answer"],
                              "places": [q["kind"]], "anchors": [found[:80]]})
                break
        if not found:
            lost[q["kind"]] += 1
    gold_groups = {r for r, _ in must}

    def unit_of(rank, xid):
        """What a slice keeps or leaves whole in a large group: a chat's session, or one file."""
        return xid.rsplit("/", 1)[0] if groups[rank]["group"].startswith("chat:") else xid

    gold_units = {unit_of(rank, entry(seq)[0]) for rank, seq in must}

    n, size = 0, collections.Counter()
    with open(os.path.join(a.out, "put.jsonl"), "w", encoding="utf-8") as f:
        for r, rows in sorted(entries.items()):
            if r not in large and r not in gold_groups and draw(a.seed, groups[r]["group"]) >= a.share:
                continue
            for source, seq in rows:
                got = entry(seq)
                if not got:
                    continue  # stored after the copy was made
                xid, blob, who, at, kind = got
                unit = unit_of(r, xid)
                if r in large and unit not in gold_units and draw(a.seed, unit) >= a.share:
                    continue
                body = text(blob)
                if body:
                    f.write(json.dumps({"source": source, "external_id": xid, "kind": kind, "who": who, "at": at,
                                        "text": body}, ensure_ascii=False) + "\n")
                    n += 1
                    size[groups[r]["group"].split("/")[0] + ("/" + groups[r]["group"].split("/")[1] if "/" in groups[r]["group"] else "")] += len(body)
    with open(os.path.join(a.out, "items.jsonl"), "w", encoding="utf-8") as f:
        for i in items:
            f.write(json.dumps(i, ensure_ascii=False) + "\n")
    print(json.dumps({"entries": n, "chars": sum(size.values()), "gold": len(items), "gold_not_found": dict(lost),
                      "groups_with_gold": len(gold_groups), "share_of_chars": {k: round(v / sum(size.values()), 3) for k, v in size.most_common(8)}},
                     ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
