#!/usr/bin/env python3
"""Orders of a first load's queue tried without the engine: the units an engine's run sent, sent again by free marks of
their text, by what the units already read gave, and with a share of random ones (../README.md, "Orders of the queue").

  priority.py --set SET --calls calls-first-load.jsonl --texts texts.jsonl --queue queue.json [--arms a,b] [--out F]

The three files are of one drained `first_load.py run --mode order --texts`. A call costs what the engine's own does: the
prompt's fixed part, its units, and at the head of each night the labels when the arm uses them. An arm sees a unit's text,
key, time and size and the shape of its group; whether a unit holds a known thing it learns only after sending it.
"""
import argparse
import collections
import hashlib
import json
import math
import os
import pickle
import random
import re
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir))

import baseline  # noqa: E402
import first_load  # noqa: E402

NIGHT = 1_000_000
SMALL, PACK_TOKENS = 2_500, 8_000  # the engine's PACK_SMALL and pack_tokens, in its estimate

# ---------------------------------------------------------------- the free marks of a line

I = re.IGNORECASE
MONTH = (r"(?:январ|феврал|март|апрел|ма[йя]\b|июн|июл|август|сентябр|октябр|ноябр|декабр|jan(?:uary)?\b|feb(?:ruary)?\b|"
         r"mar(?:ch)?\b|apr(?:il)?\b|may\b|june?\b|july?\b|aug(?:ust)?\b|sep(?:tember)?\b|oct(?:ober)?\b|nov(?:ember)?\b|dec(?:ember)?\b)")
NUMBERS = {
    "sum": re.compile(r"\d[\d\s.,]*\s?(?:₽|€|\$|£|руб|тыс|млн|евро|доллар|динар|лари|сум\b|eur\b|usd\b|rub\b|rsd\b|gel\b|gbp\b|k\b|%)"
                      r"|[€$£]\s?\d", I),
    "date": re.compile(r"\b\d{1,2}[./]\d{1,2}[./](?:19|20)\d\d\b|\b(?:19|20)\d\d-\d\d-\d\d\b|\b\d{1,2}(?:st|nd|rd|th)?\s+" + MONTH +
                       r"|\b" + MONTH + r"\w*\s+\d{1,2}\b|\b(?:в|с|до|к|in|since|until|by|от)\s+(?:19|20)\d\d\b", I),
    "number": re.compile(r"№\s?\w*\d|\b[A-Z]{0,3}\d{2}\s?\d{4,}\b|\b(?:no|nr|ref|id)[.:]?\s?[A-Z]*-?\d{3,}", I),
    "address": re.compile(r"\b(?:ул|улиц\w+|просп\w*|пр-т|переул\w*|шоссе|наб|кв|дом)\b\.?\s?[\wА-Я]|\b\d+\s+\w+\s+(?:street|st|road|"
                          r"avenue|ave|lane)\b|\b(?:rua|ulica|calle|avenida)\s+\w+", I),
}
WORDS = {
    "papers": r"договор|контракт|паспорт|свидетельств|справк|диплом|виз[аыеу]\b|внж|полис|страхов|доверенност|завещан|лицензи|"
              r"удостоверен|гражданств|нотариус|регистраци|contract|passport|certificate|visa\b|residen(?:ce|cy)|insur|licen[cs]e|"
              r"diploma|citizenship|notary|lease|agreement|permit",
    "health": r"аллерг|диагноз|врач|анализ|операци|таблетк|лекарств|давлени|больниц|болезн|хронич|прививк|беремен|мигрен|астм|"
              r"диабет|терап|рецепт на|allerg|diagnos|doctor|surgery|blood|pills?\b|medic|hospital|chronic|vaccin|pregnan|migraine|"
              r"asthma|diabet|therap|prescri|clinic|клиник|мрт|узи\b",
    "work": r"уволи|увольн|оффер|зарплат|повысил|повышени|должност|ставк[аиеу]\b|новая работа|начальник|клиент|проект|собеседован|"
            r"offer\b|salary|promot|resign|hired|\bquit|new job|position|interview|client|project|stock options|опцион",
    "moves": r"переезд|переезжа|переех|съезжа|снял\w* квартир|новая квартира|новый адрес|эмигр|релокац|mov(?:e|ed|ing) (?:to|in|out|from)|"
             r"relocat|new (?:flat|apartment|address|place)|settl(?:e|ed) in",
    "money": r"кредит|ипотек|долг|взаймы|налог|накоплен|вклад|инвест|купил[аи]? (?:квартир|машин|дом)|аренд|mortgage|loan|debt|"
             r"\btax|savings|deposit|invest|rent\b|owe[sd]?\b|borrow|lent\b|pension|пенси",
    "people": r"\bродил[аои]с|\bродила|умер|скончал|похорон|свадьб|женил|замуж|развод|развел|развод|расстал|помолв|юбилей|крёстн|"
              r"\bмам[аыеу]\b|\bпап[аыеу]\b|\bбрат|\bсестр|\bжен[аыеу]\b|\bмуж|\bдочь|\bдочк|\bсын|бабушк|дедушк|was born|died|passed away|"
              r"funeral|wedding|married|divorc|engaged|broke up|birthday|\bmum\b|\bmom\b|\bdad\b|brother|sister|\bwife|husband|"
              r"daughter|\bson\b|grand(?:ma|pa|mother|father)",
    "likes": r"запомни|на будущее|имей в виду|терпеть не могу|ненавиж|не люблю|\bлюблю\b|предпочита|никогда не|всегда |не ем\b|не пью|"
             r"не выношу|обожаю|бросил|только без|мне (?:удобн|нрав|важн|лучше|проще)|remember|keep in mind|for the future|"
             r"from now on|i (?:hate|love|prefer|never|always|don't|can't|like)|please (?:never|always|don't)|not a fan|no more than|vegetarian|"
             r"vegan|веган|вегетариан",
}
WORDS = {k: re.compile(v, I) for k, v in WORDS.items()}
SELF = re.compile(r"\b(?:я|мне|меня|мой|моя|мои|моё|мою|нас|нам|мы|наш\w*|i|i'm|i've|my|me|we|our)\b", I)
LINE = re.compile(r"^(?:\[\d+\] )?(?:(\d{4}-\d\d-\d\d)[T ]?(?:\d\d:\d\d)? ?)?(?:([^:\n]{1,60}): )?(.*)$")
OWNER = re.compile(r"\(owner\)$|^(?:user|owner|me)$")
REMEMBER = re.compile(r"запомни|запиши себе|запиши, что|имей в виду|не забывай|не забудь|на будущее|remember th(?:at|is)|"
                      r"please remember|keep in mind|for future reference|note for the future", I)  # the engine's own list
AGENT = re.compile(r"^(?:assistant|agent|model|bot)$")
MACHINE_PATH = re.compile(r"(?:^|[/_\-.])(?:runs?|run-\d+|tmp|temp|out|outputs?|artifacts?|logs?|cache|evidence|state|reports?|raw|"
                          r"drafts?|work|workspace|agents?|jobs?|tasks?|results?|evals?|snapshots?|traces?|dumps?|build|data|parsed|fixtures?)"
                          r"(?=[/_\-.]|$)", I)
MACHINE_LINE = re.compile(r'^\s*[\[{}\]]|"\w+":|^\S*\d{4}-\d\d-\d\dT?\s?\d\d:\d\d:\d\d|\b(?:INFO|WARN|DEBUG|ERROR)\b|[0-9a-f]{10,}|'
                          r"\w+_\w+\(|^\s*(?:def|import|return|const|let|fn|class)\b|https?://\S+/\S+/|\b\w+/\w+/\w+|\w+_\w+_\w+")


LEVEL = re.compile(r"\b(?:INFO|WARN(?:ING)?|DEBUG|ERROR|TRACE)\b")
FIELDS = (("t", "text", "content", "message", "body"), ("d", "date", "at", "time", "timestamp"),
          ("from", "who", "author", "sender", "role"))


def chat_json(raw):
    """(date, who, words) of a chat export's JSON line, by the keys the engine's `inventory::chat_line` reads; a part of
    a long export holds such lines as they are."""
    at = raw.find("{")
    if at < 0 or at > 90 or not raw.rstrip().endswith("}"):
        return None
    try:
        row = json.loads(raw[at:])
    except ValueError:
        return None
    text, day, who = (next((row[k] for k in keys if isinstance(row.get(k), str) and row[k].strip()), "") for keys in FIELDS)
    if not text or not who or not re.match(r"\d{4}-\d\d-\d\d", day):
        return None
    return day[:10], who + (" (owner)" if row.get("me") is True else ""), text


def lines_of(text):
    """[(date, who, words, whether a chat export's line)] of a unit's transcript; a line that opens no new message keeps the last speaker.
    A long file of a machine is read by an even sample of its lines."""
    out, who, day = [], "", ""
    raws = text.split("\n")
    if len(raws) > 400 and sum(bool(MACHINE_LINE.search(x)) for x in raws[1:400:20]) > 10:
        raws = raws[::len(raws) // 200]
    for raw in raws:
        if not raw.strip():
            continue
        got = chat_json(raw)
        if got:
            day, who = got[0], got[1]
            out.append((day, who, got[2], True))
            continue
        m = LINE.match(raw)
        opened = raw.startswith("[") or m.group(1)
        if opened:
            day, who = m.group(1) or day, (m.group(2) or "").strip()
        words = m.group(3) if opened else raw
        # a chat export's line comes after the item's own name: `file.jsonl: 2024-05-01T10:00 Ann: hi`
        inner = re.match(r"^(\d{4}-\d\d-\d\d)[T ]\d\d:\d\d(?::\d\d)? ?([^:\n]{0,60}): (.*)$", words)
        said = bool(inner) and not LEVEL.search(inner.group(2))
        if said:
            day, who, words = inner.group(1), inner.group(2).strip(), inner.group(3)
        out.append((day, who, words, said))
    return out


def shape(u):
    """What a unit is by its key and its lines, never by a folder's name alone."""
    if u["unit"].startswith("thread:"):
        return "mail"
    if u["unit"].startswith("day:"):
        return "event"
    if u["group"].startswith("chat:"):
        return "talk"  # a session with an assistant or an agent
    if sum(x[3] for x in u["lines"]) > 0.5 * len(u["lines"]):
        return "chat"
    return "file"


def marks(u):
    """The free marks of one unit, each about 0 to 1."""
    lines, kind = u["lines"], u["shape"]
    said = [x for _, w, x, _ in lines if not AGENT.search(w)] or [x for _, _, x, _ in lines]
    letters = sum(c.isalpha() or c == " " for _, _, x, _ in lines for c in x)
    chars = sum(len(x) for _, _, x, _ in lines) or 1
    machine = sum(bool(MACHINE_LINE.search(x)) for _, _, x, _ in lines) / max(1, len(lines))
    m = {"machine": machine, "dense": max(0.0, 0.75 - letters / chars) * 2}
    # the best three lines, so that one telling line of a month's chat is not drowned by the rest
    best = []
    for x in said:
        words = [k for k, r in WORDS.items() if r.search(x)]
        nums = [k for k, r in NUMBERS.items() if r.search(x)]
        own = bool(SELF.search(x))
        best.append((len(words) + 0.7 * len(nums) + 0.5 * own * bool(words) + 0.3 * (len(x) > 90), words, nums, own))
    best.sort(key=lambda b: -b[0])
    top = best[:3]
    for k in WORDS:
        m["w_" + k] = max([1.0 if k in w else 0.0 for _, w, _, _ in top[:1]] + [0.6 if k in w else 0.0 for _, w, _, _ in top[1:]] + [0.0])
    for k in NUMBERS:
        m["n_" + k] = max([1.0 if k in n else 0.0 for _, _, n, _ in top[:1]] + [0.6 if k in n else 0.0 for _, _, n, _ in top[1:]] + [0.0])
    m["peak"] = min(1.0, top[0][0] / 4) if top else 0.0
    m["self"] = sum(o for _, _, _, o in best) / max(1, len(best))
    mine = sum(bool(OWNER.search(w)) for _, w, _, _ in lines) / max(1, len(lines))
    m["owner"] = mine if kind in ("chat", "talk") else 0.0
    for k in ("mail", "event", "talk", "chat", "file"):
        m["is_" + k] = float(kind == k)
    m["short"] = 1 / (1 + u["est"] / 1500)
    return m


def group_marks(us):
    """The shape of each group, from the stock alone: its size, its time, who speaks and how regularly."""
    of = collections.defaultdict(list)
    for u in us:
        of[u["group"]].append(u)
    for group, members in of.items():
        size, n = sum(u["est"] for u in members), len(members)
        days = sorted({d[:7] for u in members for d, _, _, _ in u["lines"] if d})
        years = (int(days[-1][:4]) - int(days[0][:4]) + 1) if days else 1
        machine = statistics.fmean(u["marks"]["machine"] for u in members)
        path = group.split(":", 1)[1]
        folder = group.startswith("files:")
        steps = len(MACHINE_PATH.findall(path)) if folder else 0
        chat = statistics.fmean(u["marks"]["is_chat"] for u in members)
        owner = statistics.fmean(u["marks"]["owner"] for u in members)
        for u in members:
            u["marks"].update({
                "g_small": 1 / (1 + size / 20_000) if folder and chat < 0.5 else 0.0,
                "g_agent": min(1.0, 0.35 * min(2, steps) + 0.6 * machine) if folder and chat < 0.5 else machine * 0.5,
                "g_regular": chat * min(1.0, len(days) / 24) * (owner > 0.05),
                "g_long": chat * min(1.0, years / 5) * (owner > 0.05),
                "g_channel": float(chat > 0.5 and owner <= 0.05),
                "g_owner": owner,
            })
        for u in members:
            u["g_size"], u["g_n"] = size, n


FAMILIES = {
    "kind": ("is_mail", "is_event", "is_talk", "is_chat", "is_file", "short"),
    "owner": ("owner", "g_owner", "self"),
    "contact": ("g_regular", "g_long", "g_channel"),
    "numbers": tuple("n_" + k for k in NUMBERS),
    "words": tuple("w_" + k for k in WORDS) + ("peak",),
    "folders": ("g_small",),
    "service": ("machine", "dense", "g_agent"),
}

# ---------------------------------------------------------------- the units


def load(set_dir, calls, texts, queue):
    """(units, log rows with this set's things, label costs by night, groups, items)."""
    items = [i for i in baseline.read_jsonl(os.path.join(set_dir, "items.jsonl")) if i["level"] != "minor"]
    known, size = {i["id"] for i in items}, {}
    rows = baseline.read_jsonl(calls)
    for r in rows:
        for u in r.get("units", []):
            size[(r["source"], u["unit"])] = (u["est"], u["tokens"], [h for h in u["hits"] if h in known])
    units, seen = [], set()
    with open(texts, encoding="utf-8") as f:
        for line in f:
            u = json.loads(line)
            key = (u["source"], u["unit"])
            if key in seen or key not in size:
                continue
            u["est"], u["tokens"], u["hits"] = size[key]
            u["lines"] = lines_of(u["text"])
            u["shape"] = shape(u)
            u["remember"] = u["group"].startswith("chat:") and any(
                REMEMBER.search(x) for _, w, x, _ in u["lines"] if OWNER.search(w))
            u["marks"] = marks(u)
            u["at"] = next((d for d, _, _, _ in u["lines"] if d), "")
            seen.add(key)
            u["text"] = u["text"][:200]
            units.append(u)
    group_marks(units)
    for u in units:
        del u["lines"]
    groups = {g["group"]: g for g in baseline.read_json(queue)["groups"]}
    labels = collections.Counter()
    for r in rows:
        if r["kind"] == "label":
            labels[r["night"]] += r["tokens"]
    extra = [r["tokens"] - sum(u["tokens"] for u in r["units"]) for r in rows if r["kind"] == "extract"]
    return {"units": units, "rows": rows, "labels": [labels[n] for n in sorted(labels)], "groups": groups, "items": items,
            "fixed": round(statistics.median(extra))}


# ---- the order: what is below may change without reading the units again

# Set by hand on the tuning set (firstload/build.py's archive) alone: README.md, "Orders of the queue".
WEIGHTS = {
    "is_mail": 0.0, "is_event": -1.0, "is_talk": 0.0, "is_chat": 0.2, "is_file": 0.2, "short": 0.5,
    "owner": 0.8, "g_owner": 0.4, "self": 0.4,
    "g_regular": 0.6, "g_long": 0.4, "g_channel": -1.5,
    "n_sum": 0.5, "n_date": 0.5, "n_number": 0.4, "n_address": 0.4,
    "w_papers": 0.7, "w_health": 0.7, "w_work": 0.5, "w_moves": 0.7, "w_money": 0.7, "w_people": 0.6, "w_likes": 0.8, "peak": 1.0,
    "g_small": 1.8,
    "machine": -1.5, "dense": -0.8, "g_agent": -2.0,
}
BASE = -3.0


def chance(u, weights, off=()):
    """The chance that a unit holds something important, by its marks."""
    drop = {m for f in off for m in FAMILIES[f]}
    z = BASE + sum(w * u["marks"][k] for k, w in weights.items() if k not in drop)
    return 1 / (1 + math.exp(-z))


class Arm:
    """One order: `value` of a unit over its cost to the power `thrift`, times what its group has shown."""

    def __init__(self, data, weights=None, off=(), thrift=0.6, labels=0.0, learn=None, explore=0.0, miss=0.0, false=0.0,
                 seed=1, pack=2):
        self.d, self.learn, self.explore, self.r = data, learn, explore, random.Random(seed)
        self.miss, self.false, self.pack, self.uses_labels = miss, false, pack, bool(labels)
        self.weights = WEIGHTS if weights is None else weights
        self.units = data["units"]
        self.p = [chance(u, self.weights, off) for u in self.units]
        if labels:
            score = {g: x["score"] for g, x in data["groups"].items()}
            mid = statistics.median(score.values())
            self.p = [p * (max(0.02, score.get(u["group"], mid)) / mid) ** labels for p, u in zip(self.p, self.units)]
        fixed = data["fixed"]
        self.value = [p / (u["tokens"] + fixed * (0.5 if u["est"] < SMALL else 1)) ** thrift for p, u in zip(self.p, self.units)]
        self.of = collections.defaultdict(list)
        for i, u in enumerate(self.units):
            self.of[u["group"]].append(i)
        self.time = {}
        for g, members in self.of.items():
            for k, i in enumerate(sorted(members, key=lambda i: (self.units[i]["at"], self.units[i]["unit"]))):
                self.time[i] = (g, k)
        self.place = {v: k for k, v in self.time.items()}

    def feedback(self, i):
        """What the gardener would know of a unit it has read: whether it gave something important, with its own errors."""
        if self.units[i]["hits"]:
            return self.r.random() >= self.miss
        return self.r.random() < self.false

    def run(self):
        units, left = self.units, set(range(len(self.units)))
        gain = [1.0] * len(units)      # what the units read nearby have shown
        share = dict.fromkeys(self.of, 1.0)
        read, good, dry = collections.Counter(), collections.Counter(), collections.Counter()
        queue = {g: sorted(m, key=lambda i: -self.value[i]) for g, m in self.of.items()}
        head = {g: self.value[q[0]] for g, q in queue.items()}
        steps, spent, night = [], 0, 0
        labels = self.d["labels"] if self.uses_labels else []

        def best_of(g):
            q = queue[g]
            while q and q[0] not in left:
                q.pop(0)
            return q[0] if q else None

        while left:
            if spent >= night * NIGHT:
                night += 1
                if labels:
                    c = labels[min(night, len(labels)) - 1]
                    steps.append({"cost": c, "parts": [("labels", c, [])]})
                    spent += c
            if self.explore and self.r.random() < self.explore:
                first, random_one = self.r.choice(sorted(left)), True
            else:
                g = max(head, key=head.get)
                first, random_one = best_of(g), False
            g = units[first]["group"]
            call = [first]
            left.discard(first)
            if units[first]["est"] < SMALL and self.pack > 1:
                size = units[first]["est"]
                for j in queue[g]:
                    if len(call) >= self.pack:
                        break
                    if j in left and units[j]["est"] < SMALL and units[j]["source"] == units[first]["source"] and size + units[j]["est"] <= PACK_TOKENS:
                        call.append(j)
                        left.discard(j)
                        size += units[j]["est"]
            total = sum(units[j]["tokens"] for j in call) or 1
            cost = total + self.d["fixed"]
            spent += cost
            steps.append({"cost": cost, "group": g, "random": random_one, "units": call,
                          "parts": [(klass(units[j], self.d["service"]), cost * units[j]["tokens"] / total, units[j]["hits"]) for j in call]})
            if self.learn:
                for j in call:
                    ok = self.feedback(j)
                    read[g] += self.p[j]
                    good[g] += ok
                    dry[g] = 0 if ok else dry[g] + 1
                    if ok:
                        _, k = self.time[j]
                        for near in (k - 1, k + 1):
                            n = self.place.get((g, near))
                            if n in left:
                                gain[n] *= self.learn.get("near", 1.0)
                share[g] = self.shown(g, read, good, dry)
                queue[g] = sorted((j for j in queue[g] if j in left), key=lambda j: -self.value[j] * gain[j])
            top = best_of(g)
            if top is None:
                del head[g]
            else:
                head[g] = self.value[top] * gain[top] * share[g]
        return steps

    def shown(self, g, read, good, dry):
        """The factor of a group after its units read: `prior` units' worth of the guess against what they gave, or the
        card's plain rule, three empty in a row and the group goes down."""
        a = self.learn.get("prior")
        f = 1.0
        if a:
            f = (a + good[g]) / (a + read[g])
        if self.learn.get("dry") and dry[g] >= 3:
            f *= self.learn["dry"] ** (dry[g] - 2)
        return max(f, 0.02)


def klass(u, service):
    return "important" if u["hits"] else "service" if u["group"].startswith(service) else "trivia"


def walk(data, inside=None, pack=2, small=0, last=False, learn=0.0, near=False, explore=0.0, miss=0.0, false=0.0, seed=1):
    """The engine's queue in small: quotas by the square of the group's score, always the group whose spend is the smallest
    share of its quota; its units spread over time, or the best first by `inside`, a value per unit. On top of it:
    `small`: folders of documents and notes of at most so many estimated tokens go first, whole; `last`: agents' working
    folders and coding sessions get a hundredth of their quota, so they wait for the rest and are not dropped;
    `learn`: a group's quota follows what its read units gave against the archive's own rate so far, with `learn` units'
    worth of doubt; `near`: the neighbours in time of a unit that gave go next; `explore`: this share of calls is random."""
    units, groups, service = data["units"], data["groups"], data["service"]
    of = collections.defaultdict(list)
    for i, u in enumerate(units):
        of[u["group"]].append(i)
    for g in of:
        # `units` are in the order the engine sent them, so a group's own order is the engine's
        of[g] = sorted(of[g], key=lambda i: -inside[i]) if inside else of[g]
    score = {g: groups.get(g, {}).get("score", 0.1) for g in of}
    steps, night, rnd = [], 0, random.Random(seed)
    read, good, factor = collections.Counter(), collections.Counter(), dict.fromkeys(of, 1.0)
    when = {}
    for g, members in of.items():
        line = sorted(members, key=lambda i: (units[i]["at"], units[i]["unit"]))
        when[g] = (line, {i: k for k, i in enumerate(line)})

    def agents(g):
        m = units[of[g][0]]["marks"]
        return m["g_agent"] >= 0.5

    slow = {g for g in of if last and agents(g)}
    early = {g for g in of if small and g.startswith("files:") and units[of[g][0]]["g_size"] <= small and not agents(g)
             and units[of[g][0]]["shape"] == "file"}

    def heed(call):
        """What the call's units gave, by the gardener's own eyes, moves its group and their neighbours."""
        g = units[call[0]]["group"]
        for j in call:
            ok = rnd.random() >= miss if units[j]["hits"] else rnd.random() < false
            read[g] += 1
            good[g] += ok
            if near and ok:
                line, place = when[g]
                for k in (place[j] + 1, place[j] - 1):
                    if 0 <= k < len(line) and line[k] in of[g]:
                        of[g].remove(line[k])
                        of[g].insert(0, line[k])
        rate = (1 + sum(good.values())) / (10 + sum(read.values()))
        factor[g] = min(5.0, max(0.05, (learn * rate + good[g]) / (learn + read[g]) / rate))

    def send(call, lucky=False):
        total = sum(units[j]["tokens"] for j in call) or 1
        cost = total + data["fixed"]
        steps.append({"cost": cost, "group": units[call[0]]["group"], "random": lucky, "units": call,
                      "parts": [(klass(units[j], service), cost * units[j]["tokens"] / total, units[j]["hits"]) for j in call]})
        if learn:
            heed(call)
        return cost

    asked = sorted((i for i, u in enumerate(units) if u["remember"]), key=lambda i: -score[units[i]["group"]])
    while any(of.values()):
        c = data["labels"][min(night, len(data["labels"]) - 1)] if data["labels"] else 0
        night += 1
        steps.append({"cost": c, "parts": [("labels", c, [])]})
        open_ = {g for g in of if of[g]}
        size = {g: sum(units[i]["est"] for i in of[g]) for g in open_}
        quota, left = dict.fromkeys(open_, 0.0), NIGHT - c
        for _ in range(8):
            free = [g for g in open_ if quota[g] < size[g]]
            total = sum(score[g] ** 2 for g in free)
            if not free or left <= 0 or not total:
                break
            given = 0
            for g in free:
                add = min(left * score[g] ** 2 / total, size[g] - quota[g])
                quota[g] += add
                given += add
            left -= given
        for g in sorted(slow & open_):
            quota[g] *= 0.01
        used, spent = dict.fromkeys(open_, 0.0), c
        while asked and spent < c + 0.15 * NIGHT:
            i = asked.pop(0)
            of[units[i]["group"]].remove(i)
            cost = send([i])
            used[units[i]["group"]] += cost
            spent += cost
        open_ = {g for g in open_ if of[g]}
        while spent < NIGHT and open_:
            lucky = rnd.random() < explore
            if lucky:
                g = units[rnd.choice(sorted(i for g in open_ for i in of[g]))]["group"]
                i = rnd.choice(of[g])
                of[g].remove(i)
                of[g].insert(0, i)
            else:
                g = min(early & open_ or open_, key=lambda g: (
                    (used[g] + units[of[g][0]]["est"]) / max(1, quota[g] * factor[g]), -score[g], g))
            call, est = [of[g].pop(0)], 0
            est = units[call[0]]["est"]
            while (of[g] and len(call) < pack and est < SMALL and not units[call[0]]["remember"] and units[of[g][0]]["est"] < SMALL
                   and not units[of[g][0]]["remember"]):
                call.append(of[g].pop(0))
            cost = send(call, lucky)
            used[g] += cost
            spent += cost
            if not of[g]:
                open_.discard(g)
    return steps


# ---------------------------------------------------------------- the figures

SHUFFLES = 20
MARKS = (0.5, 1, 2, 3, 5, 10)


def figures(steps, data, shuffles=SHUFFLES):
    """What README.md's tables show of an order. The random and the ideal order are of the same calls."""
    items = {i["id"]: i for i in data["items"]}
    n, total = len(items), sum(s["cost"] for s in steps)
    points = first_load.curve(steps)
    out = {"calls": len(steps), "tokens": total, "sent": {}, "waste": {}, "by": {}}
    for m in MARKS:
        seen = {h for at, new in points if at <= m * 1e6 for h in new}
        out["sent"][m] = len(seen) / n
        spent, waste = 0, 0
        for s in steps:
            if spent + s["cost"] > m * 1e6:
                break
            spent += s["cost"]
            waste += sum(c for k, c, _ in s["parts"] if k in ("service", "trivia"))
        out["waste"][m] = waste / max(1, spent)
        by = collections.defaultdict(lambda: [0, 0])
        for i in items.values():
            for key in (i["category"], "lang " + i.get("lang", "?"), "level " + i["level"]) + (("passing",) if passing(i) else ()):
                by[key][1] += 1
                by[key][0] += i["id"] in seen
        out["by"][m] = {k: round(a / b, 3) for k, (a, b) in sorted(by.items())}
    if any(s.get("random") for s in steps):
        at, seen, out["random"] = 0, set(), {m: {"found": 0, "tokens": 0} for m in MARKS}
        for s in steps:
            at += s["cost"]
            new = {h for _, _, hits in s["parts"] for h in hits} - seen
            seen |= new
            for m in MARKS:
                if s.get("random") and at <= m * 1e6:
                    out["random"][m]["found"] += len(new)
                    out["random"][m]["tokens"] += s["cost"]
    out["reach"] = {p: first_load.reach(steps, n, p) for p in (0.5, 0.8, 0.95)}
    r = random.Random(1)
    calls = [s for s in steps if s["parts"][0][0] != "labels"]
    best = first_load.ideal(steps)
    shuffled = [r.sample(calls, len(calls)) for _ in range(shuffles)]
    out["quality"] = {}
    for name, horizon in (("whole", None), ("tenth", total / 10)):
        q, i = first_load.area(steps, n, horizon), first_load.area(best, n, horizon)
        z = statistics.fmean(first_load.area(s, n, horizon) for s in shuffled)
        out["quality"][name] = (q - z) / (i - z)
    return out


def passing(item):
    """A preference said in passing, to an assistant or an agent."""
    return item["category"].startswith("preference") and bool(set(item["places"]) & {"dialogue", "sessions", "ai"})


def row(name, f):
    r = lambda p: "никогда" if f["reach"][p] is None else f"{f['reach'][p] / 1e6:.2f}"  # noqa: E731
    return (f"| {name} | " + " | ".join(f"{100 * f['sent'][m]:.0f}" for m in MARKS) + f" | {r(0.5)} | {r(0.8)} | {r(0.95)} | "
            f"{f['quality']['whole']:.2f} | {f['quality']['tenth']:.2f} | {100 * f['waste'][1]:.0f} |")


HEAD = ("| Order | " + " | ".join(f"{m}M" for m in MARKS) + " | 50% | 80% | 95% | quality | first tenth | waste 1M |\n" + "|---" * 13 + "|")

SMALL_FOLDER = 20_000  # estimated tokens
LEARN = {"prior": 1.0, "near": 1.5}
ARMS = {
    "engine's log": lambda d: first_load.steps_of(d["rows"], d["service"], {i["id"] for i in d["items"]}),
    "queue": lambda d: walk(d),
    "queue, pack 16": lambda d: walk(d, pack=16),
    "queue, small folders first": lambda d: walk(d, small=SMALL_FOLDER),
    "queue, agents last": lambda d: walk(d, last=True),
    "queue, small first, agents last": lambda d: walk(d, small=SMALL_FOLDER, last=True),
    "queue, best units of a group first": lambda d: walk(d, Arm(d).value),
    "queue + learning": lambda d: walk(d, learn=4, near=True),
    "queue + learning, noisy": lambda d: walk(d, learn=4, near=True, miss=0.1, false=0.15),
    "queue + 10% random": lambda d: walk(d, explore=0.1),
    "chosen": lambda d: walk(d, Arm(d).value, learn=4),
    "chosen, noisy": lambda d: walk(d, Arm(d).value, learn=4, miss=0.1, false=0.15),
    "chosen, measured noise": lambda d: walk(d, Arm(d).value, learn=4, miss=0.18, false=0.01),
    "chosen + 10% random": lambda d: walk(d, Arm(d).value, learn=4, explore=0.1),
    "chosen, pack 4": lambda d: walk(d, Arm(d).value, learn=4, pack=4),
    **{f"chosen without {f}": (lambda f: lambda d: walk(d, Arm(d, off=(f,)).value, learn=4))(f) for f in FAMILIES},
    "queue, folders + learning": lambda d: walk(d, small=SMALL_FOLDER, last=True, learn=4, near=True),
    "queue, folders + learning, noisy": lambda d: walk(d, small=SMALL_FOLDER, last=True, learn=4, near=True, miss=0.1, false=0.15),
    "queue, folders + learning + 10% random": lambda d: walk(d, small=SMALL_FOLDER, last=True, learn=4, near=True, explore=0.1),
    "queue, folders + learning + marks": lambda d: walk(d, Arm(d).value, small=SMALL_FOLDER, last=True, learn=4, near=True),
    "marks": lambda d: Arm(d).run(),
    "marks + labels": lambda d: Arm(d, labels=1.0).run(),
    **{f"marks without {f}": (lambda f: lambda d: Arm(d, off=(f,)).run())(f) for f in FAMILIES},
    "marks + learning": lambda d: Arm(d, learn=LEARN).run(),
    "marks + three empty": lambda d: Arm(d, learn={"dry": 0.5, "near": 1.5}).run(),
    "marks + learning, noisy": lambda d: Arm(d, learn=LEARN, miss=0.1, false=0.15).run(),
    "marks + 10% random": lambda d: Arm(d, explore=0.1).run(),
    "marks + learning + 10% random": lambda d: Arm(d, learn=LEARN, explore=0.1).run(),
    "marks + labels + learning": lambda d: Arm(d, labels=1.0, learn=LEARN).run(),
    "marks + labels + learning, noisy": lambda d: Arm(d, labels=1.0, learn=LEARN, miss=0.1, false=0.15).run(),
}


def cached(set_dir, calls, texts, queue):
    """`load`, kept beside the texts until one of the files or the reading part of this one changes."""
    files = [os.path.join(set_dir, "items.jsonl"), calls, texts, queue]
    code = baseline.read_text(os.path.abspath(__file__)).split("# ---- the order")[0]
    key = hashlib.sha256((json.dumps([(f, os.stat(f).st_mtime_ns) for f in files]) + code).encode()).hexdigest()[:16]
    path = f"{texts}.{key}.pickle"
    if not os.path.exists(path):
        data = load(set_dir, calls, texts, queue)
        with open(path + ".new", "wb") as f:
            pickle.dump(data, f)
        os.replace(path + ".new", path)
    with open(path, "rb") as f:
        return pickle.load(f)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("--set", "--calls", "--texts", "--queue"):
        ap.add_argument(name, required=True)
    ap.add_argument("--arms", default="", help="a regular expression over the names of ARMS")
    ap.add_argument("--out", default="")
    a = ap.parse_args(argv)
    data = cached(a.set, a.calls, a.texts, a.queue)
    data["service"] = first_load.service_of(a.set)
    print(HEAD)
    out = {}
    for name in [x for x in ARMS if re.search(a.arms, x)]:
        out[name] = figures(ARMS[name](data), data)
        print(row(name, out[name]), flush=True)
    if a.out:
        baseline.write_json(a.out, out)


if __name__ == "__main__":
    main()
