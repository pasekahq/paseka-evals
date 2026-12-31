"""The model side of the stand: the gateway the night talks to, which plays a script, holds a stage back or passes the
turn on to a running qb gateway, and the prototype's own turns. A turn that a paid login answers stops the run."""

import http.client
import json
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "agreement-recall"), str(HERE.parent)]

from gateways import TURN, Gateway, Handler, Upstream  # noqa: E402

VENDOR = "anthropic"  # the subscription's vendor in qb; a login by key has another one
MESSAGE = re.compile(r"\[(\d+)\] ")
GROUP = re.compile(r"^#(\d+) ", re.MULTILINE)
# The stages of a night by the words their system prompt opens with.
STAGES = (("You take stock of a personal archive", "label"), ("You sort notes into", "seed"),
          ("You sort a personal archive into", "extract"), ("You check new facts", "judge"),
          ("You check whether two entities", "merge"), ("You check one person's card", "card"),
          ("You settle where one person", "card"), ("You verify what a check", "card"),
          ("You write short summaries", "summary"))
ALWAYS_SCRIPTED = ("label", "summary")  # neither changes a fact
SCRIPT, EXTRACT, WHOLE = "script", "extract", "whole"
HELD = "held back by the eval"
TRIES, PAUSE_S = 5, 30
CHECKS, CHECK_S = 20, 10
READY = "ready"


class Stopped(Exception):
    """The run must end: the subscription is out, or a paid login answered."""


def stage_of(system: str) -> str:
    for opening, stage in STAGES:
        if system.startswith(opening):
            return stage
    raise ValueError(f"no stage of the night opens its prompt with {system[:80]!r}")


def user_text(body: dict) -> str:
    return "\n".join(b.get("text", "") for m in body["messages"] if m["role"] == "user" for b in m["content"])


def lines_of(prompt: str) -> list[dict]:
    return [json.loads(line) for line in prompt.splitlines() if line.startswith("{")]


def text_events(text: str) -> list[dict]:
    return [{"type": "route", "route": {"vendor": VENDOR, "model": "scripted", "login_label": "scripted",
                                        "lease": "scripted"}},
            {"type": "text_delta", "text": text},
            {"type": "usage", "usage": {"input": 1, "output": 1, "cache_read": 0, "cache_write": 0}},
            {"type": "stop", "reason": "end"}]


class Script:
    """A perfect reader of the set: it takes from a message the facts the set names there, and judges nothing."""

    def __init__(self):
        self.facts: dict[str, tuple] = {}

    def know(self, messages) -> None:
        self.facts.update({m.text: m.facts for m in messages})

    def answer(self, stage: str, prompt: str) -> str:
        return json.dumps(getattr(self, stage)(prompt), ensure_ascii=False)

    def label(self, prompt: str) -> dict:
        return {"groups": [{"g": int(n), "what": "talks and notes of the owner", "kind": "bot_dialogue", "personal": 3,
                            "primary": 3, "owner": 2, "lasting": 3} for n in GROUP.findall(prompt)]}

    @staticmethod
    def candidate(fact: dict) -> dict:
        owner = fact["entity"] == "owner"
        about = "owner" if owner else "person" if fact["kind"] == "person" else "world"
        return {"entity": "owner" if owner else fact["entity"], "kind": fact["kind"], "fact": fact["text"],
                "confidence": 0.9, "about": about, **({"takes_back": True} if fact.get("takes_back") else {})}

    def seed(self, prompt: str) -> dict:
        return {"records": [{"ref": r["ref"], "candidates": [self.candidate(f) for f in self.facts[r["text"]]]}
                            for r in lines_of(prompt)]}

    def extract(self, prompt: str) -> dict:
        found = []
        for line in prompt.splitlines():
            if not (number := MESSAGE.match(line)):
                continue
            for text, facts in self.facts.items():
                if line.endswith(f" {text}"):
                    found += [{**self.candidate(f), "message": int(number[1]), "type": "state", "mine": True,
                               "matters": 3, "close": f["kind"] == "person" and f["entity"] != "owner"} for f in facts]
        for c in found:
            if not c["close"]:
                del c["close"]
        return {"summary": "The owner talks with the assistant.", "candidates": found}

    def judge(self, prompt: str) -> dict:
        return {"items": [{"ref": r["new"]["ref"], "verdicts": []} for r in lines_of(prompt) if "new" in r]}

    def merge(self, prompt: str) -> dict:
        return {"items": [{"pair": r["pair"]["id"], "decision": "unsure", "reason": "nothing but the name"}
                          for r in lines_of(prompt) if "pair" in r]}

    def card(self, _prompt: str) -> dict:
        return {"findings": []}

    def summary(self, prompt: str) -> dict:
        return {"people": [{"person": r["person"]["id"], "statements": []} for r in lines_of(prompt)
                           if "person" in r]}


# --- the live side ---

class Live:
    """Turns on the qb gateway at `path`, on the subscription only. One of them serves a whole run."""

    def __init__(self, path: Path):
        self.path, self.stopped, self.checked = path, None, {}

    def get(self, path: str) -> dict:
        conn = Upstream(self.path)
        try:
            conn.request("GET", path)
            return json.loads(conn.getresponse().read())
        finally:
            conn.close()

    def stop(self, why: str) -> None:
        self.stopped = self.stopped or why
        raise Stopped(self.stopped)

    def check(self, route: str) -> None:
        """The next turn of `route` would run on the subscription; asked again after CHECK_S."""
        if self.stopped:
            raise Stopped(self.stopped)
        if time.monotonic() < self.checked.get(route, 0):
            return
        for _ in range(CHECKS):
            answer = self.get(f"/v1/model/ladder?route={route}")
            if "steps" in answer:
                break
            time.sleep(1)  # the gateway answers so while it is busy
        else:
            self.stop(f"the gateway does not say which login route {route} would take: {answer}")
        steps = answer["steps"]
        ready = [c["vendor"] for step in steps for c in step["candidates"] if c["state"] == READY]
        if not ready or ready[0] != VENDOR:
            self.stop(f"route {route} has no subscription login ready: {steps}")
        self.checked[route] = time.monotonic() + CHECK_S

    def turn(self, body: dict) -> list[dict]:
        """The events of one turn, tried again when the gateway is busy."""
        for attempt in range(1, TRIES + 1):
            self.check(body["route"])
            events, error = self.once(body)
            if events and events[-1].get("type") == "stop":
                return events
            if "quota_exhausted" in error:
                self.stop(error)
            if "bad_request" in error or attempt == TRIES:
                raise RuntimeError(f"the gateway failed: {error[:500]}")
            time.sleep(PAUSE_S)
        raise AssertionError("unreachable")

    def once(self, body: dict) -> tuple[list[dict], str]:
        conn = Upstream(self.path)
        events: list[dict] = []
        try:
            conn.request("POST", TURN, json.dumps(body, ensure_ascii=False).encode(),
                         {"Content-Type": "application/json"})
            answer = conn.getresponse()
            if answer.status != 200:
                return [], f"{answer.status} {answer.read()[:500]!r}"
            for line in answer:
                if not line.strip():
                    continue
                event = json.loads(line)
                events.append(event)
                if event["type"] == "route" and event["route"]["vendor"] != VENDOR:
                    self.stop(f"a login of {event['route']['vendor']} answered instead of the subscription")
                if event["type"] == "error":
                    return events, json.dumps(event)
            return events, "the stream was cut"
        except (OSError, http.client.HTTPException, ValueError) as e:
            return events, str(e)
        finally:
            conn.close()


def text_of(events: list[dict]) -> str:
    return "".join(e.get("text") or "" for e in events if e["type"] == "text_delta")


def used(events: list[dict]) -> dict:
    """The model and the tokens of a turn."""
    usage = next((e["usage"] for e in reversed(events) if e["type"] == "usage"), {})
    stop = events[-1]
    model = stop.get("model") or next((e["route"]["model"] for e in events if e["type"] == "route"), None)
    return {"model": model, "in": sum(usage.get(k, 0) for k in ("input", "cache_read", "cache_write")),
            "out": usage.get("output", 0)}


def corrections_read(turns: list[dict], messages: list) -> list[dict]:
    """The corrections the extraction found in `messages`, whether the garden got them or the night's ledger of people
    holds them back: each with the message it comes from."""
    out = []
    for turn in turns:
        lines = {int(m[1]): line for line in turn["prompt"].splitlines() if (m := MESSAGE.match(line))}
        try:
            found = json.loads(turn["answer"][turn["answer"].index("{"):turn["answer"].rindex("}") + 1])["candidates"]
        except (ValueError, KeyError):
            continue
        for c in found:
            source = next((m for m in messages if lines.get(c.get("message"), "").endswith(f" {m.text}")), None)
            if c.get("takes_back") and source:
                out.append({"fact": c["fact"], "entity": c["entity"], "kind": c["kind"], "about": c.get("about"),
                            "source_ref": f"archive:{source.item}", "observed_at": source.at})
    return out


def without_corrections(prompt: str, text: str) -> str:
    """The judge's answer `text` with no verdict on a fact that takes something back."""
    own = {r["new"]["ref"] for r in lines_of(prompt) if "new" in r and r["new"].get("takes_back")}
    try:
        answer = json.loads(text[text.index("{"):text.rindex("}") + 1])
        for item in answer["items"]:
            if item["ref"] in own:
                item["verdicts"] = []
    except (ValueError, KeyError, TypeError):
        return text  # the engine refuses it as it is
    return json.dumps(answer, ensure_ascii=False)


class NightGateway(Gateway):
    """What the night of one stand talks to. `mode` says who answers: SCRIPT everything by the script; EXTRACT the
    extraction by the model, the judges not at all, so that their work waits for the next night; WHOLE the model
    everything but labels and summaries. With `own_corrections` the judge of new facts decides nothing on a correction,
    which the prototype has decided. `read` holds the extraction's answers by prompt, for the other arms of an epoch."""

    def __init__(self, path: Path, script: Script, live: Live | None):
        self.script, self.live = script, live
        self.mode, self.own_corrections, self.read = SCRIPT, False, {}
        self.turns: list[dict] = []
        self.failed: str | None = None
        super().__init__(path, NightHandler)

    def events(self, body: dict) -> list[dict]:
        stage, prompt = stage_of(body.get("system") or ""), user_text(body)
        if self.mode == SCRIPT or stage in ALWAYS_SCRIPTED:
            return text_events(self.script.answer(stage, prompt))
        reading = stage in ("extract", "seed")
        if self.mode == EXTRACT and not reading:
            return text_events(HELD)
        if reading and prompt in self.read:
            return self.read[prompt]
        started = time.monotonic()
        events = self.live.turn(body)
        with self.lock:
            self.turns.append({"stage": stage, **used(events), "s": round(time.monotonic() - started, 1),
                               "prompt": prompt, "answer": text_of(events)})
        if reading:
            self.read[prompt] = events
        if stage == "judge" and self.own_corrections:
            others = [e for e in events if e["type"] != "text_delta"]
            text = without_corrections(prompt, text_of(events))
            return [others[0], {"type": "text_delta", "text": text}, *others[1:]]
        return events


class NightHandler(Handler):
    server: NightGateway

    def do_GET(self) -> None:
        self.whole(200, json.dumps({"routes": [{"alias": "small", "state": READY}]}).encode())

    def do_POST(self) -> None:
        raw = self.body()
        if self.path != TURN:
            return self.whole(404, b'{"class": "bad_request", "retryable": false, "message": "not served"}')
        try:
            events = self.server.events(json.loads(raw))
        except Exception as e:  # noqa: BLE001  every failure ends the night and then the run
            self.server.failed = f"{type(e).__name__}: {e}"
            return self.whole(503, json.dumps({"class": "bad_request", "retryable": False,
                                               "message": self.server.failed[:500]}).encode())
        try:
            self.begin_stream("application/x-ndjson")
            for event in events:
                self.chunk(json.dumps(event).encode() + b"\n")
            self.wfile.write(b"0\r\n\r\n")
        except ConnectionError:  # the engine hangs up once it has read the last event
            pass
