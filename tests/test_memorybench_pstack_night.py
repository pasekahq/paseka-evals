"""`pstack.py night` straight to the gateway, and with --record and --replay through
evals/c4g_proxy.py, against a fake `paseka-engine` and a stub C4G gateway: no paseka, no model."""

import contextlib
import io
import json
import os
import shutil
import sys
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent / "memorybench"))
sys.path.insert(0, str(TESTS))

import pstack  # noqa: E402
from test_c4g_proxy import StubGateway, answer_by_text, short_dir  # noqa: E402

TAG = "conv-1-run"

# One night: a turn whose request id and session key carry the run, on the config's qb socket;
# the socket it used goes to used-socket.txt, the prompt comes from prompt.txt.
ENGINE = '''#!{python}
import http.client, json, os, socket, sys, time, tomllib
cfg = sys.argv[sys.argv.index("--config") + 1]
sock = tomllib.load(open(cfg, "rb"))["qb"]["socket"]
d = os.path.dirname(cfg)
open(os.path.join(d, "used-socket.txt"), "a").write(sock + "\\n")
run = f"{{time.time_ns()}}-{{os.getpid()}}"
body = {{"route": "small", "system": "You extract facts.", "max_tokens": 64, "session_key": "night-" + run,
        "request_id": "night-" + run + "-1",
        "messages": [{{"role": "user", "content": [{{"type": "text", "text": open(os.path.join(d, "prompt.txt")).read()}}]}}]}}
class C(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(sock)
c = C("localhost", timeout=5)
c.request("POST", "/v1/model/turn", json.dumps(body), {{"content-type": "application/json"}})
r = c.getresponse()
events = [json.loads(x) for x in r.read().splitlines() if x] if r.status == 200 else []
ok = bool(events) and events[-1]["type"] == "stop"
print("night: " + ("done" if ok else "failed") + "; waiting " + ("0" if ok else "1"), file=sys.stderr)
sys.exit(0 if ok else 1)
'''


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
        self.stub = StubGateway(pstack.GATEWAY, answer_by_text)
        self.cassette = self.c / "night" / "cassette.jsonl"
        self.cassette.parent.mkdir()

    def tearDown(self):
        self.stub.close()
        for k, v in self.saved.items():
            setattr(pstack, k, v)
        shutil.rmtree(self.dir)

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

    def test_the_proxy_stops_when_the_night_fails_to_run(self):
        (Path(pstack.BIN) / "paseka-engine").unlink()
        with self.assertRaises(FileNotFoundError):
            pstack.night(TAG, record=str(self.cassette))
        self.assert_config_restored_and_proxy_gone()
        self.assertEqual(self.cassette.read_text(), "")


if __name__ == "__main__":
    unittest.main()
