"""evals/c4g_proxy.py record and replay against a stub C4G gateway on a Unix socket: no paseka,
no network, no model."""

import http.client
import json
import os
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PROXY = REPO / "evals" / "c4g_proxy.py"

ROUTE = {"type": "route", "route": {"vendor": "vendor-a", "model": "model-small", "login_label": "login-1",
                                    "lease": "l-1"}}
USAGE = {"type": "usage", "usage": {"input": 12, "output": 4, "cache_read": 0, "cache_write": 0}}
STOP = {"type": "stop", "reason": "end"}
OVERLOADED = {"class": "overloaded", "retryable": True, "retry_after": 5, "message": "turn cap reached"}


def short_dir() -> Path:
    """A directory whose socket paths stay under the 107 bytes of sun_path."""
    return Path(tempfile.mkdtemp(prefix="c4g-", dir=os.environ.get("XDG_RUNTIME_DIR") or "/tmp"))


def turn(text: str, run: str = "1765650000-41", call: int = 1, system: str = "You extract facts.") -> dict:
    return {"route": "small", "system": system, "max_tokens": 4096, "session_key": f"night-{run}",
            "request_id": f"night-{run}-{call}",
            "messages": [{"role": "user", "content": [{"type": "text", "text": text}]}]}


def events_for(text: str) -> list:
    return [ROUTE, {"type": "text_delta", "text": "{\"summary\":"}, {"type": "text_delta", "text": f"\"{text}\"}}"},
            USAGE, STOP]


class StubGateway(socketserver.ThreadingUnixStreamServer):
    """A C4G gateway: answers each turn by `answer(body)` as (status, events or Error), one chunk
    per event; `gate`, when set, holds the stream after its first event until it is set."""

    daemon_threads = True

    def __init__(self, path: str, answer):
        self.answer, self.seen, self.raw_bodies = answer, [], []
        self.gate: threading.Event | None = None
        self.barrier: threading.Barrier | None = None
        super().__init__(path, StubHandler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def close(self):
        self.shutdown()
        self.server_close()


class StubHandler(socketserver.StreamRequestHandler):
    def handle(self):
        head = b""
        while not head.endswith(b"\r\n\r\n"):
            head += self.rfile.readline()
        length = next(int(h.split(b":")[1]) for h in head.split(b"\r\n") if h.lower().startswith(b"content-length"))
        body = json.loads(self.rfile.read(length))
        self.server.seen.append(body)
        if self.server.barrier:
            self.server.barrier.wait(timeout=3)
        status, payload = self.server.answer(body)
        if status != 200:
            data = json.dumps(payload).encode()
            self.wfile.write(b"HTTP/1.1 %d Too Many Requests\r\nContent-Type: application/json\r\n"
                             b"Content-Length: %d\r\nConnection: close\r\n\r\n%s" % (status, len(data), data))
            return
        self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/x-ndjson\r\n"
                         b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n")
        raw = b""
        for i, event in enumerate(payload):
            line = json.dumps(event).encode() + b"\n"
            chunk = b"%x\r\n%s\r\n" % (len(line), line)
            raw += chunk
            self.wfile.write(chunk)
            if i == 0 and self.server.gate:
                self.server.gate.wait(timeout=3)
        self.wfile.write(b"0\r\n\r\n")
        self.server.raw_bodies.append(raw + b"0\r\n\r\n")


def answer_by_text(body: dict):
    text = body["messages"][0]["content"][0]["text"]
    if text == "refuse me":
        return 429, OVERLOADED
    return 200, events_for(text)


class UnixHTTP(http.client.HTTPConnection):
    def __init__(self, path: str):
        super().__init__("localhost", timeout=5)
        self.unix = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.unix)


def post_turn(sock: str, body: dict) -> tuple[int, object]:
    """The status and the events of a 200 stream, else the Error body."""
    c = UnixHTTP(sock)
    c.request("POST", "/v1/model/turn", json.dumps(body), {"content-type": "application/json"})
    r = c.getresponse()
    data = r.read()
    c.close()
    if r.status == 200:
        return 200, [json.loads(line) for line in data.splitlines() if line]
    return r.status, json.loads(data)


class Running:
    """A proxy process in `mode`; `stop()` sends SIGTERM and gives its exit code and stderr."""

    def __init__(self, mode: str, listen: Path, cassette: Path, *extra: str):
        self.listen = listen
        self.p = subprocess.Popen([sys.executable, "-I", str(PROXY), mode, "--listen", str(listen),
                                   "--cassette", str(cassette), *extra],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        deadline = time.monotonic() + 3
        while not listen.exists():
            if self.p.poll() is not None or time.monotonic() > deadline:
                raise AssertionError(f"proxy did not start: {self.p.communicate()[1]}")
            time.sleep(0.01)

    def stop(self) -> tuple[int, str]:
        self.p.send_signal(signal.SIGTERM)
        _, err = self.p.communicate(timeout=5)
        return self.p.returncode, err


class RecordReplay(unittest.TestCase):
    """One recording of four requests (a turn, one prompt asked twice with two answers, a pre-turn
    Error) and replays of it."""

    @classmethod
    def setUpClass(cls):
        cls.dir = short_dir()
        cls.answers = {"twice": iter([events_for("first"), events_for("second")])}

        def answer(body):
            text = body["messages"][0]["content"][0]["text"]
            return (200, next(cls.answers[text])) if text in cls.answers else answer_by_text(body)

        cls.stub = StubGateway(str(cls.dir / "gw.sock"), answer)
        cls.cassette = cls.dir / "cassette.jsonl"
        proxy = Running("record", cls.dir / "rec.sock", cls.cassette, "--upstream", str(cls.dir / "gw.sock"))
        sock = str(proxy.listen)
        cls.recorded = {
            "turn": post_turn(sock, turn("Ada moved to Sample Road.", call=1)),
            "twice-1": post_turn(sock, turn("twice", call=2)),
            "twice-2": post_turn(sock, turn("twice", call=3)),
            "refused": post_turn(sock, turn("refuse me", call=4)),
        }
        cls.record_exit, _ = proxy.stop()
        cls.upstream_requests = len(cls.stub.seen)

    @classmethod
    def tearDownClass(cls):
        cls.stub.close()
        shutil.rmtree(cls.dir)

    def replay(self, name: str) -> Running:
        return Running("replay", self.dir / f"{name}.sock", self.cassette, "--misses", str(self.dir / f"{name}.misses"))

    def tearDown(self):
        self.assertEqual(len(self.stub.seen), self.upstream_requests, "replay sent a request upstream")

    def test_record_passes_the_gateway_answers_through_and_writes_one_line_per_request(self):
        self.assertEqual(self.record_exit, 0)
        self.assertEqual(self.recorded["turn"], (200, events_for("Ada moved to Sample Road.")))
        self.assertEqual(self.recorded["refused"], (429, OVERLOADED))
        lines = [json.loads(x) for x in self.cassette.read_text().splitlines()]
        self.assertEqual(len(lines), 4)
        first = lines[0]
        self.assertEqual(first["answer"], {"status": 200, "events": events_for("Ada moved to Sample Road.")})
        self.assertEqual(first["request"]["method"], "POST")
        self.assertEqual(first["request"]["path"], "/v1/model/turn")
        self.assertNotIn("request_id", first["request"]["body"])
        self.assertNotIn("session_key", first["request"]["body"])
        self.assertNotEqual(lines[0]["key"], lines[1]["key"])
        self.assertEqual(lines[1]["key"], lines[2]["key"])

    def test_replay_serves_the_recorded_stream_to_a_request_differing_in_normalized_fields(self):
        proxy = self.replay("same")
        got = post_turn(str(proxy.listen), turn("Ada moved to Sample Road.", run="1765999999-7", call=9))
        code, err = proxy.stop()
        self.assertEqual(got, self.recorded["turn"])
        self.assertEqual((code, err), (0, ""))

    def test_a_pre_turn_error_is_replayed(self):
        proxy = self.replay("refused")
        got = post_turn(str(proxy.listen), turn("refuse me", run="2-2", call=1))
        proxy.stop()
        self.assertEqual(got, (429, OVERLOADED))

    def test_one_key_is_served_in_recorded_order_and_a_further_ask_is_a_miss(self):
        proxy = self.replay("twice")
        sock = str(proxy.listen)
        got = [post_turn(sock, turn("twice", run="3-3", call=n)) for n in (1, 2, 3)]
        code, err = proxy.stop()
        self.assertEqual(got[:2], [self.recorded["twice-1"], self.recorded["twice-2"]])
        self.assertEqual(got[2][0], 503)
        self.assertEqual(got[2][1]["class"], "unavailable")
        self.assertIn("asked more often than the 2 recorded", got[2][1]["message"])
        self.assertEqual(code, 3)
        miss = json.loads((self.dir / "twice.misses").read_text())
        self.assertEqual((miss["recorded"], miss["key"], miss["diff"]), (2, miss["nearest"], ""))

    def test_a_changed_prompt_is_a_miss_with_the_diff_of_the_nearest_request(self):
        proxy = self.replay("changed")
        status, error = post_turn(str(proxy.listen), turn("Ada moved to Example Lane.", run="4-4"))
        code, err = proxy.stop()
        self.assertEqual(status, 503)
        self.assertEqual((error["class"], error["retryable"]), ("unavailable", False))
        miss = json.loads((self.dir / "changed.misses").read_text())
        recorded = json.loads(self.cassette.read_text().splitlines()[0])
        self.assertEqual(miss["nearest"], recorded["key"])
        self.assertEqual(miss["recorded"], 0)
        self.assertIn("-body.messages[0].content[0].text | Ada moved to Sample Road.", miss["diff"])
        self.assertIn("+body.messages[0].content[0].text | Ada moved to Example Lane.", miss["diff"])
        self.assertIn("+body.messages[0].content[0].text | Ada moved to Example Lane.", err)

    def test_replay_exits_non_zero_after_a_miss(self):
        proxy = self.replay("exit")
        post_turn(str(proxy.listen), turn("never recorded"))
        code, err = proxy.stop()
        self.assertEqual(code, 3)
        self.assertIn("1 request(s) missed", err)


    def test_a_replay_counts_each_request_it_refuses_and_each_miss_once(self):
        proxy = self.replay("refusals")
        sock = str(proxy.listen)
        heads = {404: b"GET /v1/health HTTP/1.1\r\n\r\n",
                 411: b"POST /v1/model/turn HTTP/1.1\r\n\r\n",
                 400: b"POST /v1/model/turn HTTP/1.1\r\nContent-Length: x\r\n\r\n"}
        for status, head in heads.items():
            self.assertTrue(raw_turn(sock, head).startswith(b"HTTP/1.1 %d " % status))
        self.assertEqual(post_turn(sock, turn("never recorded"))[0], 503)
        code, err = proxy.stop()
        self.assertEqual(code, 3)
        self.assertIn("4 request(s) missed", err)
        lines = [json.loads(x) for x in (self.dir / "refusals.misses").read_text().splitlines()]
        self.assertEqual([x["key"] is None for x in lines], [True, True, True, False])
        self.assertIn("Content-Length is required", lines[1]["reason"])

    def test_a_client_that_closes_inside_its_head_is_one_line_and_not_a_failure(self):
        proxy = self.replay("closed")
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(str(proxy.listen))
        s.sendall(b"POST /v1/model/turn HTTP/1.1\r\nHost: loc")
        s.close()
        # served after it, by one accept loop: its handler has started by then, and stop() joins it
        got = post_turn(str(proxy.listen), turn("refuse me"))
        code, err = proxy.stop()
        self.assertEqual(got, (429, OVERLOADED))
        self.assertEqual(code, 0)
        self.assertEqual(err, "c4g_proxy: a client left before its request: the connection closed inside the head\n")


class Streaming(unittest.TestCase):
    def setUp(self):
        self.dir = short_dir()
        self.stub = StubGateway(str(self.dir / "gw.sock"), answer_by_text)
        self.proxy = Running("record", self.dir / "rec.sock", self.dir / "c.jsonl",
                             "--upstream", str(self.dir / "gw.sock"))

    def tearDown(self):
        if self.proxy.p.poll() is None:
            self.proxy.p.kill()
            self.proxy.p.wait()
        self.stub.close()
        shutil.rmtree(self.dir)

    def test_record_streams_each_event_through_unchanged_as_it_arrives(self):
        self.stub.gate = threading.Event()
        body = json.dumps(turn("streamed")).encode()
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(3)
        s.connect(str(self.proxy.listen))
        s.sendall(b"POST /v1/model/turn HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\n"
                  b"Content-Length: %d\r\nConnection: close\r\n\r\n%s" % (len(body), body))
        got = b""
        while b'"route"' not in got:
            got += s.recv(65536)
        # the stub holds the rest of its stream until the client saw the first event
        self.stub.gate.set()
        while chunk := s.recv(65536):
            got += chunk
        s.close()
        head, _, rest = got.partition(b"\r\n\r\n")
        self.assertIn(b"Transfer-Encoding: chunked", head)
        self.assertEqual(rest, self.stub.raw_bodies[0])
        self.assertEqual(self.proxy.stop()[0], 0)

    def test_concurrent_turns_are_recorded_and_replayed(self):
        self.stub.barrier = threading.Barrier(3)
        texts = ["one", "two", "three"]
        results = {}

        def ask(text, sock):
            results[text] = post_turn(sock, turn(text))

        def all_at_once(sock):
            threads = [threading.Thread(target=ask, args=(t, sock)) for t in texts]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            return dict(results)

        # the stub answers none until all three wait at its barrier
        recorded = all_at_once(str(self.proxy.listen))
        self.assertEqual(self.proxy.stop()[0], 0)
        self.assertEqual(recorded, {t: (200, events_for(t)) for t in texts})
        replay = Running("replay", self.dir / "rep.sock", self.dir / "c.jsonl")
        results.clear()
        self.stub.barrier = None
        replayed = all_at_once(str(replay.listen))
        self.assertEqual(replay.stop()[0], 0)
        self.assertEqual(replayed, recorded)
        self.assertEqual(len(self.stub.seen), 3)


def raw_turn(sock: str, head: bytes, body: bytes = b"") -> bytes:
    """Everything the proxy sends back to one request until it closes the connection."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(3)
    s.connect(sock)
    s.sendall(head + body)
    got = b""
    while chunk := s.recv(65536):
        got += chunk
    s.close()
    return got


class BigHeadGateway(socketserver.ThreadingUnixStreamServer):
    """A gateway whose answer head runs over 8 KiB."""

    daemon_threads = True

    def __init__(self, path: str):
        super().__init__(path, BigHeadHandler)
        threading.Thread(target=self.serve_forever, daemon=True).start()


class BigHeadHandler(socketserver.StreamRequestHandler):
    def handle(self):
        self.rfile.readline()
        self.wfile.write(b"HTTP/1.1 200 OK\r\nX-Pad: " + b"a" * 9000 + b"\r\n\r\n")


class RecordFailures(unittest.TestCase):
    """Every request record mode does not write to the cassette is counted, listed and exits 3."""

    def setUp(self):
        self.dir = short_dir()
        self.cassette = self.dir / "c.jsonl"
        self.unrecorded = self.dir / "unrecorded.jsonl"
        self.stub = StubGateway(str(self.dir / "gw.sock"), answer_by_text)

    def tearDown(self):
        if self.stub.gate:
            self.stub.gate.set()
        self.stub.close()
        shutil.rmtree(self.dir)

    def record(self, upstream: str, *extra: str) -> Running:
        return Running("record", self.dir / "rec.sock", self.cassette, "--upstream", upstream,
                       "--unrecorded", str(self.unrecorded), *extra)

    def lines(self, path: Path) -> list:
        return [json.loads(x) for x in path.read_text().splitlines()]

    def test_an_upstream_silent_past_the_idle_timeout_cuts_the_stream_and_exits_3(self):
        self.stub.gate = threading.Event()
        proxy = self.record(str(self.dir / "gw.sock"), "--upstream-idle-s", "0.3")
        body = json.dumps(turn("stalled")).encode()
        got = raw_turn(str(proxy.listen), b"POST /v1/model/turn HTTP/1.1\r\nHost: localhost\r\n"
                       b"Content-Length: %d\r\n\r\n" % len(body), body)
        code, err = proxy.stop()
        self.assertIn(b'"route"', got)
        self.assertFalse(got.endswith(b"0\r\n\r\n"))
        self.assertEqual(code, 3)
        self.assertEqual(self.cassette.read_text(), "")
        [line] = self.lines(self.unrecorded)
        self.assertIn("timed out", line["reason"])
        self.assertIn(f"{line['key']} not recorded", err)

    def test_an_upstream_head_over_8_kib_answers_503_and_exits_3(self):
        BigHeadGateway(str(self.dir / "big.sock"))
        proxy = self.record(str(self.dir / "big.sock"))
        status, error = post_turn(str(proxy.listen), turn("big head"))
        code, err = proxy.stop()
        self.assertEqual((status, error["class"]), (503, "unavailable"))
        self.assertIn("head over 8 KiB", error["message"])
        self.assertEqual(code, 3)
        [line] = self.lines(self.unrecorded)
        self.assertIn(f"{line['key']} not recorded", err)

    def test_a_malformed_content_length_answers_400_and_exits_3(self):
        proxy = self.record(str(self.dir / "gw.sock"))
        got = raw_turn(str(proxy.listen), b"POST /v1/model/turn HTTP/1.1\r\nHost: localhost\r\n"
                       b"Content-Length: 12abc\r\n\r\n", b"{}")
        code, err = proxy.stop()
        head, _, body = got.partition(b"\r\n\r\n")
        self.assertTrue(head.startswith(b"HTTP/1.1 400 "))
        self.assertEqual(json.loads(body)["class"], "bad_request")
        self.assertEqual(code, 3)
        self.assertEqual(self.lines(self.unrecorded)[0]["key"], None)
        self.assertIn("Content-Length is not a byte count", err)
        self.assertEqual(self.stub.seen, [])

    def test_a_second_record_appends_to_the_cassette_and_replay_serves_both_in_order(self):
        for text in ("night one", "night two"):
            proxy = self.record(str(self.dir / "gw.sock"))
            post_turn(str(proxy.listen), turn(text))
            self.assertEqual(proxy.stop()[0], 0)
        replay = Running("replay", self.dir / "rep.sock", self.cassette)
        got = [post_turn(str(replay.listen), turn(t, run="9-9")) for t in ("night one", "night two")]
        self.assertEqual(replay.stop(), (0, ""))
        self.assertEqual(got, [(200, events_for("night one")), (200, events_for("night two"))])

    def test_a_resumed_record_serves_the_earlier_answers_by_key_and_asks_the_gateway_the_rest(self):
        earlier = self.dir / "earlier.jsonl"
        proxy = self.record(str(self.dir / "gw.sock"))
        for text in ("kept", "kept", "refuse me"):
            post_turn(str(proxy.listen), turn(text))
        self.assertEqual(proxy.stop()[0], 0)
        self.cassette.rename(earlier)
        self.stub.answer = lambda body: (200, events_for("live " + body["messages"][0]["content"][0]["text"]))
        proxy = self.record(str(self.dir / "gw.sock"), "--resume", str(earlier))
        got = [post_turn(str(proxy.listen), turn(t, run="9-9")) for t in ("kept", "new", "kept", "kept", "refuse me")]
        self.assertEqual(proxy.stop()[0], 0)
        self.assertEqual(got, [(200, events_for("kept")), (200, events_for("live new")), (200, events_for("kept")),
                               (200, events_for("live kept")), (200, events_for("live refuse me"))])
        self.assertEqual([x["messages"][0]["content"][0]["text"] for x in self.stub.seen[3:]],
                         ["new", "kept", "refuse me"])
        self.assertEqual([x["answer"]["events"] for x in self.lines(self.cassette)], [e for _, e in got])

    def test_a_cassette_line_cut_by_a_crash_is_named_by_every_mode_that_reads_it(self):
        whole = {"key": "k", "request": {}, "answer": {}}
        torn = json.dumps(dict(whole, request={"text": "Переезд"}), ensure_ascii=False).encode()
        proxy = self.record(str(self.dir / "gw.sock"))
        post_turn(str(proxy.listen), turn("kept"))
        self.assertEqual(proxy.stop()[0], 0)
        good = self.cassette.read_bytes()
        cut = self.dir / "cut.jsonl"
        for tail in (torn[:12], torn[:torn.index("П".encode()) + 1]):  # the second inside a character
            cut.write_bytes(good + tail)
            for args in (["record", "--cassette", str(cut), "--upstream", "gw"],
                         ["record", "--cassette", str(self.dir / "new.jsonl"), "--upstream", "gw", "--resume", str(cut)],
                         ["replay", "--cassette", str(cut)]):
                with self.subTest(args=args[0], tail=tail):
                    p = subprocess.run([sys.executable, "-I", str(PROXY), *args, "--listen", str(self.dir / "cut.sock")],
                                       capture_output=True, text=True, timeout=10)
                    self.assertEqual(p.returncode, 1)
                    self.assertTrue(p.stderr.startswith(f"{cut}:2: not a JSON line"), p.stderr)
            self.assertEqual(cut.read_bytes(), good + tail)

    def test_a_system_prompt_of_the_night_is_replaced_and_any_other_is_kept(self):
        opening = "You sort a personal archive into a garden of facts. "
        prompt = self.dir / "prompt.txt"
        prompt.write_text(opening + "New rules.")
        proxy = self.record(str(self.dir / "gw.sock"), "--system", str(prompt))
        for system in (opening + "Old rules.", "You judge facts."):
            post_turn(str(proxy.listen), dict(turn("kept"), system=system))
        self.assertEqual(proxy.stop()[0], 0)
        self.assertEqual([x["system"] for x in self.stub.seen], [opening + "New rules.", "You judge facts."])
        self.assertEqual([x["request"]["body"]["system"] for x in self.lines(self.cassette)],
                         [opening + "New rules.", "You judge facts."])


if __name__ == "__main__":
    unittest.main()
