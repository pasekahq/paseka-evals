"""`paseka-evals plan`, `ceiling` and `workflows check` on synthetic registries, usage answers and workflows."""

import contextlib
import io
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from evals_fixtures import main  # puts the checkout root on sys.path

SCENARIOS = """\
[[scenario]]
id = "s01"
group = "memory"
title = "Asks about the past, gets the right answer"
kind = "capability"
primary = ""
adr_ids = []
sources = []
"""

SUBEVAL = """
[[eval.subeval]]
id = "e1.{part}"
stage = "night"
input = "synthetic cases"
metrics = ["cost.tokens_in"]
model = "live"
scorer = {{id = "judge", version = "1"}}
epochs = {epochs}
placement = "{placement}"
{extra}
"""

RUNNER = 'command = \'python3 -I ci/run.py --out "$OUT/r.json"\''


def evals(*subevals: str) -> str:
    return '[[eval]]\nid = "e1"\nscenarios = ["s01"]\ncadence = "manual"\nvisibility = "public"\n' + "".join(subevals)


def subeval(part: str, epochs: int = 1, placement: str = "runner", extra: str = RUNNER) -> str:
    return SUBEVAL.format(part=part, epochs=epochs, placement=placement, extra=extra)


REGISTRY = evals(subeval("merge", extra=f"cost_estimate = 1000\n{RUNNER}"),
                 subeval("twice", epochs=3, extra=f"cost_estimate = 250\n{RUNNER}"),
                 subeval("fresh"),
                 subeval("rented", placement="bitlaunch", extra="cost_estimate = 10"),
                 subeval("offline", extra="cost_estimate = 10"))


def run(argv: list[str], env: dict | None = None) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.dict(os.environ, env or {}), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


class Plan(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "scenarios.toml").write_text(SCENARIOS, "utf-8")
        (self.dir / "evals.toml").write_text(REGISTRY, "utf-8")

    def plan(self, *ids: str, commands: Path | None = None) -> tuple[int, str, str]:
        argv = ["plan", "--scenarios", str(self.dir / "scenarios.toml"), "--evals", str(self.dir / "evals.toml")]
        for sid in ids:
            argv += ["--subeval", sid]
        if commands is not None:
            argv += ["--commands", str(commands)]
        return run(argv)

    def test_table_has_a_row_per_subeval_and_the_total(self):
        code, out, _ = self.plan("e1.merge", "e1.twice")
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), [
            "| sub-eval | model | placement | epochs | estimated tokens |",
            "|---|---|---|---:|---:|",
            "| e1.merge | live | runner | 1 | 1,000 |",
            "| e1.twice | live | runner | 3 | 750 |",
            "| total | | | | 1,750 |",
        ])

    def test_subeval_without_estimate_says_so_in_its_row_and_the_total(self):
        code, out, _ = self.plan("e1.fresh", "e1.merge")
        self.assertEqual(code, 0)
        self.assertIn("| e1.fresh | live | runner | 1 | нет оценки |", out)
        self.assertIn("| total | | | | 1,000 + нет оценки (1) |", out)

    def test_commands_file_lists_each_subeval_in_run_order(self):
        path = self.dir / "commands.tsv"
        self.assertEqual(self.plan("e1.twice", "e1.merge", commands=path)[0], 0)
        command = 'python3 -I ci/run.py --out "$OUT/r.json"'
        self.assertEqual(path.read_text("utf-8"), f"e1.twice\t{command}\ne1.merge\t{command}\n")

    def test_unknown_bitlaunch_and_commandless_subevals_fail_the_plan(self):
        for sid, message in (("e1.nothing", "sub-eval 'e1.nothing' is not in the eval registry"),
                             ("e1.rented", "sub-eval e1.rented has placement bitlaunch, not runner"),
                             ("e1.offline", "sub-eval e1.offline has no runner command")):
            with self.subTest(sid=sid):
                path = self.dir / f"{sid}.tsv"
                code, out, err = self.plan("e1.merge", sid, commands=path)
                self.assertEqual(code, 2)
                self.assertIn(message, err)
                self.assertEqual(out, "")
                self.assertFalse(path.exists())

    def test_repeated_subeval_fails_the_plan(self):
        code, _, err = self.plan("e1.merge", "e1.merge")
        self.assertEqual(code, 2)
        self.assertIn("sub-eval e1.merge is named twice", err)


class Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def usage_answer(body: object) -> mock.Mock:
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return mock.Mock(return_value=Answer(raw))


def http_error(code: int) -> mock.Mock:
    return mock.Mock(side_effect=urllib.error.HTTPError("https://example.invalid", code, "x", {}, None))


class Ceiling(unittest.TestCase):
    def ceiling(self, urlopen: mock.Mock, ceiling: str = "80", token: str = "synthetic-token"):
        with mock.patch("urllib.request.urlopen", urlopen):
            return run(["ceiling", "--max", ceiling], {"CLAUDE_CODE_OAUTH_TOKEN": token})

    def test_usage_below_the_ceiling_passes_and_the_request_carries_the_token(self):
        urlopen = usage_answer({"five_hour": {"utilization": 99.0}, "seven_day": {"utilization": 41.5}})
        code, out, _ = self.ceiling(urlopen)
        self.assertEqual(code, 0)
        self.assertIn("weekly usage 41.5%, below the ceiling 80%", out)
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.anthropic.com/api/oauth/usage")
        self.assertEqual(request.get_header("Authorization"), "Bearer synthetic-token")

    def test_usage_at_or_above_the_ceiling_stops(self):
        for used in (80, 80.0, 93.2):
            with self.subTest(used=used):
                code, _, err = self.ceiling(usage_answer({"seven_day": {"utilization": used}}))
                self.assertEqual(code, 1)
                self.assertIn("is at or above the ceiling 80%; no model step runs", err)

    def test_unreadable_usage_fails_closed(self):
        for name, urlopen, message in (
                ("no scope", http_error(403), "HTTP 403, the token lacks the scope"),
                ("no endpoint", http_error(404), "HTTP 404, no usage endpoint"),
                ("server error", http_error(500), "HTTP 500, unexpected status"),
                ("no network", mock.Mock(side_effect=urllib.error.URLError("unreachable")), "unreachable"),
                ("not json", usage_answer(b"<html>"), "the answer is not JSON"),
                ("no seven_day", usage_answer({"five_hour": {"utilization": 10}}), "no non-negative seven_day"),
                ("null utilisation", usage_answer({"seven_day": {"utilization": None}}), "no non-negative"),
                ("text utilisation", usage_answer({"seven_day": {"utilization": "12"}}), "no non-negative"),
                ("negative", usage_answer({"seven_day": {"utilization": -1}}), "no non-negative"),
                ("list answer", usage_answer([1, 2]), "no non-negative")):
            with self.subTest(name=name):
                code, _, err = self.ceiling(urlopen)
                self.assertEqual(code, 2)
                self.assertIn("cannot read the weekly usage", err)
                self.assertIn(message, err)

    def test_missing_token_fails_closed_without_a_request(self):
        urlopen = usage_answer({"seven_day": {"utilization": 1}})
        code, _, err = self.ceiling(urlopen, token="")
        self.assertEqual(code, 2)
        self.assertIn("CLAUDE_CODE_OAUTH_TOKEN is not set", err)
        urlopen.assert_not_called()

    def test_ceiling_outside_0_to_100_is_a_usage_error(self):
        for ceiling in ("0", "-5", "100.5"):
            with self.subTest(ceiling=ceiling):
                urlopen = usage_answer({"seven_day": {"utilization": 1}})
                code, _, err = self.ceiling(urlopen, ceiling)
                self.assertEqual(code, 2)
                self.assertIn("is not above 0 and at most 100", err)
                urlopen.assert_not_called()


GUARDED_STEPS = """
jobs:
  run:
    runs-on: ubuntu-24.04
    environment: expensive-evals
    steps:
      - run: echo hi
"""

TOKEN_STEPS = """
jobs:
  run:
    runs-on: ubuntu-24.04
    steps:
      - env:
          CLAUDE_CODE_OAUTH_TOKEN: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}
        run: echo hi
"""

NAMED_ENVIRONMENT_STEPS = """
jobs:
  run:
    runs-on: ubuntu-24.04
    environment:
      name: 'expensive-evals'
      url: https://example.invalid
    steps:
      - run: echo hi
"""

OTHER_TRIGGERS = ("push", "pull_request", "schedule", "workflow_run", "repository_dispatch", "workflow_call")


def block(trigger: str) -> str:
    """`on:` as a block mapping holding workflow_dispatch and the trigger, each with a body."""
    return f"on:\n  workflow_dispatch:\n    inputs: {{}}\n  {trigger}:\n    branches: [main]\n"


class Workflows(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.workflows = self.root / ".github" / "workflows"
        self.workflows.mkdir(parents=True)

    def check(self, **files: str) -> tuple[int, str, str]:
        for name, text in files.items():
            (self.workflows / f"{name}.yml").write_text(text, "utf-8")
        return run(["workflows", "check", "--root", str(self.root)])

    def test_manual_only_guarded_workflows_pass_in_every_on_form(self):
        for name, on in (("scalar", "on: workflow_dispatch\n"),
                         ("flow list", "on: [workflow_dispatch]  # by hand\n"),
                         ("block list", "'on':\n  - workflow_dispatch\n"),
                         ("block mapping", "on:\n  # by hand only\n  workflow_dispatch:\n    inputs:\n"
                                           "      ceiling:\n        type: number\n")):
            for steps in (GUARDED_STEPS, TOKEN_STEPS, NAMED_ENVIRONMENT_STEPS):
                with self.subTest(form=name, steps=steps):
                    code, out, err = self.check(w=f"name: w\n{on}{steps}")
                    self.assertEqual((code, err), (0, ""))
                    self.assertIn("1 workflow(s) read, 1 reach", out)

    def test_every_other_trigger_of_a_guarded_workflow_fails(self):
        for trigger in OTHER_TRIGGERS:
            for name, on in (("scalar", f"on: {trigger}\n"),
                             ("flow list", f'on: [workflow_dispatch, "{trigger}"]\n'),
                             ("block list", f"on:\n  - workflow_dispatch\n  - {trigger}\n"),
                             ("block mapping", block(trigger))):
                for steps in (GUARDED_STEPS, TOKEN_STEPS, NAMED_ENVIRONMENT_STEPS):
                    with self.subTest(trigger=trigger, form=name, steps=steps):
                        code, _, err = self.check(w=f"{on}{steps}")
                        self.assertEqual(code, 2)
                        self.assertIn(f"w.yml: reaches environment expensive-evals or CLAUDE_CODE_OAUTH_TOKEN "
                                      f"and starts on {trigger}; only workflow_dispatch may start it", err)

    def test_unguarded_workflow_may_start_on_anything(self):
        code, out, err = self.check(ci=block("push") + "jobs:\n  t:\n    environment: staging\n")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("1 workflow(s) read, 0 reach", out)

    def test_unreadable_on_of_a_guarded_workflow_fails(self):
        for name, on in (("missing", ""), ("flow mapping", "on: {workflow_dispatch: {}}\n"),
                         ("empty block", "on:\njobs: {}\n"), ("two", "on: workflow_dispatch\non: push\n")):
            with self.subTest(form=name):
                code, _, err = self.check(w=f"{on}{TOKEN_STEPS}")
                self.assertEqual(code, 2)
                self.assertIn("w.yml: ", err)


if __name__ == "__main__":
    unittest.main()
