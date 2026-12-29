"""The two model gateways of the stand, on the unix socket its config names: one that plays a script, and one that passes
everything to a running qb gateway and keeps the turns. Neither needs a port or a privilege."""

import http.client
import json
import socket
import socketserver
import sys
import threading
from collections.abc import Mapping, Sequence
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from types import MappingProxyType

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "turn-speed"), str(HERE.parent)]

import scripted_model  # noqa: E402
from scripted_model import Answer, Step  # noqa: E402

TURN = "/v1/model/turn"
ROUTES = ("main", "compact", "small")
UPSTREAM_IDLE_S = 900
PASSED = ("content-type", "content-length", "x-request-id")
NOT_SCRIPTED = {"class": "bad_request", "retryable": False, "message": "not in the script"}


class Gateway(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def __init__(self, path: Path, handler: type):
        super().__init__(str(path), handler)
        self.lock, self.closing = threading.Lock(), threading.Event()
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def close(self) -> None:
        self.closing.set()
        self.shutdown()
        self.server_close()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_) -> None:
        pass

    def body(self) -> bytes:
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def whole(self, status: int, body: bytes, kind: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def begin_stream(self, kind: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

    def chunk(self, data: bytes) -> None:
        self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))


# --- the script ---

class ScriptGateway(Gateway):
    """turn-speed/scripted_model.py without qb: the same order, checks and refusals, answered as qb's gateway does."""

    step_of = scripted_model.ScriptedModel.step_of
    step_of_kind = scripted_model.ScriptedModel.step_of_kind
    next_step = scripted_model.ScriptedModel.next_step
    refuse = scripted_model.ScriptedModel.refuse
    problems = scripted_model.ScriptedModel.problems

    def __init__(self, path: Path, script: Sequence[Step], kinds: Mapping[str, Answer] = MappingProxyType({}),
                 models: Mapping[str, str] = MappingProxyType({})):
        self.script, self.kinds, self.models = script, kinds, models
        self.asked = self.kinds_asked = 0
        self.refused: list[str] = []
        self.requests: list[dict] = []
        super().__init__(path, ScriptHandler)


def events_of(step: Step, number: str, model: str) -> list[dict]:
    calls = [{"type": "tool_call", "tool_call": {"id": f"toolu_scripted_{number}_{i}", "name": name, "input": value}}
             for i, (name, value) in enumerate(step.calls, 1)]
    return [{"type": "route", "route": {"vendor": "anthropic", "model": model, "login_label": "scripted",
                                        "lease": f"scripted-{number}"}},
            *([{"type": "text_delta", "text": step.text}] if step.text else calls),
            {"type": "usage", "usage": {"input": step.input_tokens, "output": step.output_tokens, "cache_read": 0,
                                        "cache_write": 0}},
            {"type": "stop", "reason": "end" if step.text else "tool_use"}]


class ScriptHandler(Handler):
    server: ScriptGateway

    def do_GET(self) -> None:
        if self.path == "/v1/model/routes":
            return self.whole(200, json.dumps({"routes": [{"alias": r, "state": "ready"} for r in ROUTES]}).encode())
        self.whole(404, json.dumps(NOT_SCRIPTED).encode())

    def do_POST(self) -> None:
        raw = self.body()
        if self.path != TURN:
            self.server.refuse(f"POST {self.path}")
            return self.whole(404, json.dumps(NOT_SCRIPTED).encode())
        body = json.loads(raw)
        self.server.requests.append(body)
        number, step = self.server.step_of(body)
        if step is None:
            return self.whole(400, json.dumps(NOT_SCRIPTED).encode())
        self.server.closing.wait(step.delay_s)
        model = self.server.models.get(body["route"], f"scripted-{body['route']}")
        try:
            self.begin_stream("application/x-ndjson")
            for event in events_of(step, number, model):
                self.chunk(json.dumps(event).encode() + b"\n")
            self.wfile.write(b"0\r\n\r\n")
        except ConnectionError:  # an interrupted turn no longer waits for its answer
            pass


# --- the live gateway ---

class Upstream(http.client.HTTPConnection):
    def __init__(self, path: Path):
        super().__init__("localhost", timeout=UPSTREAM_IDLE_S)
        self.path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(self.path))


class KeepingGateway(Gateway):
    """Passes every request to the gateway at `upstream` and its answer back as it arrives. `turns` has the request body
    and the events of every turn, in the order they were asked."""

    def __init__(self, path: Path, upstream: Path):
        self.upstream = upstream
        self.turns: list[dict] = []
        super().__init__(path, KeepingHandler)


class KeepingHandler(Handler):
    server: KeepingGateway

    def do_GET(self) -> None:
        self.pass_on("GET")

    def do_POST(self) -> None:
        self.pass_on("POST")

    def pass_on(self, method: str) -> None:
        raw = self.body()
        kept = None
        if self.path == TURN:
            kept = {"request": json.loads(raw), "events": []}
            with self.server.lock:
                self.server.turns.append(kept)
        upstream = Upstream(self.server.upstream)
        begun = False
        try:
            upstream.request(method, self.path, raw or None,
                             {k: v for k, v in self.headers.items() if k.lower() in PASSED})
            answer = upstream.getresponse()
            kind = answer.headers.get("Content-Type", "application/json")
            if answer.status != 200 or kept is None:
                return self.whole(answer.status, answer.read(), kind)
            self.begin_stream(kind)
            begun = True
            while line := answer.readline():
                if line.strip():
                    kept["events"].append(json.loads(line))
                self.chunk(line)
            self.wfile.write(b"0\r\n\r\n")
        except (OSError, http.client.HTTPException, ValueError) as e:
            # Once the stream has begun, cutting it short is what tells the engine.
            if not begun:
                try:
                    self.whole(503, json.dumps({"class": "unavailable", "retryable": True, "message": str(e)}).encode())
                except OSError:
                    pass
        finally:
            upstream.close()
