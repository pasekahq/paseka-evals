#!/usr/bin/env python3
"""The "forgotten person" scenario (#648) on the fast path, synthetic data only, against a COPY of
the store served by its own daemon (the propose route writes into it).

Morning: records about a new person written through /v1/propose, so they stay in the seedbed (no
night run): her name in several forms, her GitHub login, a weak fact with no login. A namesake
(same given name, another surname and login) is written too; names and logins are invented and
absent from the snapshot used. Afternoon: queries by a diminutive
in an oblique case, by the login, by another form, in English, and for the namesake.

Measured per query: is the expected record in the top 3 of
  main     the daemon's /v1/search (seedbed records are lexical only today)
  dense    + seedbed records on the dense side (e5 vectors of the records, cosine), RRF with main
  card     the alias dictionary over the records' entity names (fp.aliases forms), card first
and is the namesake's record kept out of the top 1 when the query names the other person.

    forgotten.py --sock SOCK --helper BIN --model-dir DIR --out F.json
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "long-messages"))

from fp import aliases, embed  # noqa: E402
from lmeval.garden import DaemonGarden  # noqa: E402

MORNING = [
    ("zlata", "Злата", "Злата (Злата Светлова) — новая дизайнерка, будет делать лендинг пасеки."),
    ("zlata", "Злата", "У Златы Светловой логин на GitHub quietfox, ей нужен доступ к репозиторию лендинга."),
    ("zlata", "Злата", "Златка прислала токен от своего аккаунта, токен лежит в конфиге деплоя, не в секретнице."),
    ("zlata2", "Злата", "Злата Гречко — коллега из бухгалтерии, её GitHub brightowl, доступ только к репо отчётов."),
]
QUERIES = [
    ("q1", "Давай настроим профиль на гитхабе для Златки", "zlata", "quietfox"),
    ("q2", "Дай доступ quietfox к репозиторию лендинга", "zlata", "quietfox"),
    ("q3", "Что там у Златы Светловой с лендингом?", "zlata", "лендинг"),
    ("q4", "Set up a GitHub profile for Zlata Svetlova", "zlata", "quietfox"),
    ("q5", "Скинь Злате Гречко отчёт по расходам", "zlata2", "brightowl"),
    ("q6", "Куда Златка положила токен?", "zlata", "токен"),
]


def post(sock, method, body):
    s = socket.socket(socket.AF_UNIX)
    s.connect(sock)
    data = json.dumps(body, ensure_ascii=False).encode()
    s.sendall(f"POST /v1/{method} HTTP/1.1\r\nHost: g\r\nContent-Type: application/json\r\nContent-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode() + data)
    buf = b""
    while c := s.recv(65536):
        buf += c
    s.close()
    return json.loads(buf.partition(b"\r\n\r\n")[2] or b"{}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sock", required=True)
    ap.add_argument("--helper", required=True)
    ap.add_argument("--model-dir", required=True)
    ap.add_argument("--snap", required=True, help="the frozen snapshot: seed vectors compete with its facts")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    from fp import store
    snap = store.Snapshot(a.snap)
    fids, fmat = snap.matrix()
    now = int(time.time())
    refs = {}
    names = {"zlata": "Злата Светлова", "zlata2": "Злата Гречко"}
    for i, (who, _, text) in enumerate(MORNING):
        r = post(a.sock, "propose", {"fact": text, "entity": names[who], "kind": "person",
                                    "source_ref": f"synthetic:{i}", "source_kind": "raw",
                                    "observed_at": now - 6 * 3600, "private": True})
        refs.setdefault(who, []).append((r.get("seed_ref") or r.get("ref") or r.get("record") or json.dumps(r)[:80], text))
    g = DaemonGarden(a.sock, patched=True, private=True)
    h = embed.Helper(a.helper, a.model_dir)
    seed_texts = [t for _, _, t in MORNING]
    sv = h.passages(seed_texts)
    morph = aliases.Morph()
    ent_keys = {}
    for who, nm in names.items():
        ks = set()
        for w in nm.split():
            ks |= aliases.canon_keys(w, morph)
        ent_keys[who] = ks
    rows = []
    for qid, q, who, must in QUERIES:
        t0 = time.perf_counter()
        res = g.search(q, 10)
        ms = (time.perf_counter() - t0) * 1000
        main = [f.text for f in res.facts]
        qv = h.queries([q])[0]
        cos = sv @ qv
        # dense parity: the records ranked by cosine among all current facts of the snapshot
        fcos = fmat @ qv
        pool = [(float(c), snap.facts[f].text) for c, f in zip(fcos, fids)] + [(float(c), t) for c, t in zip(cos, seed_texts)]
        pool.sort(key=lambda x: -x[0])
        dense_seeds = [t for _, t in pool[:100]]
        fused = {}
        for lst in (main, dense_seeds):
            for i, x in enumerate(lst):
                fused[x] = fused.get(x, 0) + 1 / (5 + i + 1)
        dense = [x for x, _ in sorted(fused.items(), key=lambda kv: -kv[1])]
        t1 = time.perf_counter()
        toks = aliases.TOKEN.findall(q)
        keys = set()
        for t in toks:
            if t[:1].isupper() or t.lower() in aliases.FORM2CANON:
                keys |= aliases.canon_keys(t, morph)
        matched = [w for w, ks in ent_keys.items() if ks & keys]
        # a surname in the query picks one namesake; a given name alone matches both
        if len(matched) > 1:
            full = [w for w in matched if len(ent_keys[w] & keys) > 1]
            matched = full or matched
        logins = [w for w, txts in refs.items() for _, t in txts if any(tok.lower() in t.lower() for tok in toks if len(tok) > 5 and tok.isascii())]
        card_ents = list(dict.fromkeys(logins + matched))
        card = sorted((t for w in card_ents for _, t in refs[w]), key=lambda t: -float(sv[seed_texts.index(t)] @ qv))
        alias_ms = (time.perf_counter() - t1) * 1000
        card_first = list(dict.fromkeys(card[:2] + main))

        def ok(lst, k=3):
            return any(must.lower() in x.lower() and x in [t for _, t in refs[who]] for x in lst[:k])

        def wrong_top1(lst):
            other = [t for w2, txts in refs.items() if w2 != who for _, t in txts]
            return bool(lst) and lst[0] in other
        rows.append({"q": qid, "expect": who, "main@3": ok(main), "dense_seeds@3": ok(dense),
                     "card@3": ok(card_first), "main_wrong_top1": wrong_top1(main),
                     "card_wrong_top1": wrong_top1(card_first), "ambiguous": len(card_ents) > 1,
                     "search_ms": round(ms, 1), "alias_ms": round(alias_ms, 2),
                     "main_lexical_hits_on_records": sum(1 for x in main if x in seed_texts)})
    json.dump({"rows": rows, "propose_answers": {k: [r for r, _ in v] for k, v in refs.items()}},
              open(a.out, "w"), ensure_ascii=False, indent=1)
    for r in rows:
        print(r)
    h.close()


if __name__ == "__main__":
    main()
