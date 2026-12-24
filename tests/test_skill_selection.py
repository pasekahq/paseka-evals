"""The skill-selection eval: catalog and index, the answer parser, the scorer, and whole runs through a fake
Claude Code CLI (tests/fake_claude_skills.py), so no model is called."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from collections import Counter
from pathlib import Path

from evals_fixtures import ROOT  # puts the checkout root on sys.path

from evals import cases, records, registries  # noqa: E402

SCRIPT = ROOT / "skill-selection" / "skill_selection.py"
CASES = ROOT / "skill-selection" / "cases.jsonl"
FAKE = Path(__file__).resolve().parent / "fake_claude_skills.py"
CORE_DIR = Path("crates/core/src/plugins/core_skills")
spec = importlib.util.spec_from_file_location("skill_selection", SCRIPT)
ss = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ss)

CORE = ("outbound-writing", "hive-tasks", "mail-triage", "inbound-documents", "daily-briefings", "grounded-search")
PLUGINS = {"activity": "activity-logging", "finances": "finances-logging", "nutrition": "nutrition-logging"}

# crates/engine/tests/fixtures/prompt/skills-index.txt of pasekahq/paseka: the index the engine renders
ENGINE_INDEX = """\
## Skills (mandatory)
Before replying, scan the skills below. If a skill matches or is even partially relevant to your task, you MUST \
load it with skill_view(name) and follow its instructions. Err on the side of loading — it is always better to \
have context you don't need than to miss critical steps, pitfalls, or established workflows. Skills contain \
specialized knowledge — API endpoints, tool-specific commands, and proven workflows that outperform \
general-purpose approaches. Load the skill even if you think you could handle the task with basic tools like \
web_search or terminal. Skills also encode the user's preferred approach, conventions, and quality standards for \
tasks like code review, planning, and testing — load them even for tasks you already know how to do, because the \
skill defines how it should be done here.
After difficult/iterative tasks, offer to save as a skill. If a skill you loaded was missing steps, had wrong \
commands, or needed pitfalls you discovered, update it before finishing.

<available_skills>
  garden:
    - compost-heap: Turn the compost heap every two weeks.
  household: Errands, lists and the weekly routine.
    - grocery-list: Keep the shared grocery list sorted by aisle.
    - laundry
    - meal-plan: Plan the meals of the coming week from what is in the pan...
  notes/archive:
    - diary: Add one line to the household diary each evening.
  standalone:
    - standalone: A skill outside any category.
</available_skills>

Only proceed without loading a skill if genuinely none are relevant to the task."""


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, "utf-8")


def skill_md(name: str, description: str) -> str:
    return f"---\nname: {name}\ndescription: {description}\n---\n\n# {name}\n\nBody.\n"


def fake_paseka(root: Path, core: tuple = (), plugins: dict | None = None) -> Path:
    """A paseka checkout with the given core skills and plugin skills (plugin to skill name)."""
    for name in core:
        write(root / CORE_DIR / name / "SKILL.md", skill_md(name, f"The {name} skill of the core, for its own tasks."))
    for plugin, name in (plugins or {}).items():
        write(root / "plugins" / plugin / "skills" / name / "SKILL.md",
              skill_md(name, f"Log the owner's {plugin} with the {plugin} plugin's tools; the program counts."))
        write(root / "plugins" / plugin / "plugin.toml", "name = 'x'\n")
    return root


def gold_cases() -> list[dict]:
    return [json.loads(line) for line in CASES.read_text("utf-8").splitlines() if line.strip()]


class Catalog(unittest.TestCase):
    def test_frontmatter_scalars(self):
        text = ("---\nname: 'mail-triage'\ndescription: >\n  Sort the inbox,\n  draft replies.\nother: \"a \\u00e9\"\n"
                "plain: one\n  two\n---\nbody: not read\n")
        self.assertEqual(ss.frontmatter(text), {"name": "mail-triage", "description": "Sort the inbox, draft replies.",
                                                "other": "a é", "plain": "one two"})
        self.assertEqual(ss.frontmatter("# no frontmatter\n"), {})
        self.assertEqual(ss.frontmatter("---\nname: x\n"), {})

    def test_index_matches_the_engine_fixture(self):
        meal = "Plan the meals of the coming week from what is in the pantry and the fridge."
        skills = [ss.Skill("compost-heap", ss._index_description("Turn the compost heap every two weeks."), "garden", ""),
                  ss.Skill("meal-plan", ss._index_description(meal), "household", ""),
                  ss.Skill("laundry", ss._index_description(""), "household", ""),
                  ss.Skill("grocery-list", ss._index_description("'Keep the shared grocery list sorted by aisle.'"),
                           "household", ""),
                  ss.Skill("diary", "Add one line to the household diary each evening.", "notes/archive", ""),
                  ss.Skill("standalone", "A skill outside any category.", "standalone", "")]
        got = ss.index(skills, {"household": "Errands, lists and the weekly routine."})
        self.assertEqual(got, ENGINE_INDEX)
        self.assertEqual(ss.index([], {}), "")

    def test_catalog_of_a_checkout_core_and_plugins(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = fake_paseka(Path(tmp), ("mail-triage",), {"activity": "activity-logging"})
            write(root / "plugins" / "activity" / "skills" / "DESCRIPTION.md", "---\ndescription: Sport.\n---\n")
            write(root / "plugins" / "empty" / "plugin.toml", "")
            skills, categories = ss.catalog(root)
        self.assertEqual([(s.name, s.category, s.path) for s in skills],
                         [("mail-triage", "core", f"{CORE_DIR}/mail-triage/SKILL.md"),
                          ("activity-logging", "plugin-activity",
                           "plugins/activity/skills/activity-logging/SKILL.md")])
        self.assertEqual(skills[1].description, "Log the owner's activity with the activity plugin's tools...")
        self.assertEqual(len(skills[1].description), ss.DESC_LIMIT)
        self.assertEqual(categories, {"plugin-activity": "Sport."})
        prompt = ss.system_prompt(skills, categories)
        self.assertIn("  plugin-activity: Sport.\n    - activity-logging: Log the owner's", prompt)
        self.assertIn("  core:\n    - mail-triage: The mail-triage skill", prompt)
        self.assertTrue(prompt.endswith(ss.ASK))

    def test_a_skill_without_a_name_takes_its_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            write(Path(tmp) / CORE_DIR / "hive-tasks" / "SKILL.md", "---\ndescription: Tasks.\n---\n")
            skills, _ = ss.catalog(Path(tmp))
        self.assertEqual((skills[0].name, skills[0].description), ("hive-tasks", "Tasks."))

    def test_core_skills_fall_back_to_the_top_skills_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            write(Path(tmp) / "skills" / "hive-tasks" / "SKILL.md", skill_md("hive-tasks", "Tasks."))
            skills, _ = ss.catalog(Path(tmp))
            self.assertEqual([(s.name, s.category, s.path) for s in skills],
                             [("hive-tasks", "core", "skills/hive-tasks/SKILL.md")])
            write(Path(tmp) / CORE_DIR / "mail-triage" / "SKILL.md", skill_md("mail-triage", "Mail."))
            skills, _ = ss.catalog(Path(tmp))
        self.assertEqual([s.name for s in skills], ["mail-triage"])  # the crate's tree wins

    def test_frontmatter_of_a_core_skill_with_metadata(self):
        text = ("---\nname: mail-triage\ndescription: When sorting the inbox, summarizing or drafting replies.\n"
                "version: 1.0.0\nmetadata:\n  paseka:\n    layer: core\n    tags: [mail, inbox]\n---\n# Mail\n")
        fm = ss.frontmatter(text)
        self.assertEqual((fm["name"], fm["description"]),
                         ("mail-triage", "When sorting the inbox, summarizing or drafting replies."))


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
                ("bad gold", [dict(good, gold="Mail Triage")], "lowercase"),
                ("empty", [], "no case")):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "c.jsonl"
                path.write_text("".join(json.dumps(r) + "\n" for r in rows), "utf-8")
                with self.assertRaisesRegex(ss.InputError, fragment):
                    ss.read_cases(path)


class Answers(unittest.TestCase):
    NAMES = {"mail-triage", "hive-tasks"}

    def test_parse(self):
        for text, pick in (("mail-triage", "mail-triage"), ("  `hive-tasks`\n", "hive-tasks"), ("**none**", "none"),
                           ("None.", "none"), ("\n\nmail-triage\nbecause the inbox", "mail-triage"),
                           ('skill_view("hive-tasks")', "hive-tasks"), ("skill_view(name='mail-triage')", "mail-triage"),
                           ("«mail-triage»", "mail-triage"), ("Mail-Triage", "mail-triage"),
                           ("I would load mail-triage", None), ("grounded-search", None), ("", None), (None, None),
                           ("mail-triage, hive-tasks", None)):
            with self.subTest(text=text):
                self.assertEqual(ss.parse_answer(text, self.NAMES), pick)


def result(gold: str, pick: str | None, error: bool = False) -> "ss.Result":
    reply = ss.Reply(None if error else (pick or "???"), error="boom" if error else None)
    return ss.Result({"id": f"c-{gold}-{pick}", "gold": gold, "request": "r", "lang": "en"}, reply, pick)


class Scorer(unittest.TestCase):
    NAMES = {"a", "b", "c"}

    def test_figures_follow_the_definitions(self):
        results = [result("a", "a"), result("a", "b"), result("a", "none"), result("a", None),
                   result("b", "b"), result("none", "none"), result("none", "a"), result("none", None),
                   result("b", None, error=True)]
        f = ss.figures(results, self.NAMES)
        # recall: gold skill and picked exactly it (a, b) of the 5 scored gold-skill cases
        self.assertEqual(f["recall"], {"value": 0.4, "n": 5})
        # precision: right skill picks (a, b) of the picks of any skill (a, b, b, a)
        self.assertEqual(f["precision"], {"value": 0.5, "n": 4})
        self.assertEqual(f["none_accuracy"], {"value": round(1 / 3, 4), "n": 3})
        self.assertEqual(f["accuracy"], {"value": 0.375, "n": 8})
        self.assertEqual((f["invalid"], f["errors"]), (2, 1))
        self.assertEqual(f["per_skill"]["a"], {"recall": {"value": 0.25, "n": 4}, "precision": {"value": 0.5, "n": 2}})
        self.assertEqual(f["per_skill"]["b"], {"recall": {"value": 1.0, "n": 1}, "precision": {"value": 0.5, "n": 2}})
        self.assertEqual(f["per_skill"]["c"], {"recall": None, "precision": None})
        self.assertEqual(ss.confusion(results)["a"], Counter({"a": 1, "b": 1, "none": 1, "invalid": 1}))

    def test_records_are_valid_and_map_to_the_subeval(self):
        results = [result("a", "a"), result("none", "a"), result("b", None, error=True)]
        run = {"id": "r1", "at": "2026-12-21T00:00:00Z", "class": "model-stage", "source": None, "url": None}
        recs = ss.build_records(results, [{"id": "x", "gold": "d"}], 4, self.NAMES,
                                dataset={"id": ss.DATASET_ID, "sha256": "ab" * 32, "subset": "without d",
                                         "origin": "synthetic"},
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
        self.assertEqual(by[("skills.skipped_cases", None)]["value"], 1)
        self.assertEqual(by[("skills.selection_recall", None)]["status"], "partial")  # one call failed
        self.assertNotIn(("skills.selection_recall", "b"), by)  # its only case is an error


class Runs(unittest.TestCase):
    """Whole runs of the script against a fake paseka checkout and the fake CLI."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.out = self.tmp / "out"
        self.log = self.tmp / "calls.jsonl"

    def answers(self, mapping: dict) -> Path:
        path = self.tmp / "answers.json"
        path.write_text(json.dumps(mapping, ensure_ascii=False), "utf-8")
        return path

    def run_command(self, paseka: Path, answers: dict) -> subprocess.CompletedProcess:
        """The sub-eval's `command` of evals.toml as expensive-evals runs it: bash in the paseka checkout."""
        evals = tomllib.loads((ROOT / "evals.toml").read_text("utf-8"))
        cmd = next(u for e in evals["eval"] for u in e.get("subeval", []) if u["id"] == ss.SUBEVAL)["command"]
        env = dict(os.environ, PASEKA_EVALS=str(ROOT / "paseka-evals"), CLAUDE_BIN=str(FAKE), OUT=str(self.out),
                   RUN_ID="expensive-evals-skill-selection.pick-1-1", RUN_AT="2026-12-20T10:00:00Z",
                   RUN_SOURCE="pasekahq/paseka-evals expensive-evals", RUN_URL="https://example.invalid/run/1",
                   PASEKA_COMMIT="0123456789abcdef0123456789abcdef01234567",
                   FAKE_SKILLS_ANSWERS=str(self.answers(answers)), FAKE_SKILLS_LOG=str(self.log))
        return subprocess.run(["bash", "-c", cmd], cwd=paseka, env=env, capture_output=True, text=True, timeout=120)

    def rows(self) -> list[dict]:
        return [json.loads(x) for x in (self.out / "cases.jsonl").read_text("utf-8").splitlines()]

    def recs(self) -> dict:
        lines = (self.out / "records.jsonl").read_text("utf-8").splitlines()
        return {(r["metric"], r["slice"].get("skill")): r for r in map(json.loads, lines)}

    def test_plugins_only_checkout_skips_core_cases_and_scores_the_rest(self):
        paseka = fake_paseka(self.tmp / "paseka", (), PLUGINS)
        gold = gold_cases()
        wrong = {"skills-activity-logging-1": "finances-logging", "skills-none-3": "activity-logging",
                 "skills-none-4": "I'd rather just answer"}
        answers = {c["request"]: wrong.get(c["id"], c["gold"]) for c in gold}
        done = self.run_command(paseka, answers)
        self.assertEqual(done.returncode, 0, done.stderr)
        ran = [c for c in gold if c["gold"] == "none" or c["gold"] in PLUGINS.values()]
        calls = [json.loads(x) for x in self.log.read_text("utf-8").splitlines()]
        self.assertEqual(len(calls), len(ran))
        argv = calls[0]["argv"]
        for flag in ("-p", "--disable-slash-commands", "--strict-mcp-config", "--no-session-persistence"):
            self.assertIn(flag, argv)
        self.assertEqual(argv[argv.index("--output-format") + 1], "json")
        self.assertEqual(argv[argv.index("--tools") + 1], "")
        self.assertEqual(argv[argv.index("--setting-sources") + 1], "")
        self.assertEqual(argv[argv.index("--model") + 1], "opus")
        system = argv[argv.index("--system-prompt") + 1]
        self.assertIn("    - nutrition-logging: ", system)
        self.assertNotIn("mail-triage", system)
        self.assertNotEqual(Path(calls[0]["cwd"]).resolve(), paseka.resolve())  # an empty directory per call

        self.assertEqual(records.validate_files([str(self.out / "records.jsonl")], records.load_registry()), [])
        recs = self.recs()
        n_skill = len(ran) - sum(c["gold"] == "none" for c in ran)
        n_none = len(ran) - n_skill
        self.assertEqual(recs[("skills.selection_recall", None)]["value"], round((n_skill - 1) / n_skill, 4))
        self.assertEqual(recs[("skills.selection_recall", None)]["n"], n_skill)
        # skill picks: every right gold-skill case but one, plus the wrong one and a none case picking a skill
        self.assertEqual(recs[("skills.selection_precision", None)]["value"], round((n_skill - 1) / (n_skill + 1), 4))
        self.assertEqual(recs[("skills.none_accuracy", None)]["value"], round((n_none - 2) / n_none, 4))
        self.assertEqual(recs[("skills.invalid_answers", None)]["value"], 1)
        self.assertEqual(recs[("skills.skipped_cases", None)]["value"], len(gold) - len(ran))
        self.assertEqual(recs[("cost.tokens_in", None)]["value"], 600 * len(ran))
        r = recs[("skills.selection_recall", None)]
        self.assertEqual((r["eval"], r["subeval"], r["status"], r["stage"]), (ss.EVAL, ss.SUBEVAL, "measured", "turn"))
        self.assertEqual(r["dataset"]["subset"], "without " + ",".join(sorted(CORE)))
        self.assertEqual(r["subject"]["commit"], "0123456789abcdef0123456789abcdef01234567")
        self.assertEqual(r["models"], {"turn": "claude-fake-1"})
        rows = self.rows()
        self.assertEqual(cases.checked(rows), rows)
        by = {row["case"]: row for row in rows}
        self.assertEqual(len(by), len(ran))
        self.assertEqual(by["skills-activity-logging-1"]["verdict"], "fail")
        self.assertEqual(by["skills-activity-logging-1"]["explanation"], "gold activity-logging; picked finances-logging")
        self.assertEqual(by["skills-none-4"]["explanation"], "gold none; picked an invalid answer")
        self.assertEqual(by["skills-none-1"]["verdict"], "pass")
        summary = (self.out / "summary.md").read_text("utf-8")
        self.assertIn("| activity-logging | ", summary)
        self.assertIn("Skipped: skills-outbound-writing-1", summary)
        self.assertTrue((self.out / "prompt.txt").read_text("utf-8").startswith("## Skills (mandatory)"))
        # the run's records pass the checks of the publish job
        check = subprocess.run([str(ROOT / "paseka-evals"), "registry", "check", "--records",
                                str(self.out / "records.jsonl")], capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertRegex(check.stdout, r"records\.jsonl: skill-selection\.pick [1-9][0-9]*, none 0")

    def test_full_catalog_runs_every_case(self):
        paseka = fake_paseka(self.tmp / "paseka", CORE, PLUGINS)
        done = self.run_command(paseka, {c["request"]: c["gold"] for c in gold_cases()})
        self.assertEqual(done.returncode, 0, done.stderr)
        recs = self.recs()
        for metric in ("skills.selection_recall", "skills.selection_precision", "skills.none_accuracy",
                       "skills.selection_accuracy"):
            self.assertEqual(recs[(metric, None)]["value"], 1.0, metric)
        self.assertEqual(recs[("skills.skipped_cases", None)]["value"], 0)
        self.assertIsNone(recs[("skills.selection_recall", None)]["dataset"]["subset"])
        self.assertEqual(len(self.rows()), len(gold_cases()))

    def test_a_failed_call_is_asked_again_then_an_error(self):
        paseka = fake_paseka(self.tmp / "paseka", (), {"activity": "activity-logging"})
        gold = {c["id"]: c for c in gold_cases()}
        answers = {gold["skills-activity-logging-1"]["request"]: "!flaky:activity-logging",
                   gold["skills-activity-logging-2"]["request"]: "!fail"}
        done = self.run_command(paseka, answers)
        self.assertEqual(done.returncode, 0, done.stderr)
        by = {row["case"]: row for row in self.rows()}
        self.assertEqual(by["skills-activity-logging-1"]["verdict"], "pass")
        self.assertEqual(by["skills-activity-logging-2"]["verdict"], "error")
        recs = self.recs()
        self.assertEqual(recs[("skills.selection_recall", None)]["status"], "partial")
        self.assertEqual(recs[("skills.selection_recall", None)]["n"],
                         sum(c["gold"] == "activity-logging" for c in gold.values()) - 1)

    def test_a_refused_account_stops_the_run_and_writes_no_records(self):
        paseka = fake_paseka(self.tmp / "paseka", (), PLUGINS)
        done = self.run_command(paseka, {c["request"]: "!refuse" for c in gold_cases()})
        self.assertEqual(done.returncode, 2)
        self.assertIn("usage limit", done.stderr)
        self.assertFalse((self.out / "records.jsonl").exists())
        self.assertEqual(len(self.log.read_text("utf-8").splitlines()), 1)

    def test_a_checkout_without_skills_is_an_input_error(self):
        (self.tmp / "paseka").mkdir()
        done = self.run_command(self.tmp / "paseka", {})
        self.assertEqual(done.returncode, 2)
        self.assertIn("no crates/core/src/plugins/core_skills/*/SKILL.md, skills/*/SKILL.md or plugins", done.stderr)


if __name__ == "__main__":
    unittest.main()
