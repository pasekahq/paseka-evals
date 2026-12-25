#!/usr/bin/env python3
"""The held-out archive of the first load: another owner, other words, folders, sources and seed than build.py's, for one
look at an order tuned on that one (README.md, "Orders of the queue").

  heldout.py --out DIR

The things and the everyday lines are heldout.json, written by claude-opus-5-5 from a brief that did not show the marks of
priority.py and asked for trivia that looks important in four lines of ten. The sizes and the laying out are build.py's.
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import build  # noqa: E402

SEED = 90417
SERVICE = ["files:agents/workspace/", "chat:codex"]
SOURCES = {"brain": "files", "dialogue": "assistant", "coding": "codex", "ai-chats": "chatlog", "gmail": "mail"}
PATHS = (("life/documents/", "papers/"), ("life/notes/", "vault/pages/"), ("life/journal/", "vault/daily/"),
         ("life/raw/telegram/chats/", "exports/messenger/"), ("life/raw/photos/", "exports/photos/"),
         ("life/work/", "agents/workspace/"), ("agent:main:dm/", "main/"), ("imports/chatgpt/", "web/"))
PROJECTS = ("facade-audit", "thermal-model", "house-porto", "school-porto", "invoice-sorter", "bim-viewer", "tender-watch",
            "energy-cert", "family-docs", "medical-scan", "old-laptop", "site-photos", "bot-tests", "grant-2026", "van-costs",
            "client-portal", "sensor-log", "reading-list", "garden-plan", "archive-import")
STAGES = ("output", "batches", "scratch", "results", "checks", "memory", "trace", "wip", "source", "summary", "store", "sets")
PAPER_FOLDERS = ("family-docs/source/scans", "medical-scan/output/text", "house-porto/wip/papers", "van-costs/store/bills",
                 "old-laptop/source/desktop", "school-porto/results/forms", "archive-import/batches/07", "energy-cert/checks/files")
OTHERS = ("Дом на Rua Alegria", "Escola 5B", "Porto Expats", "Барахолка Порту", "Шахматы", "Рустам Ф.", "Клуб вело", "Rita",
          "João obra", "Поставщик окон", "Миша З.", "Выпуск 2005", "Padel Tue", "Marta K.", "Дача", "Стройчат", "Хайкинг",
          "Anselmo", "Кирилл", "Семья Ли", "Книжный", "Sofia R.", "Парковка", "Mestre Rui")


def write(out):
    data = json.loads(build.read(os.path.dirname(os.path.abspath(__file__)), "heldout.json"))
    lines, n = data["lines"], iter(range(1000))

    def item(i):
        year, k = i["date"][:4], next(n)
        name = re.sub(r"[^\w.-]+", "_", i["file"])
        place = {"docs": f"docs:{year}/{name}", "note": f"note:{year}/{name}", "tg": "tg:" + i["peer"], "gmail": "gmail:" + i["peer"],
                 "work": f"work:{PAPER_FOLDERS[k % len(PAPER_FOLDERS)]}/{name}"}.get(i["place"], i["place"])
        text = re.sub(r"(?m)^(?:Тимур|Timur): ", "Марина: ", i["text"].strip())  # build.py knows its owner by this name
        return {**{k: i[k] for k in ("id", "category", "level", "date", "fact")}, "place": place, "text": text}

    old = {k: getattr(build, k) for k in ("RU", "EN", "CHANNEL", "ASKS", "CODE_ASKS", "OTHERS", "PROJECTS", "STAGES", "event_items", "read_items")}
    try:
        build.RU, build.EN, build.CHANNEL = lines["ru"], lines["en"], lines["channel"]
        build.ASKS, build.CODE_ASKS, build.OTHERS = lines["asks"], lines["code_asks"], OTHERS
        build.PROJECTS, build.STAGES = PROJECTS, STAGES
        build.event_items, build.read_items = lambda: [], lambda path: [item(i) for i in data["items"]]
        a, items = build.build(SEED)
    finally:
        for k, v in old.items():
            setattr(build, k, v)
    d = build.Draw(SEED + 1)
    important = {x for i in items for x in i["anchors"]}
    rows = []
    for r in a.rows:
        text, xid = r["text"], r["external_id"]
        if not any(x in text for x in important) and not xid.startswith("life/work/"):
            if r["source"] == "gmail":
                text = text.split("\n")[0] + "\n" + " ".join(build.fill(d, d.of(lines["mail"])) for _ in range(d.n(1, 4)))
            elif xid.startswith("life/journal/"):
                text = "\n".join(build.fill(d, d.of(lines["journal"])) for _ in range(d.n(2, 18))) + "\n"
        for a_, b in PATHS:
            if xid.startswith(a_):
                xid = b + xid[len(a_):]
        text = text.replace("Марина", "Тимур").replace("Marina", "Timur")
        if xid.startswith("exports/messenger/"):  # another exporter's keys
            said = [json.loads(x) for x in text.splitlines()]
            text = "\n".join(json.dumps({"date": x["d"], "author": x["from"], "me": x["me"], "text": x["t"]}, ensure_ascii=False)
                             for x in said) + "\n"
        rows.append({**r, "source": SOURCES.get(r["source"], r["source"]), "external_id": xid, "text": text})
    for i in items:
        i["anchors"] = [x.replace("Марина", "Тимур").replace("Marina", "Timur") for x in i["anchors"]]
    os.makedirs(out, exist_ok=True)
    manifest = {"seed": SEED, "entries": len(rows), "important": len(items), "top": sum(i["level"] == "top" for i in items), "sha256": {}}
    rows.sort(key=lambda r: (r["at"], r["source"], r["external_id"]))
    for name, lot in (("put.jsonl", rows), ("items.jsonl", items)):
        body = "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in lot).encode()
        manifest["sha256"][name] = build.hashlib.sha256(body).hexdigest()
        with open(os.path.join(out, name), "wb") as f:
            f.write(body)
    with open(os.path.join(out, "service.json"), "w", encoding="utf-8") as f:
        json.dump(SERVICE, f)
    return manifest


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", required=True)
    print(json.dumps(write(ap.parse_args().out), indent=1))
