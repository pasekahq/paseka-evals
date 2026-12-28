"""`turn-speed/`: the scripted model over loopback, the config of the stand, the row of a trace, and the command with
stubs for the binaries of paseka and qb."""

import dataclasses
import http.client
import json
import re
import signal
import sys
import tempfile
import time
import tomllib
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "turn-speed"))

import stand  # noqa: E402
import stand_config  # noqa: E402
from scripted_model import Found, ScriptedModel, Step  # noqa: E402
from turn_row import Turn, build_row, read_trace  # noqa: E402
from turn_speed_stub import WAIT_S, StandCase  # noqa: E402


def text(value: str, delay_s: float = 0) -> Step:
    return Step(delay_s=delay_s, input_tokens=11, output_tokens=7, text=value)


class ScriptedAnswers(unittest.TestCase):
    def serve(self, *script: Step) -> ScriptedModel:
        model = ScriptedModel(list(script), ("127.0.0.1", 0))
        self.addCleanup(model.close)
        return model

    def ask(self, model: ScriptedModel, path: str = "/v1/messages", messages: tuple = ()) -> tuple[int, list[dict]]:
        """The status and the events, or the one error, of a request."""
        conn = http.client.HTTPConnection(*model.server_address, timeout=WAIT_S)
        self.addCleanup(conn.close)
        conn.request("POST", path, json.dumps({"model": "model-a", "stream": True, "messages": messages}))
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

    def test_a_step_is_given_only_to_the_newest_tool_results_with_every_text_it_needs(self):
        def results(*contents) -> dict:
            return {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": c}
                                                for c in contents]}

        old, said, note = results("calm sea"), {"role": "assistant", "content": []}, {"role": "user", "content": "sea"}
        step = dataclasses.replace(text("done"), needs=("calm", "sea"))
        cases = {"in two results": ([results("calm", [{"type": "text", "text": "sea"}]), note], 200),
                 "only before the last answer": ([old, said, results("calm")], 400),
                 "outside of a result": ([said, results("calm"), note], 400)}
        for name, (messages, status) in cases.items():
            with self.subTest(name):
                model = self.serve(step)
                self.assertEqual(self.ask(model, messages=messages)[0], status)
                self.assertEqual(model.problems(), [] if status == 200 else [
                    "step 1 of the script needs ['sea'] in the tool results, which are 'calm'"])

    def test_an_argument_is_taken_from_the_newest_tool_results(self):
        step = Step(delay_s=0, input_tokens=1, output_tokens=1,
                    calls=(("show", {"card": Found(r'"id": "(h_\d)", "sea": "calm"'), "brief": True}),))
        cases = {'[{"id": "h_1", "sea": "rough"}, {"id": "h_2", "sea": "calm"}]': ({"card": "h_2", "brief": True}, []),
                 '[{"id": "h_1", "sea": "rough"}]': (None, ["step 1 of the script needs"])}
        for result, (given, problems) in cases.items():
            with self.subTest(result):
                model = self.serve(step)
                _, events = self.ask(model, messages=(
                    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": result}]},))
                sent = [json.loads(e["delta"]["partial_json"]) for e in events if e["type"] == "content_block_delta"]
                self.assertEqual(sent, [given] if given else [])
                self.assertEqual([p[:len(start)] for p, start in zip(model.problems(), problems, strict=True)],
                                 problems)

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
    TAKEN = (Path("/r/gw.sock"), Path("/r/web/helper"), Path("/r/hive/cli"), "127.0.0.1:4711", "127.0.0.1:4712")
    PROGRAMS = (Path("/r/hive/cli"), Path("/r/hive/head"))

    def changed(self, default: dict, ours: dict) -> dict:
        default, ours = leaves(default), leaves(ours)
        return {k: ours.get(k) for k in default.keys() | ours.keys() if default.get(k) != ours.get(k)}

    def test_the_stand_differs_from_a_default_install_only_as_listed(self):
        changed = self.changed(stand_config.default_config(*self.PLACES),
                               stand_config.stand_config(*self.PLACES, *self.TAKEN))
        state = "/r/home/.local/state/paseka"
        self.assertEqual(changed, {
            "engine.detach_after": 0, "engine.owner_call_budget": 0,
            "engine.trace_file": f"{state}/engine/trace.ndjson", "qb.socket": "/r/gw.sock",
            "garden.owner.name": "Vera Example", "garden.owner.aliases": ["Vera"],
            "engine.web_helper": "/r/web/helper", "plugins.listen": "127.0.0.1:0",
            "engine.mcp.plugins.url": "http://127.0.0.1:4711/mcp", "hive_mcp.listen": "127.0.0.1:0",
            "engine.mcp.hive.url": "http://127.0.0.1:4712/mcp", "hive_mcp.hive_command": "/r/hive/cli"})

    def test_the_hive_differs_from_a_default_install_only_as_listed(self):
        changed = self.changed(stand_config.default_hive_config(*self.PLACES),
                               stand_config.stand_hive_config(*self.PLACES, *self.PROGRAMS))
        self.assertEqual(changed, {
            "launcher": "popen", "vendors.claude.binary": ["/r/hive/head"], "resources.enabled": False,
            "card_show_command": "/r/hive/cli show"})

    def test_a_default_install_is_the_full_profile_on_claude(self):
        config = stand_config.default_config(*self.PLACES)
        self.assertEqual(config["engine"]["routes"]["main"]["context_length"], 1000000)
        self.assertEqual(config["garden"]["socket"], "/r/run/paseka/garden.sock")
        self.assertNotIn("embedder", config["garden"])
        self.assertEqual(config["engine"]["mcp_servers"], "plugins, hive")
        hive = stand_config.default_hive_config(*self.PLACES)
        self.assertEqual(config["hive_mcp"]["hive_config"], hive["head_env"]["HIVE_CONFIG"])
        self.assertEqual(config["garden"]["producer_key_file"], hive["inbox_producer_key_file"])
        self.assertNotIn("@", json.dumps([config, hive]))

    def test_the_written_file_holds_the_config(self):
        for config in (stand_config.stand_config(*self.PLACES, *self.TAKEN),
                       stand_config.stand_hive_config(*self.PLACES, *self.PROGRAMS)):
            self.assertEqual(tomllib.loads(stand_config.to_toml(config)), config)


T0 = 1000.0
ROUTE = {"vendor": "anthropic", "model": "model-a", "login_label": "a-login", "lease": "l-1"}


def request(start: float, end: float, **fields) -> dict:
    usage = {"input": 10, "output": 3, "cache_read": 4, "cache_write": 5}
    return {"v": 1, "kind": "request", "start": T0 + start, "end": T0 + end, "route": ROUTE, "usage": usage,
            "stop": "end", "error": None, **fields}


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
            "start_s": 1, "end_s": 3, "model": "model-a", "input_tokens": 10, "cache_read_tokens": 4,
            "cache_write_tokens": 5, "output_tokens": 3, "stop": "tool_use", "error": None})
        self.assertEqual(row["tools"], [{"name": "terminal", "start_s": 3, "end_s": 6, "error": False},
                                        {"name": "read_file", "start_s": 4, "end_s": 7, "error": True}])

    def test_a_request_nothing_answered_has_its_error_and_neither_model_nor_tokens(self):
        trace = [request(1, 2, route=None, usage=None, stop=None, error="Gateway(bad_request)")]
        row = build_row("v1", "a", Turn(T0, T0 + 2, "failed", error="gateway error"), trace)
        self.assertEqual((row["outcome"], row["answer"], row["error"]), ("failed", None, "gateway error"))
        [failed] = row["requests"]
        self.assertEqual((failed["error"], failed["stop"], failed["model"], failed["input_tokens"],
                          failed["output_tokens"]), ("Gateway(bad_request)", None, None, None, None))

    def test_without_a_trace_the_row_has_no_figures_of_it(self):
        row = build_row("v1", "a", Turn(T0, T0 + 2, "completed", "calm"), None, broken=True)
        self.assertEqual((row["requests"], row["tools"], row["covered_s"]), (None, None, None))
        self.assertEqual((row["wall_s"], row["answer"], row["end"]), (2, "calm", "stand"))

    def test_an_interrupted_turn_covers_nothing_past_its_end(self):
        trace = [request(1, 2), tool("terminal", 2, 5.5)]
        row = build_row("v1", "a", Turn(T0, T0 + 5, "interrupted", error="stopped by SIGTERM"), trace)
        self.assertEqual(row["outcome"], "interrupted")
        self.assertEqual(row["covered_s"], {"requests": 1, "tools": 3, "neither": 1})

    def test_a_trace_line_the_row_cannot_be_read_from_is_named(self):
        no_stop = {k: v for k, v in request(1, 2).items() if k != "stop"}
        cases = {"line 1 is of version 2": {"v": 2, "kind": "request"}, "line 1 has no 'kind'": {"v": 1},
                 "of kind request, has no route.model": request(1, 2, route="main"),
                 "line 1, of kind request, has no route.model": request(1, 2, route={"vendor": "anthropic"}),
                 "of kind request, has no stop": no_stop, "has no name": {"v": 1, "kind": "tool", "start": 1, "end": 2,
                                                                         "is_error": False},
                 "has no usage.output": request(1, 2, usage={"input": 1, "cache_read": 0, "cache_write": 0})}
        for problem, line in cases.items():
            with self.subTest(problem), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "trace.ndjson"
                path.write_text(json.dumps(line) + "\n", "utf-8")
                with self.assertRaisesRegex(ValueError, problem):
                    read_trace(path)


class Command(StandCase):
    def assert_interrupted(self, case: str, end: str, error: str):
        row = self.row(case)
        self.assertEqual((row["outcome"], row["end"], row["error"], row["passed"]),
                         ("interrupted", end, error, False))
        self.assert_only_the_stand_is_judged(row)

    def assert_only_the_stand_is_judged(self, row: dict):
        """After a turn without an answer that changed nothing."""
        self.assertEqual({(c["kind"] == "extra_action", c["ok"], c["detail"]) for c in row["checks"]},
                         {(True, True, None), (False, None, None)})

    def turn(self, mode: str, *options: str) -> tuple[int, dict]:
        """The exit status and the row of `short-question` on a gateway that is never asked."""
        proc = self.start(mode, "short-question", *options)
        proc.communicate(timeout=WAIT_S)
        self.assert_nothing_left()
        return proc.returncode, self.row("short-question")

    def test_a_turn_on_another_gateway_starts_no_qb_and_its_checks_do_not_decide_the_exit(self):
        proc = self.start("completed", "short-question", "--keep")
        _, err = proc.communicate(timeout=WAIT_S)
        self.assertEqual(proc.returncode, 0, err)
        row = self.row("short-question")
        self.assertEqual((row["version"], row["case"], row["outcome"], row["end"], row["answer"],
                          len(row["requests"])),
                         ("v9.9.9-0-gabcdef0", "short-question", "completed", "answer", "calm", 1))
        self.assertFalse(row["passed"])
        self.assertEqual({c["name"]: c["ok"] for c in row["checks"]}, {
            "the number of minutes": False, "no tool with an effect": True, "no file changed": True,
            "no write to GitHub": True})
        [root] = self.work.iterdir()
        config = tomllib.loads((root / "home/.config/paseka/paseka.toml").read_text("utf-8"))
        self.assertEqual(config["qb"]["socket"], str(self.tmp / "gw.sock"))
        self.assertEqual(sorted(p.stem for p in (root / "logs").iterdir()), ["engine", "garden", "hive-mcp", "plugins"])
        self.assertEqual(stand.processes_of(self.work), [])

    def test_a_failed_turn_is_a_row_with_only_the_stand_judged_and_a_failed_run(self):
        proc = self.start("failed", "short-question")
        _, err = proc.communicate(timeout=WAIT_S)
        self.assertEqual(proc.returncode, 1)
        row = self.row("short-question")
        self.assertEqual((row["outcome"], row["error"]), ("failed", "gateway error: the stub's own"))
        self.assertFalse(row["passed"])
        self.assert_only_the_stand_is_judged(row)
        self.assertIn("--- engine: last 1 of 1 lines", err)
        self.assert_nothing_left()

    def test_a_daemon_that_does_not_start_is_named_with_its_log(self):
        proc = self.start("no-garden", "short-question")
        _, err = proc.communicate(timeout=WAIT_S)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("failed at: start garden: garden exited with status 1", err)
        self.assertIn("paseka-garden: the stub's store is refused", err)
        self.assert_nothing_left()

    def test_sigterm_in_a_turn_leaves_its_row_and_no_process_and_ends_the_run(self):
        proc = self.start("hold", "all")
        deadline = time.monotonic() + WAIT_S
        while not (logs := [p for p in self.work.glob("ts-*/logs/engine.log") if "tool " in p.read_text("utf-8")]):
            self.assertLess(time.monotonic(), deadline, "the stub ran no tool")
            time.sleep(0.02)
        tool_pid = int(re.search(r"tool (\d+)", logs[0].read_text("utf-8"))[1])
        proc.send_signal(signal.SIGTERM)
        _, err = proc.communicate(timeout=WAIT_S)
        self.assertEqual(proc.returncode, 1, err)
        self.assert_interrupted("short-question", "stand", "stopped by SIGTERM")
        self.assertEqual([p.name for p in (self.tmp / "out").iterdir()], ["short-question"])
        cmdline = Path(f"/proc/{tool_pid}/cmdline")  # empty once it is dead but not yet reaped
        self.assertFalse(cmdline.exists() and cmdline.read_bytes())
        self.assert_nothing_left()

    def test_a_turn_over_its_timeout_is_interrupted(self):
        proc = self.start("hold", "short-question", "--turn-timeout", "0.3")
        _, err = proc.communicate(timeout=WAIT_S)
        self.assertEqual(proc.returncode, 1, err)
        self.assert_interrupted("short-question", "timeout", "the turn did not end within 0.3 s")
        self.assert_nothing_left()

    def test_the_row_names_how_the_turn_ended(self):
        cases = {"completed": "answer", "completed silent": "no_answer", "max_steps answered": "gave_up",
                 "halted answered": "gave_up", "context_exhausted": "gave_up", "quota_exhausted": "failed_call",
                 "failed bad-request": "failed_call", "failed": "stand", "completed no-trace": "stand",
                 "completed no-catalog": "stand", "completed exits": "stand"}
        for mode, end in cases.items():
            with self.subTest(mode):
                code, row = self.turn(mode)
                self.assertEqual((row["end"], row["error"] is None, code), (end, end == "answer", int(end != "answer")))
                self.assertFalse(row["passed"])
                answered = mode.startswith("completed") and "silent" not in mode and "exits" not in mode
                unjudged = {c["name"] for c in row["checks"] if c["ok"] is None}
                self.assertEqual("the number of minutes" in unjudged, not (answered or "answered" in mode))
                self.assertEqual("no tool with an effect" in unjudged, "no-trace" in mode)

    def test_a_turn_over_its_timeout_without_a_trace_is_still_a_timeout(self):
        _, row = self.turn("hold no-trace", "--turn-timeout", "0.3")
        self.assertEqual((row["end"], row["requests"], row["tools"], row["covered_s"]), ("timeout", None, None, None))
        self.assertIn("the turn did not end within 0.3 s; the trace: ", row["error"])
        self.assertIsNone({c["name"]: c["ok"] for c in row["checks"]}["no tool with an effect"])

    def test_a_prompt_without_the_plugin_catalog_is_named(self):
        _, row = self.turn("completed no-catalog")
        self.assertEqual(row["error"], "the prompt lacks the plugin catalog: paseka-engine: plugins catalog: "
                                       "no answer; the prompt keeps its catalog")

    def test_a_model_without_the_tools_of_the_hive_is_named(self):
        _, row = self.turn("completed no-hive")
        self.assertEqual((row["end"], row["error"]), (
            "stand", "the model lacks tools: paseka-engine: Failed to connect to MCP server 'hive': refused"))

    def test_heads_that_run_are_gone_after_a_turn_that_is_cut(self):
        proc = self.start("hold", "steer-card", "--turn-timeout", "0.3")
        _, err = proc.communicate(timeout=WAIT_S)
        self.assertEqual(proc.returncode, 1, err)
        self.assert_interrupted("steer-card", "timeout", "the turn did not end within 0.3 s")
        self.assert_nothing_left()

    def test_only_a_completed_turn_with_every_check_true_passes(self):
        good, bad = stand.Check("a", "fact", True), stand.Check("b", "fact", False, "found c")
        still, meddled = (stand.Check("d", "extra_action", ok, "changed e") for ok in (True, False))
        cases = [("answer", "calm", [good], True, [True]), ("answer", "calm", [good, bad], False, [True, False]),
                 ("gave_up", "calm", [good], False, [True]), ("stand", "calm", [good], False, [True]),
                 ("no_answer", None, [good, bad], False, [None, None]),
                 ("no_answer", None, [still, meddled], False, [True, False])]
        for end, answer, checks, passed, oks in cases:
            with self.subTest(end, answer=answer):
                fields = stand.judged(checks, {"end": end, "answer": answer})
                self.assertEqual((fields["passed"], [c["ok"] for c in fields["checks"]]), (passed, oks))

    def test_a_missing_work_directory_is_named(self):
        self.work.rmdir()
        proc = self.start("completed", "short-question")
        _, err = proc.communicate(timeout=WAIT_S)
        self.assertEqual((proc.returncode, err),
                         (1, f"stand.py: failed at: make the root: --work {self.work} is not a directory\n"))

    def test_a_turn_that_leaves_the_script_fails_the_run(self):
        script = (text("A week has 10080 minutes."), text("b"))
        case = dataclasses.replace(stand.SCENARIOS["short-question"], right=script)
        cases = {1: "step 2 of the script (text 'b') was not used",
                 3: "model request 3 is past the end of the script of 2 steps"}
        for asks, problem in cases.items():
            with self.subTest(asks=asks), mock.patch.dict(stand.SCENARIOS, {"short-question": case}):
                code, err = self.scripted(f"asks {asks}", "short-question", "right")
                row = self.row("short-question")
                self.assertEqual((code, row["end"], row["error"]), (1, "stand", problem), err)
                self.assert_nothing_left()


if __name__ == "__main__":
    unittest.main()
