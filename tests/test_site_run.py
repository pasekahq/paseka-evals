"""Runs started from the site: `launch` in the registry, `site route`, and the host poller of `site poll`."""

import tempfile
import unittest
from pathlib import Path

from evals_fixtures import run_main  # puts the checkout root on sys.path

from evals import InputError, records, registries, site, site_host

ROOT = Path(__file__).resolve().parent.parent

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

SUB = """
[[eval.subeval]]
id = "{id}"
stage = "night"
input = "synthetic cases"
metrics = ["cost.tokens_in"]
model = "{model}"
scorer = {{id = "judge", version = "1"}}
epochs = 1
placement = "{placement}"
{extra}
"""


def registry(*subs: str, visibility: str = "public", eval_id: str = "memorybench") -> str:
    return (f'[[eval]]\nid = "{eval_id}"\nscenarios = ["s01"]\ncadence = "manual"\nvisibility = "{visibility}"\n'
            + "".join(subs))


def sub(sid: str, model: str = "none", placement: str = "runner", extra: str = "") -> str:
    return SUB.format(id=sid, model=model, placement=placement, extra=extra)


class Registry(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "scenarios.toml").write_text(SCENARIOS, "utf-8")

    def load(self, text: str):
        (self.dir / "evals.toml").write_text(text, "utf-8")
        return registries.load(self.dir / "scenarios.toml", self.dir / "evals.toml")

    def test_each_launch_fits_its_placement_and_model(self):
        regs = self.load(registry(
            sub("memorybench.search-rerun", extra='launch = "runner"'),
            sub("memorybench.answer", model="live", placement="bitlaunch", extra='launch = "host"'),
            sub("memorybench.judge", model="live", extra='command = "true"\nlaunch = "subscription"'),
            sub("memorybench.other")))
        self.assertEqual(site.route(regs, "memorybench.answer", "abcd1234")["launch"], "host")
        self.assertEqual(site.route(regs, "memorybench.judge", "abcd1234")["asset"],
                         "abcd1234-memorybench.judge.jsonl")
        with self.assertRaisesRegex(InputError, "has no launch"):
            site.route(regs, "memorybench.other", "abcd1234")

    def test_launch_that_does_not_fit_fails_the_registry(self):
        bad = {
            "runner without a job": sub("memorybench.nojob", extra='launch = "runner"'),
            "runner with a live model": sub("memorybench.search-rerun", model="live", extra='launch = "runner"'),
            "subscription without command": sub("memorybench.j", model="live", extra='launch = "subscription"'),
            "host on a runner": sub("memorybench.h", model="live", extra='launch = "host"'),
            "unknown launch": sub("memorybench.x", extra='launch = "cloud"'),
        }
        for name, text in bad.items():
            with self.subTest(name), self.assertRaisesRegex(InputError, "launch"):
                self.load(registry(text))
        with self.assertRaisesRegex(InputError, "private eval"):
            self.load(registry(sub("memorybench.answer", model="live", placement="bitlaunch", extra='launch = "host"'),
                               visibility="private"))

    def test_route_refuses_a_malformed_request(self):
        regs = self.load(registry(sub("memorybench.search-rerun", extra='launch = "runner"')))
        for req in ("", "short", "UPPERCASE1", "a" * 41, "abc-1234"):
            with self.subTest(req), self.assertRaisesRegex(InputError, "request"):
                site.route(regs, "memorybench.search-rerun", req)

    def test_site_route_prints_output_lines(self):
        (self.dir / "evals.toml").write_text(registry(sub("memorybench.search-rerun", extra='launch = "runner"')), "utf-8")
        argv = ["site", "route", "--subeval", "memorybench.search-rerun", "--request", "abcd1234",
                "--scenarios", str(self.dir / "scenarios.toml"), "--evals", str(self.dir / "evals.toml")]
        code, out, _ = run_main(argv)
        self.assertEqual(code, 0)
        self.assertIn("launch=runner\n", out)
        self.assertIn("asset=abcd1234-memorybench.search-rerun.jsonl\n", out)

    def test_repository_registry_launches(self):
        regs = registries.load(registries.SCENARIOS, records.EVALS)
        launches = {u["id"]: u.get("launch") for e in regs.evals for u in e.get("subeval", [])}
        self.assertEqual(launches["memorybench.search-rerun"], "runner")
        self.assertIsNone(launches["memorybench.night-replay"])  # its cassettes miss on a newer paseka
        self.assertEqual(launches["judge-eval.merge"], "subscription")
        self.assertEqual(launches["skill-selection.pick"], "subscription")
        self.assertEqual(launches["memorybench.answer"], "host")
        self.assertIsNone(launches["retrieval-gold.lexical"])  # a private eval

    def test_site_run_workflow_has_a_job_per_runner_launch_and_no_secret(self):
        text = (ROOT / ".github" / "workflows" / "site-run.yml").read_text("utf-8")
        for sid in site.RUNNER_JOBS:
            self.assertIn(f"needs.route.outputs.subeval == '{sid}'", text)
        self.assertNotIn("secrets.", text)
        self.assertNotIn("environment:", text)


class FakeGh:
    def __init__(self, issues, assets=None, deploys=()):
        self.issues, self.assets, self.deploys, self.calls = issues, assets, list(deploys), []

    def api(self, path, method="GET", fields=None):
        self.calls.append((method, path, fields))
        if method != "GET":
            return {}
        if "/issues?" in path:
            return self.issues
        if path.endswith("/releases/tags/site-runs"):
            if self.assets is None:
                raise InputError("404")
            return {"assets": [{"name": n, "updated_at": t} for n, t in self.assets.items()]}
        if "/actions/workflows/deploy.yml/runs" in path:
            return {"workflow_runs": [{"event": "push", "created_at": t, "conclusion": "success"} for t in self.deploys]}
        raise AssertionError(path)


class FakeHive:
    def __init__(self, state="queued"):
        self.state, self.created = state, []

    def create(self, **kw):
        self.created.append(kw)
        return {"id": "h_00000001", "state": self.state}


def issue(sub_id="memorybench.answer", request="abcd1234", labels=("site-run",), number=7):
    body = f'Запуск с сайта.\n\n```json\n{{"subeval": "{sub_id}", "request": "{request}"}}\n```\n'
    return {"number": number, "body": body, "html_url": f"https://github.com/o/r/issues/{number}",
            "labels": [{"name": n} for n in labels]}


class Poll(unittest.TestCase):
    def setUp(self):
        self.regs = registries.load(registries.SCENARIOS, records.EVALS)

    def test_new_host_request_becomes_a_card(self):
        gh, hive = FakeGh([issue()]), FakeHive()
        site_host.poll(self.regs, gh, hive, "o/r", "o/site")
        card = hive.created[0]
        self.assertEqual(card["idem"], "site-run-abcd1234-memorybench.answer")
        self.assertEqual(card["kind"], "owner_task")  # paseka-hive create refuses a card without its class
        self.assertIn("gh release upload site-runs abcd1234-memorybench.answer.jsonl -R o/r", card["goal"])
        self.assertIn("abcd1234-memorybench.answer.jsonl", card["acceptance"])
        self.assertIn("живой сад", card["goal"])
        self.assertIn(("POST", "repos/o/r/issues/7/labels", {"labels": ["site-run:card"]}), gh.calls)
        self.assertNotIn("PATCH", [c[0] for c in gh.calls])

    def test_done_card_with_its_asset_closes_the_issue_and_rebuilds_the_site(self):
        gh = FakeGh([issue(labels=("site-run", "site-run:card"))],
                    assets={"abcd1234-memorybench.answer.jsonl": "2026-12-20T12:00:00Z"},
                    deploys=["2026-12-20T11:00:00Z"])
        out = site_host.poll(self.regs, gh, FakeHive("done"), "o/r", "o/site")
        self.assertIn(("POST", "repos/o/r/issues/7/labels", {"labels": ["site-run:done"]}), gh.calls)
        self.assertIn(("PATCH", "repos/o/r/issues/7", {"state": "closed"}), gh.calls)
        self.assertIn(("POST", "repos/o/site/actions/workflows/deploy.yml/dispatches", {"ref": "main"}), gh.calls)
        self.assertTrue(any("dispatch" in line for line in out))

    def test_done_card_without_asset_fails_and_no_rebuild_after_a_newer_deploy(self):
        gh = FakeGh([issue(labels=("site-run", "site-run:card"))], assets={"x.jsonl": "2026-12-20T10:00:00Z"},
                    deploys=["2026-12-20T11:00:00Z"])
        site_host.poll(self.regs, gh, FakeHive("done"), "o/r", "o/site")
        self.assertIn(("POST", "repos/o/r/issues/7/labels", {"labels": ["site-run:failed"]}), gh.calls)
        self.assertFalse(any(c[1].endswith("/dispatches") for c in gh.calls))

    def test_runner_or_malformed_request_is_closed_without_a_card(self):
        for bad in (issue(sub_id="memorybench.search-rerun"), issue(sub_id="retrieval-gold.lexical"),
                    {**issue(), "body": "no block"}):
            gh, hive = FakeGh([bad]), FakeHive()
            site_host.poll(self.regs, gh, hive, "o/r", "o/site")
            self.assertEqual(hive.created, [])
            self.assertIn(("POST", "repos/o/r/issues/7/labels", {"labels": ["site-run:failed"]}), gh.calls)


if __name__ == "__main__":
    unittest.main()
