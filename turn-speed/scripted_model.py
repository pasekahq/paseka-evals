"""A model vendor that answers from a script: the Anthropic Messages stream on a loopback address."""

import errno
import json
import random
import re
import socketserver
import threading
from collections.abc import Sequence
from dataclasses import dataclass, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# The sandbox of qb's gateway connects to this port only, on any address.
GATEWAY_PORT = 443
ADDRESS_TRIES = 20
RESULTS_SHOWN = 1000


@dataclass(frozen=True)
class Found:
    """An argument of a call that only the newest tool results hold: the first group of `pattern` in them."""
    pattern: str


@dataclass(frozen=True)
class Step:
    """One answer: a text, or tool calls as (name, input) pairs, sent `delay_s` after its request arrived. It is given
    only to a request whose newest tool results hold every text of `needs` and every argument that is `Found`."""
    delay_s: float
    input_tokens: int
    output_tokens: int
    text: str = ""
    calls: tuple[tuple[str, dict], ...] = ()
    needs: tuple[str, ...] = ()

    def __post_init__(self):
        if bool(self.text) == bool(self.calls):
            raise ValueError("a step is a text or tool calls, one of the two")

    def __str__(self):
        return f"text {self.text[:40]!r}" if self.text else "calls of " + ", ".join(name for name, _ in self.calls)


def tool_results(messages: list[dict]) -> str:
    """The text of the tool results after the last answer of the model in `messages`."""
    texts = []
    for message in reversed(messages):
        if message["role"] == "assistant":
            break
        blocks = message["content"] if isinstance(message["content"], list) else []
        for block in blocks:
            if block["type"] == "tool_result":
                content = block.get("content", "")  # the vendor's API lets an empty result leave it out
                texts += [content] if isinstance(content, str) else [c["text"] for c in content if c["type"] == "text"]
    return "\n".join(texts)


def filled(given: dict, results: str) -> dict:
    """The arguments `given` with each `Found` replaced from `results`, which hold it."""
    return {name: re.search(value.pattern, results)[1] if isinstance(value, Found) else value
            for name, value in given.items()}


def stream(step: Step, number: int, model: str) -> bytes:
    """The server-sent events of `step`, the answer to request `number` for `model`."""
    if step.text:
        blocks = [({"type": "text", "text": ""}, {"type": "text_delta", "text": step.text})]
    else:
        blocks = [({"type": "tool_use", "id": f"toolu_scripted_{number}_{i}", "name": name, "input": {}},
                   {"type": "input_json_delta", "partial_json": json.dumps(value)})
                  for i, (name, value) in enumerate(step.calls, 1)]
    events = [{"type": "message_start", "message": {
        "id": f"msg_scripted_{number}", "type": "message", "role": "assistant", "model": model, "content": [],
        "stop_reason": None, "stop_sequence": None,
        "usage": {"input_tokens": step.input_tokens, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0,
                  "output_tokens": 1}}}]
    for i, (block, delta) in enumerate(blocks):
        events += [{"type": "content_block_start", "index": i, "content_block": block},
                   {"type": "content_block_delta", "index": i, "delta": delta},
                   {"type": "content_block_stop", "index": i}]
    events += [{"type": "message_delta",
                "delta": {"stop_reason": "end_turn" if step.text else "tool_use", "stop_sequence": None},
                "usage": {"output_tokens": step.output_tokens}},
               {"type": "message_stop"}]
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


class ScriptedModel(ThreadingHTTPServer):
    """Answers the n-th `POST /v1/messages` with the n-th step of `script`. A request past the script, without a text
    its step needs or of another path gets an error the engine does not retry, and `problems` names it."""

    daemon_threads = True

    def __init__(self, script: Sequence[Step], address: tuple[str, int]):
        super().__init__(address, Handler)
        self.script = script
        self.asked = 0
        self.refused: list[str] = []
        self.lock = threading.Lock()
        self.closing = threading.Event()
        self.base_url = "http://%s:%d" % self.server_address[:2]
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def server_bind(self):
        # HTTPServer's own looks up the address's name, which can wait for a resolver.
        socketserver.TCPServer.server_bind(self)

    def next_step(self, messages: list[dict]) -> tuple[int, Step | None]:
        """The number of this request from 1 and its step, None when it gets none."""
        with self.lock:
            self.asked += 1
            if self.asked > len(self.script):
                self.refused.append(
                    f"model request {self.asked} is past the end of the script of {len(self.script)} steps")
                return self.asked, None
            step = self.script[self.asked - 1]
            results = tool_results(messages)
            missing = [text for text in step.needs if text not in results]
            missing += [value.pattern for _, given in step.calls for value in given.values()
                        if isinstance(value, Found) and not re.search(value.pattern, results)]
            if missing:
                self.refused.append(f"step {self.asked} of the script needs {missing} in the tool results, "
                                    f"which are {results[:RESULTS_SHOWN]!r}")
                return self.asked, None
            return self.asked, replace(step, calls=tuple((tool, filled(given, results)) for tool, given in step.calls))

    def refuse(self, what: str) -> None:
        with self.lock:
            self.refused.append(f"the scripted model does not serve {what}")

    def problems(self) -> list[str]:
        """How the requests so far differ from the script."""
        with self.lock:
            unused = [f"step {n} of the script ({step}) was not used"
                      for n, step in enumerate(self.script, 1) if n > self.asked]
            return self.refused + unused

    def close(self) -> None:
        self.closing.set()
        self.shutdown()
        self.server_close()


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        raw = self.rfile.read(int(self.headers["content-length"]))
        if self.path != "/v1/messages":
            self.server.refuse(f"POST {self.path}")
            return self.fail(404, "not_found_error")
        body = json.loads(raw)
        number, step = self.server.next_step(body["messages"])
        if step is None:
            return self.fail(400, "invalid_request_error")
        self.server.closing.wait(step.delay_s)
        self.reply(200, "text/event-stream", stream(step, number, body["model"]))

    def do_GET(self):
        self.server.refuse(f"GET {self.path}")
        self.fail(404, "not_found_error")

    def fail(self, status: int, kind: str) -> None:
        error = {"type": "error", "error": {"type": kind, "message": "not in the script"}}
        self.reply(status, "application/json", json.dumps(error).encode())

    def reply(self, status: int, kind: str, body: bytes) -> None:
        try:
            self.send_response(status)
            self.send_header("content-type", kind)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except ConnectionError:  # an interrupted turn no longer waits for its answer
            self.close_connection = True

    def log_message(self, *_):
        pass


def for_gateway(script: Sequence[Step]) -> ScriptedModel:
    """A scripted model on a free loopback address at the one port qb's gateway may connect to."""
    for _ in range(ADDRESS_TRIES):
        host = "127.%d.%d.%d" % (random.randint(1, 254), random.randint(0, 254), random.randint(1, 254))
        try:
            return ScriptedModel(script, (host, GATEWAY_PORT))
        except PermissionError as e:
            raise PermissionError(e.errno, f"cannot listen on port {GATEWAY_PORT}, the only one the sandbox of qb's "
                                  "gateway connects to: run `sysctl -w net.ipv4.ip_unprivileged_port_start=443` "
                                  "as root") from e
        except OSError as e:
            if e.errno != errno.EADDRINUSE:
                raise
    raise OSError(errno.EADDRINUSE, f"port {GATEWAY_PORT} is taken on {ADDRESS_TRIES} loopback addresses")
