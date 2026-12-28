"""Stands for `paseka-garden`, `paseka-engine` and `qb` of turn-speed/stand.py, by the name it is started under.

The file `mode` beside it says what the engine does with its turn: `completed`, `failed`, `hold` (it runs until
interrupted, and leaves a process of a tool behind) or `asks N` (N requests to the scripted model, then completed);
`no-garden` makes the garden exit at its start.
"""
import json
import os
import signal
import socketserver
import subprocess
import sys
import threading
import time
import tomllib
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler
from pathlib import Path


def line(kind: str, **fields) -> str:
    return json.dumps({"v": 1, "at": time.time(), "kind": kind, "session": 1, "turn": 1, **fields}) + "\n"


def ask_model(count: int) -> None:
    config = tomllib.loads((Path(os.environ["HOME"]) / ".config/qb/gateway.toml").read_text("utf-8"))
    url = config["logins"][0]["base_url"] + "/v1/messages"
    for _ in range(count):
        try:
            urllib.request.urlopen(urllib.request.Request(url, b'{"model": "m"}')).read()
        except urllib.error.HTTPError as e:
            e.close()


class Engine(BaseHTTPRequestHandler):
    mode, trace = "", Path()
    interrupted = threading.Event()

    def do_POST(self):
        self.rfile.read(int(self.headers["content-length"]))
        body = json.dumps(getattr(self, self.path.removeprefix("/v1/"))()).encode()
        self.send_response(200)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def is_idle(self):
        return {"idle": True, "version": "paseka-engine v9.9.9-0-gabcdef0"}

    def submit_turn(self):
        now = time.time()
        usage = {"input": 5, "output": 2, "cache_read": 0, "cache_write": 0}
        self.trace.write_text(line("request", start=now, end=now, usage=usage, stop="end", error=None), "utf-8")
        return {"accepted": True, "turn": "t-1", "queue_depth": 0}

    def turn_events(self):
        if self.mode == "hold":
            tool = subprocess.Popen(["sleep", "60"], start_new_session=True)
            print(f"tool {tool.pid}", flush=True)
            self.interrupted.wait(30)
        if self.mode.startswith("asks "):
            ask_model(int(self.mode.removeprefix("asks ")))
        end = {"seq": 2, "type": "end", "outcome": "completed"}
        if self.mode == "failed":
            end.update(outcome="failed", line="gateway error: the stub's own")
            return {"turn": "t-1", "state": "ended", "events": [end | {"seq": 1}]}
        return {"turn": "t-1", "state": "ended", "events": [{"seq": 1, "type": "final", "text": "calm"}, end]}

    def interrupt(self):
        self.interrupted.set()
        return {"interrupted": True, "queue_depth": 0}

    def status(self):
        return {"running": not self.interrupted.is_set(), "queue_depth": 0}

    def log_message(self, *_):
        pass


def main() -> None:
    name, config = Path(sys.argv[0]).name, Path(sys.argv[sys.argv.index("--config") + 1])
    mode = (Path(sys.argv[0]).parent / "mode").read_text("utf-8")
    if inherited := [k for k in os.environ if k.startswith("PASEKA_")]:
        sys.exit(f"{name}: the stand passed on {inherited}")
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
    if name == "qb":
        print({"daemon": "info: qbd: listening on x", "gateway": "info: qb gateway: listening on x"}[sys.argv[1]],
              flush=True)
    elif name == "paseka-garden":
        if mode == "no-garden":
            sys.exit("paseka-garden: the stub's store is refused")
        print("paseka-garden ready x", flush=True)
    else:
        engine = tomllib.loads(config.read_text("utf-8"))["engine"]
        listed = engine.get("mcp_servers", "").split(",")
        if unlisted := engine.get("mcp", {}).keys() - set(listed):
            sys.exit(f"paseka-engine: {sorted(unlisted)} not listed in engine.mcp_servers")
        Engine.mode, Engine.trace = mode, Path(engine["trace_file"])
        server = socketserver.ThreadingUnixStreamServer(engine["c6_socket"], Engine)
        server.daemon_threads = True
        print(f"paseka-engine ready {engine['c6_socket']}", flush=True)
        server.serve_forever()
    signal.pause()


if __name__ == "__main__":
    main()
