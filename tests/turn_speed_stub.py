"""What the tests of turn-speed/ and memory-provenance/ share: stubs of `paseka-garden`, `paseka-plugins`,
`paseka-hive-mcp`, `paseka-engine` and the hive's CLI, which `main` is by the name it is started under, `IDLE`, the
stub of `qb` and `paseka-memory`, and `StandCase`, which runs stand.py on them.

The file `mode` beside a stub says what the engine does with its turn: `hold` (it runs until interrupted, and leaves a
process of a tool behind), `asks N` (N requests to the scripted model, then completed), `works` (it runs the calls of
the scripted model until the model answers) or an outcome of C6. After it may stand `answered` (another outcome than
`completed` with an answer), `silent` (`completed` without one), `silent-new` (so ends a turn that opens another
session), `bad-request` (the trace has an error of the request), `no-trace`, `no-catalog` (the engine did not get the
plugin catalog), `no-hive` (nor the tools of the hive), `exits` (the engine is gone before the turn ends),
`host-exits` (the plugin host is) and `night-fails` (the night exits with an error). `no-garden` makes the garden exit
at its start.

On another gateway than the stand's own these may stand there too: `fails-once` (the first turn of each prompt has a
failed request), `fails-one-root` (so has every turn of the root that had the first one), `quota` (no turn has quota),
`other-model` (another model answers), `waits` (a turn ends only when the file `go` is beside the stub) and
`night-quota` (the night has no quota). `night-leaves` makes the first night
of a root leave work for another, `night-closes` makes every fact a past one, `night-digests` puts every record of an
agent into the digest and makes no fact of the last, and `night-holds` makes a night run until it is killed on every
root but the one that had the first turn.

The engine keeps its sessions in its journal and notes each turn, with what its session held before, in the file
`turns.ndjson` beside the stub. The garden keeps its records and facts in its store. A night asks the scripted model
about both, and a fact of the owner's own words ends those the garden had. On another gateway than the stand's own a
turn that `works` answers "calm", and a night keeps every record.

The hive keeps its cards in one JSON file. A pass starts the configured program of the heads for each card that waits.
"""
import argparse
import contextlib
import io
import itertools
import json
import os
import queue
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler
from pathlib import Path


VERSION = "v9.9.9-0-gabcdef0"
TURNS = Path(sys.argv[0]).parent / "turns.ndjson"


def line(kind: str, **fields) -> str:
    return json.dumps({"v": 1, "at": time.time(), "kind": kind, "session": 1, "turn": 1, **fields}) + "\n"


def ask_model(messages: list[dict], system: str = "") -> list[dict]:
    """The events of the scripted model's answer; none when it refuses."""
    config = tomllib.loads((Path(os.environ["HOME"]) / ".config/qb/gateway.toml").read_text("utf-8"))
    url = config["logins"][0]["base_url"] + "/v1/messages"
    body = json.dumps({"model": "m", "messages": messages, "system": [
        {"type": "text", "text": text} for text in ("The gateway's own.", system)]}).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, body)) as answer:
            lines = answer.read().decode().splitlines()
    except urllib.error.HTTPError as e:
        e.close()
        return []
    return [json.loads(text.removeprefix("data: ")) for text in lines if text.startswith("data: ")]


def ask_host(config: dict, request: dict) -> dict:
    with socket.socket(socket.AF_UNIX) as sock, sock.makefile("rwb") as line:
        sock.connect(config["plugins"]["socket"])
        line.write(json.dumps(request).encode() + b"\n")
        line.flush()
        return json.loads(line.readline())


def run_tool(config: dict, name: str, given: dict) -> str:
    """The result of one call, in the engine's format."""
    if name == "terminal":
        done = subprocess.run(["bash", "-c", given["command"]], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True)
        return json.dumps({"output": done.stdout, "exit_code": done.returncode, "error": None}, ensure_ascii=False)
    if name in ("web_search", "web_extract"):
        request = {"op": "search", "limit": 5, **given} if name == "web_search" else {
            "op": "extract", "char_limit": 15000, **given}
        return subprocess.run([config["engine"]["web_helper"]], input=json.dumps(request), env={},
                              stdout=subprocess.PIPE, text=True).stdout
    if name == "skill_view":
        [skill] = Path(config["engine"]["skills_dir"]).glob(f"*/{given['name']}/SKILL.md")
        return json.dumps({"success": True, "content": skill.read_text("utf-8")})
    if name.startswith("mcp__hive__"):
        return json.dumps({"result": "", "structuredContent": hive_tool(config["hive_mcp"], name, given)})
    answer = ask_host(config, {"op": "call", "plugin": "nutrition", "tool": name.removeprefix("mcp__plugins__"),
                               "args": given})
    return json.dumps({"result": "", "structuredContent": answer.get("result")})


def hive_tool(server: dict, name: str, given: dict) -> dict:
    """What `paseka-hive-mcp` makes of one call through the hive's CLI."""
    verb = name.removeprefix("mcp__hive__hive_")
    argv = {"create": lambda: ["--json", "--created-by", "secretary", *(
                word for key, value in given.items()
                for word in ({"details": "--body"}.get(key, "--" + key.replace("_", "-")), str(value)))],
            "list": lambda: ["--json", *(word for key, value in given.items() for word in (f"--{key}", value))],
            "steer": lambda: [given["card_id"], given["note"]],
            "cancel": lambda: [given["card_id"], given["reason"]]}[verb]()
    done = subprocess.run([server["hive_command"], verb, *argv], stdout=subprocess.PIPE, text=True, check=True,
                          env={"HIVE_CONFIG": server["hive_config"], "PATH": os.environ["PATH"]})
    if verb == "list":
        return {"cards": [{"card_id": card["id"], "round": 1, "state": card["state"], "title": card["title"]}
                          for card in json.loads(done.stdout)]}
    if verb == "create":
        made = json.loads(done.stdout)
        return {"card_class": "owner_task", "card_id": made["id"], "created": True, "state": made["state"]}
    return {"message": done.stdout.strip(), "ok": True}


def hive_cli() -> None:
    """The hive's CLI on a store that `migrate` makes."""
    sys.path.insert(0, str(Path(sys.argv[0]).resolve().parents[1]))
    import wheel_of_the_hive  # noqa: F401  the release's CLI needs its wheels too
    config = tomllib.loads(Path(os.environ["HIVE_CONFIG"]).read_text("utf-8"))
    store = Path(config["db"])
    parser = argparse.ArgumentParser()
    verbs = parser.add_subparsers(dest="verb")
    for verb in ("migrate", "tick"):
        verbs.add_parser(verb)
    create = verbs.add_parser("create")
    for name in ("title", "goal", "step", "source", "created-by"):
        create.add_argument(f"--{name}", required=True)
    for name in ("body", "accept-review", "script", "deliver", "reminder", "cron"):
        create.add_argument(f"--{name}")
    listed = verbs.add_parser("list")
    listed.add_argument("--state", action="append")
    listed.add_argument("--query", default="")
    for verb in (create, listed, shown := verbs.add_parser("show")):
        verb.add_argument("--json", action="store_true", required=True)
    shown.add_argument("card")
    for verb, words in (("steer", "text"), ("cancel", "reason")):
        changed = verbs.add_parser(verb)
        changed.add_argument("card")
        changed.add_argument(words)
    args = parser.parse_args()
    if args.verb == "migrate":
        texts = [Path(os.environ["HIVE_CONFIG"]).parent / text for text in config["texts"].values()]
        if "SAMPLE" in "".join(text.read_text("utf-8") for text in texts):
            sys.exit("hive: a text still has the first line of its sample")
        store.write_text("{}", "utf-8")
        return
    cards = json.loads(store.read_text("utf-8"))
    if args.verb == "create":
        number = f"h_{len(cards) + 1:08x}"
        cards[number] = {"id": number, "title": args.title, "goal": args.goal, "body": args.body or "",
                         "state": "created", "version": 1, "kind": "recurring" if args.cron else "task",
                         "reminder": args.reminder, "script": args.script, "block_reason": None, "steers": [],
                         "runs": []}
        print(json.dumps({"id": number, "created": True, "state": "created"}))
    elif args.verb == "list":
        print(json.dumps([{key: card[key] for key in ("id", "title", "state")} for card in cards.values()
                          if card["state"] in (args.state or [card["state"]]) and args.query in card["title"]]))
    elif args.verb == "show":
        print(json.dumps(cards[args.card]))
    elif args.verb == "steer":
        cards[args.card]["steers"].append({"by": "secretary", "text": args.text})
        print(f"{args.card} steer 1 recorded")
    elif args.verb == "cancel":
        cards[args.card].update(state="cancelled", version=cards[args.card]["version"] + 1)
        print(f"{args.card} cancelled")
    else:
        for card in cards.values():
            if card["state"] == "created" and card["script"]:
                subprocess.run(["sh", card["script"]], stdout=subprocess.DEVNULL, check=True)
                card["state"] = "done"
            elif card["state"] == "created":
                head = subprocess.Popen(config["vendors"]["claude"]["binary"], stdin=subprocess.PIPE,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                                        env={**os.environ, **config["head_env"]})
                # The runner of the real hive holds the head's input open; here a process of its own does.
                subprocess.Popen(["sleep", "60"], stdin=subprocess.DEVNULL, stdout=head.stdin,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
                card.update(state="running", runs=[{"status": "running", "error": None, "pid": head.pid}])
    store.write_text(json.dumps(cards), "utf-8")


def serve_hive(config: dict) -> None:
    server = config["hive_mcp"]
    token = Path(server["token_file"]).read_text("utf-8")
    sent = Path(config["engine"]["mcp"]["hive"]["env_file"]).read_text("utf-8")
    if not Path(tomllib.loads(Path(server["hive_config"]).read_text("utf-8"))["db"]).exists():
        sys.exit("paseka-hive-mcp: the hive has no store")
    if sent != f"Authorization=Bearer {token}\n":
        sys.exit("paseka-hive-mcp: the engine sends another token")
    host, port = server["listen"].split(":")
    listener = socket.create_server((host, int(port)))
    print(f"paseka-hive-mcp: ready: {host}:{listener.getsockname()[1]}", file=sys.stderr, flush=True)
    signal.pause()


def model_of(config: dict, flags: set[str]) -> str:
    """The model that answers a turn: the one the stand's own qbd names for the route main, or that of a gateway."""
    if not scripted(config):
        return "model-x" if "other-model" in flags else "model-a"
    ladder = tomllib.loads((Path(os.environ["HOME"]) / "qbd/qbd.toml").read_text("utf-8"))["roles"][0]["ladder"]
    return max(ladder, key=lambda step: step["difficulty"])["candidates"][0]["model"]


def scripted(config: dict) -> bool:
    """Whether the gateway in use is the stand's own, with the scripted model behind it."""
    return Path(config["qb"]["socket"]).is_relative_to(os.environ["XDG_RUNTIME_DIR"])


def text_of(events: list[dict]) -> str:
    return "".join(e["delta"]["text"] for e in events if e.get("delta", {}).get("type") == "text_delta")


def work(config: dict) -> tuple[str | None, list[str]]:
    """The model's final text, None when it refused a request, and the trace lines of the tool calls."""
    if not scripted(config):
        return "calm", []
    messages, traced = [], []
    while events := ask_model(messages):
        if text := text_of(events):
            return text, traced
        name = next(e for e in events if e["type"] == "content_block_start")["content_block"]["name"]
        given = json.loads(next(e for e in events if e["type"] == "content_block_delta")["delta"]["partial_json"])
        start = time.time()
        result = run_tool(config, name, given)
        traced.append(line("tool", name=name, start=start, end=time.time(), is_error=False))
        messages += [{"role": "assistant", "content": []},
                     {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "x", "content": result}]}]
    return None, traced


class Daemon(BaseHTTPRequestHandler):
    """A socket whose methods get the fields of the request in `given`."""
    given: dict = {}

    def do_POST(self):
        self.given = json.loads(self.rfile.read(int(self.headers["content-length"])))
        body = json.dumps(getattr(self, self.path.removeprefix("/v1/"))()).encode()
        self.send_response(200)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


def call(sock: str, method: str, body: dict) -> dict:
    data = json.dumps(body).encode()
    with socket.socket(socket.AF_UNIX) as conn, conn.makefile("rwb") as stream:
        conn.connect(sock)
        stream.write(b"POST /v1/%s HTTP/1.0\r\ncontent-length: %d\r\n\r\n%s" % (method.encode(), len(data), data))
        stream.flush()
        return json.loads(stream.read().split(b"\r\n\r\n", 1)[1])


class Garden(Daemon):
    store = Path()

    @contextlib.contextmanager
    def kept(self):
        """The records and facts of the store, written back at the end."""
        held = {"next": 1, "seeds": [], "facts": [], "digest": []}
        if self.store.exists():
            held = json.loads(self.store.read_text("utf-8"))
        yield held
        self.store.write_text(json.dumps(held), "utf-8")

    def propose(self):
        with self.kept() as held:
            ref = f"seed:{held['next']}"
            held["next"] += 1
            held["seeds"].append({"ref": ref, "candidate": self.given, "written_at": time.time()})
        return {"proposal_id": ref, "status": "seeded"}

    def seedbed_take(self):
        with self.kept() as held:
            return {"records": held["seeds"]}

    def seedbed_done(self):
        with self.kept() as held:
            for item in self.given["items"]:
                [seed] = [seed for seed in held["seeds"] if seed["ref"] == item["ref"]]
                held["seeds"].remove(seed)
                if seed["candidate"]["source_kind"] == "raw":
                    for fact in held["facts"]:
                        fact["valid_to"] = seed["written_at"]
                held["facts"] += [fact_of(seed, f"f{item['ref'][5:]}", text) for text in item["facts"]]
                held["digest"] += [{"proposal_id": f"p{item['ref'][5:]}", "reason": "low_confidence",
                                    "candidate": seed["candidate"] | {"fact": text}, "queued_at": time.time()}
                                   for text in item.get("queued", [])]
        return {}

    def forget_done(self):
        with self.kept() as held:
            for fact in held["facts"]:
                fact["valid_to"] = time.time()
        return {}

    def digest(self):
        with self.kept() as held:
            return {"items": held["digest"]}

    def search(self):
        with self.kept() as held:
            facts = [fact for fact in held["facts"] if "valid_to" not in fact]
            facts += [fact_of(seed, seed["ref"], seed["candidate"]["fact"]) | {"unprocessed": True}
                      for seed in held["seeds"]]
        return {"facts": [fact for fact in facts if self.given["q"] in fact["fact"].lower()]}

    def person_facts(self):
        with self.kept() as held:
            return {"facts": [fact for fact in held["facts"] if "valid_to" in fact]}


def fact_of(seed: dict, number: str, text: str) -> dict:
    """A fact of C7 with nothing the garden may leave out but its id, kind and source kind."""
    return {"fact": text, "entity": "owner", "valid_from": seed["written_at"], "score": 1, "fact_id": number,
            "source_ref": seed["candidate"]["source_ref"], "kind": "person",
            "source_kind": seed["candidate"]["source_kind"]}


def sessions_of(config: dict) -> list[list[str]]:
    """What was said to the engine, by session."""
    journal = Path(config["engine"]["journal"])
    return json.loads(journal.read_text("utf-8")) if journal.exists() else []


def noted_turns() -> list[dict]:
    """The turns of all roots so far, from the file beside the stub."""
    return [json.loads(text) for text in TURNS.read_text("utf-8").splitlines()]


def night(config: dict, flags: set[str]) -> None:
    if "night-fails" in flags:
        sys.exit("paseka-engine night: failed: the stub's own")
    if "night-quota" in flags:
        sys.exit("paseka-engine night: failed taken 0: gateway quota_exhausted: no login is free")
    if "night-holds" in flags and noted_turns()[0]["home"] != os.environ["HOME"]:
        signal.pause()
    garden = config["garden"]["socket"]

    def asked(system: str, prompt: str) -> dict:
        return json.loads(text_of(ask_model([{"role": "user", "content": prompt}], system)) or "null")

    seeds = call(garden, "seedbed_take", {})["records"]
    if seeds:
        lines = [json.dumps({"ref": seed["ref"], "text": seed["candidate"]["fact"]}) for seed in seeds]
        sorted_ = asked("You sort notes into a garden.", "\n".join(lines)) if scripted(config) else {
            "records": [{"ref": seed["ref"], "candidates": [seed["candidate"]]} for seed in seeds]}
        items = [{"ref": r["ref"], "facts": [c["fact"] for c in r["candidates"]]} for r in sorted_["records"]]
        if "night-digests" in flags:
            items = [item | {"queued": item["facts"]} for item in items]
            items[-1]["facts"] = []
        call(garden, "seedbed_done", {"items": items})
    said = [prompt for session in sessions_of(config) for prompt in session]
    lines = [f"[{n}] 2026-01-02 03:04 user: {prompt}" for n, prompt in enumerate(said, 1)]
    taken = asked("You sort a personal archive into a garden.", "\n".join(lines)) if scripted(config) else {
        "candidates": []}
    for candidate in taken["candidates"]:
        seed = call(garden, "propose", {"fact": candidate["fact"], "source_kind": "raw", "source_ref": "archive:1"})
        call(garden, "seedbed_done", {"items": [{"ref": seed["proposal_id"], "facts": [candidate["fact"]]}]})
    if "night-closes" in flags:
        call(garden, "forget_done", {})
    counts = ("waiting", "left", "deferred", "judge_failures", "judge_dropped", "judge_timeouts", "merge_failures",
              "merge_dropped", "merge_timeouts")
    runs = Path(config["night"]["state"]) / "runs"
    runs.mkdir(exist_ok=True)
    number = len(list(runs.iterdir())) + 1
    left = {"stop": "done_with_failures", "waiting": 1} if "night-leaves" in flags and number == 1 else {}
    (runs / f"{number}.jsonl").write_text(json.dumps({
        "type": "total", "stop": "done", "error": None, "pull_error": None, "over_limit": [], "deferred_error": None,
        "hint_wait_timed_out": False, **dict.fromkeys(counts, 0), "tokens_in": 100, "tokens_out": 7, "usd": 0.25,
        **left,
        "cards": {"left": 0}, "summaries": {"left": 0, "refused": 0},
        "sources": [{"source": "dialogue", "state": "walked"}]}) + "\n", "utf-8")
    print("paseka-engine night: done", file=sys.stderr)


class Engine(Daemon):
    mode, flags, trace, config = "", set(), Path(), {}
    interrupted = threading.Event()
    channel, handed = threading.Event(), queue.Queue()
    turns = itertools.count(1)
    running, opens, fails = "", False, ""

    def is_idle(self):
        return {"idle": True, "version": f"paseka-engine {VERSION}"}

    def submit_turn(self):
        return {"accepted": True, "turn": self.take(self.given["prompt"], self.given.get("new", False)),
                "queue_depth": 0}

    def inbox_turns(self):
        self.channel.set()
        return {"turn": self.handed.get()}

    def inject(self):
        if not self.channel.is_set():
            return {"accepted": False, "retry_after_s": 1}
        self.channel.clear()
        turn = self.take(self.given["prompt"], False)
        self.handed.put(turn)
        return {"accepted": True, "session_id": "s", "turn": turn}

    def report_delivery(self):
        return {"ok": self.given["turn"] == self.running}

    def take(self, prompt: str, new: bool) -> str:
        """Starts a turn: its id."""
        sessions = sessions_of(self.config)
        Engine.opens = new
        if new or not sessions:
            sessions.append([])
        if "quota" in self.flags and not scripted(self.config):
            Engine.fails = "quota_exhausted"
        if "fails-once" in self.flags and not scripted(self.config):
            Engine.fails = "" if prompt in [turn["prompt"] for turn in noted_turns()] else "failed"
        if "fails-one-root" in self.flags and not scripted(self.config):
            Engine.fails = "failed" if noted_turns()[0]["home"] == os.environ["HOME"] else ""
        with TURNS.open("a", encoding="utf-8") as noted:
            noted.write(json.dumps({"home": os.environ["HOME"], "prompt": prompt, "before": sessions[-1]}) + "\n")
        sessions[-1].append(prompt)
        Path(self.config["engine"]["journal"]).write_text(json.dumps(sessions), "utf-8")
        Engine.running = f"t-{next(self.turns)}"
        now = time.time()
        usage = None if self.fails else {"input": 5, "output": 2, "cache_read": 0, "cache_write": 0}
        route = None if self.fails else {"vendor": "anthropic", "model": model_of(self.config, self.flags),
                                         "login_label": "a-login", "lease": "l-1"}
        error = "Gateway(unavailable)" if "bad-request" in self.flags or self.fails else None
        if "no-trace" not in self.flags:
            with self.trace.open("a", encoding="utf-8") as trace:
                trace.write(line("request", start=now, end=now, usage=usage, stop="end", error=error, route=route))
        if "no-catalog" in self.flags:
            print("paseka-engine: plugins catalog: no answer; the prompt keeps its catalog", file=sys.stderr,
                  flush=True)
        if "no-hive" in self.flags:
            print("paseka-engine: Failed to connect to MCP server 'hive': refused", file=sys.stderr, flush=True)
        if "host-exits" in self.flags:
            ask_host(self.config, {"op": "exit"})
        return self.running

    def turn_events(self):
        if "exits" in self.flags:
            os._exit(1)
        if self.mode == "hold":
            tool = subprocess.Popen(["sleep", "60"], start_new_session=True)
            print(f"tool {tool.pid}", flush=True)
            self.interrupted.wait(30)
        if "waits" in self.flags and not scripted(self.config):
            while not (TURNS.parent / "go").exists():
                time.sleep(0.01)
        if self.mode.startswith("asks "):
            for _ in range(int(self.mode.removeprefix("asks "))):
                ask_model([])
        running = self.mode in ("hold", "works") or self.mode.startswith("asks ")
        outcome = "completed" if running else self.mode
        answer = "calm" if "silent" not in self.flags else None
        if self.mode == "works":
            answer, traced = (None, []) if self.fails else work(self.config)
            outcome = self.fails or ("completed" if answer else "failed")
            with self.trace.open("a", encoding="utf-8") as trace:
                trace.writelines(traced)
            if self.opens and "silent-new" in self.flags:
                answer = None
        events = [{"seq": 2, "type": "end", "outcome": outcome}]
        if outcome in ("failed", "quota_exhausted"):
            events[0]["line"] = "gateway error: the stub's own"
        if answer and (outcome == "completed" or "answered" in self.flags):
            events.insert(0, {"seq": 1, "type": "final", "text": answer})
        return {"turn": self.running, "state": "ended", "events": events}

    def interrupt(self):
        self.interrupted.set()
        return {"interrupted": True, "queue_depth": 0}

    def status(self):
        return {"running": not self.interrupted.is_set(), "queue_depth": 0}


GROUNDED_SEARCH = "# Grounded search\n\n- Prefer the primary source.\n"
PRODUCTS = [{"key": key, "name": name, "aliases": [alias], "per_100": {"energy_kcal": kcal}}
            for key, name, alias, kcal in (
                ("cottage-cheese-5", "Cottage cheese 5%", "cottage cheese", 121), ("banana", "Banana", "banana", 89),
                ("cheese-hard", "Hard cheese", "cheese", 356), ("rice-white-dry", "Rice, white, dry", "rice", 360))]


class PluginHost(socketserver.StreamRequestHandler):
    """The client socket of the plugin host with a food journal in memory."""
    products: list[dict] = []
    meals: list[dict] = []
    on: set[str] = set()

    def handle(self):
        request = json.loads(self.rfile.readline())
        if request["op"] == "exit":
            os._exit(0)
        if request["op"] == "toggle":
            package = Path(os.environ["HOME"]) / ".local/share/paseka/plugins" / request["plugin"]
            seed = json.loads((package / "seed/products.json").read_text("utf-8"))
            self.products.extend({"product_id": n, "version": 1, **p} for n, p in enumerate(seed, 1))
            self.on.add(request["plugin"])
            answer = {"ok": True, "result": {"name": request["plugin"], "enabled": True}}
        elif request["plugin"] not in self.on:
            answer = {"ok": False, "refusal": {"code": "off", "message": f"the plugin {request['plugin']} is off"}}
        else:
            answer = {"ok": True, "result": getattr(self, request["tool"])(**request["args"])}
        self.wfile.write(json.dumps(answer).encode() + b"\n")

    def nutrition_find(self, query: str, limit: int = 5) -> dict:
        found = [p | {"match": "partial"} for p in self.products
                 if any(query.lower() in text.lower() for text in (p["name"], p["key"], *p["aliases"]))]
        return {"query": query, "candidates": found[:limit]}

    def nutrition_product_upsert(self, name: str, per_100: dict) -> dict:
        self.products.append({"product_id": len(self.products) + 1, "version": 1, "key": name.lower(), "name": name,
                              "aliases": [], "per_100": per_100})
        return {"product": self.products[-1], "created": True}

    def nutrition_log(self, words: str, items: list[dict]) -> dict:
        eaten = []
        for item in items:
            [product] = [p for p in self.products if item["product"] in p["aliases"]]
            eaten.append({"source": f"catalogue:{product['key']}@1", "grams": float(item["amount"]),
                          "values": {"energy_kcal": product["per_100"]["energy_kcal"] * item["amount"] / 100}})
        self.meals.append({"words": words, "items": eaten,
                           "totals": {"energy_kcal": {"value": sum(i["values"]["energy_kcal"] for i in eaten)}}})
        return {"meal": self.meals[-1]}

    def nutrition_day(self) -> dict:
        return {"meals": self.meals}


def serve_plugins(config: dict) -> None:
    skill = Path(config["engine"]["skills_dir"]) / "core/grounded-search/SKILL.md"
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text(GROUNDED_SEARCH, "utf-8")
    host, port = config["plugins"]["listen"].split(":")
    listener = socket.create_server((host, int(port)))
    server = socketserver.ThreadingUnixStreamServer(config["plugins"]["socket"], PluginHost)
    print(f"paseka-plugins: ready: mcp {host}:{listener.getsockname()[1]} socket {config['plugins']['socket']} "
          "plugins [nutrition]", file=sys.stderr, flush=True)
    server.serve_forever()


def main() -> None:
    if Path(sys.argv[0]).name == "hive.py":
        return hive_cli()
    if sys.argv[1:] == ["--version"]:
        return print(f"{Path(sys.argv[0]).name} {VERSION}")
    name, config = Path(sys.argv[0]).name, Path(sys.argv[sys.argv.index("--config") + 1])
    mode = (Path(sys.argv[0]).parent / "mode").read_text("utf-8")
    if inherited := [k for k in os.environ if k.startswith("PASEKA_")]:
        sys.exit(f"{name}: the stand passed on {inherited}")
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
    if name == "paseka-garden":
        if mode == "no-garden":
            sys.exit("paseka-garden: the stub's store is refused")
        garden = tomllib.loads(config.read_text("utf-8"))["garden"]
        Garden.store = Path(garden["store"])
        server = socketserver.UnixStreamServer(garden["socket"], Garden)
        print(f"paseka-garden ready {garden['socket']}", flush=True)
        server.serve_forever()
    elif name == "paseka-plugins":
        serve_plugins(tomllib.loads(config.read_text("utf-8")))
    elif name == "paseka-hive-mcp":
        serve_hive(tomllib.loads(config.read_text("utf-8")))
    else:
        Engine.config = tomllib.loads(config.read_text("utf-8"))
        engine = Engine.config["engine"]
        Engine.mode, *flags = [mode] if mode.startswith("asks ") else mode.split()
        Engine.flags, Engine.trace = set(flags), Path(engine["trace_file"])
        if sys.argv[1] == "night":
            return night(Engine.config, Engine.flags)
        listed = [server.strip() for server in engine.get("mcp_servers", "").split(",")]
        if unlisted := engine.get("mcp", {}).keys() - set(listed):
            sys.exit(f"paseka-engine: {sorted(unlisted)} not listed in engine.mcp_servers")
        for server in engine["mcp"].values():
            host = urllib.parse.urlsplit(server["url"])
            socket.create_connection((host.hostname, host.port)).close()
        server = socketserver.ThreadingUnixStreamServer(engine["c6_socket"], Engine)
        server.daemon_threads = True
        print(f"paseka-engine ready {engine['c6_socket']}", flush=True)
        server.serve_forever()
    signal.pause()


ROOT = Path(__file__).resolve().parent.parent
WAIT_S = 20


# What only has to say that it is ready.
IDLE = """#!/bin/sh
case $1 in
daemon) echo 'info: qbd: listening on x' ;;
gateway) echo 'info: qb gateway: listening on x' ;;
serve) echo 'paseka-memory ready x' ;;
esac
exec sleep 600
"""


def install_stubs(build: Path) -> None:
    """Makes `build` a release of stubs, with the binary of qb beside it."""
    seed = build / "plugins/nutrition/seed/products.json"
    seed.parent.mkdir(parents=True)
    seed.write_text(json.dumps(PRODUCTS), "utf-8")
    hive = build / "hive-py"
    for part in ("scripts", "texts", "wheels"):
        (hive / part).mkdir(parents=True)
    texts = tomllib.loads((ROOT / "turn-speed/default/hive.toml.in").read_text("utf-8"))["texts"]
    for name in texts.values():
        (hive / "texts" / f"{Path(name).name}.sample").write_text("SAMPLE\nBe brief.\n", "utf-8")
    with zipfile.ZipFile(hive / "wheels/wheel-1-py3-none-any.whl", "w") as wheel:
        wheel.writestr("wheel_of_the_hive.py", "")
    # A module of its own is compiled once and not at every start of a stub.
    library = build / "stub"
    library.mkdir()
    shutil.copy(__file__, library / "stub.py")
    this = f"#!{sys.executable} -I\nimport sys\nsys.path.insert(0, {str(library)!r})\nimport stub\nstub.main()\n"
    names = ("paseka-engine", "paseka-garden", "paseka-plugins", "paseka-hive-mcp", "hive-py/scripts/hive.py")
    for name, text in {**dict.fromkeys(names, this), "qb": IDLE, "paseka-memory": IDLE}.items():
        (build / name).write_text(text, "utf-8")
        (build / name).chmod(0o755)


class StandCase(unittest.TestCase):
    """stand.py `run` from its command line, with this file as every binary."""

    def setUp(self):
        # The stand's sockets lie under it, and a socket path holds 107 bytes.
        self.tmp = Path(tempfile.mkdtemp(prefix="tst-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.work, self.build = self.tmp / "w", self.tmp / "b"
        self.work.mkdir()
        self.build.mkdir()
        install_stubs(self.build)

    def argv(self, mode: str, case: str, *options: str) -> list[str]:
        (self.build / "mode").write_text(mode, "utf-8")
        return ["run", "--case", case, "--build", str(self.build), "--out", str(self.tmp / "out"),
                "--work", str(self.work), *options]

    def start(self, mode: str, case: str, *options: str) -> subprocess.Popen:
        """stand.py on a gateway that is never asked."""
        proc = subprocess.Popen([sys.executable, "-I", str(ROOT / "turn-speed/stand.py"),
                                 *self.argv(mode, case, "--gateway", str(self.tmp / "gw.sock"), *options)],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                env={**os.environ, "PASEKA_ENGINE_TRACE_FILE": "/nonexistent/trace"})
        self.addCleanup(proc.communicate)
        self.addCleanup(proc.kill)
        return proc

    def scripted(self, mode: str, case: str, answers: str) -> tuple[int, str]:
        """The exit status and the stderr of stand.py in this process, with the scripted model on a free port."""
        import unittest.mock  # not above: it is a third of a stub's start

        import scripted_model
        import stand
        for number in (signal.SIGTERM, signal.SIGINT):
            self.addCleanup(signal.signal, number, signal.getsignal(number))
        err = io.StringIO()
        with (unittest.mock.patch.object(scripted_model, "GATEWAY_PORT", 0),
              contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err)):
            code = stand.main(self.argv(mode, case, "--qb", str(self.build / "qb"), "--answers", answers))
        return code, err.getvalue()

    def row(self, case: str) -> dict:
        return json.loads((self.tmp / "out" / case / "row.json").read_text("utf-8"))

    def assert_nothing_left(self):
        import stand
        self.assertEqual(list(self.work.iterdir()), [])
        self.assertEqual(stand.processes_of(self.work), [])
