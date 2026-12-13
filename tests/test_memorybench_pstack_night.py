"""`pstack.py night` straight to the gateway, and with --record and --replay through
evals/c4g_proxy.py, against a fake `paseka-engine`, a fake garden health and a stub C4G gateway:
no paseka, no model."""

import contextlib
import io
import json
import os
import shutil
import socketserver
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent / "memorybench"))
sys.path.insert(0, str(TESTS))

import pstack  # noqa: E402
from test_c4g_proxy import ROUTE, StubGateway, answer_by_text, events_for, short_dir  # noqa: E402

TAG = "conv-1-run"

# One night: one turn per line of prompt.txt, whose request id and session key carry the run, on
# the config's qb socket; the socket it used goes to used-socket.txt, each answer's text to
# answers.txt.
ENGINE = '''#!{python}
import http.client, json, os, socket, sys, time, tomllib
cfg = sys.argv[sys.argv.index("--config") + 1]
sock = tomllib.load(open(cfg, "rb"))["qb"]["socket"]
d = os.path.dirname(cfg)
open(os.path.join(d, "used-socket.txt"), "a").write(sock + "\\n")
run = f"{{time.time_ns()}}-{{os.getpid()}}"
class C(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(sock)
ok = True
for call, text in enumerate(open(os.path.join(d, "prompt.txt")).read().splitlines(), 1):
    body = {{"route": "small", "system": "You extract facts.", "max_tokens": 64, "session_key": "night-" + run,
            "request_id": f"night-{{run}}-{{call}}",
            "messages": [{{"role": "user", "content": [{{"type": "text", "text": text}}]}}]}}
    c = C("localhost", timeout=5)
    c.request("POST", "/v1/model/turn", json.dumps(body), {{"content-type": "application/json"}})
    r = c.getresponse()
    events = [json.loads(x) for x in r.read().splitlines() if x] if r.status == 200 else []
    c.close()
    ok = ok and bool(events) and events[-1]["type"] == "stop"
    open(os.path.join(d, "answers.txt"), "a").write("".join(e.get("text", "") for e in events) + "\\n")
print("night: " + ("done" if ok else "failed") + "; waiting " + ("0" if ok else "1"), file=sys.stderr)
sys.exit(0 if ok else 1)
'''


class FakeGarden(socketserver.ThreadingUnixStreamServer):
    """Garden health on `path` by `health(runs)`, `runs` the engine runs started so far (lines of
    `used`); `probes` holds (runs, health) of every probe."""

    daemon_threads = True

    def __init__(self, path: str, used: Path, health):
        self.used, self.health, self.probes = used, health, []
        super().__init__(path, HealthHandler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def close(self):
        self.shutdown()
        self.server_close()


class HealthHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers["content-length"]))
        srv = self.server
        runs = len(srv.used.read_text().splitlines()) if srv.used.exists() else 0
        h = srv.health(runs)
        srv.probes.append((runs, h))
        data = json.dumps(h).encode()
        self.send_response(200)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def settled(vectors_missing: int = 0, waiting: int = 0) -> dict:
    return {"dense": "ready", "vectors_missing": vectors_missing, "reconcile": {"waiting": waiting}}


class PstackNight(unittest.TestCase):
    def setUp(self):
        self.dir = short_dir()
        self.saved = {k: getattr(pstack, k) for k in ("ROOT", "BIN", "RUN", "GATEWAY")}
        pstack.ROOT = str(self.dir / "root")
        pstack.BIN = str(self.dir / "bin")
        pstack.RUN = str(self.dir / "run")
        pstack.GATEWAY = str(self.dir / "gw.sock")
        os.makedirs(pstack.BIN)
        os.makedirs(pstack.rdir(TAG))
        self.c = Path(pstack.cdir(TAG))
        (self.c / "logs").mkdir(parents=True)
        (self.c / "paseka.toml").write_text(pstack.config(TAG, "user,assistant"))
        (self.c / "prompt.txt").write_text("Ada moved to Sample Road.")
        engine = Path(pstack.BIN) / "paseka-engine"
        engine.write_text(ENGINE.format(python=sys.executable))
        engine.chmod(0o755)
        self.calls = 0
        self.stub = StubGateway(pstack.GATEWAY, self.answer)
        self.cassette = self.c / "night" / "cassette.jsonl"
        self.cassette.parent.mkdir()
        self.garden = FakeGarden(os.path.join(pstack.rdir(TAG), "garden.sock"), self.c / "used-socket.txt",
                                 self.unsettled_once_per_run)

    def tearDown(self):
        self.garden.close()
        self.stub.close()
        for k, v in self.saved.items():
            setattr(pstack, k, v)
        shutil.rmtree(self.dir)

    def answer(self, body: dict):
        """The stub's answers, numbered by call, so a replay shows which recorded night it serves."""
        self.calls += 1
        text = body["messages"][0]["content"][0]["text"]
        if text == "cut once" and self.calls == 1:
            return 200, [ROUTE]
        status, events = answer_by_text(body)
        return status, events_for(f"{text} {self.calls}") if status == 200 else events

    def unsettled_once_per_run(self, runs: int) -> dict:
        """A fact without its vector and one waiting for its judge hint at the first probe after
        each engine run, a settled garden from the next probe on."""
        if any(r == runs for r, _ in self.garden.probes):
            return settled()
        return settled(vectors_missing=1, waiting=1)

    def assert_settled_before_runs(self, first: int, last: int):
        """Engine runs `first` to `last` each started only after an unsettled and then a settled health."""
        self.assertEqual([(r, h["vectors_missing"]) for r, h in self.garden.probes if r >= first],
                         [(r, m) for r in range(first, last + 1) for m in (1, 0)])

    def used(self) -> list[str]:
        return (self.c / "used-socket.txt").read_text().split()

    def assert_config_restored_and_proxy_gone(self):
        self.assertEqual((self.c / "paseka.toml").read_text(), pstack.config(TAG, "user,assistant"))
        self.assertFalse((self.c / "paseka.night.toml").exists())
        self.assertFalse(os.path.exists(os.path.join(pstack.rdir(TAG), "c4g.sock")))

    def test_without_a_flag_the_night_calls_the_gateway(self):
        r = pstack.night(TAG)
        self.assertEqual([x["exit"] for x in r["runs"]], [0])
        self.assertNotIn("proxy", r)
        self.assertEqual(self.used(), [pstack.GATEWAY])

    def test_record_then_replay_through_the_proxy(self):
        rec = pstack.night(TAG, record=str(self.cassette))
        self.assertEqual([x["exit"] for x in rec["runs"]], [0])
        self.assertEqual(rec["proxy"]["exit"], 0)
        self.assertEqual(len(self.cassette.read_text().splitlines()), 1)
        self.assertEqual(len(self.stub.seen), 1)
        self.assert_config_restored_and_proxy_gone()
        rep = pstack.night(TAG, replay=str(self.cassette))
        self.assertEqual([x["exit"] for x in rep["runs"]], [0])
        self.assertEqual((rep["proxy"]["exit"], rep["proxy"]["misses"]), (0, 0))
        self.assertEqual(len(self.stub.seen), 1)
        proxy_sock = os.path.join(pstack.rdir(TAG), "c4g.sock")
        self.assertEqual(self.used(), [proxy_sock, proxy_sock])
        self.assert_config_restored_and_proxy_gone()

    def test_a_replay_miss_fails_the_night_once_and_the_command_exits_3(self):
        pstack.night(TAG, record=str(self.cassette))
        (self.c / "prompt.txt").write_text("Ada moved to Example Lane.")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = pstack.main(["night", TAG, "--replay", str(self.cassette)])
        r = json.loads(out.getvalue())
        self.assertEqual(code, 3)
        self.assertEqual([x["exit"] for x in r["runs"]], [1])
        self.assertEqual(r["proxy"]["misses"], 1)
        miss = json.loads(Path(r["proxy"]["misses_file"]).read_text())
        self.assertIn("+body.messages[0].content[0].text | Ada moved to Example Lane.", miss["diff"])
        self.assertEqual(len(self.stub.seen), 1)
        self.assert_config_restored_and_proxy_gone()

    def test_two_records_of_one_container_append_and_a_replay_serves_both_nights_in_order(self):
        for _ in range(2):
            rec = pstack.night(TAG, record=str(self.cassette))
            self.assertEqual((rec["proxy"]["exit"], rec["proxy"]["unrecorded"]), (0, 0))
        self.assertEqual(len(self.cassette.read_text().splitlines()), 2)
        (self.c / "prompt.txt").write_text("Ada moved to Sample Road.\nAda moved to Sample Road.\n")
        (self.c / "answers.txt").unlink()
        rep = pstack.night(TAG, replay=str(self.cassette))
        self.assertEqual([x["exit"] for x in rep["runs"]], [0])
        self.assertEqual((rep["proxy"]["exit"], rep["proxy"]["misses"]), (0, 0))
        self.assertEqual((self.c / "answers.txt").read_text().splitlines(),
                         ['{"summary":"Ada moved to Sample Road. 1"}', '{"summary":"Ada moved to Sample Road. 2"}'])
        self.assertEqual(self.calls, 2)

    def test_an_unrecorded_turn_leaves_the_night_its_runs_and_the_command_exits_3_with_the_count(self):
        (self.c / "prompt.txt").write_text("cut once")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = pstack.main(["night", TAG, "--record", str(self.cassette)])
        r = json.loads(out.getvalue())
        self.assertEqual(code, 3)
        self.assertEqual([x["exit"] for x in r["runs"]], [1, 0])
        self.assertEqual((r["proxy"]["exit"], r["proxy"]["unrecorded"]), (3, 1))
        self.assertIn("cut or breaks C4G", json.loads(Path(r["proxy"]["unrecorded_file"]).read_text())["reason"])
        self.assertEqual(len(self.cassette.read_text().splitlines()), 1)
        self.assert_config_restored_and_proxy_gone()

    def test_each_run_of_a_night_without_a_flag_waits_for_a_settled_garden(self):
        (self.c / "prompt.txt").write_text("cut once")
        r = pstack.night(TAG)
        self.assertEqual([x["exit"] for x in r["runs"]], [1, 0])
        self.assert_settled_before_runs(0, 1)

    def test_each_run_of_a_recorded_night_waits_for_a_settled_garden(self):
        (self.c / "prompt.txt").write_text("cut once")
        r = pstack.night(TAG, record=str(self.cassette))
        self.assertEqual([x["exit"] for x in r["runs"]], [1, 0])
        self.assert_settled_before_runs(0, 1)

    def test_each_run_of_a_replayed_night_waits_for_a_settled_garden(self):
        pstack.night(TAG, record=str(self.cassette))
        r = pstack.night(TAG, replay=str(self.cassette))
        self.assertEqual([x["exit"] for x in r["runs"]], [0])
        self.assert_settled_before_runs(1, 1)

    def test_a_health_without_a_settle_field_fails_at_once_naming_it(self):
        cases = {"vectors_missing": {"dense": "ready", "reconcile": {"waiting": 0}},
                 "reconcile.waiting": {"dense": "ready", "vectors_missing": 0, "reconcile": {}}}
        for field, health in cases.items():
            with self.subTest(field=field):
                self.garden.probes.clear()
                self.garden.health = lambda runs, h=health: h
                t0 = time.monotonic()
                with self.assertRaises(RuntimeError) as failed:
                    pstack.night(TAG)
                self.assertLess(time.monotonic() - t0, 1.0)
                self.assertIn(f"garden health has no {field}", str(failed.exception))
                self.assertEqual(len(self.garden.probes), 1)
                self.assertFalse((self.c / "used-socket.txt").exists())

    def test_a_garden_that_never_settles_fails_after_the_timeout(self):
        self.garden.health = lambda runs: settled(vectors_missing=2)
        with self.assertRaises(RuntimeError) as failed:
            pstack.settle(TAG, timeout=0.2)
        self.assertIn("did not settle in 0.2 s", str(failed.exception))
        self.assertGreater(len(self.garden.probes), 1)

    def test_the_proxy_stops_when_the_night_fails_to_run(self):
        (Path(pstack.BIN) / "paseka-engine").unlink()
        with self.assertRaises(FileNotFoundError):
            pstack.night(TAG, record=str(self.cassette))
        self.assert_config_restored_and_proxy_gone()
        self.assertEqual(self.cassette.read_text(), "")


if __name__ == "__main__":
    unittest.main()
