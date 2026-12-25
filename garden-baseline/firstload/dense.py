#!/usr/bin/env python3
"""A synthetic archive as dense as a real one: lasting facts in most of its pieces, among small talk on the same subjects
(../README.md, "The dense archive").

  dense.py --out DIR [--seed 52117] [--scale 1.0]

writes DIR/put.jsonl and DIR/items.jsonl in build.py's format, and DIR/manifest.json with their sha256. The phrases are
dense.json, written by claude-opus-5-5 from a brief that names no mark of priority.py: for each subject what a new
assistant should know first (`top`), what stays true (`main`), and lines on the same subject of no use in a year
(`minor`). A thing is important because its author meant it so, whatever words it holds. The shape of the archive, its
kinds of files, their sizes and how many things a piece holds, is in SHAPE, set by aggregate figures of one half of a
real owner's slice; no text of it is here. The same thing said in several places is one item.
"""
import argparse
import datetime as dt
import hashlib
import json
import math
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import build  # noqa: E402

SEED = 52117
BLOCK = 7_000  # estimated tokens: about what the engine takes of a file as one unit
SHAPE = {
    # kind: groups, files a group (median, sigma, most), tokens a file (median, sigma, most), share of groups without a thing
    "chat": (54, 2.0, 1.5, 75, 6_500, 1.3, 40_000, 0.04),
    "json": (28, 7.0, 1.1, 80, 13_000, 1.0, 45_000, 0.08),
    "txt": (2, 45.0, 0.3, 60, 13_000, 0.2, 20_000, 0.0),
    "jsonl": (4, 8.0, 0.5, 14, 14_000, 0.4, 20_000, 0.1),
    "md": (18, 2.6, 0.8, 12, 2_800, 1.5, 20_000, 0.1),
    "notes": (4, 55.0, 0.7, 120, 700, 1.7, 24_000, 0.0),
    "lists": (14, 2.0, 0.7, 12, 700, 1.7, 12_000, 0.3),
}
TALK = {"dialogue": (64, 8_000, 1.0, 12_000), "coding": (180, 4_200, 1.3, 12_000)}
THINGS = {"rate": 1.15, "power": 0.55, "group": 0.4, "piece": 0.45, "top": 0.04, "top_group": 0.9}
GIANT = 0.75  # the first group of chats and of json files has the most files and is this much as rich
MINOR, POST = 0.22, 0.05  # of the other lines of a chat; a note has the same share of the first
SUBJECTS = (("work", 25), ("moves", 18), ("money", 17), ("health", 17), ("people", 13), ("preferences", 6), ("documents", 4))

NAMES = (("Рената", "Ренаты", "Ренате", "Ренатой"), ("Глеб", "Глеба", "Глебу", "Глебом"), ("Тоня", "Тони", "Тоне", "Тоней"),
         ("Марат", "Марата", "Марату", "Маратом"), ("Яна", "Яны", "Яне", "Яной"), ("Платон", "Платона", "Платону", "Платоном"),
         ("Лида", "Лиды", "Лиде", "Лидой"), ("Эдик", "Эдика", "Эдику", "Эдиком"), ("Соня", "Сони", "Соне", "Соней"),
         ("Борис", "Бориса", "Борису", "Борисом"), ("Аля", "Али", "Але", "Алей"), ("Захар", "Захара", "Захару", "Захаром"),
         ("Вера", "Веры", "Вере", "Верой"), ("Роман", "Романа", "Роману", "Романом"), ("Нелли", "Нелли", "Нелли", "Нелли"),
         ("Савва", "Саввы", "Савве", "Саввой"), ("Ульяна", "Ульяны", "Ульяне", "Ульяной"), ("Артур", "Артура", "Артуру", "Артуром"))
NAMES_EN = ("Renata", "Gleb", "Tonya", "Marat", "Yana", "Platon", "Lida", "Noah", "Sonya", "Boris", "Holly", "Zakhar", "Vera", "Ruben")
CITIES = (("Рига", "в Риге", "в Ригу"), ("Валенсия", "в Валенсии", "в Валенсию"), ("Тверь", "в Твери", "в Тверь"),
          ("Краков", "в Кракове", "в Краков"), ("Самара", "в Самаре", "в Самару"), ("Гданьск", "в Гданьске", "в Гданьск"),
          ("Ереван", "в Ереване", "в Ереван"), ("Измир", "в Измире", "в Измир"), ("Пермь", "в Перми", "в Пермь"),
          ("Лион", "в Лионе", "в Лион"), ("Вильнюс", "в Вильнюсе", "в Вильнюс"), ("Псков", "в Пскове", "в Псков"))
CITIES_EN = ("Riga", "Valencia", "Krakow", "Gdansk", "Yerevan", "Izmir", "Lyon", "Vilnius", "Leeds", "Porto")
MONTHS = (("январь", "января", "в январе", "January"), ("февраль", "февраля", "в феврале", "February"), ("март", "марта", "в марте", "March"),
          ("апрель", "апреля", "в апреле", "April"), ("май", "мая", "в мае", "May"), ("июнь", "июня", "в июне", "June"),
          ("июль", "июля", "в июле", "July"), ("август", "августа", "в августе", "August"), ("сентябрь", "сентября", "в сентябре", "September"),
          ("октябрь", "октября", "в октябре", "October"), ("ноябрь", "ноября", "в ноябре", "November"), ("декабрь", "декабря", "в декабре", "December"))
FIRMS = ("Норд Линия", "Кедр и Ко", "Тихий Дом", "Альта Фонд", "Вектор Плюс", "Синий Мост", "Лаборатория Эхо", "Мартовский Свет")
FIRMS_EN = ("Nordline", "Cedar & Co", "Quiet House", "Alta Fund", "Bluebridge", "Echo Lab", "Marchlight", "Vector Plus")
STREETS = ("Липовая", "Заречная", "Мельничная", "Портовая", "Садовая", "Кленовая", "Литейная", "Озёрная", "Верхняя", "Гончарная")
STREETS_EN = ("Linden", "River", "Mill", "Harbour", "Garden", "Maple", "Foundry", "Lake", "Upper", "Potter")
PROJECTS = ("life-digest", "chat-reader", "profile-notes", "voice-diary", "timeline", "people-map", "old-phone", "letters", "studio-books",
            "health-log", "money-map", "memory-draft", "interviews", "album-notes")
SOURCES = ("messenger", "voice", "mail", "phone", "papers", "calls")


class Bank:
    """dense.json's phrases, their slots filled; what was said once may be said again."""

    def __init__(self, d, data):
        self.d, self.data = d, data

    def fill(self, line, ru):
        d = self.d

        def one(m):
            k = m.group(1)
            if k.startswith("name"):
                return d.of(NAMES)[("name", "name_gen", "name_dat", "name_ins").index(k)] if ru else d.of(NAMES_EN)
            if k.startswith("city"):
                return d.of(CITIES)[("city", "city_in", "city_to").index(k)] if ru else d.of(CITIES_EN)
            if k == "sum":
                return self.amount(ru)
            if k == "date":
                m = d.of(MONTHS)
                return d.of((f"{d.n(1, 28)} {m[1] if ru else m[3]}", f"{d.n(1, 28):02d}.{d.n(1, 12):02d}", f"{d.n(1, 28):02d}.{d.n(1, 12):02d}.{d.n(2016, 2026)}"))
            if k in ("month", "month_in"):
                return d.of(MONTHS)[0 if k == "month" and ru else 2 if ru else 3]
            if k == "year":
                return str(d.n(2009, 2026))
            if k == "n":
                return str(d.n(2, 40))
            if k == "firm":
                return d.of(FIRMS if ru else FIRMS_EN)
            if k == "street":
                return f"{d.of(STREETS)}, {d.n(1, 90)}" if ru else f"{d.n(1, 90)} {d.of(STREETS_EN)} St"
            return d.of((f"№ {d.n(1000, 99999)}", f"{d.n(10, 99)} {d.n(100000, 999999)}", f"{d.of('ABKMT')}{d.n(1000, 9999)}-{d.n(10, 99)}"))
        return re.sub(r"\{(\w+)\}", one, line)

    def amount(self, ru):
        n = self.d.n(2, 90)
        return self.d.of((f"{n}0 000 ₽", f"{n * 50} €", f"{n} тыс", f"{n}00 000 руб", f"{n * 10} евро") if ru
                         else (f"€{n * 50}", f"{n}k", f"${n * 100}", f"{n * 20} euros"))

    def thing(self, level, register, ru):
        """(subject, line) of a level: top, main or minor."""
        x = self.d.r() * sum(w for _, w in SUBJECTS)
        for subject, w in SUBJECTS:
            x -= w
            if x < 0:
                break
        return subject, self.fill(self.d.of(self.data[f"{register}/{subject}/{'ru' if ru else 'en'}"][level]), ru)

    def plain(self, kind, ru):
        return self.fill(self.d.of(self.data[f"plain/{kind}/{'ru' if ru else 'en'}"]["lines"]), ru)


class Maker:
    def __init__(self, seed, scale):
        self.d, self.a, self.scale = build.Draw(seed), build.Archive(), scale
        self.bank = Bank(self.d, json.loads(build.read(os.path.dirname(os.path.abspath(__file__)), "dense.json")))
        self.items = {}

    def lot(self, mean):
        """A Poisson draw."""
        left, n = math.exp(-min(mean, 40)), 0
        x = self.d.r()
        while x > left:
            n += 1
            x *= self.d.r()
        return n

    def things(self, size, group, register, ru, place):
        """The important lines of one block of `size` tokens."""
        t, out = THINGS, []
        mean = t["rate"] * (size / 1000) ** t["power"] * group["rich"] * self.d.lognormal(1.0, t["piece"])
        for _ in range(self.lot(mean) if group["life"] else 0):
            level = "top" if self.d.r() < group["top"] else "main"
            subject, line = self.bank.thing(level, register, ru)
            item = self.items.setdefault(line, {"id": f"d{len(self.items) + 1:05d}", "category": subject, "level": level,
                                                "lang": "ru" if ru else "en", "fact": line, "places": [], "anchors": [line]})
            if place not in item["places"]:
                item["places"].append(place)
            out.append(line)
        return out

    def block(self, size, group, register, ru, place, other):
        """`size` tokens of lines in a drawn order: the important ones among what `other()` gives."""
        out = [(x, True) for x in self.things(size, group, register, ru, place)]
        got = sum(build.tokens(x) + group["frame"] for x, _ in out)
        while got < size:
            x = other()
            out.append((x, False))
            got += build.tokens(x) + group["frame"]
        for i in range(len(out) - 1, 0, -1):
            j = self.d.n(0, i)
            out[i], out[j] = out[j], out[i]
        return out

    def group(self, dead, frame):
        t = THINGS
        return {"life": self.d.r() >= dead, "rich": self.d.lognormal(1.0, t["group"]), "frame": frame,
                "top": min(0.7, t["top"] * self.d.lognormal(1.0, t["top_group"])), "ru": self.d.r() < 0.78,
                "years": (self.d.n(2016, 2024), self.d.n(1, 3))}

    def files(self, kind):
        """(group's number, group, file's number, its tokens) of a kind."""
        groups, files, spread, most, size, wide, top, dead = SHAPE[kind]
        for g in range(max(1, round(groups * self.scale))):
            group = self.group(dead, {"chat": 22, "json": 62, "jsonl": 48}.get(kind, 2))
            own, count = self.d.lognormal(1.0, 0.5), max(1, min(most, round(self.d.lognormal(files, spread))))
            if g == 0 and kind in ("chat", "json"):
                group["life"], group["rich"], own, count = True, GIANT, 1.0, most
            for n in range(count):
                yield g, group, n, max(60, min(top, self.d.lognormal(size * own, wide)))

    def day(self, group):
        first, years = group["years"]
        return f"{min(2026, self.d.n(first, first + years))}-{self.d.n(1, 12):02d}-{self.d.n(1, 28):02d}"

    def small_talk(self, group, ru, channel=False):
        x = self.d.r()
        if channel or x < POST:
            return self.bank.plain("post", ru)
        return self.bank.thing("minor", "chat", ru)[1] if x < POST + MINOR else self.bank.plain("chat", ru)

    def note(self, ru):
        return self.bank.thing("minor", "digest", ru)[1] if self.d.r() < MINOR else self.bank.plain("note", ru)

    def chats(self):
        d = self.d
        for g, group, n, size in self.files("chat"):
            peer = NAMES[g % len(NAMES)][0] + ("" if g < len(NAMES) else f" {'АБВГД'[g // len(NAMES) - 1]}.")
            channel, rows = not group["life"], []
            month = f"{group['years'][0] + n // 12}-{n % 12 + 1:02d}"
            while size > 0:
                for x, _ in self.block(min(size, BLOCK), group, "chat", group["ru"], "chat", lambda: self.small_talk(group, group["ru"], channel)):
                    who = peer if channel or d.r() < 0.5 else "Инга"
                    rows.append((d.n(1, 28), d.n(8, 23), d.n(0, 59), who, x))
                size -= BLOCK
            rows.sort(key=lambda r: r[:3])
            text = "\n".join(json.dumps({"d": f"{month}-{a:02d}T{h:02d}:{m:02d}", "from": who, "me": who == "Инга", "t": x}, ensure_ascii=False)
                             for a, h, m, who, x in rows)
            self.a.file(f"life/raw/telegram/chats/{310_000 + g * 377}/{month}.jsonl", build.stamp(f"{month}-28"), text + "\n", "application/x-ndjson")

    def record(self, line, ru):
        d = self.d
        return {"id": f"{int(d.r() * 16 ** 10):010x}", "source": f"{d.of(SOURCES)}/{d.n(1, 900)}", "at": f"{d.n(2016, 2026)}-{d.n(1, 12):02d}-{d.n(1, 28):02d}",
                "text": line, "score": round(d.r(), 3)}

    def working(self, kind, ext, media):
        """Agents' files: what they wrote out of the owner's life, and in a group without it their own traces."""
        d = self.d
        for g, group, n, size in self.files(kind):
            project, ru = PROJECTS[g % len(PROJECTS)], group["ru"]
            folder = f"life/work/{project}/{build.STAGES[(g * 5 + len(kind)) % len(build.STAGES)]}/{kind}-{g + 1}"
            if not group["life"]:
                text = {"json": build.work_json, "jsonl": build.work_jsonl, "md": build.work_md}[ext](d, project, size)
            else:
                lines = []
                while size > 0:
                    lines += [x for x, _ in self.block(min(size, BLOCK), group, "digest", ru, "work", lambda: self.note(ru))]
                    size -= BLOCK
                if ext == "json":
                    text = json.dumps({"project": project, "part": n + 1, "records": [self.record(x, ru) for x in lines]}, ensure_ascii=False, indent=1) + "\n"
                elif ext == "jsonl":
                    text = "\n".join(json.dumps(self.record(x, ru), ensure_ascii=False) for x in lines) + "\n"
                else:
                    text = self.prose(lines, f"{project} {n + 1}" if ext == "md" else "")
            self.a.file(f"{folder}/part_{n + 1:03d}.{ext}", build.stamp(self.day({"years": (2025, 1)})), text, media)

    def prose(self, lines, title):
        d, out, row = self.d, [f"# {title}", ""] if title else [], []
        for x in lines:
            row.append(x if x[-1] in ".!?…" else x + ".")
            if d.r() < 0.4:
                out.append(("- " if d.r() < 0.4 else "") + " ".join(row))
                row = []
                if title and d.r() < 0.1:
                    out += ["", f"## {d.of(('Кратко', 'Люди', 'Вопросы', 'Хронология', 'Notes', 'Open'))} {d.n(1, 9)}"]
        return "\n".join(out + [" ".join(row)] * bool(row)) + "\n"

    def notes(self):
        for g, group, n, size in self.files("notes"):
            lines = []
            while size > 0:
                lines += [x for x, _ in self.block(min(size, BLOCK), group, "digest", group["ru"], "notes", lambda: self.note(group["ru"]))]
                size -= BLOCK
            self.a.file(f"life/{('notes', 'journal', 'friends', 'places')[g % 4]}/{group['years'][0]}/{n + 1:03d}.md", build.stamp(self.day(group)),
                        self.prose(lines, f"{n + 1}"))
        for g, group, n, size in self.files("lists"):
            lines = [x for x, _ in self.block(size, group, "digest", group["ru"], "lists", lambda: self.note(group["ru"]))]
            self.a.file(f"life/lists/{PROJECTS[g % len(PROJECTS)]}-{g + 1}/{n + 1:02d}.jsonl", build.stamp(self.day(group)),
                        "\n".join(json.dumps(self.record(x, group["ru"]), ensure_ascii=False) for x in lines) + "\n", "application/x-ndjson")

    def talks(self):
        """The assistant's dialogue and the coding sessions; the owner is `user`, and says her things there too."""
        d = self.d
        for source, (count, size, wide, most) in TALK.items():
            group = {**self.group(0, 12), "life": True, "rich": 1.0, "top": THINGS["top"]}
            for n in range(round(count * self.scale)):
                ru, day = d.r() < 0.78, (dt.date(2025, 3, 1) + dt.timedelta(days=n * 600 // count)).isoformat()
                rows, left = [], max(60, min(most, d.lognormal(size, wide)))
                for x, told in self.block(left, group, "chat", ru, source, lambda: self.bank.plain("ask" if d.r() < 0.45 else "note", ru)):
                    rows.append(("user" if told or d.r() < 0.4 else "assistant", x))
                    if source == "coding" and d.r() < 0.2:
                        rows.append(("tool", build.work_txt(d, d.of(PROJECTS), d.n(60, 300))))
                sid = f"agent:main:dm/{n + 1}" if source == "dialogue" else f"{day.replace('-', '')}_{n + 1:05d}"
                for i, (who, x) in enumerate(rows, 1):
                    self.a.add(source, f"{sid}/{i}", "application/json", build.stamp(day, 10) + i * 40, x, who)


def make(seed=SEED, scale=1.0):
    m = Maker(seed, scale)
    m.chats()
    m.working("json", "json", "application/json")
    m.working("txt", "txt", "text/plain")
    m.working("jsonl", "jsonl", "application/x-ndjson")
    m.working("md", "md", "text/markdown")
    m.notes()
    m.talks()
    return m.a, list(m.items.values())


def write(out, seed=SEED, scale=1.0):
    a, items = make(seed, scale)
    os.makedirs(out, exist_ok=True)
    rows, sha = sorted(a.rows, key=lambda r: (r["at"], r["source"], r["external_id"])), {}
    for name, lot in (("put.jsonl", rows), ("items.jsonl", items)):
        body = "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in lot).encode()
        sha[name] = hashlib.sha256(body).hexdigest()
        with open(os.path.join(out, name), "wb") as f:
            f.write(body)
    manifest = {"seed": seed, "scale": scale, "entries": len(rows), "tokens_by_source": dict(sorted(a.by_source.items())), "important": len(items),
                "top": sum(i["level"] == "top" for i in items), "said_twice_or_more": sum(len(i["places"]) > 1 for i in items),
                "by_category": {c: sum(i["category"] == c for i in items) for c in build.CATEGORIES}, "sha256": sha}
    with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=1)
        f.write("\n")
    return manifest


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, default=SEED)
    ap.add_argument("--scale", type=float, default=1.0)
    a = ap.parse_args()
    print(json.dumps(write(a.out, a.seed, a.scale), indent=1))
