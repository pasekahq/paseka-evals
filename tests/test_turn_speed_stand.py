"""`turn-speed/`: the scripted model over loopback, the config of the stand, the row of a trace, and the command with
stubs for the binaries of paseka and qb."""

import contextlib
import http.client
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "turn-speed"))

import scripted_model  # noqa: E402
import stand  # noqa: E402
import stand_config  # noqa: E402
from scripted_model import ScriptedModel, Step  # noqa: E402
from turn_row import Turn, build_row, read_trace  # noqa: E402

STUB = ROOT / "tests" / "turn_speed_stub.py"
WAIT_S = 20


def text(value: str, delay_s: float = 0) -> Step:
    return Step(delay_s=delay_s, input_tokens=11, output_tokens=7, text=value)


class ScriptedAnswers(unittest.TestCase):
    def serve(self, *script: Step) -> ScriptedModel:
        model = ScriptedModel(list(script), ("127.0.0.1", 0))
        self.addCleanup(model.close)
        return model

    def ask(self, model: ScriptedModel, path: str = "/v1/messages") -> tuple[int, list[dict]]:
        """The status and the events, or the one error, of a request."""
        conn = http.client.HTTPConnection(*model.server_address, timeout=WAIT_S)
        self.addCleanup(conn.close)
        conn.request("POST", path, json.dumps({"model": "model-a", "stream": True}))
        answer = conn.getresponse()
        body = answer.read().decode()
        if answer.status != 200:
            return answer.status, [json.loads(body)]
        return 200, [json.loads(line.removeprefix("data: ")) for line in body.splitlines() if line.startswith("data: ")]

    def test_the_steps_are_answered_in_order_as_a_messages_stream(self):
        calls = (("terminal", {"command": "true"}), ("read_file", {"path": "a"}))
        model = self.serve(Step(delay_s=0, input_tokens=100, output_tokens=20, calls=calls), text("done"))
        _, first = self.ask(model)
        _, second = self.ask(model)
        block = ["content_block_start", "content_block_delta", "content_block_stop"]
        self.assertEqual([e["type"] for e in first], ["message_start", *block, *block, "message_delta", "message_stop"])
        self.assertEqual(first[0]["message"]["usage"]["input_tokens"], 100)
        self.assertEqual(first[0]["message"]["model"], "model-a")
        starts = [e["content_block"] for e in first if e["type"] == "content_block_start"]
        inputs = [json.loads(e["delta"]["partial_json"]) for e in first if e["type"] == "content_block_delta"]
        self.assertEqual([(s["name"], i) for s, i in zip(starts, inputs, strict=True)], list(calls))
        self.assertEqual(len({s["id"] for s in starts}), 2)
        self.assertEqual((first[-2]["delta"]["stop_reason"], first[-2]["usage"]["output_tokens"]), ("tool_use", 20))
        self.assertEqual(second[2]["delta"], {"type": "text_delta", "text": "done"})
        self.assertEqual(second[-2]["delta"]["stop_reason"], "end_turn")
        self.assertEqual(model.problems(), [])

    def test_a_step_waits_its_delay(self):
        model = self.serve(text("late", delay_s=0.15))
        start = time.monotonic()
        self.ask(model)
        self.assertGreaterEqual(time.monotonic() - start, 0.15)

    def test_a_request_past_the_script_is_refused_and_named(self):
        model = self.serve(text("only"))
        self.ask(model)
        status, [error] = self.ask(model)
        self.assertEqual((status, error["error"]["type"]), (400, "invalid_request_error"))
        self.assertEqual(model.problems(), ["model request 2 is past the end of the script of 1 steps"])

    def test_an_unused_step_is_named(self):
        model = self.serve(text("first"), text("second"))
        self.ask(model)
        self.assertEqual(model.problems(), ["step 2 of the script (text 'second') was not used"])

    def test_another_path_is_refused_and_named(self):
        model = self.serve()
        self.assertEqual(self.ask(model, "/v1/other")[0], 404)
        self.assertEqual(model.problems(), ["the scripted model does not serve POST /v1/other"])

    def test_a_step_is_a_text_or_calls(self):
        for fields in ({}, {"text": "a", "calls": (("terminal", {}),)}):
            with self.subTest(fields), self.assertRaises(ValueError):
                Step(delay_s=0, input_tokens=1, output_tokens=1, **fields)


def leaves(table: dict, prefix: str = "") -> dict:
    out = {}
    for key, value in table.items():
        name = f"{prefix}{key}"
        out.update(leaves(value, name + ".") if isinstance(value, dict) else {name: value})
    return out


class Config(unittest.TestCase):
    PLACES = (Path("/b"), Path("/r/home"), Path("/r/run"))

    def test_the_stand_differs_from_a_default_install_only_as_listed(self):
        default = leaves(stand_config.default_config(*self.PLACES))
        ours = leaves(stand_config.stand_config(*self.PLACES, Path("/r/gw.sock")))
        changed = {k: ours.get(k) for k in default.keys() | ours.keys() if default.get(k) != ours.get(k)}
        state = "/r/home/.local/state/paseka"
        self.assertEqual(changed, {
            "engine.detach_after": 0, "engine.trace_file": f"{state}/engine/trace.ndjson", "qb.socket": "/r/gw.sock",
            "garden.owner.name": "Vera Example", "garden.owner.aliases": ["Vera"], "engine.mcp_servers": None,
            "engine.mcp.plugins.url": None, "engine.mcp.plugins.env_file": None,
            "plugins.state": None, "plugins.socket": None, "plugins.env_file": None})

    def test_a_default_install_is_the_full_profile_on_claude(self):
        config = stand_config.default_config(*self.PLACES)
        self.assertEqual(config["engine"]["routes"]["main"]["context_length"], 1000000)
        self.assertEqual(config["garden"]["socket"], "/r/run/paseka/garden.sock")
        self.assertNotIn("embedder", config["garden"])
        self.assertNotIn("@", json.dumps(config))

    def test_the_written_file_holds_the_config(self):
        config = stand_config.stand_config(*self.PLACES, Path("/r/gw.sock"))
        self.assertEqual(tomllib.loads(stand_config.to_toml(config)), config)


T0 = 1000.0


def request(start: float, end: float, **fields) -> dict:
    usage = {"input": 10, "output": 3, "cache_read": 4, "cache_write": 5}
    return {"v": 1, "kind": "request", "start": T0 + start, "end": T0 + end, "usage": usage, "stop": "end",
            "error": None, **fields}


def tool(name: str, start: float, end: float, is_error: bool = False) -> dict:
    return {"v": 1, "kind": "tool", "name": name, "start": T0 + start, "end": T0 + end, "is_error": is_error}


class Row(unittest.TestCase):
    def test_overlapping_tool_calls_are_counted_once(self):
        trace = [{"v": 1, "kind": "turn"}, request(1, 3, stop="tool_use"), tool("terminal", 3, 6),
                 tool("read_file", 4, 7, is_error=True), request(7.5, 9)]
        row = build_row("v1", "case-a", Turn(T0, T0 + 10, "completed", "calm"), trace)
        self.assertEqual((row["version"], row["case"], row["outcome"], row["answer"], row["error"]),
                         ("v1", "case-a", "completed", "calm", None))
        self.assertEqual(row["wall_s"], 10)
        self.assertEqual(row["covered_s"], {"requests": 3.5, "tools": 4, "neither": 2.5})
        self.assertEqual(row["requests"][0], {
            "start_s": 1, "end_s": 3, "input_tokens": 10, "cache_read_tokens": 4, "cache_write_tokens": 5,
            "output_tokens": 3, "stop": "tool_use", "error": None})
        self.assertEqual(row["tools"], [{"name": "terminal", "start_s": 3, "end_s": 6, "error": False},
                                        {"name": "read_file", "start_s": 4, "end_s": 7, "error": True}])

    def test_a_failed_request_has_its_error_and_no_tokens(self):
        trace = [request(1, 2, usage=None, stop=None, error="Gateway(bad_request)")]
        row = build_row("v1", "a", Turn(T0, T0 + 2, "failed", error="gateway error"), trace)
        self.assertEqual((row["outcome"], row["answer"], row["error"]), ("failed", None, "gateway error"))
        [failed] = row["requests"]
        self.assertEqual((failed["error"], failed["stop"], failed["input_tokens"], failed["output_tokens"]),
                         ("Gateway(bad_request)", None, None, None))

    def test_an_interrupted_turn_covers_nothing_past_its_end(self):
        trace = [request(1, 2), tool("terminal", 2, 5.5)]
        row = build_row("v1", "a", Turn(T0, T0 + 5, "interrupted", error="stopped by SIGTERM"), trace)
        self.assertEqual(row["outcome"], "interrupted")
        self.assertEqual(row["covered_s"], {"requests": 1, "tools": 3, "neither": 1})

    def test_a_trace_of_another_version_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "trace.ndjson"
            path.write_text('{"v": 2, "kind": "request"}\n', "utf-8")
            with self.assertRaisesRegex(ValueError, "version 2"):
                read_trace(path)


class Command(unittest.TestCase):
    """stand.py from its command line, with tests/turn_speed_stub.py as every binary."""

    def setUp(self):
        # The stand's sockets lie under it, and a socket path holds 107 bytes.
        self.tmp = Path(tempfile.mkdtemp(prefix="tst-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.work, self.build = self.tmp / "w", self.tmp / "b"
        self.work.mkdir()
        self.build.mkdir()
        for name in ("paseka-engine", "paseka-garden", "qb"):
            binary = self.build / name
            binary.write_text(f"#!{sys.executable} -I\n{STUB.read_text('utf-8')}", "utf-8")
            binary.chmod(0o755)

    def argv(self, mode: str, *options: str) -> list[str]:
        (self.build / "mode").write_text(mode, "utf-8")
        return ["smoke", "--build", str(self.build), "--out", str(self.tmp / "out"), "--work", str(self.work), *options]

    def start(self, mode: str, *options: str) -> subprocess.Popen:
        proc = subprocess.Popen([sys.executable, "-I", str(ROOT / "turn-speed/stand.py"),
                                 *self.argv(mode, "--gateway", str(self.tmp / "gw.sock"), *options)],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                env={**os.environ, "PASEKA_ENGINE_TRACE_FILE": "/nonexistent/trace"})
        self.addCleanup(proc.communicate)
        self.addCleanup(proc.kill)
        return proc

    def row(self) -> dict:
        return json.loads((self.tmp / "out/row.json").read_text("utf-8"))

    def assert_nothing_left(self):
        self.assertEqual(list(self.work.iterdir()), [])
        self.assertEqual(stand.processes_of(self.work), [])

    def test_a_turn_on_another_gateway_starts_no_qb(self):
        proc = self.start("completed", "--keep")
        _, err = proc.communicate(timeout=WAIT_S)
        self.assertEqual(proc.returncode, 0, err)
        row = self.row()
        self.assertEqual((row["version"], row["case"], row["outcome"], row["answer"], len(row["requests"])),
                         ("v9.9.9-0-gabcdef0", "smoke", "completed", "calm", 1))
        [root] = self.work.iterdir()
        config = tomllib.loads((root / "home/.config/paseka/paseka.toml").read_text("utf-8"))
        self.assertEqual(config["qb"]["socket"], str(self.tmp / "gw.sock"))
        self.assertEqual(sorted(p.stem for p in (root / "logs").iterdir()), ["engine", "garden"])
        self.assertEqual(stand.processes_of(self.work), [])

    def test_a_failed_turn_is_a_row_and_a_failed_run(self):
        proc = self.start("failed")
        _, err = proc.communicate(timeout=WAIT_S)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual((self.row()["outcome"], self.row()["error"]), ("failed", "gateway error: the stub's own"))
        self.assertIn("--- engine: last 1 of 1 lines", err)
        self.assert_nothing_left()

    def test_a_daemon_that_does_not_start_is_named_with_its_log(self):
        proc = self.start("no-garden")
        _, err = proc.communicate(timeout=WAIT_S)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("failed at: start garden: garden exited with status 1", err)
        self.assertIn("paseka-garden: the stub's store is refused", err)
        self.assert_nothing_left()

    def test_sigterm_in_a_turn_leaves_its_row_and_no_process(self):
        proc = self.start("hold")
        deadline = time.monotonic() + WAIT_S
        while not (logs := [p for p in self.work.glob("ts-*/logs/engine.log") if "tool " in p.read_text("utf-8")]):
            self.assertLess(time.monotonic(), deadline, "the stub ran no tool")
            time.sleep(0.02)
        tool_pid = int(re.search(r"tool (\d+)", logs[0].read_text("utf-8"))[1])
        proc.send_signal(signal.SIGTERM)
        _, err = proc.communicate(timeout=WAIT_S)
        self.assertEqual(proc.returncode, 1, err)
        self.assertEqual((self.row()["outcome"], self.row()["error"]), ("interrupted", "stopped by SIGTERM"))
        cmdline = Path(f"/proc/{tool_pid}/cmdline")  # empty once it is dead but not yet reaped
        self.assertFalse(cmdline.exists() and cmdline.read_bytes())
        self.assert_nothing_left()

    def test_a_turn_that_leaves_the_script_fails_the_run(self):
        for number in (signal.SIGTERM, signal.SIGINT):
            self.addCleanup(signal.signal, number, signal.getsignal(number))
        cases = {2: None, 1: "step 2 of the script (text 'b') was not used",
                 3: "model request 3 is past the end of the script of 2 steps"}
        for asks, problem in cases.items():
            err = io.StringIO()
            with (self.subTest(asks=asks), mock.patch.object(scripted_model, "GATEWAY_PORT", 0),
                  mock.patch.object(stand, "SMOKE_SCRIPT", [text("a"), text("b")]),
                  contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err)):
                code = stand.main(self.argv(f"asks {asks}", "--qb", str(self.build / "qb")))
                self.assertEqual((code, self.row()["error"]), (1 if problem else 0, problem), err.getvalue())
                self.assert_nothing_left()


if __name__ == "__main__":
    unittest.main()
