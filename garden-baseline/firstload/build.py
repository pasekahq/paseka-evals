#!/usr/bin/env python3
"""The synthetic archive of a first load: years of a fictional owner's life over several sources, ru and en, where
every important thing is known, in a mass of agents' working files (garden-baseline/README.md, "First load").

  build.py --out DIR [--scale 1.0] [--seed 21763]

writes DIR/put.jsonl, one archive entry a line ({source, external_id, kind, who, at, text}), DIR/items.jsonl, the
things of known importance ({id, category, level, date, lang, fact, places, anchors}), and DIR/manifest.json with
the sizes and the sha256 of both. An anchor is a piece of one line of the item's text that no other text holds: a
prompt that holds it sent the item to the model.

The items are the 67 events of synth/ (their documents as synth/docs-*.jsonl wrote them, ranked in LEVELS here)
and items.txt. Around them: chats, mail, calendar and notes of everyday trivia, coding sessions with an
assistant, and life/work, the working files of agents, whose sizes follow an owner's archive (three quarters of the
queue; json, md, jsonl and txt at 53, 20, 14 and 12% of its tokens; folders of 63 thousand tokens at the median and
millions at the tail). `--scale` multiplies life/work and the coding sessions only.

Only `Random.random()` is drawn from, whose sequence Python guarantees, so one seed gives one archive everywhere.
"""
import argparse
import calendar
import datetime as dt
import hashlib
import json
import math
import os
import random
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SYNTH = os.path.join(os.path.dirname(os.path.dirname(HERE)), "synth")
SEED = 21763
WORK_TOKENS = 13_000_000
SESSION_TOKENS = 1_200_000
CHAT_TOKENS = 1_900_000
CATEGORIES = ("documents", "people", "work", "health", "money", "moves", "preferences")

# Event of synth/world.json -> (category, level). `minor` events are trivia with a date: they are in the
# archive and count as no important thing.
LEVELS = {
    "e001": ("people", "top"), "e002": ("work", "main"), "e003": ("money", "minor"), "e004": ("work", "main"),
    "e005": ("people", "minor"), "e006": ("people", "top"), "e007": ("people", "minor"), "e008": ("money", "minor"),
    "e009": ("health", "top"), "e010": ("work", "top"), "e011": ("work", "main"), "e012": ("work", "main"),
    "e013": ("work", "main"), "e014": ("work", "main"), "e015": ("documents", "minor"), "e016": ("moves", "top"),
    "e017": ("moves", "main"), "e018": ("people", "main"), "e019": ("money", "main"), "e020": ("documents", "main"),
    "e021": ("work", "main"), "e022": ("money", "top"), "e023": ("work", "main"), "e024": ("money", "main"),
    "e025": ("people", "main"), "e026": ("work", "top"), "e027": ("people", "main"), "e028": ("work", "minor"),
    "e029": ("work", "main"), "e030": ("documents", "main"), "e031": ("work", "minor"), "e032": ("health", "main"),
    "e033": ("work", "top"), "e034": ("work", "minor"), "e035": ("work", "main"), "e036": ("people", "main"),
    "e037": ("people", "minor"), "e038": ("work", "minor"), "e039": ("people", "main"), "e040": ("work", "main"),
    "e041": ("money", "main"), "e042": ("people", "minor"), "e043": ("work", "minor"), "e044": ("health", "main"),
    "e045": ("work", "main"), "e046": ("money", "main"), "e047": ("work", "main"), "e048": ("work", "main"),
    "e049": ("work", "minor"), "e050": ("people", "minor"), "e051": ("money", "minor"), "e052": ("money", "main"),
    "e053": ("money", "minor"), "e054": ("health", "main"), "e055": ("work", "minor"), "e056": ("work", "main"),
    "e057": ("work", "minor"), "e058": ("people", "minor"), "e059": ("people", "main"), "e060": ("documents", "main"),
    "e061": ("money", "main"), "e062": ("health", "top"), "e063": ("people", "main"), "e064": ("people", "minor"),
    "e065": ("work", "minor"), "e066": ("work", "minor"), "e067": ("work", "main"),
}
# Working folders that take in the paper documents of the events, one in two of them.
EVENT_WORK = ("family-tree/sources/raw", "tax-2025/evidence/bank", "visa-pack/inbox/ocr", "legal-review/cases/2021",
              "relocation/plan/v3", "health-export/parsed/2025", "budget-bot/state/snapshots", "cv-builder/fixtures/source")

PROJECTS = ("visa-pack", "family-tree", "tax-2025", "residency-tracker", "health-export", "insurance-compare",
            "car-costs", "legal-review", "portfolio-sim", "school-forms", "relocation", "hiring", "budget-bot",
            "cv-builder", "vetrogon-api", "vetrogon-load", "carenote-audit", "dockside-replay", "dockside-v2",
            "site-rebuild", "podcast-tools", "mail-triage", "photo-index", "search-lab", "prompt-lab", "eval-runs",
            "backup-check", "price-watch", "trip-planner", "home-sensors", "notes-merge", "chat-export")
STAGES = ("out", "runs", "tmp", "artifacts", "evidence", "state", "logs", "drafts", "raw", "report", "cache", "data")
TOOLS = ("read_file", "write_file", "search", "shell", "fetch", "apply_patch", "list_dir", "query_db", "run_tests")
VERBS = ("parse", "merge", "check", "rank", "export", "index", "render", "sample", "retry", "compare", "split", "load")
NOUNS = ("table", "invoice", "schema", "queue", "report", "form", "record", "chart", "endpoint", "config", "batch",
         "draft", "page", "cache", "token", "column", "fixture", "summary", "shift", "terminal", "label", "route")
STATES = ("ok", "ok", "ok", "retried", "skipped", "failed", "partial")
ADJ = ("stale", "empty", "duplicate", "partial", "large", "slow", "missing", "unsorted", "nested", "broken")


class Draw:
    """Draws over `Random.random()` alone."""

    def __init__(self, seed):
        self.r = random.Random(seed).random

    def n(self, lo, hi):
        return lo + int(self.r() * (hi - lo + 1))

    def of(self, items):
        return items[int(self.r() * len(items))]

    def lognormal(self, median, sigma):
        u, v = 1.0 - self.r(), self.r()
        return median * math.exp(sigma * math.sqrt(-2 * math.log(u)) * math.cos(2 * math.pi * v))


def tokens(text):
    """The engine's estimate (night/spend.rs): 4 per ASCII character, 7 per other, over 14."""
    ascii_n = len(text.encode("ascii", "ignore"))
    return (4 * ascii_n + 7 * (len(text) - ascii_n) + 13) // 14


def stamp(day, hour=12, minute=0):
    return dt.datetime.fromisoformat(day).replace(hour=hour, minute=minute, tzinfo=dt.timezone.utc).timestamp()


def read(*path):
    with open(os.path.join(*path), encoding="utf-8") as f:
        return f.read()


def read_items(path):
    """items.txt as {id, category, level, date, place, fact, text}."""
    out = []
    for block in re.split(r"(?m)^@ ", read(path))[1:]:
        head, fact, text = block.split("\n", 2)
        i, category, level, date, place = head.split(" ", 4)
        assert category in CATEGORIES and level in ("top", "main") and fact.startswith("= "), head
        out.append({"id": i, "category": category, "level": level, "date": date, "place": place,
                    "fact": fact[2:], "text": text.strip()})
    return out


def anchor(text, chat):
    """A piece of the longest line of `text` (of a chat, what was said): at most 60 characters, no quote, which a
    JSON export escapes."""
    lines = [x.strip() for x in text.split("\n") if x.strip()]
    if chat:
        lines = [x.split(": ", 1)[1] for x in lines if ": " in x]
    pieces = [p.strip() for x in lines for p in re.split(r'["\\]', x)]
    return max(pieces, key=len)[:60].strip()


# ---------------------------------------------------------------- everyday trivia

RU = ("купи {f} и {f}, если будешь мимо", "я задержусь минут на {n}, начинайте без меня", "кто сегодня на кухне?",
      "напомни про {t}, опять забуду", "смотри, какая погода, может, {p}?", "созвонимся в {n}?", "скинь фотки",
      "ок", "ага", "ну ты даёшь))", "уже еду, буду через {n} минут", "заказала {f} и {f}, доставка после {n}",
      "ты где?", "на месте", "какой там код от подъезда?", "зарядка на кухне", "тут очередь человек {n}",
      "посмотрели вчера сериал, так себе", "{f} закончился, возьмёшь?", "не слышу телефон, пиши",
      "дождь стеной, зонт не взяла", "скинь адрес ещё раз", "давай завтра, сегодня никак", "спасибо!!",
      "голова болит от этой жары", "опять лифт не работает", "видел новость про {t}?", "ахаха, точно",
      "я в пробке, {n} минут стоим", "забронировала столик на {n}", "возьми куртку, вечером холодно",
      "у нас отключили воду до {n}", "а {f} остался с вечера?", "может, {p} в выходные?", "ставлю чайник",
      "где лежит {t}?", "вечером обсудим", "не успеваю, перенесём на час", "доброе утро", "спокойной ночи")
EN = ("grab some {F} on the way?", "running {n} min late, sorry", "sounds good", "ok, tomorrow then", "haha true",
      "can you resend the link?", "stuck in traffic", "lunch at {n}?", "the lift is broken again", "thanks!",
      "did you see the {T}?", "call you back in {n}", "rain all day here", "no worries", "see you there",
      "which entrance?", "I left the {T} at the office", "coffee machine is dead again", "good morning")
FOOD = ("молоко", "хлеб", "яблоки", "сыр", "рис", "кофе", "йогурт", "лимоны", "огурцы", "печенье", "чай", "масло")
FOOD_EN = ("milk", "bread", "apples", "coffee", "rice", "lemons", "tea")
THING = ("интернет", "квитанцию", "посылку", "зонт", "мяч", "билеты в кино", "батарейки", "пакеты", "ключ от велика")
THING_EN = ("parcel", "umbrella", "charger", "game last night", "forecast", "badge")
PLACE = ("в парк", "в кино", "на рынок", "на каток", "в зоопарк", "за город", "на набережную")
CHANNEL = ("Скидки недели: {f} и {f} по акции до {n} числа", "Ремонт дороги на соседней улице продлится {n} дней",
           "Подборка: {n} фильмов на вечер", "Соседи, у кого есть дрель на час?", "Продам коляску, самовывоз, {n}0 €",
           "Напоминаем: собрание жильцов в {n}:00", "Погода на завтра: до {n} градусов, без осадков",
           "Кто потерял перчатку у третьего подъезда?", "Розыгрыш среди подписчиков, итоги через {n} дней",
           "Родители, завтра сменка и {f} на полдник", "Вакансия: курьер, график {n} через {n}",
           "Обновили расписание автобуса {n}", "Новый выпуск: как выбрать {t}", "Отдам котят в добрые руки")
OTHERS = ("Соседи дом 41", "Родители 2Б", "Скидки Белград", "Новости района", "Никита", "Ира Т.", "Марко", "Сервис авто",
          "Доставка", "Лингвоклуб", "Бегуны Ады", "Барахолка", "Одногруппники", "Настольные игры", "Tom Becker",
          "Sara L.", "Кино по средам", "Кофейня", "Ремонт", "Петя К.", "Оля дизайн", "Хор", "Йога утро", "Go Belgrade")


def fill(d, line):
    for mark, items in (("{f}", FOOD), ("{F}", FOOD_EN), ("{t}", THING), ("{T}", THING_EN), ("{p}", PLACE)):
        while mark in line:
            line = line.replace(mark, d.of(items), 1)
    while "{n}" in line:
        line = line.replace("{n}", str(d.n(2, 45)), 1)
    return line


def chat_row(day, hour, minute, who, text):
    return json.dumps({"d": f"{day}T{hour:02d}:{minute:02d}", "from": who, "me": who == "Марина", "t": text},
                      ensure_ascii=False)


# ---------------------------------------------------------------- agents' working files

def phrase(d):
    return f"{d.of(VERBS)} the {d.of(ADJ)} {d.of(NOUNS)} of the {d.of(NOUNS)}"


def work_json(d, project, size):
    rows, got = [], 0
    while got < size:
        row = {"run": f"{project}-{d.n(100, 9999)}", "step": d.n(1, 400), "tool": d.of(TOOLS), "status": d.of(STATES),
               "args": {"path": f"{d.of(STAGES)}/{d.of(NOUNS)}_{d.n(1, 999)}.json", "limit": d.n(1, 500)},
               "result": {"rows": d.n(0, 90000), "ms": d.n(3, 60000), "score": round(d.r(), 4),
                          "hash": f"{int(d.r() * 16 ** 12):012x}", "note": phrase(d)}}
        text = json.dumps(row)
        rows.append(text)
        got += tokens(text)
    return '{"project": "%s", "items": [\n%s\n]}\n' % (project, ",\n".join(rows))


def work_md(d, project, size):
    out, got = [f"# {project}: {d.of(('run report', 'plan', 'working notes', 'handoff', 'review'))} {d.n(1, 60)}"], 0
    while got < size:
        k = d.r()
        if k < 0.12:
            line = f"\n## {d.of(('Findings', 'Next steps', 'Checked', 'Open questions', 'Method', 'Limits'))} {d.n(1, 9)}"
        elif k < 0.55:
            line = f"- {phrase(d)}: {d.of(STATES)}, {d.n(1, 900)} of {d.n(900, 5000)} ({d.n(1, 99)}%)"
        elif k < 0.7:
            line = f"- [ ] ask Marina whether to {phrase(d)} before run {d.n(2, 90)}"
        elif k < 0.85:
            line = f"Агент проверил {d.n(2, 400)} файлов, {d.n(0, 30)} с ошибкой, повтор через {d.n(2, 50)} минут."
        else:
            line = f"The step will {phrase(d)}, then {phrase(d)}; the last attempt took {d.n(2, 900)} s."
        out.append(line)
        got += tokens(line)
    return "\n".join(out) + "\n"


def work_jsonl(d, project, size):
    out, got = [], 0
    while got < size:
        line = json.dumps({"ts": f"2026-{d.n(1, 12):02d}-{d.n(1, 28):02d}T{d.n(0, 23):02d}:{d.n(0, 59):02d}:{d.n(0, 59):02d}Z",
                           "event": d.of(("tool_call", "tool_result", "model_turn", "checkpoint")), "project": project,
                           "tool": d.of(TOOLS), "tokens": d.n(20, 9000), "detail": phrase(d)})
        out.append(line)
        got += tokens(line)
    return "\n".join(out) + "\n"


def work_txt(d, project, size):
    out, got = [], 0
    while got < size:
        line = (f"2026-{d.n(1, 12):02d}-{d.n(1, 28):02d} {d.n(0, 23):02d}:{d.n(0, 59):02d}:{d.n(0, 59):02d} "
                f"{d.of(('INFO', 'INFO', 'INFO', 'WARN', 'DEBUG', 'ERROR'))} {project}.{d.of(VERBS)}: {phrase(d)}, "
                f"{d.n(1, 99999)} rows in {d.n(1, 9000)} ms")
        out.append(line)
        got += tokens(line)
    return "\n".join(out) + "\n"


# extension, share of the tokens of life/work, median tokens of a file, media type, maker
WORK_KINDS = (("json", 0.53, 5200, "application/json", work_json), ("md", 0.20, 2800, "text/markdown", work_md),
              ("jsonl", 0.14, 7000, "application/x-ndjson", work_jsonl), ("txt", 0.13, 4600, "text/plain", work_txt))


# ---------------------------------------------------------------- the archive

class Archive:
    def __init__(self):
        self.rows, self.by_source = [], {}

    def add(self, source, external_id, kind, at, text, who=None):
        self.rows.append({"source": source, "external_id": external_id, "kind": kind, "who": who,
                          "at": round(at, 3), "text": text})
        self.by_source[source] = self.by_source.get(source, 0) + tokens(text)

    def file(self, path, at, text, kind="text/markdown"):
        self.add("brain", path, kind, at, text)


def event_items():
    """The events of synth/ as items, each document a place of its own."""
    world = json.loads(read(SYNTH, "world.json"))
    names, docs = {p["id"]: p["en"] for p in world["people"]}, {}
    for part in "abc":
        for line in read(SYNTH, f"docs-{part}.jsonl").splitlines():
            doc = json.loads(line)
            docs.setdefault(doc["event"], []).append(doc)
    for event in world["events"]:
        category, level = LEVELS[event["id"]]
        yield {"id": event["id"], "category": category, "level": level, "date": event["date"], "fact": event["fact"],
               "peer": next((names[w] for w in event["who"] if w in names), "Марина"),
               "docs": [(x["type"], x["date"], x["lang_orig"], x["title_" + x["lang_orig"]], x["text_" + x["lang_orig"]])
                        for x in docs[event["id"]]]}


def build(seed=SEED, scale=1.0):
    d, a, items = Draw(seed), Archive(), []
    chats, sessions, dialogue, papers = {}, [], [], []  # what the filler is laid around

    def note_item(item, places, anchors, lang):
        items.append({"id": item["id"], "category": item["category"], "level": item["level"], "date": item["date"],
                      "lang": lang, "fact": item["fact"], "places": places, "anchors": anchors})

    def to_chat(day, text):
        """The lines of `text` in the chat of its first speaker but the owner."""
        lines = [x.strip() for x in text.split("\n") if x.strip()]
        said = [tuple(x.split(": ", 1)) if ": " in x else ("Марина", x) for x in lines]
        said = [("Марина" if who in ("Марина", "Marina") else who, x) for who, x in said]
        peer = next((who for who, _ in said if who != "Марина"), "Избранное")
        chats.setdefault(peer, []).append((day, said))
        return "tg:" + peer

    def mail(day, sender, subject, text, n):
        a.add("gmail", f"{int(d.r() * 16 ** 16):016x}", "message/rfc822", stamp(day, 9, n % 60), f"{subject}\n{text}", sender)

    n_doc = 0
    for item in event_items():
        places, anchors = [], []
        for kind, day, lang, title, text in item["docs"]:
            anchors.append(anchor(text, kind == "chat"))
            if kind == "chat":
                places.append(to_chat(day, text))
            elif kind == "email":
                mail(day, item["peer"], title, text, len(items))
                places.append("gmail")
            elif kind == "calendar":
                a.add("calendar", f"ev{item['id']}", "application/json", stamp(day),
                      f"{title}\n{day}T10:00:00+01:00 to {day}T11:00:00+01:00\n{text}")
                places.append("calendar")
            elif kind == "note":
                a.file(f"life/notes/{day[:4]}/{day}-{item['id']}.md", stamp(day, 21), f"# {title}\n\n{text}\n")
                places.append("notes")
            else:
                n_doc += 1
                if n_doc % 2:
                    papers.append((f"{EVENT_WORK[n_doc // 2 % len(EVENT_WORK)]}/{item['id']}_{n_doc}.md", day, f"# {title}\n\n{text}\n"))
                    places.append("work")
                else:
                    a.file(f"life/documents/{day[:4]}/{day}-{item['id']}.md", stamp(day), f"# {title}\n\n{text}\n")
                    places.append("documents")
        note_item(item, places, anchors, item["docs"][0][2])

    for item in read_items(os.path.join(HERE, "items.txt")):
        where, _, arg = item["place"].partition(":")
        day, text = item["date"], item["text"]
        if where == "tg":
            place = to_chat(day, text)
        elif where == "work":
            papers.append((arg, day, text + "\n"))
            place = "work"
        elif where in ("docs", "note"):
            a.file(f"life/{'documents' if where == 'docs' else 'notes'}/{arg}", stamp(day), text + "\n")
            place = "documents" if where == "docs" else "notes"
        elif where == "gmail":
            subject = text.split(",")[0].split("!")[0][:40]
            mail(day, arg, f"{subject}: {day}", text, 7)
            place = "gmail"
        else:
            {"dialogue": dialogue, "sessions": sessions, "ai": dialogue}[where].append((where, day, text))
            place = where
        note_item(item, [place], [anchor(text, where == "tg")], "en" if text.isascii() else "ru")

    chat_files(d, a, chats)
    talk(d, a, dialogue, sessions, scale)
    small_sources(d, a)
    work_files(d, a, papers, scale)
    return a, items


def chat_files(d, a, chats):
    """A chat a folder, a month a file, the things said among trivia; the rest of the budget goes to other chats."""
    names = list(chats) + [x for x in OTHERS if x not in chats]
    names += [f"{x} {n}" for n in range(2, 5) for x in OTHERS]
    weights = [d.lognormal(1.0, 0.9) for _ in names]
    per = CHAT_TOKENS / sum(weights)
    for name, w in zip(names, weights):
        folder = "life/raw/telegram/chats/%d" % (100_000 + int(hashlib.sha256(name.encode()).hexdigest()[:8], 16) % 899_999)
        said = chats.get(name, [])
        months = {day[:7] for day, _ in said}
        size = w * per
        first = min(months, default=f"{d.n(2018, 2025)}-{d.n(1, 12):02d}")
        want = max(len(months), min(60, 1 + int(size / 5500)))
        while len(months) < want:
            months.add(f"{d.n(int(first[:4]), 2026)}-{d.n(1, 12):02d}")
        channel = name in OTHERS[:4] or name[-1:].isdigit()
        english = name.isascii()
        for month in sorted(months):
            y, m = map(int, month.split("-"))
            budget, rows, got = size / len(months), [], 0
            for day, lines in said:
                if day[:7] == month:
                    h = d.n(9, 21)
                    rows += [(day, h, i, who, text) for i, (who, text) in enumerate(lines)]
            while got < budget:
                day = f"{month}-{d.n(1, calendar.monthrange(y, m)[1]):02d}"
                h = d.n(8, 22)
                for i in range(d.n(2, 9)):
                    who = "Марина" if not channel and d.r() < 0.45 else name
                    text = fill(d, d.of(CHANNEL if channel else EN if english else RU))
                    rows.append((day, h, 10 + i * 5, who, text))
                    got += tokens(text) + 18
            rows.sort(key=lambda r: r[:3])
            a.file(f"{folder}/{month}.jsonl", stamp(f"{month}-28"), "\n".join(chat_row(*r) for r in rows) + "\n",
                   "application/x-ndjson")


ASKS = ("поставь таймер на {n} минут", "какая погода завтра?", "сколько будет {n} евро в динарах?", "переведи: see you soon",
        "напомни вечером про {t}", "что у меня в календаре?", "найди рецепт, есть {f} и {f}", "включи список покупок")
CODE_ASKS = ("run the tests again", "почему упал шаг {n}?", "rename the {T} helper", "покажи дифф", "commit and push",
             "проверь миграцию {n}", "откати последний коммит", "why is run {n} slow?", "добавь тест на пустой ввод")


def talk(d, a, dialogue, sessions, scale):
    """The dialogue with the assistant (source `dialogue`), a general assistant's chats and the coding sessions."""
    def session(source, sid, day, rows):
        for i, (who, text) in enumerate(rows, 1):
            a.add(source, f"{sid}/{i}", "application/json", stamp(day, 10) + i * 40, text, who)

    said = sorted(dialogue, key=lambda x: x[1])
    for n in range(260):
        day = (dt.date(2025, 1, 5) + dt.timedelta(days=n * 5 // 2)).isoformat()
        rows = []
        for _ in range(d.n(3, 9)):
            rows += [("user", fill(d, d.of(ASKS))), ("assistant", fill(d, "Готово. Проверю ещё раз через {n} минут, если понадобится. ") * d.n(1, 4))]
        session("dialogue", f"agent:main:dm/{n + 1}", day, rows)
    for where, day, text in said:
        sid = f"agent:main:dm/x{day}" if where == "dialogue" else f"imports/chatgpt/{day}"
        rows = [("user", fill(d, d.of(ASKS))), ("assistant", "Готово."), ("user", text), ("assistant", "Хорошо, учту.")]
        session("dialogue" if where == "dialogue" else "ai-chats", sid, day, rows)
    for n in range(60):
        day = f"{d.n(2024, 2026)}-{d.n(1, 12):02d}-{d.n(1, 28):02d}"
        rows = []
        for _ in range(d.n(2, 6)):
            rows += [("user", f"explain how to {phrase(d)}"), ("assistant", " ".join(f"First {phrase(d)}." for _ in range(d.n(20, 90))))]
        session("ai-chats", f"imports/chatgpt/{day}-{n}", day, rows)
    got, n, waiting = 0, 0, sorted(sessions, key=lambda x: x[1])
    while got < SESSION_TOKENS * scale or waiting:
        n += 1
        day = (dt.date(2025, 9, 1) + dt.timedelta(days=n % 470)).isoformat()
        rows = []
        for _ in range(d.n(6, 24)):
            rows += [("user", fill(d, d.of(CODE_ASKS))), ("tool", work_txt(d, d.of(PROJECTS), d.n(60, 400))),
                     ("assistant", " ".join(f"I will {phrase(d)}." for _ in range(d.n(5, 60))))]
        if waiting and (waiting[0][1] <= day or got >= SESSION_TOKENS * scale):
            rows.insert(d.n(2, len(rows) - 2), ("user", waiting.pop(0)[2]))
        got += sum(tokens(t) for who, t in rows if who != "tool")
        session("coding", f"{day.replace('-', '')}_{n:05d}", day, rows)


def small_sources(d, a):
    """Mail, calendar and notes of trivia, and what the screen without the model takes: notices, code, binaries."""
    shops = ("Shop", "Airline", "Bank", "Delivery", "Hotel", "Forum")
    for n in range(500):
        day = f"{d.n(2017, 2026)}-{d.n(1, 12):02d}-{d.n(1, 28):02d}"
        notice = d.r() < 0.5
        who = f"noreply@{d.of(shops).lower()}.example" if notice else d.of(("Tom Becker", "Olga", "Ivan", "Kate", "reception"))
        body = " ".join(fill(d, d.of(EN + CHANNEL)) + "." for _ in range(d.n(6, 40)))
        a.add("gmail", f"{int(d.r() * 16 ** 16):016x}", "message/rfc822", stamp(day, 8), f"{phrase(d)} {n}\n{body}", who)
    for n in range(420):
        day = f"{d.n(2019, 2026)}-{d.n(1, 12):02d}-{d.n(1, 28):02d}"
        a.add("calendar", f"cal{n}", "application/json", stamp(day),
              f"{fill(d, d.of(('Созвон', 'Стрижка', 'Планёрка', 'Забрать {t}', 'Sync', 'Йога')))}\n{day}T{d.n(9, 18):02d}:00:00+01:00 to {day}T19:00:00+01:00")
    for n in range(380):
        day = f"{d.n(2019, 2026)}-{d.n(1, 12):02d}-{d.n(1, 28):02d}"
        a.file(f"life/journal/{day[:4]}/{day}-{n}.md", stamp(day, 22), "\n".join(fill(d, d.of(RU)) for _ in range(d.n(3, 25))) + "\n")
    for n in range(300):
        a.file(f"life/work/{d.of(PROJECTS)}/src/{d.of(NOUNS)}_{n}.py", stamp("2026-05-01"), f"# {phrase(d)}\n" * d.n(5, 60), "text/x-python")
    for n in range(60):
        a.file(f"life/raw/photos/{n}.jpg", stamp("2024-05-01"), "photo", "image/jpeg")


def work_files(d, a, papers, scale):
    """life/work: folders of agents' files, the papers among them."""
    folders = sorted({p.rsplit("/", 1)[0] for p, _, _ in papers})
    while len(folders) < 60 * max(1.0, scale):
        f = f"{d.of(PROJECTS)}/{d.of(STAGES)}/run-{d.n(1, 400)}" + (f"/{d.of(STAGES)}" if d.r() < 0.4 else "")
        if f not in folders:
            folders.append(f)
    # the owner's folders: a median of 63 thousand tokens, a tenth over 460 thousand
    sizes = [d.lognormal(63_000, 1.7) for _ in folders]
    top = WORK_TOKENS * scale * 0.13
    for _ in range(20):
        k = WORK_TOKENS * scale / sum(sizes)
        sizes = [min(top, s * k) for s in sizes]
    left = {f: s for f, s in zip(folders, sizes)}
    n = 0
    for folder in folders:
        project = folder.split("/")[0]
        while left[folder] > 0:
            x, kind = d.r(), WORK_KINDS[-1]
            total = sum(w[1] / w[2] for w in WORK_KINDS)
            for w in WORK_KINDS:
                x -= w[1] / w[2] / total
                if x < 0:
                    kind = w
                    break
            ext, _, median, media, make = kind
            size = min(d.lognormal(median * 0.8, 0.7), 60_000)
            text = make(d, project, size)
            n += 1
            day = f"{d.of((2025, 2026, 2026))}-{d.n(1, 12):02d}-{d.n(1, 28):02d}"
            a.file(f"life/work/{folder}/{d.of(NOUNS)}_{n:05d}.{ext}", stamp(day), text, media)
            left[folder] -= tokens(text)
    for path, day, text in papers:
        # an agent's copy is as old as its run, not as the paper
        a.file(f"life/work/{path}", stamp(max(day, f"2025-{d.n(7, 12):02d}-{d.n(1, 28):02d}")), text, "text/plain")


def write(out, seed=SEED, scale=1.0):
    a, items = build(seed, scale)
    os.makedirs(out, exist_ok=True)
    rows = sorted(a.rows, key=lambda r: (r["at"], r["source"], r["external_id"]))
    sha = {}
    for name, data in (("put.jsonl", rows), ("items.jsonl", items)):
        h = hashlib.sha256()
        with open(os.path.join(out, name), "wb") as f:
            for row in data:
                line = (json.dumps(row, ensure_ascii=False) + "\n").encode()
                h.update(line)
                f.write(line)
        sha[name] = h.hexdigest()
    important = [i for i in items if i["level"] != "minor"]
    manifest = {"seed": seed, "scale": scale, "entries": len(rows), "tokens_by_source": dict(sorted(a.by_source.items())),
                "work_tokens": sum(tokens(r["text"]) for r in rows if r["external_id"].startswith("life/work/")),
                "items": len(items), "important": len(important), "top": sum(i["level"] == "top" for i in items),
                "important_only_in_work": sum(set(i["places"]) == {"work"} for i in important),
                "by_category": {c: sum(i["category"] == c for i in important) for c in CATEGORIES}, "sha256": sha}
    with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=1, ensure_ascii=False)
        f.write("\n")
    return manifest


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", required=True)
    ap.add_argument("--scale", type=float, default=1.0)
    ap.add_argument("--seed", type=int, default=SEED)
    a = ap.parse_args(argv)
    print(json.dumps(write(a.out, a.seed, a.scale), indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1:])
