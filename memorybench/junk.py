#!/usr/bin/env python3
"""A model-written "junk" slice of the fictional life of `synth/world.json`: a ledger of facts
over a window of days, then each day's raw exports in the layout `slice_export.py` and
`slice_google.py` read, every model turn through `evals/c4g_proxy.py`.

  junk.py --world FILE --start YYYY-MM-DD --days N --seed N --out DIR --cassette FILE
          (--record --gateway SOCK --tally FILE --max-tokens-in N --max-tokens-out N [--resume FILE]
           | --replay)
          --prices FILE --run-id ID --run-at UTC [--plan-route R] [--render-route R]
          [--questions-route R] [--prompts DIR] [--min-noise SHARE] [--questions-per-type N]

Stage `plan` asks the model once for the window's ledger, stage `render` once per day for that
day's items, stage `questions` once for the eval questions with gold answers from the ledger and
the world. A turn's request depends only on the seed, the window, the world file and the
prompts, so a replay of the cassette writes the same `slice/`, `ledger.jsonl`, `carries.jsonl`
and `questions.jsonl`. DIR also gets `meta.json` and the `cost` records `metrics.jsonl`. A record
writes only the turns whose answers pass their checks to the cassette; it serves a turn from the
`--resume` cassette when its request is recorded there with an answer that passes, else asks the
gateway and adds the turn's tokens to the run id's totals in `--tally`, over every attempt. Exit 0
done, 1 the gateway answered a turn with an error, 2 a usage or input error or a model answer that
breaks a check, 3 a turn missed in replay or left unrecorded, 4 the run id's tokens over a cap, or
the output left under it short of the turns still to ask.
"""
import argparse
import copy
import email.policy
import email.utils
import json
import os
import re
import shutil
import sys
import tempfile
from datetime import date, datetime, time, timedelta, timezone
from email.headerregistry import Address
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
# `python3 -I` leaves the script's own directory off sys.path
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from evals import c4g_proxy, records  # noqa: E402
from pstack import C4GProxy, UnixHTTP  # noqa: E402
from snapshots import sha256_bytes  # noqa: E402

PROMPTS = HERE / "junk"
STAGES = ("plan", "render", "questions")
ROUTES = {"plan": "main", "render": "small", "questions": "main"}
MAX_TOKENS = 32000
TURN_TIMEOUT_S = 1800
MIN_NOISE = 0.85
QUESTIONS_PER_TYPE = 6
QUESTION_TYPES = ("fact", "paraphrase", "time_change", "false_premise", "null")
QUESTION_ID = re.compile(r"q\d{3,}")
ITEM_TEXTS = ("text", "name", "subject", "summary", "description", "location", "html")
# Words too common to make a paraphrase echo its source; case-folded, with ё as е.
STOP_WORDS = frozenset("""
about after also been before does from have into that their them then there they this what when
where which will with would your
было были будет если есть какая какие какой какую когда меня может надо нужно сейчас сколько
тоже только чтобы этот этой этого наша наши нашей моей мной
""".split())
TZ = ZoneInfo("Europe/Belgrade")
OWNER_EMAIL = "marina.kovaleva@example.test"
DATASET = "paseka-synthetic-junk"
PRODUCER = {"name": "paseka-evals memorybench/junk.py", "commit": None}
LANGS = ("ru", "en")
CHAT_TYPES = ("personal_chat", "private_group", "private_supergroup", "public_channel", "saved_messages")
STATUSES = ("confirmed", "cancelled")
PRICE_KEYS = ("input", "output", "cache_read", "cache_write")
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
CLOCK = re.compile(r"(\d{2}):(\d{2})(?::(\d{2}))?")
FACT_ID = re.compile(r"f\d{3,}")
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
EVENT_ID = re.compile(r"[a-z0-9]{1,64}")
EMAIL = re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)")
LINK = re.compile(r"(?:https?://|www\.)([\w-]+(?:\.[\w-]+)+)", re.I)
RESERVED = (".example", ".test", ".invalid")
WORD = re.compile(r"[^\W\d_]+")
EXIT_GATEWAY, EXIT_CHECK, EXIT_CAP = 1, 2, 4


class CheckError(Exception):
    """A model answer or an input that breaks a rule of the ledger, the slice or the questions."""


class GatewayError(Exception):
    """A turn the gateway, or the proxy in its name, answered with an error or cut short."""


class CapError(Exception):
    """The tokens of a run id's turns, over every attempt, exceed a cap, or the output left under
    it cannot cover the turns still to ask."""


# --- the ledger ---

def parse_day(value, where: str) -> date:
    if not isinstance(value, str) or not DAY.fullmatch(value):
        raise CheckError(f"{where}: {value!r} is not YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise CheckError(f"{where}: {value!r} is not a date") from None


def window_dates(start: date, days: int) -> list[str]:
    return [(start + timedelta(n)).isoformat() for n in range(days)]


def check_ledger(world: dict, start: date, days: int, answer) -> list[dict]:
    """The facts of a plan answer in (day, id) order; raises `CheckError` for a fact whose day is
    outside the window, whose person, place or project id is not in `world`, or that is malformed."""
    if not isinstance(answer, dict) or not isinstance(answer.get("facts"), list) or not answer["facts"]:
        raise CheckError("plan: no facts list")
    known = {kind: {x["id"] for x in world[kind]} for kind in ("people", "places", "projects")}
    end = start + timedelta(days - 1)
    facts, seen = [], {}
    for n, f in enumerate(answer["facts"]):
        if not isinstance(f, dict) or not isinstance(f.get("id"), str) or not FACT_ID.fullmatch(f["id"]):
            raise CheckError(f"plan: fact {n} has no id f<digits>")
        where = f"plan: fact {f['id']}"
        if f["id"] in seen:
            raise CheckError(f"{where}: id used twice")
        day = parse_day(f.get("day"), f"{where} day")
        if not start <= day <= end:
            raise CheckError(f"{where}: day {day} is outside the window {start}..{end}")
        valid_from = parse_day(f.get("valid_from"), f"{where} valid_from")
        fact = {"id": f["id"], "day": f["day"], "valid_from": f["valid_from"]}
        if f.get("valid_until") is not None:
            if parse_day(f["valid_until"], f"{where} valid_until") < valid_from:
                raise CheckError(f"{where}: valid_until is before valid_from")
            fact["valid_until"] = f["valid_until"]
        if f.get("supersedes") is not None:
            fact["supersedes"] = f["supersedes"]
        for kind in ("people", "places", "projects"):
            ids = f.get(kind)
            if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
                raise CheckError(f"{where}: {kind} is not a list of ids")
            unknown = sorted(set(ids) - known[kind])
            if unknown:
                raise CheckError(f"{where}: {kind} {', '.join(unknown)} not in the world")
            fact[kind] = ids
        if f.get("lang") not in LANGS:
            raise CheckError(f"{where}: lang {f.get('lang')!r} is neither ru nor en")
        if not isinstance(f.get("text"), str) or not f["text"].strip():
            raise CheckError(f"{where}: no text")
        fact["lang"], fact["text"] = f["lang"], f["text"]
        facts.append(fact)
        seen[fact["id"]] = fact
    for fact in facts:
        earlier = seen.get(fact.get("supersedes"))
        if "supersedes" in fact and (earlier is None or earlier is fact or earlier["day"] > fact["day"]):
            raise CheckError(f"plan: fact {fact['id']}: supersedes {fact['supersedes']!r}, not an earlier fact of the ledger")
    return sorted(facts, key=lambda x: (x["day"], x["id"]))


# --- the slice ---

def at_of(day: str, clock, where: str) -> datetime:
    m = CLOCK.fullmatch(clock) if isinstance(clock, str) else None
    if m is None:
        raise CheckError(f"{where}: time {clock!r} is not HH:MM[:SS]")
    try:
        t = time(int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))
    except ValueError:
        raise CheckError(f"{where}: time {clock!r} is not a time of day") from None
    return datetime.combine(date.fromisoformat(day), t, TZ)


def text_of(item: dict, key: str, where: str) -> str:
    value = item.get(key)
    if not isinstance(value, str) or not value.strip():
        raise CheckError(f"{where}: no {key}")
    return value


def reserved_domains(text: str, where: str) -> None:
    for pattern in (EMAIL, LINK):
        for m in pattern.finditer(text):
            if not m.group(1).lower().endswith(RESERVED):
                raise CheckError(f"{where}: {m.group(0)!r} is not on a .example or .test domain")


def words(name: str) -> set[str]:
    return {w.casefold().replace("ё", "е") for w in WORD.findall(name)}


def strings(value):
    """Every string inside a JSON value."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict | list):
        for v in value.values() if isinstance(value, dict) else value:
            yield from strings(v)


def iso_utc(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def number(seed: str) -> int:
    return int(sha256_bytes(seed.encode())[:8], 16)


class Slice:
    """The items of the days rendered so far over one ledger, checked as they are added."""

    def __init__(self, world: dict, ledger: list[dict]):
        self.facts = {f["id"]: f for f in ledger}
        self.owner = world["persona"]["name"]
        self.known_words = set().union(*map(words, strings(world)))
        self.names: set[str] = set()
        self.chats: dict[str, dict] = {}
        self.items: list[dict] = []

    def of(self, source: str) -> list[dict]:
        return [i for i in self.items if i["source"] == source]

    def context(self) -> dict:
        """What the render prompt of the next day needs of the days before it."""
        events = {}
        for e in self.of("calendar"):
            events[e["event"]] = {k: e[k] for k in ("summary", "start", "end", "status")}
        chats = {slug: {**chat, "last_id": max(self.message_ids(slug), default=0)} for slug, chat in self.chats.items()}
        return {"chats": chats, "events": events, "notes": sorted(i["name"] for i in self.of("notes"))}

    def name(self, value, where: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise CheckError(f"{where}: no name")
        unknown = words(value) - self.known_words
        if unknown:
            raise CheckError(f"{where}: {value!r} is neither in the world nor in names")
        return value

    def address(self, value, where: str) -> dict:
        if not isinstance(value, dict) or not isinstance(value.get("email"), str) \
                or EMAIL.fullmatch(value["email"]) is None:
            raise CheckError(f"{where}: not {{name, email}}")
        reserved_domains(value["email"], where)
        return {"name": self.name(value.get("name"), where), "email": value["email"]}

    def common(self, source: str, day: str, item, where: str) -> dict:
        if not isinstance(item, dict):
            raise CheckError(f"{where}: not an object")
        out = {"source": source, "day": day, "at": at_of(day, item.get("time"), where), "seq": len(self.items)}
        for key, ids in (("facts", item.get("facts")), ("mistakes", item.get("mistakes", []))):
            if not isinstance(ids, list):
                raise CheckError(f"{where}: {key} is not a list")
            for fid in ids:
                if fid not in self.facts or self.facts[fid]["day"] > day:
                    raise CheckError(f"{where}: {key} names {fid!r}, not a ledger fact of this day or before")
            out[key] = sorted(set(ids))
        for value in item.values():
            for text in value if isinstance(value, list) else [value]:
                if isinstance(text, str):
                    reserved_domains(text, where)
        return out

    def add_day(self, day: str, answer) -> None:
        """Checks the render answer of `day` and adds its items."""
        where = f"render {day}"
        if not isinstance(answer, dict):
            raise CheckError(f"{where}: not an object")
        names = answer.get("names", [])
        if not isinstance(names, list) or not all(isinstance(n, str) and n.strip() for n in names):
            raise CheckError(f"{where}: names is not a list of names")
        self.names |= set(names)
        self.known_words |= set().union(*map(words, names))
        chats = answer.get("chats", {})
        if not isinstance(chats, dict):
            raise CheckError(f"{where}: chats is not an object")
        for slug, chat in chats.items():
            w = f"{where} chat {slug}"
            if not SLUG.fullmatch(slug) or not isinstance(chat, dict) or chat.get("type") not in CHAT_TYPES:
                raise CheckError(f"{w}: not a slug with a name and a type of {', '.join(CHAT_TYPES)}")
            title = text_of(chat, "name", w)
            if chat["type"] == "public_channel":
                self.name(title, w)
            if slug in self.chats and self.chats[slug] != {"name": title, "type": chat["type"]}:
                raise CheckError(f"{w}: name or type differ from an earlier day")
            self.chats[slug] = {"name": title, "type": chat["type"]}
        for key in ("telegram", "voice", "notes", "mail", "calendar"):
            if not isinstance(answer.get(key, []), list):
                raise CheckError(f"{where}: {key} is not a list")
        replies = []
        for n, m in enumerate(answer.get("telegram", [])):
            w = f"{where} telegram {n}"
            item = self.common("telegram", day, m, w)
            if m.get("chat") not in self.chats:
                raise CheckError(f"{w}: chat {m.get('chat')!r} is not in chats")
            mid = m.get("id")
            if not isinstance(mid, int) or isinstance(mid, bool) or mid < 1 or mid in self.message_ids(m["chat"]):
                raise CheckError(f"{w}: id {mid!r} is not a positive integer new in chat {m['chat']}")
            item.update(chat=m["chat"], message=mid, sender=self.name(m.get("from"), f"{w} from"))
            if m.get("sticker") is not None:
                item["sticker"] = text_of(m, "sticker", w)
            else:
                item["text"] = text_of(m, "text", w)
            if m.get("forwarded_from") is not None:
                item["forwarded_from"] = self.name(m["forwarded_from"], f"{w} forwarded_from")
            if m.get("reply_to") is not None:
                replies.append((w, item, m["reply_to"]))
            self.items.append(item)
        for w, item, r in replies:
            target = None
            if isinstance(r, int) and not isinstance(r, bool):
                target = next((i for i in self.of("telegram") if i["chat"] == item["chat"] and i["message"] == r), None)
            if target is None or target["at"] > item["at"]:
                raise CheckError(f"{w}: reply_to {r!r} is not the id of an earlier message of this chat")
            item["reply"] = target
        for n, v in enumerate(answer.get("voice", [])):
            w = f"{where} voice {n}"
            item = self.common("voice", day, v, w)
            item["id"] = "v-" + item["at"].strftime("%Y%m%d-%H%M%S")
            if any(i["id"] == item["id"] for i in self.of("voice")):
                raise CheckError(f"{w}: a second transcript at {item['at']}")
            if v.get("lang") not in LANGS:
                raise CheckError(f"{w}: lang {v.get('lang')!r} is neither ru nor en")
            d = v.get("duration_s")
            if not isinstance(d, (int, float)) or isinstance(d, bool) or d <= 0:
                raise CheckError(f"{w}: duration_s is not a positive number")
            item.update(lang=v["lang"], duration_s=d, text=text_of(v, "text", w))
            self.items.append(item)
        for n, note in enumerate(answer.get("notes", [])):
            w = f"{where} note {n}"
            item = self.common("notes", day, note, w)
            name = note.get("name")
            if not isinstance(name, str) or not SLUG.fullmatch(name) or any(i["name"] == name for i in self.of("notes")):
                raise CheckError(f"{w}: name {name!r} is not a new slug")
            item.update(name=name, text=text_of(note, "text", w))
            self.items.append(item)
        for n, mail in enumerate(answer.get("mail", [])):
            w = f"{where} mail {n}"
            item = self.common("mail", day, mail, w)
            if mail.get("lang") not in LANGS:
                raise CheckError(f"{w}: lang {mail.get('lang')!r} is neither ru nor en")
            to = mail.get("to")
            if not isinstance(to, list) or not to:
                raise CheckError(f"{w}: no to")
            item.update(id=sha256_bytes(f"{day}/{n}".encode())[:16], lang=mail["lang"],
                        sender=self.address(mail.get("from"), f"{w} from"),
                        to=[self.address(a, f"{w} to") for a in to],
                        subject=text_of(mail, "subject", w), text=text_of(mail, "text", w))
            if mail.get("html") is not None:
                item["html"] = text_of(mail, "html", w)
            if mail.get("quote") is not None:
                q = mail["quote"]
                if not isinstance(q, dict) or not isinstance(q.get("at"), str):
                    raise CheckError(f"{w}: quote is not {{from, at, text}}")
                qday, _, qclock = q["at"].partition("T")
                parse_day(qday, f"{w} quote at")
                quote = {"sender": self.address(q.get("from"), f"{w} quote from"),
                         "at": at_of(qday, qclock, f"{w} quote"), "text": text_of(q, "text", f"{w} quote")}
                reserved_domains(quote["text"], f"{w} quote")
                if quote["at"] >= item["at"]:
                    raise CheckError(f"{w}: the quoted mail is not earlier")
                item["quote"] = quote
            self.items.append(item)
        for n, e in enumerate(answer.get("calendar", [])):
            w = f"{where} calendar {n}"
            item = self.common("calendar", day, e, w)
            if not isinstance(e.get("event"), str) or not EVENT_ID.fullmatch(e["event"]):
                raise CheckError(f"{w}: event {e.get('event')!r} is not an id of a-z and 0-9")
            if e.get("status") not in STATUSES:
                raise CheckError(f"{w}: status {e.get('status')!r} is not one of {', '.join(STATUSES)}")
            versions = [i for i in self.of("calendar") if i["event"] == e["event"]]
            if versions and versions[-1]["at"] >= item["at"]:
                raise CheckError(f"{w}: event {e['event']} changed at {item['at']}, not after its last version")
            start, end = (self.when(e.get(k), f"{w} {k}") for k in ("start", "end"))
            if ("date" in start) != ("date" in end) or end["at"] <= start["at"]:
                raise CheckError(f"{w}: end is not after start in the same form")
            item.update(event=e["event"], status=e["status"], summary=text_of(e, "summary", w),
                        start=start["value"], end=end["value"], version=len(versions))
            for key in ("description", "location"):
                if e.get(key) is not None:
                    item[key] = text_of(e, key, w)
            self.items.append(item)

    def when(self, value, where: str) -> dict:
        """An event's start or end: an all-day `date`, else a local `dateTime`."""
        if isinstance(value, str) and DAY.fullmatch(value):
            d = parse_day(value, where)
            return {"date": True, "at": datetime.combine(d, time(), TZ), "value": {"date": value}}
        if not isinstance(value, str) or "T" not in value:
            raise CheckError(f"{where}: {value!r} is neither YYYY-MM-DD nor YYYY-MM-DDTHH:MM")
        d, _, clock = value.partition("T")
        parse_day(d, where)
        at = at_of(d, clock, where)
        return {"at": at, "value": {"dateTime": at.isoformat(), "timeZone": TZ.key}}

    def message_ids(self, chat: str) -> set[int]:
        return {i["message"] for i in self.of("telegram") if i["chat"] == chat}

    def archived(self, item: dict) -> bool:
        """Whether the item reaches the archive: every item but a calendar version a later one replaces."""
        return item["source"] != "calendar" or not any(
            i["event"] == item["event"] and i["version"] > item["version"] for i in self.of("calendar"))

    def tellers(self, fid: str) -> list[dict]:
        """The items that tell fact `fid`, whether or not they reach the archive."""
        return [i for i in self.items if fid in i["facts"]]

    def told_words(self, fid: str) -> list[str]:
        """The content words of the items that tell fact `fid`, which a paraphrase of it avoids."""
        return sorted(set().union(*(content_words(t) for i in self.tellers(fid) for t in item_texts(i))))

    def archived_facts(self) -> dict[str, bool]:
        """Per ledger fact, whether an item that reaches the archive tells it."""
        return {fid: any(self.archived(i) for i in self.tellers(fid)) for fid in self.facts}

    def check(self, min_noise: float) -> None:
        """The rules of the whole window; raises `CheckError` for the first one broken."""
        for source in ("telegram", "voice", "notes", "mail", "calendar"):
            if not self.of(source):
                raise CheckError(f"slice: no {source} item")
        carried = {}
        for i in self.items:
            for fid in i["facts"]:
                carried.setdefault(fid, []).append(i)
        for fid, archived in self.archived_facts().items():
            if not archived:
                raise CheckError(f"slice: no item that reaches the archive carries {fid}")
        if not any(len(items) > 1 for items in carried.values()):
            raise CheckError("slice: no fact is told twice")
        mistaken = [(i, fid) for i in self.items for fid in i["mistakes"]]
        if not mistaken:
            raise CheckError("slice: no mistaken figure")
        for i, fid in mistaken:
            if not any(c["at"] > i["at"] for c in carried.get(fid, [])):
                raise CheckError(f"slice: the mistake about {fid} at {i['at']} is not corrected later")
        mail = self.of("mail")
        if not any("html" in m for m in mail) or not any("quote" in m for m in mail):
            raise CheckError("slice: no HTML mail or no mail quoting another")
        share = self.noise_share()
        if share < min_noise:
            raise CheckError(f"slice: {share:.3f} of the items carry no fact, below {min_noise}")

    def noise_share(self) -> float:
        return sum(1 for i in self.items if not i["facts"] and not i["mistakes"]) / len(self.items)

    # --- files ---

    def files(self) -> dict[str, bytes]:
        """The slice's files by path, and per item its `external_id` and `file`."""
        out = {}
        for slug, chat in sorted(self.chats.items()):
            messages = sorted((i for i in self.of("telegram") if i["chat"] == slug), key=lambda i: (i["at"], i["seq"]))
            if not messages:
                continue
            exported = []
            for i in messages:
                m = {"id": i["message"], "type": "message", "date": i["at"].replace(tzinfo=None).isoformat(),
                     "date_unixtime": str(int(i["at"].timestamp())), "from": i["sender"],
                     "from_id": f"user{number(i['sender'])}"}
                if "forwarded_from" in i:
                    m["forwarded_from"] = i["forwarded_from"]
                if "reply" in i:
                    m["reply_to_message_id"] = i["reply"]["message"]
                if "sticker" in i:
                    m.update(file="(File not included. Change data exporting settings to download.)",
                             media_type="sticker", sticker_emoji=i["sticker"], text="")
                else:
                    m["text"] = i["text"]
                exported.append(m)
                i.update(external_id=f"{slug}/{i['message']}", file=f"telegram/{slug}/result.json")
            out[f"telegram/{slug}/result.json"] = dumps({"name": chat["name"], "type": chat["type"],
                                                          "id": number(slug), "messages": exported})
        for i in self.of("voice"):
            i.update(external_id=i["id"], file=f"voice/{i['id']}.json")
            out[i["file"]] = (json.dumps({"id": i["id"], "at": i["at"].isoformat(), "lang": i["lang"],
                                          "duration_s": i["duration_s"], "text": i["text"]},
                                         ensure_ascii=False) + "\n").encode()
        for i in self.of("notes"):
            i.update(external_id=i["name"], file=f"notes/{i['name']}.md")
            out[i["file"]] = f"<!-- at: {i['at'].isoformat()} -->\n{i['text'].strip()}\n".encode()
        for i in self.of("mail"):
            i.update(external_id=i["id"], file=f"mail/{i['id']}.eml")
            out[i["file"]] = eml(i)
        events, created = [], {}
        for i in sorted(self.of("calendar"), key=lambda i: (i["at"], i["seq"])):
            created.setdefault(i["event"], iso_utc(i["at"]))
            e = {"kind": "calendar#event", "id": i["event"], "status": i["status"], "created": created[i["event"]],
                 "updated": iso_utc(i["at"]), "summary": i["summary"]}
            e.update({k: i[k] for k in ("description", "location") if k in i})
            e.update(organizer={"email": OWNER_EMAIL, "displayName": self.owner, "self": True},
                     start=i["start"], end=i["end"], sequence=i["version"])
            events.append(e)
            i.update(external_id=i["event"], updated=e["updated"], file="calendar/events.json")
        out["calendar/events.json"] = dumps(events)
        return dict(sorted(out.items()))

    def carries(self) -> list[dict]:
        """One side-file line per item, after `files`: where it is and the facts it carries."""
        lines = []
        for i in self.items:
            line = {"source": i["source"], "external_id": i["external_id"]}
            if "updated" in i:
                line["updated"] = i["updated"]
            line.update(file=i["file"], facts=i["facts"], mistakes=i["mistakes"])
            lines.append(line)
        return sorted(lines, key=lambda x: (x["source"], x["file"], x["external_id"], x.get("updated", "")))


# --- the questions ---

def content_words(text: str) -> set[str]:
    return {w for w in words(text) if len(w) >= 4} - STOP_WORDS


def item_texts(item: dict) -> list[str]:
    return [item[k] for k in ITEM_TEXTS if k in item] + ([item["quote"]["text"]] if "quote" in item else [])


def check_questions(world: dict, junk: Slice, per_type: int, answer) -> list[dict]:
    """The questions of a questions answer in id order; raises `CheckError` for an unknown type, a
    count per type other than `per_type`, an id outside the ledger or the world, or a question its
    type's rule refuses."""
    if not isinstance(answer, dict) or not isinstance(answer.get("questions"), list):
        raise CheckError("questions: no questions list")
    events = {e["id"] for e in world["events"]}
    archived = junk.archived_facts()
    out, seen = [], set()
    for n, q in enumerate(answer["questions"]):
        if not isinstance(q, dict) or not isinstance(q.get("id"), str) or not QUESTION_ID.fullmatch(q["id"]):
            raise CheckError(f"questions: question {n} has no id q<digits>")
        where = f"questions: {q['id']}"
        if q["id"] in seen:
            raise CheckError(f"{where}: id used twice")
        seen.add(q["id"])
        kind = q.get("type")
        if kind not in QUESTION_TYPES:
            raise CheckError(f"{where}: type {kind!r} is not one of {', '.join(QUESTION_TYPES)}")
        if q.get("lang") not in LANGS:
            raise CheckError(f"{where}: lang {q.get('lang')!r} is neither ru nor en")
        question = {"id": q["id"], "type": kind, "lang": q["lang"], "question": text_of(q, "question", where),
                    "gold": text_of(q, "gold", where)}
        for key, known in (("facts", junk.facts), ("world", events)):
            ids = q.get(key)
            if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
                raise CheckError(f"{where}: {key} is not a list of ids")
            unknown = sorted(set(ids) - set(known))
            if unknown:
                raise CheckError(f"{where}: {key} {', '.join(unknown)} not in the {'ledger' if key == 'facts' else 'world'}")
            question[key] = ids
        facts = question["facts"]
        if kind in ("fact", "paraphrase", "time_change") and not facts:
            raise CheckError(f"{where}: a {kind} question rests on no ledger fact")
        if kind in ("fact", "paraphrase") and not all(archived[fid] for fid in facts):
            raise CheckError(f"{where}: no item that reaches the archive tells {', '.join(f for f in facts if not archived[f])}")
        if kind == "time_change" and not any({"supersedes", "valid_until"} & set(junk.facts[fid]) for fid in facts):
            raise CheckError(f"{where}: no fact of a time_change question has supersedes or valid_until")
        if kind == "null" and facts:
            raise CheckError(f"{where}: a null question has facts")
        if kind == "false_premise":
            ids = q.get("contradicts")
            if not isinstance(ids, list) or not ids or not all(i in junk.facts or i in events for i in ids):
                raise CheckError(f"{where}: contradicts names no ledger fact or world event its premise contradicts")
            question["contradicts"] = ids
        elif "contradicts" in q:
            raise CheckError(f"{where}: contradicts on a {kind} question")
        if kind == "paraphrase":
            source = set().union(*(junk.told_words(fid) for fid in facts))
            shared = sorted(content_words(question["question"]) & source)
            if shared:
                raise CheckError(f"{where}: the paraphrase shares {', '.join(shared)} with the items that tell its facts")
        out.append(question)
    for kind in QUESTION_TYPES:
        count = sum(1 for q in out if q["type"] == kind)
        if count != per_type:
            raise CheckError(f"questions: {count} {kind} questions, not {per_type}")
    return sorted(out, key=lambda q: q["id"])


def dumps(obj) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, indent=1) + "\n").encode()


def jsonl(lines: list[dict]) -> bytes:
    return "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in lines).encode()


def mailbox(a: dict) -> Address:
    user, _, domain = a["email"].rpartition("@")
    return Address(display_name=a["name"], username=user, domain=domain)


def eml(i: dict) -> bytes:
    """One RFC 5322 message with CRLF line ends; its boundary is fixed by the item's id."""
    msg = EmailMessage(policy=email.policy.SMTP)
    msg["From"] = mailbox(i["sender"])
    msg["To"] = [mailbox(a) for a in i["to"]]
    msg["Subject"] = i["subject"]
    msg["Date"] = email.utils.format_datetime(i["at"])
    msg["Message-ID"] = f"<{i['id']}@{i['sender']['email'].rpartition('@')[2]}>"
    text = i["text"].strip()
    if "quote" in i:
        q = i["quote"]
        ref = f"<{sha256_bytes(q['at'].isoformat().encode() + q['sender']['email'].encode())[:16]}" \
              f"@{q['sender']['email'].rpartition('@')[2]}>"
        msg["In-Reply-To"] = ref
        msg["References"] = ref
        who = f"{q['sender']['name']} <{q['sender']['email']}>"
        if i["lang"] == "ru":
            head = f"{q['at']:%d.%m.%Y}, {q['at']:%H:%M}, {who}:"
        else:
            head = f"On {email.utils.format_datetime(q['at'])[:16]} at {q['at']:%H:%M}, {who} wrote:"
        quoted = "\n".join("> " + line if line else ">" for line in q["text"].strip().split("\n"))
        text = f"{text}\n\n{head}\n{quoted}"
    msg.set_content(text + "\n")
    if "html" in i:
        msg.add_alternative(i["html"], subtype="html")
        msg.set_boundary(f"b-{i['id']}")
    return msg.as_bytes()


# --- the model ---

def turn(sock: str, data: bytes, request_id: str) -> list[dict]:
    """The events of one C4G turn of body `data`."""
    c = UnixHTTP(sock, TURN_TIMEOUT_S)
    try:
        c.request("POST", "/v1/model/turn", data, {"Content-Type": "application/json"})
        r = c.getresponse()
        answer = r.read()
    finally:
        c.close()
    if r.status != 200:
        raise GatewayError(f"{request_id}: {r.status} {answer[:500].decode(errors='replace')}")
    return [json.loads(line) for line in answer.splitlines() if line.strip()]


def reading(request_id: str, events: list[dict]) -> dict:
    """A turn's `text`, last `usage` and route `model` from its events."""
    out = {"text": "", "usage": None, "model": None}
    for ev in events:
        if ev["type"] == "text_delta":
            out["text"] += ev["text"]
        elif ev["type"] == "usage":
            out["usage"] = ev["usage"]
        elif ev["type"] == "route":
            out["model"] = ev["route"]["model"]
        elif ev["type"] == "error":
            raise GatewayError(f"{request_id}: {json.dumps(ev.get('error'))[:500]}")
        elif ev["type"] == "stop":
            if out["usage"] is None or out["model"] is None:
                raise GatewayError(f"{request_id}: the turn has no usage or no route")
            return out
    raise GatewayError(f"{request_id}: the stream ended before its stop event")


def answer_of(text: str, where: str):
    """The JSON value of a model answer, a fenced code block unwrapped."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0]
    try:
        return json.loads(text)
    except ValueError as e:
        raise CheckError(f"{where}: the answer is not JSON: {e}") from None


def request(route: str, system: str, request_id: str, user: dict, max_tokens: int = MAX_TOKENS) -> dict:
    """A C4G turn body whose one user message is `user` as JSON."""
    return turn_body(route, system, request_id, [json.dumps(user, ensure_ascii=False, sort_keys=True, indent=1)],
                     max_tokens)


def turn_body(route: str, system: str, request_id: str, texts: list[str], max_tokens: int) -> dict:
    """A C4G turn body of one user message of one text block per text of `texts`."""
    return {"route": route, "system": system, "max_tokens": max_tokens, "request_id": request_id,
            "messages": [{"role": "user", "content": [{"type": "text", "text": t}]} for t in texts]}


def tokens(usage: dict) -> tuple[int, int]:
    """The input tokens (with cache reads and writes) and the output tokens of a turn's usage."""
    return usage["input"] + usage["cache_read"] + usage["cache_write"], usage["output"]


class Cost:
    """The usage of one stage's turns priced at `prices` (USD per million tokens)."""

    def __init__(self, prices: dict):
        self.prices = prices
        self.turns = self.tokens_in = self.tokens_out = 0
        self.usd = 0.0
        self.models: set[str] = set()

    def add(self, t: dict) -> None:
        u, model = t["usage"], t["model"]
        if model not in self.prices:
            raise CheckError(f"--prices has no price of model {model}")
        self.turns += 1
        tokens_in, tokens_out = tokens(u)
        self.tokens_in += tokens_in
        self.tokens_out += tokens_out
        self.usd += sum(u[k] * self.prices[model][k] for k in PRICE_KEYS) / 1e6
        self.models.add(model)

    def model(self) -> str:
        return "+".join(sorted(self.models))


class Tally:
    """The turns of every attempt of one run id in a JSON Lines file, one line per turn carrying
    `fields`, and the caps on their summed input and output tokens. A turn's request id starts
    with `<prefix>-<stage>`."""

    def __init__(self, path: Path, run_id: str, fields: dict, max_in: int, max_out: int, prefix: str):
        self.path, self.run_id, self.fields = path, run_id, fields
        self.max_in, self.max_out, self.prefix = max_in, max_out, prefix
        lines = [json.loads(x) for x in path.read_text("utf-8").splitlines()] if path.exists() else []
        self.turns = [x for x in lines if x["run_id"] == run_id]
        self.attempt = 1 + max((x["attempt"] for x in self.turns), default=0)

    def totals(self) -> tuple[int, int]:
        return sum(x["tokens_in"] for x in self.turns), sum(x["tokens_out"] for x in self.turns)

    def over(self) -> bool:
        tokens_in, tokens_out = self.totals()
        return tokens_in > self.max_in or tokens_out > self.max_out

    def report(self) -> str:
        """Per turn of the run id its tokens, then the totals against the caps."""
        rows = [f"attempt {x['attempt']} " + "".join(f"{k} {x[k]} " for k in self.fields)
                + f"{x['request_id']} {x['model']}: in {x['tokens_in']} out {x['tokens_out']}" for x in self.turns]
        tokens_in, tokens_out = self.totals()
        return "\n".join(rows + [f"run {self.run_id}: in {tokens_in}/{self.max_in} out {tokens_out}/{self.max_out}"])

    def estimate(self, stage: str, ceiling: int) -> int:
        """The most output tokens a tallied turn of `stage` took, or `ceiling` before one."""
        return max((x["tokens_out"] for x in self.turns if x["request_id"].startswith(f"{self.prefix}-{stage}")),
                   default=ceiling)

    def cover(self, stages: list[str], ceiling: int) -> None:
        """Raises `CapError` when the output left under the cap is short of a turn of each of
        `stages` at its stage's estimate."""
        need = sum(self.estimate(s, ceiling) for s in stages)
        left = self.max_out - self.totals()[1]
        if need > left:
            raise CapError(f"run {self.run_id}: {left} output tokens left under the cap, the {len(stages)} "
                           f"turns still to ask need {need}\n{self.report()}")

    def add(self, request_id: str, t: dict) -> None:
        """Appends the turn `t`; raises `CapError` once a total exceeds its cap."""
        tokens_in, tokens_out = tokens(t["usage"])
        line = {"run_id": self.run_id, "attempt": self.attempt, **self.fields, "request_id": request_id,
                "model": t["model"], "tokens_in": tokens_in, "tokens_out": tokens_out}
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
        self.turns.append(line)
        total_in, total_out = self.totals()
        print(f"tally: {request_id} {t['model']}: in {tokens_in} out {tokens_out}; "
              f"run {self.run_id}: in {total_in}/{self.max_in} out {total_out}/{self.max_out}", file=sys.stderr)
        if self.over():
            raise CapError(f"the tokens of run {self.run_id} exceed a cap\n{self.report()}")


def read_resume(path: Path) -> dict[str, list[dict]]:
    """The 200 answers of an earlier cassette by request key, in cassette order."""
    out: dict[str, list[dict]] = {}
    for entry in c4g_proxy.read_cassette(str(path)):
        if entry["answer"]["status"] == 200:
            out.setdefault(entry["key"], []).append(entry["answer"])
    return out


def generate(sock: str, world_bytes: bytes, start: date, days: int, seed: int, prompts: dict, routes: dict,
             min_noise: float, per_type: int, prices: dict, tally: Tally | None, accepted: Path | None,
             resume: dict[str, list[dict]]):
    """The ledger, the slice, the questions and the cost per stage of one window. A turn whose
    request `resume` holds with an answer its check takes is served from it; any other goes to
    `sock`, and to `tally` when one is given. Each accepted turn is appended to `accepted`."""
    world = json.loads(world_bytes)
    dates = window_dates(start, days)
    costs = {s: Cost(prices) for s in STAGES}

    def ask(stage: str, request_id: str, user: dict, accept, later: list[str]):
        """`accept` of the turn's text: it raises `CheckError` for an answer that breaks a check."""
        data = json.dumps(request(routes[stage], prompts[stage], request_id, user), ensure_ascii=False).encode()
        req = c4g_proxy.normalize(*c4g_proxy.TURN, data)
        key = c4g_proxy.key_of(req)
        for answer in resume.get(key, []):
            try:
                t = reading(request_id, answer["events"])
                value = accept(t["text"])
            except (GatewayError, CheckError):
                continue
            break
        else:
            if tally is not None:
                tally.cover([stage, *later], MAX_TOKENS)
            answer = {"status": 200, "events": turn(sock, data, request_id)}
            t = reading(request_id, answer["events"])
            if tally is not None:
                tally.add(request_id, t)
            value = accept(t["text"])
        costs[stage].add(t)
        if accepted is not None:
            with open(accepted, "a", encoding="utf-8") as f:
                f.write(json.dumps({"key": key, "request": req, "answer": answer}, ensure_ascii=False) + "\n")
        return value

    def rendered(day: str):
        def accept(text: str) -> Slice:
            trial = copy.deepcopy(junk)
            trial.add_day(day, answer_of(text, f"render {day}"))
            return trial
        return accept

    ledger = ask("plan", "junk-plan", {"seed": seed, "window": {"start": dates[0], "days": days, "dates": dates},
                                       "world": world},
                 lambda text: check_ledger(world, start, days, answer_of(text, "plan")), ["render"] * days + ["questions"])
    junk = Slice(world, ledger)
    for n, day in enumerate(dates):
        user = {"seed": seed, "day": day, "world": world, **junk.context(),
                "facts": [f for f in ledger if f["day"] == day],
                "earlier": [f for f in ledger if f["day"] < day]}
        junk = ask("render", f"junk-render-{day}", user, rendered(day), ["render"] * (days - n - 1) + ["questions"])
    junk.check(min_noise)
    questions = ask("questions", "junk-questions",
                    {"seed": seed, "per_type": per_type, "world": world, "ledger": ledger,
                     "archived": junk.archived_facts(),
                     "told_words": {f["id"]: junk.told_words(f["id"]) for f in ledger}},
                    lambda text: check_questions(world, junk, per_type, answer_of(text, "questions")), [])
    return ledger, junk, questions, costs


def cost_records(costs: dict, dataset: dict, run: dict, routes: dict, seed: int, status: str) -> list[dict]:
    out = []
    for stage, c in costs.items():
        for metric, value, unit in (("cost.tokens_in", c.tokens_in, "tokens"), ("cost.tokens_out", c.tokens_out, "tokens"),
                                    ("cost.usd_api_equiv", round(c.usd, 6), "usd")):
            out.append(records.record(metric, value, unit=unit, n=c.turns, dataset=dataset, stage="sources", run=run,
                                      producer=PRODUCER, slice_={"stage": "sources", "part": stage},
                                      setting={"route": routes[stage], "seed": seed}, models={stage: c.model()},
                                      status=status))
    return out


def read_prices(path: Path) -> dict:
    prices = json.loads(path.read_text("utf-8"))
    ok = isinstance(prices, dict) and all(
        isinstance(p, dict) and set(p) == set(PRICE_KEYS)
        and all(isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 for v in p.values())
        for p in prices.values())
    if not ok:
        raise CheckError(f"{path}: not {{model: {{{', '.join(PRICE_KEYS)}: USD per million tokens}}}}")
    return prices


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="junk.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("--world", required=True, type=Path)
    ap.add_argument("--start", required=True, type=date.fromisoformat)
    ap.add_argument("--days", required=True, type=int)
    ap.add_argument("--seed", required=True, type=int)
    ap.add_argument("--out", required=True, type=Path, help="a new directory")
    ap.add_argument("--cassette", required=True, type=Path)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--record", action="store_true", help="append the turns to the cassette")
    mode.add_argument("--replay", action="store_true", help="serve the turns from the cassette alone")
    ap.add_argument("--gateway", help="the C4G gateway socket --record forwards to")
    ap.add_argument("--prices", required=True, type=Path, help="JSON: USD per million tokens per model")
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--run-at", required=True, help="UTC YYYY-MM-DDTHH:MM:SSZ")
    for stage in STAGES:
        ap.add_argument(f"--{stage}-route", default=ROUTES[stage], help=f"the route of the {stage} turns")
    ap.add_argument("--tally", type=Path, help="JSON Lines of the tokens of every recorded turn per run id, "
                                               "kept across attempts; outside --out")
    ap.add_argument("--max-tokens-in", type=int, help="cap on the run id's input tokens over every attempt")
    ap.add_argument("--max-tokens-out", type=int, help="cap on the run id's output tokens over every attempt")
    ap.add_argument("--resume", type=Path, help="an earlier cassette whose accepted turns --record serves")
    ap.add_argument("--prompts", type=Path, default=PROMPTS, help="the directory of plan.md, render.md and questions.md")
    ap.add_argument("--min-noise", type=float, default=MIN_NOISE, help="least share of items carrying no fact")
    ap.add_argument("--questions-per-type", type=int, default=QUESTIONS_PER_TYPE, help="questions of each type")
    a = ap.parse_args(argv)
    if a.days < 1:
        ap.error("--days is not positive")
    if a.questions_per_type < 1:
        ap.error("--questions-per-type is not positive")
    for flag in ("gateway", "tally", "max_tokens_in", "max_tokens_out"):
        if a.record != (getattr(a, flag) is not None):
            ap.error(f"--{flag.replace('_', '-')} goes with --record and only with it")
    if a.record and (a.max_tokens_in < 0 or a.max_tokens_out < 0):
        ap.error("a --max-tokens cap is negative")
    if a.record and a.out.resolve() in a.tally.resolve().parents:
        ap.error("--tally is inside --out")
    if a.resume is not None and not (a.record and a.resume.is_file()):
        ap.error("--resume is not a file or goes without --record")
    if a.record and a.cassette.exists():
        ap.error(f"--cassette exists: {a.cassette}")
    if not records.UTC.fullmatch(a.run_at):
        ap.error("--run-at is not UTC YYYY-MM-DDTHH:MM:SSZ")
    if a.out.exists():
        ap.error(f"--out exists: {a.out}")
    if a.replay and not a.cassette.is_file():
        ap.error(f"--cassette is not a file: {a.cassette}")
    try:
        prices = read_prices(a.prices)
        resume = read_resume(a.resume) if a.resume is not None else {}
    except (OSError, ValueError, CheckError) as e:
        print(f"junk.py: {e}", file=sys.stderr)
        return EXIT_CHECK
    routes = {s: getattr(a, f"{s}_route") for s in STAGES}
    tally = Tally(a.tally, a.run_id, {"seed": a.seed}, a.max_tokens_in, a.max_tokens_out, "junk") if a.record else None
    if tally is not None and tally.over():
        print(f"junk.py: the tokens of run {a.run_id} already exceed a cap\n{tally.report()}", file=sys.stderr)
        return EXIT_CAP
    world_bytes = a.world.read_bytes()
    prompts = {s: (a.prompts / f"{s}.md").read_text("utf-8") for s in STAGES}
    work = Path(tempfile.mkdtemp(prefix="junk-", dir=os.environ.get("XDG_RUNTIME_DIR") or "/tmp"))
    kind = "record" if a.record else "replay"
    failed, log = work / f"c4g-{'unrecorded' if a.record else 'misses'}.jsonl", work / "c4g-proxy.log"
    try:
        # The record proxy takes every live answer, a refused one too; the cassette only accepted turns.
        proxy = C4GProxy(kind, work / "live.jsonl" if a.record else a.cassette, str(work / "c4g.sock"),
                         str(failed), str(log), a.gateway)
        code, error = 0, None
        try:
            result = generate(proxy.sock, world_bytes, a.start, a.days, a.seed, prompts, routes, a.min_noise,
                              a.questions_per_type, prices, tally, a.cassette if a.record else None, resume)
        except GatewayError as e:
            code, error = EXIT_GATEWAY, e
        except CheckError as e:
            code, error = EXIT_CHECK, e
        except CapError as e:
            code, error = EXIT_CAP, e
        finally:
            proxy_code = proxy.stop()
        if proxy_code:
            sys.stderr.write(log.read_text("utf-8", errors="replace"))
            print(f"junk.py: c4g_proxy {kind} exited {proxy_code}: a turn missed or left unrecorded", file=sys.stderr)
            return proxy_code
        if error is not None:
            print(f"junk.py: {error}", file=sys.stderr)
            return code
    finally:
        shutil.rmtree(work)
    ledger, junk, questions, costs = result
    files = junk.files()
    world_sha = sha256_bytes(world_bytes)
    run = {"id": a.run_id, "at": a.run_at, "class": "model-stage" if a.record else "replay",
           "source": "memorybench/junk.py", "url": None}
    dataset = {"id": DATASET, "sha256": world_sha, "subset": f"{a.start}+{a.days}d", "origin": "synthetic"}
    metrics = cost_records(costs, dataset, run, routes, a.seed, "measured" if a.record else "harness-only")
    registry = records.load_registry()
    errors = [e for r in metrics for e in records.validate(r, registry)]
    if errors:
        print(f"junk.py: a cost record is invalid: {errors[0]}", file=sys.stderr)
        return EXIT_CHECK
    meta = {"run": run, "world": {"file": a.world.name, "sha256": world_sha},
            "window": {"start": a.start.isoformat(), "days": a.days}, "seed": a.seed, "routes": routes,
            "prompts": {s: sha256_bytes(prompts[s].encode()) for s in STAGES},
            "models": {s: c.model() for s, c in costs.items()}, "turns": {s: c.turns for s, c in costs.items()},
            "items": len(junk.items), "noise_share": round(junk.noise_share(), 3), "min_noise": a.min_noise,
            "names": sorted(junk.names), "questions_per_type": a.questions_per_type}
    for rel, data in files.items():
        (a.out / "slice" / rel).parent.mkdir(parents=True, exist_ok=True)
        (a.out / "slice" / rel).write_bytes(data)
    (a.out / "ledger.jsonl").write_bytes(jsonl(ledger))
    (a.out / "carries.jsonl").write_bytes(jsonl(junk.carries()))
    (a.out / "questions.jsonl").write_bytes(jsonl(questions))
    (a.out / "meta.json").write_bytes(dumps(meta))
    (a.out / "metrics.jsonl").write_text(records.dumps(metrics), "utf-8")
    print(f"junk.py: {len(ledger)} facts, {len(junk.items)} items, {len(files)} files, {len(questions)} questions in {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
