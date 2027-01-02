"""The skill-selection eval: the capture against a stub engine and plugin host (tests/fake_paseka_*.py), the MCP server
over stdio, the scorer, the prompt check, and whole runs through a fake Claude Code CLI
(tests/fake_claude_skills.py) and a stub gateway, so no paseka binary starts and no model is called."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import tomllib
import unittest
from collections import Counter
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from evals_fixtures import ROOT  # puts the checkout root on sys.path

from evals import cases, records, registries  # noqa: E402

EVAL_DIR = ROOT / "skill-selection"
SCRIPT = EVAL_DIR / "skill_selection.py"
CASES = EVAL_DIR / "cases.jsonl"
TESTS = Path(__file__).resolve().parent
FAKE = TESTS / "fake_claude_skills.py"
spec = importlib.util.spec_from_file_location("skill_selection", SCRIPT)
ss = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ss)
import capture as cap  # noqa: E402  skill_selection.py puts its directory on sys.path
import tools_mcp  # noqa: E402

CORE = ("outbound-writing", "hive-tasks", "mail-triage", "inbound-documents", "daily-briefings", "grounded-search")
PLUGINS = {"activity": "activity-logging", "finances": "finances-logging", "nutrition": "nutrition-logging"}
GOLDS = set(CORE) | set(PLUGINS.values())
TEMPLATE = """\
# a comment
[engine]
mcp_servers = "@MCP_SERVERS@"
language = "@INSTALL_LANG@"
soul_file = "@STATE@/engine/brain/SOUL.md"
skills_dir = "@STATE@/engine/brain/skills"

[engine.mcp.plugins]
url = "http://127.0.0.1:8741/mcp"
env_file = "@STATE@/plugins/mcp.env"
#hive
#hive [engine.mcp.hive]
#hive url = "http://127.0.0.1:8740/mcp"
#chatgpt [engine.chatgpt]

[qb]
socket = "@RUNTIME_DIR@/qb-gateway/gateway.sock"

[plugins]
socket = "@RUNTIME@/plugins.sock"
listen = "127.0.0.1:8741"
#hive
#hive [hive_mcp]
#hive listen = "127.0.0.1:8740"
"""


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, "utf-8")


def fake_install(root: Path, core: tuple = CORE) -> tuple[Path, Path]:
    """An unpacked release of the stub programs with the plugin packages and `core`, and its paseka checkout."""
    release, paseka = root / "release", root / "paseka"
    write(paseka / "deploy/paseka.toml.in", TEMPLATE)
    write(paseka / "deploy/SOUL.md.in", "# @BOT_NAME@\n\nAnswer in @LANGUAGE@.\n")
    write(release / "prompt.txt", "List the skills with skills_list — then skill_view.")
    for name in core:
        write(release / "core" / name / "SKILL.md", f"# {name}\n")
    for plugin, name in (PLUGINS | {"garmin": "garmin-sync"}).items():
        write(release / "plugins" / plugin / "skills" / name / "SKILL.md", f"# {name} «ё»\n")
    for program in ("engine", "plugins", "hive-mcp"):
        fake = f"fake_paseka_{program.replace('-', '_')}.py"
        shutil.copy(TESTS / fake, release / f"paseka-{program}")
        (release / f"paseka-{program}").chmod(0o755)
    return release, paseka


def gold_cases() -> list[dict]:
    return [json.loads(line) for line in CASES.read_text("utf-8").splitlines() if line.strip()]


class Temporary(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        # the capture's home is one path under TMPDIR: one per test, so suites on one host do not meet
        patch = mock.patch.object(tempfile, "tempdir", str(self.tmp))
        patch.start()
        self.addCleanup(patch.stop)


class CaptureTest(Temporary):
    def test_the_prompt_the_tools_and_every_answer_of_the_engine(self):
        release, paseka = fake_install(self.tmp)
        got = cap.capture(release, paseka, GOLDS)
        home = self.tmp / "paseka-default"
        self.assertEqual(got.system, "# Buzz\n\nAnswer in English.\n\nList the skills with skills_list — then "
                                     "skill_view.\n\nServers: plugins, hive\n\n"
                                     f"User home directory: {home}\n"
                                     f"Current working directory: {home}/.local/state/paseka/engine/work")
        self.assertEqual([t["name"] for t in got.tools], ["terminal", "skills_list", "skill_view",
                                                         "mcp__plugins__activity_log", "mcp__plugins__activity_day",
                                                         "mcp__hive__hive_create"])
        self.assertEqual(got.tools[2]["description"], "The engine's skill_view.")
        self.assertEqual(got.max_tokens, 1000)
        self.assertEqual(got.skills, GOLDS)  # garmin owns no gold skill, so it stays off
        self.assertEqual(got.categories["activity-logging"], "plugin-activity")
        self.assertEqual(json.loads(got.views["activity-logging"]["content"])["content"], "# activity-logging «ё»\n")
        self.assertEqual({s["name"] for s in json.loads(got.lists["core"]["content"])["skills"]}, set(CORE))
        self.assertEqual(json.loads(got.lists[cap.UNKNOWN]["content"])["skills"], [])
        self.assertTrue(got.views[cap.UNKNOWN]["is_error"])
        self.assertFalse(home.exists())
        self.assertEqual(cap.capture(release, paseka, GOLDS).system, got.system)

    def test_a_missing_skill_tool_or_program_is_an_error_with_the_logs(self):
        def lost_skill(release):
            shutil.rmtree(release / "core/mail-triage")

        def lost_tool(release):
            write(release / "without.txt", "skill_view")

        def no_hive(release):
            write(release / "paseka-hive-mcp", "#!/bin/sh\necho no config >&2\nexit 4\n")

        def lost_plugins(release):
            write(release / "without.txt", "mcp__hive__hive_create")

        def late_catalog(release):
            write(release / "log.txt", "paseka-engine: plugins catalog: no answer; the prompt keeps its catalog\n")

        def broken_host(release):
            write(release / "paseka-plugins", "#!/bin/sh\necho no landlock >&2\nexit 3\n")

        for name, damage, message in (("skill", lost_skill, "lacks the gold skills mail-triage"),
                                      ("tool", lost_tool, "failed|lacks skill_view"),
                                      ("plugins", lost_plugins, "lacks the tools of mcp__hive__"),
                                      ("hive", no_hive, "paseka-hive-mcp exited 4(.|\n)*no config"),
                                      ("catalog", late_catalog, "lacks the plugin catalog: paseka-engine: plugins"),
                                      ("host", broken_host, "exited 3 before it was ready(.|\n)*no landlock")):
            with self.subTest(name):
                release, paseka = fake_install(self.tmp / name)
                damage(release)
                with self.assertRaisesRegex(cap.CaptureError, message):
                    cap.capture(release, paseka, GOLDS)
                self.assertFalse((self.tmp / "paseka-default").exists())

    def test_a_placeholder_the_capture_does_not_know_is_an_error(self):
        release, paseka = fake_install(self.tmp)
        write(paseka / "deploy/paseka.toml.in", TEMPLATE + 'new = "@NEW_KEY@"\n')
        with self.assertRaisesRegex(cap.CaptureError, "@NEW_KEY@"):
            cap.capture(release, paseka, GOLDS)

    def test_a_home_in_use_is_left_alone(self):
        release, paseka = fake_install(self.tmp)
        write(self.tmp / "paseka-default/kept", "x")
        with self.assertRaisesRegex(cap.CaptureError, "another capture runs"):
            cap.capture(release, paseka, GOLDS)
        self.assertTrue((self.tmp / "paseka-default/kept").exists())


def small_capture() -> "cap.Capture":
    def answer(text, is_error=False):
        return {"content": text, "is_error": is_error}

    names = (*cap.TOOLS, "terminal", "mcp__plugins__activity_log")
    tools = [{"name": n, "description": f"d {n}", "input_schema": {"type": "object"}} for n in names]
    return cap.Capture("system", tools, {"": answer("all"), "core": answer("core only"), cap.UNKNOWN: answer("empty")},
                       {"mail-triage": answer("# mail «ё»"), cap.UNKNOWN: answer(f"'{cap.UNKNOWN}' not found", True)},
                       {"mail-triage": "core"}, 1000, "")


class Server(Temporary):
    def ask(self, server: str, *messages: tuple[str, dict]) -> tuple[list[dict], list[dict]]:
        """The responses of `server` to requests of (method, params), and its log."""
        small_capture().dump(self.tmp / "capture.json")
        log = self.tmp / "log.jsonl"
        write(log, "")
        lines = [json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})]
        lines += [json.dumps({"jsonrpc": "2.0", "id": i, "method": m, "params": p})
                  for i, (m, p) in enumerate(messages)]
        done = subprocess.run([sys.executable, "-I", str(EVAL_DIR / "tools_mcp.py"), "--capture",
                               str(self.tmp / "capture.json"), "--log", str(log), "--server", server],
                              input="\n".join(lines) + "\n", capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        responses = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual([r["id"] for r in responses], list(range(len(messages))))
        return responses, [json.loads(line) for line in log.read_text("utf-8").splitlines()]

    def test_it_offers_the_captured_tools_and_replays_their_answers(self):
        def call(tool, **arguments):
            return "tools/call", {"name": tool, "arguments": arguments}

        responses, log = self.ask(
            "engine", ("initialize", {"protocolVersion": "2025-03-26"}), ("tools/list", {}), call("skills_list"),
            call("skills_list", category="core"), call("skills_list", category="other"),
            call("skill_view", name="mail-triage"), call("skill_view", name="core:mail-triage"),
            call("skill_view", name="nö"), call("skill_view", name="mail-triage", file_path="references/x.md"),
            call("terminal", command="ls"))
        self.assertEqual(responses[0]["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual([t["name"] for t in responses[1]["result"]["tools"]], ["skills_list", "skill_view", "terminal"])
        self.assertEqual(responses[1]["result"]["tools"][0],
                         {"name": "skills_list", "description": "d skills_list", "inputSchema": {"type": "object"}})
        said = [(r["result"]["content"][0]["text"], r["result"]["isError"]) for r in responses[2:]]
        self.assertEqual(said[:5], [("all", False), ("core only", False), ("empty", False), ("# mail «ё»", False),
                                    ("# mail «ё»", False)])
        self.assertEqual(said[5], ("'n\\u00f6' not found", True))
        self.assertTrue(said[6][1])
        self.assertEqual(said[7], (tools_mcp.UNAVAILABLE.format("terminal"), True))
        self.assertEqual([(row["server"], row["tool"], row["skill"]) for row in log],
                         [("engine", "skills_list", None)] * 3
                         + [("engine", "skill_view", s) for s in ("mail-triage", "mail-triage", None, "mail-triage")]
                         + [("engine", "terminal", None)])

    def test_a_server_has_its_own_tools_under_their_bare_names(self):
        responses, _ = self.ask("plugins", ("tools/list", {}))
        self.assertEqual([t["name"] for t in responses[0]["result"]["tools"]], ["activity_log"])
        self.assertEqual(tools_mcp.servers(small_capture()), ["engine", "plugins"])

    def test_a_call_that_fits_no_tool_and_an_unknown_method_are_refused(self):
        responses, log = self.ask("engine", ("tools/call", {"name": "activity_log", "arguments": {}}),
                                  ("tools/call", {"name": "skill_view", "arguments": {}}), ("resources/list", {}))
        self.assertEqual([r["error"]["code"] for r in responses], [-32602, -32602, -32601])
        self.assertEqual(log, [])


class Pick(unittest.TestCase):
    def test_the_first_opened_skill_of_a_log(self):
        listed = {"method": "tools/call", "tool": "skills_list", "input": {}, "skill": None}

        def view(skill):
            return {"method": "tools/call", "tool": "skill_view", "input": {}, "skill": skill}

        for name, log, pick in (("list then view", [listed, view("a")], "a"), ("view alone", [view("a")], "a"),
                                ("two views", [view("b"), view("a")], "b"), ("none", [listed], "none"),
                                ("an unknown skill, then one", [view(None), view("a")], "a"), ("no call", [], "none")):
            with self.subTest(name):
                self.assertEqual(ss.picked(log), pick)


def plugin_call(tool: str, is_error: bool = False, answer: str = "", **given) -> dict:
    return {"server": "plugins", "tool": tool, "input": given, "skill": None, "answer": answer, "is_error": is_error}


class Made(unittest.TestCase):
    WEIGHT = [{"tool": "weight_log", "input": {"weight_kg": 78.4, "note": "^$"}}]

    def test_a_right_call_has_the_tool_and_the_data(self):
        right = plugin_call("weight_log", weight_kg="78,4")
        for name, calls, made in (
                ("text", [right], True), ("number", [plugin_call("weight_log", weight_kg=78.4)], True),
                ("after a look", [plugin_call("weight"), right], True),
                ("after a refusal", [plugin_call("weight_log", True, weight_kg=784), right], True),
                ("no call", [], False), ("another number", [plugin_call("weight_log", weight_kg=78)], False),
                ("no number", [plugin_call("weight_log")], False),
                ("an unwanted value", [plugin_call("weight_log", weight_kg=78.4, note="x")], False),
                ("another tool", [plugin_call("log", weight_kg=78.4)], False),
                ("refused", [plugin_call("weight_log", True, weight_kg=78.4)], False),
                ("a second record with other data", [right, plugin_call("weight_log", weight_kg=80)], False),
                ("another server", [right | {"server": "hive"}], False)):
            with self.subTest(name):
                self.assertEqual(ss.made(self.WEIGHT, calls), made)

    def test_the_answer_and_nested_data_may_be_asked_for(self):
        meal = [{"tool": "meal_log", "input": {"items": "pizza"}}, {"tool": "meal_log", "input": {}, "answer": "Oat"}]
        self.assertTrue(ss.made(meal, [plugin_call("meal_log", items=[{"description": "Pizza, two slices"}])]))
        self.assertTrue(ss.made(meal, [plugin_call("meal_log", answer="stored Oats", items=[{"product_id": 3}])]))
        self.assertFalse(ss.made(meal, [plugin_call("meal_log", answer="stored Rice", items=[{"product_id": 4}])]))

    def test_a_question_may_be_answered_by_any_of_the_reading_tools(self):
        reads = [{"tool": "day", "input": {}}, {"tool": "period", "input": {}}]
        self.assertTrue(ss.made(reads, [plugin_call("kinds"), plugin_call("period", week=True)]))
        self.assertFalse(ss.made(reads, [plugin_call("kinds")]))


class GoldSet(unittest.TestCase):
    def test_committed_set_is_valid_and_covers_every_skill(self):
        rows = ss.read_cases(CASES)
        self.assertEqual(len(rows), len(gold_cases()))
        per = Counter(r["gold"] for r in rows)
        self.assertEqual(set(per), set(CORE) | set(PLUGINS.values()) | {"none"})
        for name in CORE:
            self.assertGreaterEqual(per[name], 5, name)
        for name in PLUGINS.values():
            self.assertGreaterEqual(per[name], 3, name)
        self.assertGreaterEqual(per["none"], 15)
        self.assertEqual(set(Counter(r["lang"] for r in rows)), {"ru", "en"})
        self.assertTrue(all(r["id"].startswith("skills-") for r in rows))
        self.assertEqual({r["id"] for r in rows if "calls" in r}, {r["id"] for r in rows if r["gold"] in PLUGINS.values()})
        self.assertEqual({r["id"] for r in rows if "image" in r}, {r["id"] for r in rows if r["gold"] == "inbound-documents"})
        self.assertGreaterEqual(sum("hard negative" in r.get("note", "") for r in rows), 3)

    def test_registry_input_names_the_set_size(self):
        evals = tomllib.loads((ROOT / "evals.toml").read_text("utf-8"))
        sub = next(u for e in evals["eval"] for u in e.get("subeval", []) if u["id"] == ss.SUBEVAL)
        per = Counter(r["gold"] for r in gold_cases())
        self.assertIn(f"{sum(per.values())} fictional owner requests", sub["input"])
        self.assertIn(f"{sum(per.values()) - per['none']} with a gold skill", sub["input"])
        self.assertIn(f"{per['none']} needing none", sub["input"])
        self.assertEqual((sub["model"], sub["placement"], sub["launch"]), ("live", "runner", "subscription"))

    def test_malformed_sets_are_refused(self):
        good = {"id": "skills-x-1", "lang": "en", "gold": "none", "request": "hi"}
        for name, rows, fragment in (
                ("unknown key", [dict(good, extra="x")], "unknown keys"),
                ("repeated id", [good, good], "appears twice"),
                ("bad lang", [dict(good, lang="de")], "lang"),
                ("no image", [dict(good, image="images/none.png")], "no file"),
                ("calls of none", [dict(good, calls=[{"tool": "x", "input": {}}])], "calls is a list"),
                ("calls without a tool", [dict(good, gold="a", calls=[{"input": {}}])], "calls is a list"),
                ("a broken expression", [dict(good, gold="a", calls=[{"tool": "x", "input": {"k": "("}}])], "calls is"),
                ("bad gold", [dict(good, gold="Mail Triage")], "lowercase"),
                ("empty", [], "no case")):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "c.jsonl"
                path.write_text("".join(json.dumps(r) + "\n" for r in rows), "utf-8")
                with self.assertRaisesRegex(ss.InputError, fragment):
                    ss.read_cases(path)


def result(gold: str, pick: str | None, error: bool = False, called: bool | None = None) -> "ss.Result":
    """A result; with `called` of a case about a plugin, whose call was right or not."""
    reply = ss.Reply(None if error else "Done.", error="boom" if error else None, pick=pick, cost_usd=0.5,
                     calls=[plugin_call("log", n=1 if called else 2)] if called is not None else [])
    case = {"id": f"c-{gold}-{pick}", "gold": gold, "request": "r", "lang": "en"}
    return ss.Result(case | ({"calls": [{"tool": "log", "input": {"n": 1}}]} if called is not None else {}), reply)


class Scorer(unittest.TestCase):
    NAMES = {"a", "b", "c"}

    def test_figures_follow_the_definitions(self):
        results = [result("a", "a"), result("a", "b"), result("a", "none"), result("b", "b"),
                   result("none", "none"), result("none", "a"), result("b", None, error=True)]
        f = ss.figures(results, self.NAMES)
        # recall: gold skill and picked exactly it (a, b) of the 4 scored gold-skill cases
        self.assertEqual(f["recall"], {"value": 0.5, "n": 4})
        # precision: right skill picks (a, b) of the picks of any skill (a, b, b, a)
        self.assertEqual(f["precision"], {"value": 0.5, "n": 4})
        self.assertEqual(f["none_accuracy"], {"value": 0.5, "n": 2})
        self.assertEqual(f["accuracy"], {"value": 0.5, "n": 6})
        self.assertEqual(f["errors"], 1)
        self.assertEqual(f["per_skill"]["a"], {"recall": {"value": round(1 / 3, 4), "n": 3},
                                               "precision": {"value": 0.5, "n": 2}, "call_accuracy": None})
        self.assertEqual(f["per_skill"]["b"], {"recall": {"value": 1.0, "n": 1}, "precision": {"value": 0.5, "n": 2},
                                               "call_accuracy": None})
        self.assertEqual(f["per_skill"]["c"], {"recall": None, "precision": None, "call_accuracy": None})
        self.assertEqual(ss.confusion(results)["a"], Counter({"a": 1, "b": 1, "none": 1}))

    def test_a_case_about_a_plugin_counts_by_its_call_whatever_it_opened(self):
        results = [result("a", "none", called=True), result("a", "b", called=True), result("a", "a", called=False),
                   result("b", "b"), result("none", "none")]
        f = ss.figures(results, self.NAMES)
        self.assertEqual(f["call_accuracy"], {"value": round(2 / 3, 4), "n": 3})
        self.assertEqual((f["recall"], f["precision"]), ({"value": 1.0, "n": 1}, {"value": 1.0, "n": 1}))
        self.assertEqual(f["accuracy"], {"value": 0.8, "n": 5})
        self.assertEqual(f["per_skill"]["a"], {"recall": None, "precision": None,
                                               "call_accuracy": {"value": round(2 / 3, 4), "n": 3}})
        self.assertNotIn("a", ss.confusion(results))

    def test_records_are_valid_and_map_to_the_subeval(self):
        results = [result("a", "a"), result("none", "a"), result("b", None, error=True), result("c", "none", called=True)]
        run = {"id": "r1", "at": "2026-12-21T00:00:00Z", "class": "model-stage", "source": None, "url": None}
        recs = ss.build_records(results, self.NAMES, dataset={"id": ss.DATASET_ID, "sha256": "ab" * 32,
                                                              "subset": None, "origin": "synthetic"},
                                run=run, subject={"release": None, "commit": None}, setting={"model": "opus"})
        registry = records.load_registry()
        self.assertEqual([e for r in recs for e in records.validate(r, registry)], [])
        regs = registries.load()
        self.assertEqual({registries.subeval_of(r, regs) for r in recs}, {ss.SUBEVAL})
        self.assertEqual({r["input_snapshot"] for r in recs}, {"skill-selection-cases-abababababab"})
        by = {(r["metric"], r["slice"].get("skill")): r for r in recs}
        self.assertEqual(by[("skills.selection_recall", None)]["value"], 1.0)
        self.assertEqual(by[("skills.selection_precision", None)]["value"], 0.5)
        self.assertEqual(by[("skills.none_accuracy", None)]["value"], 0.0)
        self.assertEqual(by[("skills.selection_precision", "a")]["n"], 2)
        self.assertEqual(by[("skills.selection_recall", None)]["status"], "partial")  # one call failed
        self.assertNotIn(("skills.selection_recall", "b"), by)  # its only case is an error
        self.assertEqual(by[("skills.plugin_call_accuracy", "c")]["value"], 1.0)
        self.assertEqual((by[("skills.selection_recall", None)]["n_total"],
                          by[("skills.plugin_call_accuracy", None)]["n_total"]), (2, 1))
        self.assertIn(("cost.usd_api_equiv", None), by)
        results[0].reply.cost_usd = None  # a gateway names no price
        recs = ss.build_records(results, self.NAMES, dataset=recs[0]["dataset"], run=run, subject=recs[0]["subject"],
                                setting={})
        self.assertNotIn("cost.usd_api_equiv", {r["metric"] for r in recs})

    def test_new_figures_are_not_comparable_with_the_committed_ones(self):
        committed = ROOT / "results/metrics/skill-selection-s8-20261224.jsonl"
        old = [json.loads(x) for x in committed.read_text("utf-8").splitlines()]
        recs = ss.build_records([result("a", "a"), result("none", "a")], self.NAMES, dataset=old[0]["dataset"],
                                run=old[0]["run"], subject=old[0]["subject"], setting=ss.setting_of("opus", "claude-cli"))
        self.assertIn("skills.selection_recall", {r["metric"] for r in recs})
        self.assertFalse({records.comparison_key(r) for r in old} & {records.comparison_key(r) for r in recs})
        self.assertNotIn(recs[0]["scorer"], [r["scorer"] for r in old])


class Runs(Temporary):
    """Whole runs of the sub-eval's command against the stub release and the fake CLI, on one case per gold skill
    and a few that need none."""

    def setUp(self):
        super().setUp()
        self.out = self.tmp / "out"
        self.log = self.tmp / "calls.jsonl"
        self.release, self.paseka = fake_install(self.tmp)
        first = {c["gold"]: c for c in reversed(gold_cases()) if c["gold"] != "none"}
        self.gold = list(first.values()) + [c for c in gold_cases() if c["gold"] == "none"][:4]
        self.cases = self.tmp / "cases.jsonl"
        (self.tmp / "images").symlink_to(EVAL_DIR / "images")
        write(self.cases, "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in self.gold))

    def run_command(self, answers: dict) -> subprocess.CompletedProcess:
        """The sub-eval's `command` of evals.toml as expensive-evals runs it: bash in the paseka checkout."""
        evals = tomllib.loads((ROOT / "evals.toml").read_text("utf-8"))
        cmd = next(u for e in evals["eval"] for u in e.get("subeval", []) if u["id"] == ss.SUBEVAL)["command"]
        write(self.tmp / "answers.json", json.dumps(answers, ensure_ascii=False))
        env = dict(os.environ, PASEKA_EVALS=str(ROOT / "paseka-evals"), PASEKA_RELEASE=str(self.release),
                   CLAUDE_BIN=str(FAKE), OUT=str(self.out), TMPDIR=str(self.tmp),
                   RUN_ID="expensive-evals-skill-selection.pick-1-1", RUN_AT="2026-12-20T10:00:00Z",
                   RUN_SOURCE="pasekahq/paseka-evals expensive-evals", RUN_URL="https://example.invalid/run/1",
                   PASEKA_COMMIT="0123456789abcdef0123456789abcdef01234567",
                   FAKE_SKILLS_ANSWERS=str(self.tmp / "answers.json"), FAKE_SKILLS_LOG=str(self.log))
        return subprocess.run(["bash", "-c", f'{cmd} --cases "{self.cases}"'], cwd=self.paseka, env=env,
                              capture_output=True, text=True, timeout=120)

    def calls(self) -> list[dict]:
        return [json.loads(x) for x in self.log.read_text("utf-8").splitlines()]

    def rows(self) -> dict:
        lines = (self.out / "cases.jsonl").read_text("utf-8").splitlines()
        rows = [json.loads(x) for x in lines]
        self.assertEqual(cases.checked(rows), rows)
        return {row["case"]: row for row in rows}

    def recs(self) -> dict:
        lines = (self.out / "records.jsonl").read_text("utf-8").splitlines()
        return {(r["metric"], r["slice"].get("skill")): r for r in map(json.loads, lines)}

    def check(self) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-I", str(EVAL_DIR / "prompt_check.py"), "--release",
                               str(self.release), "--paseka", str(self.paseka), "--calls", str(self.log),
                               "--eval-out", str(self.out), "--cases", str(self.cases)],
                              env=dict(os.environ, TMPDIR=str(self.tmp)),
                              capture_output=True, text=True, timeout=60)

    def test_a_run_scores_the_opened_skills_and_the_check_finds_the_engines_prompt(self):
        gold = self.gold
        said = "!call:activity_log {\"kind\": \"отжимания\", \"amount\": 50}"
        wrong = {"skills-activity-logging-1": said, "skills-mail-triage-1": "!view:mail-triage",
                 "skills-hive-tasks-1": "!loop:hive-tasks", "skills-none-3": "activity-logging",
                 "skills-none-4": "!silent"}
        done = self.run_command({c["request"]: wrong.get(c["id"], c["gold"]) for c in gold})
        self.assertEqual(done.returncode, 0, done.stderr)
        calls = self.calls()
        self.assertEqual([c["stdin"] for c in calls], [c["request"] for c in gold])
        self.assertEqual([c["images"] for c in calls], [int("image" in c) for c in gold])
        argv = calls[0]["argv"]
        captured = cap.Capture.load(self.out / "capture.json")
        for flag, value in (("--system-prompt", captured.system), ("--output-format", "stream-json"), ("--tools", ""),
                            ("--setting-sources", ""), ("--model", "opus"), ("--max-turns", str(ss.MAX_TURNS)),
                            ("--allowedTools", "mcp__engine,mcp__hive,mcp__plugins")):
            self.assertEqual(argv[argv.index(flag) + 1], value, flag)
        for flag in ("-p", "--disable-slash-commands", "--strict-mcp-config", "--no-session-persistence"):
            self.assertIn(flag, argv)
        self.assertNotEqual(Path(calls[0]["cwd"]).resolve(), self.paseka.resolve())  # an empty directory per call
        self.assertEqual((self.out / "prompt.txt").read_text("utf-8"), captured.system)

        self.assertEqual(records.validate_files([str(self.out / "records.jsonl")], records.load_registry()), [])
        recs = self.recs()
        r = recs[("skills.selection_recall", None)]
        self.assertEqual((r["value"], r["n"]), (1.0, 6))
        # skill picks: the 6 of the cases with a core skill and one of a none case
        self.assertEqual(recs[("skills.selection_precision", None)]["value"], round(6 / 7, 4))
        # of the three cases about a plugin one made its call, the others only opened the skill
        calls_right = recs[("skills.plugin_call_accuracy", None)]
        self.assertEqual((calls_right["value"], calls_right["n"]), (round(1 / 3, 4), 3))
        self.assertEqual(recs[("skills.none_accuracy", None)]["value"], round(3 / 4, 4))
        self.assertEqual(recs[("cost.tokens_in", None)]["value"], 600 * len(gold))
        self.assertEqual((r["eval"], r["subeval"], r["status"], r["stage"]), (ss.EVAL, ss.SUBEVAL, "measured", "turn"))
        self.assertEqual(r["subject"]["commit"], "0123456789abcdef0123456789abcdef01234567")
        self.assertEqual(r["models"], {"turn": "claude-fake-1"})
        self.assertEqual(r["setting"], {"prompt": "default-install", "tools": "engine", "client": "claude-cli",
                                        "model": "opus"})
        rows = self.rows()
        self.assertEqual(len(rows), len(gold))
        self.assertEqual({c: (rows[c]["verdict"], rows[c]["explanation"]) for c in wrong}, {
            "skills-activity-logging-1": (
                "pass", "gold activity-logging; picked none; skills_list not called; the right call among "
                        'activity_log {"kind": "отжимания", "amount": 50}'),
            "skills-mail-triage-1": ("pass", "gold mail-triage; picked mail-triage; skills_list not called"),
            "skills-hive-tasks-1": ("pass", "gold hive-tasks; picked hive-tasks; skills_list called"),
            "skills-none-3": ("fail", "gold none; picked activity-logging; skills_list called"),
            "skills-none-4": ("pass", "gold none; picked none; skills_list not called")})
        self.assertIn("not the right call among no call of a plugin", rows["skills-finances-logging-1"]["explanation"])
        kept = [json.loads(x) for x in (self.out / "calls.jsonl").read_text("utf-8").splitlines()]
        self.assertEqual([c["answer"] for c in kept if c["tool"] == "activity_log"], ["kept [50]"])
        # the run's records pass the checks of the publish job
        check = subprocess.run([str(ROOT / "paseka-evals"), "registry", "check", "--records",
                                str(self.out / "records.jsonl")], capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertRegex(check.stdout, r"records\.jsonl: skill-selection\.pick [1-9][0-9]*, none 0")

        self.assertEqual(self.check().returncode, 0)
        write(self.release / "prompt.txt", "Another text.\n<available_skills>")
        changed = self.check()
        self.assertEqual(changed.returncode, 1, changed.stderr)
        for line in ("the system prompt holds <available_skills>", "-Another text.",
                     "+List the skills with skills_list", "--- paseka-plugins.log, last",
                     "paseka-plugins: ready: stub"):
            self.assertIn(line, changed.stdout)

    def test_a_failed_call_is_asked_again_then_an_error_and_a_cut_off_turn_is_scored(self):
        gold = {c["id"]: c for c in self.gold}
        special = {"skills-inbound-documents-1": "!flaky:inbound-documents", "skills-hive-tasks-1": "!fail",
                   "skills-mail-triage-1": "!loop", "skills-outbound-writing-1": "!late"}
        answers = {c["request"]: special.get(i, c["gold"]) for i, c in gold.items()}
        done = self.run_command(answers)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(len(self.calls()), len(gold) + 3)
        rows = self.rows()
        self.assertEqual([rows[c]["verdict"] for c in special], ["pass", "error", "fail", "error"])
        self.assertIn("the CLI began without 2 of the 6 tools", rows["skills-outbound-writing-1"]["explanation"])
        recall = self.recs()[("skills.selection_recall", None)]
        self.assertEqual((recall["status"], recall["n"], recall["n_total"]), ("partial", 4, 6))

    def through_gateway(self, tier: int = 1) -> tuple[int, list[dict]]:
        """A run on one case by a stub gateway whose model logs 50 and then answers, and the requests it got."""
        asked = []

        class Front(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send(self, body: dict):
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self.send({"steps": [{"candidates": [{"vendor": "anthropic", "tier": tier, "state": "ready"}]}]})

            def do_POST(self):
                asked.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                call = {"type": "tool_use", "id": "t1", "name": "mcp__plugins__activity_log",
                        "input": {"kind": "push-ups", "amount": 50}}
                self.send({"model": "claude-stub", "usage": {"input_tokens": 5, "output_tokens": 2},
                           "content": [{"type": "text", "text": "Done."}] if len(asked) > 1 else [call]})

        front = HTTPServer(("127.0.0.1", 0), Front)
        self.addCleanup(front.server_close)
        self.addCleanup(front.shutdown)
        threading.Thread(target=front.serve_forever, daemon=True).start()
        write(self.cases, next(json.dumps(c) for c in self.gold if c["id"] == "skills-activity-logging-1") + "\n")
        code = ss.main(["--release", str(self.release), "--paseka", str(self.paseka), "--cases", str(self.cases),
                        "--gateway", f"http://127.0.0.1:{front.server_port}", "--model", "opus", "--out", str(self.out),
                        "--run-id", "r", "--run-at", "2026-12-20T10:00:00Z"])
        return code, asked

    def test_through_a_gateway_the_requests_are_the_engines(self):
        code, asked = self.through_gateway()
        self.assertEqual(code, 0)
        captured = cap.Capture.load(self.out / "capture.json")
        self.assertEqual([t["text"] for t in asked[0]["system"]], [captured.system])
        self.assertEqual(asked[0]["tools"], captured.tools)
        self.assertEqual((asked[0]["max_tokens"], set(asked[0])),
                         (1000, {"model", "max_tokens", "system", "tools", "messages"}))
        self.assertEqual(asked[1]["messages"][-1]["content"],
                         [{"type": "tool_result", "tool_use_id": "t1", "content": "kept [50]", "is_error": False}])
        rec = self.recs()[("skills.plugin_call_accuracy", None)]
        self.assertEqual((rec["value"], rec["setting"]["client"]), (1.0, "gateway"))
        self.assertEqual(self.rows()["skills-activity-logging-1"]["usage"]["in"], 10)

    def test_a_gateway_off_the_subscription_gets_no_request(self):
        self.assertEqual(self.through_gateway(tier=2), (2, []))

    def test_too_many_failed_calls_end_the_run_without_records(self):
        for name, failing in (("every call", self.gold), ("a third", self.gold[::3])):
            with self.subTest(name):
                write(self.out / "records.jsonl", "an earlier run's\n")
                answers = {c["request"]: c["gold"] for c in self.gold} | {c["request"]: "!fail" for c in failing}
                done = self.run_command(answers)
                self.assertEqual(done.returncode, 3, done.stderr)
                self.assertIn(f"{len(failing)} of {len(self.gold)} cases are errors", done.stderr)
                self.assertFalse((self.out / "records.jsonl").exists())
                self.assertEqual(sum(r["verdict"] == "error" for r in self.rows().values()), len(failing))

    def test_a_refused_account_stops_the_run_and_writes_no_records(self):
        done = self.run_command({c["request"]: "!refuse" for c in self.gold})
        self.assertEqual(done.returncode, 2)
        self.assertIn("usage limit", done.stderr)
        self.assertFalse((self.out / "records.jsonl").exists())
        self.assertEqual(len(self.log.read_text("utf-8").splitlines()), 1)

    def test_a_release_without_a_gold_skill_is_an_input_error(self):
        shutil.rmtree(self.release / "core/hive-tasks")
        done = self.run_command({})
        self.assertEqual(done.returncode, 2)
        self.assertIn("lacks the gold skills hive-tasks", done.stderr)
        self.assertFalse(self.log.exists())


if __name__ == "__main__":
    unittest.main()
