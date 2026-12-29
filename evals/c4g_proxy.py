#!/usr/bin/env python3
"""C4G recording proxy of an eval stack (paseka ADR-0125 section 7.1), on the socket `paseka.toml`
names as `qb.socket`; it serves `POST /v1/model/turn` only, the one C4G request of the night.

  c4g_proxy.py record --listen SOCK --upstream SOCK --cassette FILE [--unrecorded FILE]
                      [--upstream-idle-s S] [--resume FILE] [--system FILE]
  c4g_proxy.py replay --listen SOCK --cassette FILE [--misses FILE]

`record` forwards each turn to the gateway at `--upstream`, passes its answer through to the
client byte for byte as it arrives, and appends one JSON line per complete answer to the
cassette, a new or an existing one: `{"key", "request", "answer"}`, the answer
`{"status": 200, "events": [...]}` or `{"status": <non-200>, "error": <C4G Error>}`. Every
request it does not record (one it refuses, a gateway that cannot be reached, is silent for
`--upstream-idle-s` or breaks HTTP, a stream cut before its `stop` or `error` event) is a line
`{"key", "reason"}` in `--unrecorded` (default `<cassette>.unrecorded.jsonl`) and on stderr.
With `--resume`, a request whose key an earlier cassette answered with a 200 is served that answer,
each answer of a key once in cassette order, and appended to the cassette with no gateway call.
With `--system`, a turn whose system prompt opens with the first 40 characters of FILE
is forwarded, and recorded, with FILE as its system prompt: a prompt the engine does not have yet.
`replay` opens no socket but `--listen`:
it serves the answers of a key in cassette order, and a key it does not hold, or asked more often
than recorded, is a miss: a 503 `unavailable` C4G `Error`, which the night takes as a failed turn,
and a line with the unified diff against the nearest recorded request in `--misses` (default
`<cassette>.misses.jsonl`) and on stderr. A request it refuses before the lookup has no key and is a
line `{"key": null, "reason"}` there. SIGTERM or SIGINT stops the proxy; it exits 3 when any request
was missed, refused or left unrecorded, so the caller knows a model-stage is needed. A client that
closes before its request head ended asked nothing: one line on stderr, not counted.

`request` is `{"method", "path", "body"}` with the turn body's fields that differ between two
nights over one input removed, and the key is the sha256 of its canonical JSON. In paseka
v0.1.1-nightly.20261213 these are, and are exactly:
- `request_id`: `night-<run>-<call>`, crates/engine/src/night/extract.rs:492;
- `session_key`: `night-<run>`, crates/engine/src/night/extract.rs:490;
where `<run>` is the night's start time and process id (crates/engine/src/main.rs:503-511). The
other fields are the route and `max_tokens` of the config (extract.rs:483-489), the system
prompts are fixed texts (extract.rs `SEED_SYSTEM`, `HISTORY_SYSTEM`, night/judge.txt,
night/merge_judge.txt) and the user message renders archive items and garden facts, whose ids
are row numbers and entity slugs (crates/garden/src/edge.rs:1528, 1260).
"""
import argparse
import difflib
import hashlib
import json
import os
import signal
import socket
import socketserver
import sys
import threading

TURN = ("POST", "/v1/model/turn")
NORMALIZED = ("request_id", "session_key")
EXIT_INCOMPLETE = 3
MAX_HEAD = 8 * 1024
MAX_SUN_PATH = 107
UPSTREAM_IDLE_S = 900
SAME_PROMPT = 40  # characters: two versions of one prompt of the night open alike
REASONS = {400: "Bad Request", 404: "Not Found", 411: "Length Required", 503: "Service Unavailable"}


class Refused(Exception):
    """A request the proxy answers itself with a C4G `Error`."""

    def __init__(self, status: int, cls: str, message: str):
        super().__init__(message)
        self.status, self.cls, self.message = status, cls, message


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def normalize(method: str, path: str, body: bytes) -> dict:
    try:
        turn = json.loads(body)
    except ValueError:
        raise Refused(400, "bad_request", "c4g_proxy: the body is not JSON") from None
    if not isinstance(turn, dict):
        raise Refused(400, "bad_request", "c4g_proxy: the body is not a JSON object")
    return {"method": method, "path": path, "body": {k: v for k, v in turn.items() if k not in NORMALIZED}}


def key_of(request: dict) -> str:
    return hashlib.sha256(canonical(request)).hexdigest()


def with_system(body: bytes, system: str | None) -> bytes:
    """`body` with `system` in place of a system prompt that opens as it does, else `body`."""
    if system is None:
        return body
    try:
        turn = json.loads(body)
    except ValueError:
        return body
    if not isinstance(turn, dict) or not str(turn.get("system", "")).startswith(system[:SAME_PROMPT]):
        return body
    return json.dumps(dict(turn, system=system), ensure_ascii=False).encode()


def view(obj, path: str = "") -> list[str]:
    """`obj` as one line per scalar and per line of each text, for a readable diff."""
    if isinstance(obj, dict):
        return [line for k in sorted(obj) for line in view(obj[k], f"{path}.{k}" if path else k)]
    if isinstance(obj, list):
        return [line for i, v in enumerate(obj) for line in view(v, f"{path}[{i}]")]
    if isinstance(obj, str):
        return [f"{path} | {line}" for line in obj.split("\n")]
    return [f"{path} = {json.dumps(obj)}"]


def dechunk(raw: bytes) -> tuple[bytes, bool]:
    """The data of a chunked body and whether its last chunk arrived."""
    data, pos = bytearray(), 0
    while True:
        end = raw.find(b"\r\n", pos)
        if end < 0:
            return bytes(data), False
        size = int(raw[pos:end].split(b";")[0], 16)
        if size == 0:
            return bytes(data), True
        if len(raw) < end + 2 + size + 2:
            return bytes(data), False
        data += raw[end + 2:end + 2 + size]
        pos = end + 2 + size + 2


def complete_events(raw: bytes) -> list | None:
    """The events of a chunked NDJSON turn stream, `None` when it is malformed or ended before
    its terminal event."""
    try:
        data, ended = dechunk(raw)
        events = [json.loads(line) for line in data.split(b"\n") if line.strip()]
    except ValueError:
        return None
    if not ended or not events or events[-1].get("type") not in ("stop", "error"):
        return None
    return events


def read_head(rfile) -> tuple[bytes, list[str]]:
    """The raw head up to its empty line and its lines."""
    head = bytearray()
    while not head.endswith(b"\r\n\r\n"):
        line = rfile.readline(MAX_HEAD + 1)
        if not line:
            raise ConnectionError("the connection closed inside the head")
        head += line
        if len(head) > MAX_HEAD:
            raise Refused(400, "bad_request", "c4g_proxy: head over 8 KiB")
    return bytes(head), head.decode("latin-1").split("\r\n")[:-2]


def headers_of(lines: list[str]) -> dict:
    return {k.strip().lower(): v.strip() for k, _, v in (h.partition(":") for h in lines[1:])}


def read_cassette(path: str, key=key_of) -> list[dict]:
    """The entries of a cassette; exits when a line is not JSON (a crash cut it) or an entry's key is not
    `key` of its request."""
    entries = []
    with open(path, "rb") as f:  # a cut inside a character fails on its own line, not in the reader
        for n, line in enumerate(f, 1):
            try:
                entry = json.loads(line)
            except ValueError as e:
                raise SystemExit(f"{path}:{n}: not a JSON line, cut by a crash? Remove it to go on: {e}") from None
            if key(entry["request"]) != entry["key"]:
                raise SystemExit(f"{path}:{n}: the key does not match its request")
            entries.append(entry)
    return entries


def turns_of(path: str) -> list[dict]:
    """Per recorded turn of a cassette: its model, tokens and system prompt."""
    out = []
    for t in read_cassette(path):
        turn = {"model": None, "in": 0, "out": 0, "system": t["request"]["body"].get("system")}
        for e in t["answer"].get("events") or []:
            if e["type"] == "route":
                turn["model"] = e["route"]["model"]
            elif e["type"] == "usage":
                u = e["usage"]
                turn["in"] = u["input"] + (u.get("cache_read") or 0) + (u.get("cache_write") or 0)
                turn["out"] = u["output"]
        out.append(turn)
    return out


def status_of(status_line: str) -> int:
    version, _, rest = status_line.partition(" ")
    code = rest[:3]
    if not (version.startswith("HTTP/") and code.isascii() and code.isdigit()):
        raise Refused(503, "unavailable", f"c4g_proxy: no HTTP status line: {status_line[:80]!r}")
    return int(code)


class Proxy(socketserver.ThreadingUnixStreamServer):
    def __init__(self, listen: str, cassette: str, upstream: str | None, failed: str, idle_s: float | None,
                 resume: str | None, system: str | None = None):
        """`failed` takes one JSON line per missed (replay) or unrecorded (record) request; a record
        serves the 200 answers of `resume` by key."""
        self.upstream, self.idle_s, self.system = upstream, idle_s, system
        self.lock = threading.Lock()
        self.failures = 0
        self.recorded: dict[str, list] = {}
        self.requests: dict[str, dict] = {}
        self.served: dict[str, int] = {}
        if upstream is None:
            for entry in read_cassette(cassette):
                self.recorded.setdefault(entry["key"], []).append(entry["answer"])
                self.requests[entry["key"]] = entry["request"]
            self.out = None
        else:
            if os.path.exists(cassette):
                read_cassette(cassette)
            for entry in read_cassette(resume) if resume else []:
                if entry["answer"]["status"] == 200:
                    self.recorded.setdefault(entry["key"], []).append(entry["answer"])
            self.out = open(cassette, "a")
        self.failed = open(failed, "w")
        super().__init__(listen, Handler)
        os.chmod(listen, 0o600)

    def close_files(self) -> None:
        if self.out:
            self.out.close()
        self.failed.close()

    def write(self, f, obj: dict) -> None:
        with self.lock:
            f.write(json.dumps(obj, ensure_ascii=False) + "\n")
            f.flush()

    def unrecorded(self, key: str | None, reason: str) -> None:
        self.write(self.failed, {"key": key, "reason": reason})
        self.fail(f"{reason}; {key or 'a request without a key'} not recorded")

    def refused(self, reason: str) -> None:
        """A replayed request refused before its lookup, so no miss counted it."""
        self.write(self.failed, {"key": None, "reason": reason})
        self.fail(f"c4g_proxy replay: refused a request without a key: {reason}")

    def fail(self, message: str) -> None:
        with self.lock:
            self.failures += 1
        print(message, file=sys.stderr, flush=True)

    def answer(self, key: str) -> dict | None:
        with self.lock:
            n = self.served.get(key, 0)
            self.served[key] = n + 1
            answers = self.recorded.get(key, [])
            return answers[n] if n < len(answers) else None

    def miss(self, key: str, request: dict) -> str:
        asked = view(request)
        nearest = max(self.requests, default=None, key=lambda k: difflib.SequenceMatcher(
            None, view(self.requests[k]), asked, autojunk=False).ratio())
        recorded = len(self.recorded.get(key, []))
        diff = "\n".join(difflib.unified_diff(
            view(self.requests[nearest]) if nearest else [], asked,
            f"recorded {nearest}" if nearest else "recorded (empty cassette)", f"asked {key}", lineterm=""))
        why = (f"asked more often than the {recorded} recorded" if recorded
               else f"not recorded; nearest {nearest}")
        self.write(self.failed, {"key": key, "nearest": nearest, "recorded": recorded, "request": request, "diff": diff})
        self.fail(f"c4g_proxy replay: miss {key}: {why}\n{diff}")
        return f"c4g_proxy replay: miss {key}: {why}; no live call"


class Handler(socketserver.StreamRequestHandler):
    server: Proxy

    def handle(self) -> None:
        key = None
        try:
            try:
                _, lines = read_head(self.rfile)
            except ConnectionError as e:
                print(f"c4g_proxy: a client left before its request: {e}", file=sys.stderr, flush=True)
                return
            method, path, _ = (lines[0].split(" ") + ["", ""])[:3]
            headers = headers_of(lines)
            if (method, path) != TURN:
                raise Refused(404, "bad_request", "c4g_proxy serves POST /v1/model/turn only")
            if "transfer-encoding" in headers:
                raise Refused(400, "bad_request", "c4g_proxy: Transfer-Encoding is refused")
            if "content-length" not in headers:
                raise Refused(411, "bad_request", "c4g_proxy: Content-Length is required")
            length = headers["content-length"]
            if not (length.isascii() and length.isdigit()):
                raise Refused(400, "bad_request", f"c4g_proxy: Content-Length is not a byte count: {length[:40]!r}")
            body = with_system(self.rfile.read(int(length)), self.server.system)
            request = normalize(method, path, body)
            key = key_of(request)
            if self.server.upstream is None:
                self.replay(key, request)
            elif (resumed := self.server.answer(key)) is not None:
                self.stream(resumed)
                self.server.write(self.server.out, {"key": key, "request": request, "answer": resumed})
            else:
                self.record(key, request, method, path, body)
        except Refused as e:
            if self.server.upstream is not None:
                self.server.unrecorded(key, e.message)
            elif key is None:  # with a key it is a miss, counted already
                self.server.refused(e.message)
            self.error(e.status, {"class": e.cls, "retryable": False, "message": e.message})

    def error(self, status: int, error: dict) -> None:
        body = json.dumps(error).encode()
        self.wfile.write(f"HTTP/1.1 {status} {REASONS.get(status, 'Error')}\r\nContent-Type: application/json\r\n"
                         f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)

    def replay(self, key: str, request: dict) -> None:
        answer = self.server.answer(key)
        if answer is None:
            raise Refused(503, "unavailable", self.server.miss(key, request))
        if answer["status"] != 200:
            self.error(answer["status"], answer["error"])
            return
        self.stream(answer)

    def stream(self, answer: dict) -> None:
        """The events of a 200 `answer` as a chunked NDJSON turn stream."""
        self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/x-ndjson\r\n"
                         b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n")
        for event in answer["events"]:
            line = json.dumps(event, ensure_ascii=False).encode() + b"\n"
            self.wfile.write(b"%x\r\n%s\r\n" % (len(line), line))
        self.wfile.write(b"0\r\n\r\n")

    def record(self, key: str, request: dict, method: str, path: str, body: bytes) -> None:
        """Raises `Refused` while the client has no answer head; after it, a failure cuts the stream."""
        answered = False
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as up:
            up.settimeout(self.server.idle_s)
            try:
                up.connect(self.server.upstream)
                up.sendall(f"{method} {path} HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\n"
                           f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
                rfile = up.makefile("rb", buffering=0)
                head, lines = read_head(rfile)
                status = status_of(lines[0])
                client = self.send(head)
                answered = True
                raw = bytearray()
                while chunk := rfile.read(64 * 1024):
                    raw += chunk
                    client = client and self.send(chunk)
            except (OSError, Refused) as e:
                reason = f"c4g_proxy record: gateway {self.server.upstream}: {e.message if isinstance(e, Refused) else e}"
                if not answered:
                    raise Refused(503, "unavailable", reason) from None
                self.server.unrecorded(key, f"{reason}; the stream to the client is cut")
                return
        chunked = "chunked" in headers_of(lines).get("transfer-encoding", "").lower()
        answer = None
        if status == 200 and chunked:
            events = complete_events(bytes(raw))
            answer = events and {"status": 200, "events": events}
        elif status != 200 and not chunked:
            try:
                answer = {"status": status, "error": json.loads(raw)}
            except ValueError:
                pass
        if answer is None:
            self.server.unrecorded(key, f"c4g_proxy record: the {status} answer is cut or breaks C4G")
            return
        self.server.write(self.server.out, {"key": key, "request": request, "answer": answer})

    def send(self, data: bytes) -> bool:
        """Writes `data` to the client; `False` once it went away, so the answer is still recorded."""
        try:
            self.wfile.write(data)
            return True
        except OSError:
            return False


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="c4g_proxy.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="mode", required=True)
    rec = sub.add_parser("record")
    rec.add_argument("--listen", required=True)
    rec.add_argument("--upstream", required=True)
    rec.add_argument("--cassette", required=True)
    rec.add_argument("--unrecorded")
    rec.add_argument("--upstream-idle-s", type=float, default=UPSTREAM_IDLE_S)
    rec.add_argument("--resume", help="an earlier cassette whose 200 answers are served by key")
    rec.add_argument("--system", help="a file whose text replaces the system prompt that opens as it does")
    rep = sub.add_parser("replay")
    rep.add_argument("--listen", required=True)
    rep.add_argument("--cassette", required=True)
    rep.add_argument("--misses")
    a = ap.parse_args(argv)
    if len(os.fsencode(a.listen)) > MAX_SUN_PATH:
        ap.error(f"--listen is over {MAX_SUN_PATH} bytes: {a.listen}")
    if os.path.exists(a.listen):
        ap.error(f"--listen exists: {a.listen}")
    stem = os.path.splitext(a.cassette)[0]
    if a.mode == "record":
        system = None
        if a.system:
            with open(a.system, encoding="utf-8") as f:
                system = f.read()
        server = Proxy(a.listen, a.cassette, a.upstream, a.unrecorded or stem + ".unrecorded.jsonl", a.upstream_idle_s,
                       a.resume, system)
    else:
        server = Proxy(a.listen, a.cassette, None, a.misses or stem + ".misses.jsonl", None, None)
    stop = lambda *_: threading.Thread(target=server.shutdown).start()  # noqa: E731
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        server.close_files()
        os.unlink(a.listen)
    if server.failures:
        print(f"c4g_proxy {a.mode}: {server.failures} request(s) missed, refused or not recorded", file=sys.stderr)
        return EXIT_INCOMPLETE
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
