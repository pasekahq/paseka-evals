"""Runs started from the site: `launch` in the registry, `site route`, and the host poller of `site poll`."""

import hashlib
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timezone
from unittest import mock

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

    def write_pin(self, name="snapshots/set.pin", line=None):
        (self.dir / name).parent.mkdir(parents=True, exist_ok=True)
        (self.dir / name).write_text((line or PIN) + "\n", "utf-8")
        return name

    def input_subs(self, answer_extra=""):
        pin = self.write_pin()
        return registry(
            sub("memorybench.search-rerun", extra=f'launch = "runner"\ninput_stage = "S2"\noutput_stages = ["S3"]\n'
                                                  f'default_pin = "{pin}"\nsnapshot_launch = "runner"'),
            sub("memorybench.answer", model="live", placement="bitlaunch",
                extra=f'launch = "host"\ninput_stage = "S3"\noutput_stages = ["S4", "S5"]\ndefault_pin = "{pin}"\n'
                      f'fresh = ["memorybench.search-rerun"]{answer_extra}'),
            sub("memorybench.night-replay", extra='input_stage = "S1"\noutput_stages = ["S2"]\nno_launch = "кассеты"'))

    def test_input_fields_are_read_and_checked(self):
        regs = self.load(self.input_subs())
        r = site.route(regs, "memorybench.answer", "abcd1234")
        self.assertEqual((r["pin_line"], r["stage"], r["snapshot"]), (PIN, "S3", ""))
        pin = self.write_pin()
        bad = {
            "unknown stage": sub("memorybench.a", extra='input_stage = "S9"'),
            "output before input": sub("memorybench.a", extra='input_stage = "S3"\noutput_stages = ["S2"]'),
            "pin without input stage": sub("memorybench.a", extra=f'default_pin = "{pin}"'),
            "missing pin file": sub("memorybench.a", extra='input_stage = "S2"\ndefault_pin = "snapshots/none.pin"'),
            "pin outside the repository": sub("memorybench.a", extra='input_stage = "S2"\ndefault_pin = "../x.pin"'),
            "snapshot launch without a job": sub("memorybench.a", extra=f'launch = "runner"\ninput_stage = "S2"\n'
                                                 f'output_stages = ["S3"]\ndefault_pin = "{pin}"\nsnapshot_launch = "runner"'),
            "no_launch beside a launch": sub("memorybench.search-rerun", extra='launch = "runner"\nno_launch = "x"'),
            "empty no_launch": sub("memorybench.a", extra='no_launch = " "'),
        }
        for name, text in bad.items():
            with self.subTest(name), self.assertRaises(InputError):
                self.load(registry(text))
        self.write_pin("snapshots/bad.pin", "o/r t 1234")
        with self.assertRaisesRegex(InputError, "default_pin"):
            self.load(registry(sub("memorybench.a", extra='input_stage = "S2"\ndefault_pin = "snapshots/bad.pin"')))

    def test_fresh_names_a_launched_part_of_the_same_eval_writing_the_input(self):
        with self.assertRaisesRegex(InputError, "fresh"):
            self.load(registry(sub("memorybench.b", extra='input_stage = "S3"\nfresh = ["memorybench.none"]')))
        with self.assertRaisesRegex(InputError, "does not write S3"):
            self.load(registry(
                sub("memorybench.search-rerun", extra='launch = "runner"\noutput_stages = ["S2"]'),
                sub("memorybench.b", extra='input_stage = "S3"\nfresh = ["memorybench.search-rerun"]')))
        with self.assertRaisesRegex(InputError, "has no launch"):
            self.load(registry(
                sub("memorybench.a", extra='output_stages = ["S3"]'),
                sub("memorybench.b", extra='input_stage = "S3"\nfresh = ["memorybench.a"]')))

    def test_route_checks_a_given_input(self):
        regs = self.load(self.input_subs())
        good = {"kind": "snapshot", "pin_line": OTHER, "stage": "S2", "name": "bench-garden-v0.1.0-179ca2bf-1a2b-s1"}
        r = site.route(regs, "memorybench.search-rerun", "abcd1234", good)
        self.assertEqual((r["pin_line"], r["stage"], r["snapshot"]), (OTHER, "S2", good["name"]))
        bad = {
            "other kind": {**good, "kind": "fresh"},
            "other stage": {**good, "stage": "S3"},
            "other repository": {**good, "pin_line": "evil/repo snapshots-x " + "a" * 64},
            "tag not a snapshot set": {**good, "pin_line": "pasekahq/paseka-evals site-runs " + "a" * 64},
            "short sha": {**good, "pin_line": "pasekahq/paseka-evals snapshots-x abc"},
            "malformed name": {**good, "name": "../etc"},
            "extra key": {**good, "url": "x"},
            "no pin line": {"kind": "snapshot", "stage": "S2"},
            "not an object": ["snapshot"],
        }
        for name, given in bad.items():
            with self.subTest(name), self.assertRaisesRegex(InputError, "input"):
                site.route(regs, "memorybench.search-rerun", "abcd1234", given)
        regs = self.load(registry(sub("memorybench.search-rerun", extra='launch = "runner"')))
        with self.assertRaisesRegex(InputError, "takes no input"):
            site.route(regs, "memorybench.search-rerun", "abcd1234", good)

    def test_check_published_reads_the_index_of_the_pinned_set(self):
        regs = self.load(self.input_subs())
        index = json.dumps({"snapshots": [{"stage": "S2", "name": "bench-garden-a-s1"},
                                          {"stage": "S3", "name": "bench-search-a-s1"}]}).encode()
        line = f"pasekahq/paseka-evals snapshots-x {hashlib.sha256(index).hexdigest()}"
        urls = []

        def fetcher(url):
            urls.append(url)
            return index
        given = {"kind": "snapshot", "pin_line": line, "stage": "S3"}
        r = site.route(regs, "memorybench.answer", "abcd1234", given, published=True, fetcher=fetcher)
        self.assertEqual(r["snapshot"], "bench-search-a-s1")
        self.assertEqual(urls, ["https://github.com/pasekahq/paseka-evals/releases/download/snapshots-x/index.json"])
        with self.assertRaisesRegex(InputError, "no S3 snapshot bench-search-b-s1"):
            site.route(regs, "memorybench.answer", "abcd1234", {**given, "name": "bench-search-b-s1"},
                       published=True, fetcher=fetcher)
        with self.assertRaisesRegex(InputError, "the pin says"):
            site.route(regs, "memorybench.answer", "abcd1234", {**given, "pin_line": OTHER}, published=True,
                       fetcher=fetcher)

        def missing(url):
            raise OSError("HTTP Error 404")
        with self.assertRaisesRegex(InputError, "not published"):
            site.route(regs, "memorybench.answer", "abcd1234", given, published=True, fetcher=missing)

    def test_site_route_takes_the_input_as_json(self):
        (self.dir / "evals.toml").write_text(self.input_subs(), "utf-8")
        base = ["site", "route", "--subeval", "memorybench.search-rerun", "--request", "abcd1234",
                "--scenarios", str(self.dir / "scenarios.toml"), "--evals", str(self.dir / "evals.toml")]
        code, out, _ = run_main(base + ["--input", json.dumps({"kind": "snapshot", "pin_line": OTHER, "stage": "S2"})])
        self.assertEqual(code, 0)
        self.assertIn(f"pin_line={OTHER}\n", out)
        self.assertIn("stage=S2\nsnapshot=\n", out)
        code, out, _ = run_main(base + ["--input", "null"])
        self.assertIn(f"pin_line={PIN}\n", out)
        code, _, err = run_main(base + ["--input", "{not json"])
        self.assertEqual(code, 2)
        self.assertIn("not JSON", err)

    def test_snapshot_route(self):
        regs = self.load(self.input_subs())
        r = site.snapshot_route(regs, "feed1234", "7a4cde35a6b3c34f", "memorybench.search-rerun")
        self.assertEqual(r["tag"], "snapshots-site-7a4cde35a6b3c34f")
        self.assertEqual(r["set"], "site-7a4cde35a6b3c34f")
        self.assertEqual(r["stage_assets"], "7a4cde35a6b3c34f-memorybench.search-rerun-S3.tar.gz")
        self.assertEqual(r["meta_asset"], "7a4cde35a6b3c34f-memorybench.search-rerun-S3.json")
        with self.assertRaisesRegex(InputError, "no snapshot_launch"):
            site.snapshot_route(regs, "feed1234", "7a4cde35a6b3c34f", "memorybench.answer")
        regs = registries.load(registries.SCENARIOS, records.EVALS)
        r = site.snapshot_route(regs, "feed1234", "7a4cde35a6b3c34f", "memorybench.answer")
        self.assertEqual((r["tag"], r["set"], r["stage"]),
                         ("snapshots-site-7a4cde35a6b3c34f-s5", "site-7a4cde35a6b3c34f-s5", "S5"))
        self.assertEqual(r["stage_assets"], "7a4cde35a6b3c34f-memorybench.answer-S4.tar.gz "
                                            "7a4cde35a6b3c34f-memorybench.answer-S5.tar.gz")
        self.assertEqual(r["meta_asset"], "7a4cde35a6b3c34f-memorybench.answer-S5.json")
        with self.assertRaisesRegex(InputError, "source"):
            site.snapshot_route(regs, "feed1234", "../x", "memorybench.search-rerun")

    def test_repository_registry_inputs(self):
        regs = registries.load(registries.SCENARIOS, records.EVALS)
        subs = {u["id"]: u for e in regs.evals for u in e.get("subeval", [])}
        self.assertEqual(subs["memorybench.search-rerun"]["input_stage"], "S2")
        self.assertEqual(subs["memorybench.search-rerun"]["snapshot_launch"], "runner")
        self.assertEqual(subs["memorybench.answer"]["fresh"], ["memorybench.search-rerun"])
        for sid, u in subs.items():
            if "launch" not in u:
                self.assertTrue(u.get("no_launch") or regs.evals[[e["id"] for e in regs.evals].index(sid.split(".")[0])]
                                ["visibility"] != "public", sid)
        r = site.route(regs, "memorybench.answer", "abcd1234")
        self.assertEqual(r["pin_line"], (ROOT / "snapshots" / "memorybench-2026-12-18-opus.pin").read_text().strip())

    def test_snapshot_build_workflow_has_no_secret_and_the_site_run_keeps_its_stage(self):
        text = (ROOT / ".github" / "workflows" / "snapshot-build.yml").read_text("utf-8")
        self.assertIn("types: [snapshot-build]", text)
        self.assertIn("site snapshot-route", text)
        self.assertIn("snapshots.py derive", text)
        self.assertNotIn("secrets.", text)
        self.assertNotIn("environment:", text)
        run = (ROOT / ".github" / "workflows" / "site-run.yml").read_text("utf-8")
        self.assertIn("pin-line: ${{ needs.route.outputs.pin_line }}", run)
        self.assertIn("keep-stage: true", run)
        self.assertIn("--check-published", run)
        self.assertIn("toJSON(github.event.client_payload.input)", run)

    def test_repository_registry_launches(self):
        regs = registries.load(registries.SCENARIOS, records.EVALS)
        launches = {u["id"]: u.get("launch") for e in regs.evals for u in e.get("subeval", [])}
        self.assertEqual(launches["memorybench.search-rerun"], "runner")
        self.assertEqual(launches["memorybench.night-replay"], "runner")  # the synthetic set, cassettes of v0.1.3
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


PIN = "pasekahq/paseka-evals snapshots-memorybench-2026-12-18-opus " + "e" * 64
OTHER = "pasekahq/paseka-evals snapshots-memorybench-2026-12-12 " + "7" * 64


class FakeGh:
    def __init__(self, issues, assets=None, deploys=(), sets=(), runs=None, fails=None, failed=()):
        """`fails`: part of a path -> the HTTP status (None: no answer) of each next call of it, "ok" to answer;
        `deploys` and `failed`: when the site's good and failed deploys were started."""
        self.failed = list(failed)
        self.issues, self.assets, self.deploys, self.calls = issues, assets, list(deploys), []
        self.sets, self.runs, self.fails = list(sets), runs or {}, {k: list(v) for k, v in (fails or {}).items()}

    def api(self, path, method="GET", fields=None):
        self.calls.append((method, path, fields))
        for part, statuses in self.fails.items():
            if part in path and statuses and (status := statuses.pop(0)) != "ok":
                raise site_host.GhError(f"HTTP {status}", status)
        if method != "GET":
            return {}
        if "/issues?" in path:
            return self.issues
        if path.endswith("/releases/tags/site-runs"):
            if self.assets is None:
                raise site_host.GhError("HTTP 404", 404)
            return {"assets": [{"name": n, "updated_at": t} for n, t in self.assets.items()]}
        if "/releases?" in path:
            return [{"tag_name": t, "published_at": at, "draft": False} for t, at in self.sets]
        for workflow, runs in self.runs.items():
            if f"/actions/workflows/{workflow}/runs" in path:
                return {"workflow_runs": runs}
        if "/actions/workflows/site-run.yml/runs" in path or "/actions/workflows/snapshot-build.yml/runs" in path:
            return {"workflow_runs": []}
        if "/actions/workflows/deploy.yml/runs" in path:
            return {"workflow_runs": [{"event": "push", "created_at": t, "conclusion": "success"} for t in self.deploys]
                    + [{"event": "workflow_dispatch", "created_at": t, "conclusion": "failure"} for t in self.failed]}
        raise AssertionError(path)


class FakeHive:
    def __init__(self, state="queued"):
        self.state, self.created = state, []

    def create(self, **kw):
        self.created.append(kw)
        return {"id": "h_00000001", "state": self.state}


def issue(sub_id="memorybench.answer", request="abcd1234", labels=("site-run",), number=7, given=None):
    req = {"subeval": sub_id, "request": request, **({"input": given} if given else {})}
    body = f'Запуск с сайта.\n\n```json\n{json.dumps(req)}\n```\n'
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
        out, _ = site_host.poll(self.regs, gh, FakeHive("done"), "o/r", "o/site")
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

    def test_a_done_card_is_failed_only_after_github_said_its_asset_is_missing(self):
        done = issue(labels=("site-run", "site-run:card"))
        asset, release = "abcd1234-memorybench.answer.jsonl", "/releases/tags/site-runs"
        # the release cannot be read: the poll stops with the error, the issue stays open for the next one
        for status in (502, 403, None):
            gh = FakeGh([done], assets={asset: "2026-12-20T12:00:00Z"}, fails={release: [status]})
            with self.subTest(status), self.assertRaises(InputError):
                site_host.poll(self.regs, gh, FakeHive("done"), "o/r", "o/site")
            self.assertEqual([c for c in gh.calls if c[0] != "GET"], [])
        # the asset is not there yet when the poll starts, and the second read fails: open too
        gh = FakeGh([done], assets={}, fails={release: ["ok", 502]})
        out, _ = site_host.poll(self.regs, gh, FakeHive("done"), "o/r", "o/site")
        self.assertEqual([c for c in gh.calls if c[0] != "GET"], [])
        self.assertIn("#7: left open for the next poll: HTTP 502", out)

        # the card uploads it between the poll's first read and the look at the card
        class Uploading(FakeHive):
            def create(self, **kw):
                gh.assets = {asset: "2026-12-20T12:00:00Z"}
                return super().create(**kw)
        gh = FakeGh([done], assets={})
        site_host.poll(self.regs, gh, Uploading("done"), "o/r", "o/site")
        self.assertIn(("POST", "repos/o/r/issues/7/labels", {"labels": ["site-run:done"]}), gh.calls)

    def test_a_fresh_check_github_did_not_answer_leaves_the_issue_open(self):
        fresh = {**issue(given=site.FRESH), "created_at": ""}

        def unpublished(url):
            raise OSError("HTTP Error 404")

        def poll(status):
            gh, hive = FakeGh([fresh], fails={"/workflows/site-run.yml/runs": [status]}), FakeHive()
            out, _ = site_host.poll(self.regs, gh, hive, "o/r", "o/site", fetcher=unpublished)
            self.assertEqual(hive.created, [])
            return gh, out
        for status in (502, 429, None):
            with self.subTest(status):
                gh, out = poll(status)
                self.assertEqual([c for c in gh.calls if c[0] != "GET"], [])
                self.assertIn(f"#7: left open for the next poll: HTTP {status}", out)
        # a call GitHub refuses for good still closes it
        gh, _ = poll(404)
        self.assertIn(("POST", "repos/o/r/issues/7/labels", {"labels": ["site-run:failed"]}), gh.calls)

    def test_a_fresh_part_that_kept_its_stage_during_the_poll_is_not_failed(self):
        fresh = {**issue(given=site.FRESH), "created_at": ""}
        ran = {"site-run.yml": [{"display_title": "site-run abcd1234 memorybench.search-rerun", "status": "completed",
                                 "conclusion": "success", "html_url": "u"}]}
        kept = {f"abcd1234-memorybench.search-rerun-S3.{x}": "2026-12-20T12:00:00Z" for x in ("tar.gz", "json")}

        def unpublished(url):
            raise OSError("HTTP Error 404")

        class Uploading(FakeGh):
            def api(self, path, method="GET", fields=None):
                if "/workflows/site-run.yml/runs" in path:
                    self.assets = kept
                return super().api(path, method, fields)
        for gh, line in ((Uploading([fresh], assets={}, runs=ran), "the next poll dispatches its snapshot-build"),
                         (FakeGh([fresh], assets={}, runs=ran, fails={"/tags/site-runs": ["ok", 502]}),
                          "left open for the next poll: HTTP 502")):
            out, _ = site_host.poll(self.regs, gh, FakeHive(), "o/r", "o/site", fetcher=unpublished)
            self.assertEqual([c for c in gh.calls if c[0] != "GET" and "/issues/" in c[1]], [])
            self.assertTrue(any(line in x for x in out), out)
        # its files are really missing: failed
        gh = FakeGh([fresh], assets={}, runs=ran)
        site_host.poll(self.regs, gh, FakeHive(), "o/r", "o/site", fetcher=unpublished)
        self.assertIn(("POST", "repos/o/r/issues/7/labels", {"labels": ["site-run:failed"]}), gh.calls)

    def test_gh_errors_carry_the_status_gh_prints(self):
        def fails(stderr=None):
            if stderr is None:
                return mock.patch.object(site_host.subprocess, "run", side_effect=subprocess.TimeoutExpired("gh", 60))
            return mock.patch.object(site_host.subprocess, "run",
                                     return_value=subprocess.CompletedProcess([], 1, "", stderr))
        for stderr, status, refused in (("gh: Not Found (HTTP 404)", 404, True), ("gh: HTTP 502", 502, False),
                                        ("gh: API rate limit exceeded (HTTP 403)", 403, False),
                                        ("error connecting to api.github.com", None, False), (None, None, False)):
            with self.subTest(stderr), fails(stderr), self.assertRaises(site_host.GhError) as cm:
                site_host.Gh().api("repos/o/r")
            self.assertEqual((cm.exception.status, cm.exception.refused), (status, refused))

    def test_host_card_names_its_input_and_keeps_its_stages(self):
        name = "bench-search-v0.1.0-179ca2bf-1a2b-s1"
        given = {"kind": "snapshot", "pin_line": OTHER, "stage": "S3", "name": name}
        gh, hive = FakeGh([issue(given=given)]), FakeHive()
        site_host.poll(self.regs, gh, hive, "o/r", "o/site")
        card = hive.created[0]
        self.assertIn(f"--pin-line '{OTHER}'", card["goal"])
        self.assertIn(f"input_snapshot ровно {name}", card["goal"])
        self.assertIn("snapshots.py answers", card["goal"])
        for kept in ("S4.tar.gz", "S5.tar.gz", "S5.json"):
            self.assertIn(f"abcd1234-memorybench.answer-{kept}", card["goal"])
            self.assertIn(f"grep -qxF 'abcd1234-memorybench.answer-{kept}'", card["acceptance"])
        self.assertIn("input_snapshot", card["acceptance"])
        self.assertIn(f"'{name}'", card["acceptance"])
        # without an input: the registry's default pin, the stage's name read from its index
        hive = FakeHive()
        site_host.poll(self.regs, FakeGh([issue()]), hive, "o/r", "o/site")
        pin = (ROOT / "snapshots" / "memorybench-2026-12-18-opus.pin").read_text().strip()
        self.assertIn(pin, hive.created[0]["goal"])
        self.assertIn("default_pin", hive.created[0]["goal"])
        # a host sub-eval without an input stage keeps its prose input and no kept stage
        hive = FakeHive()
        site_host.poll(self.regs, FakeGh([issue(sub_id="junk-week.chain")]), hive, "o/r", "o/site")
        self.assertNotIn("-S4.tar.gz", hive.created[0]["acceptance"])

    def test_the_acceptance_reads_the_records_themselves(self):
        name = "bench-search-v0.1.0-179ca2bf-1a2b-s1"
        given = {"kind": "snapshot", "pin_line": OTHER, "stage": "S3", "name": name}
        hive = FakeHive()
        site_host.poll(self.regs, FakeGh([issue(given=given)]), hive, "o/r", "o/site")
        with_input = hive.created[0]["acceptance"]
        hive = FakeHive()
        site_host.poll(self.regs, FakeGh([issue(sub_id="junk-week.chain")]), hive, "o/r", "o/site")
        without = hive.created[0]["acceptance"]
        def first(run):
            return json.loads((ROOT / f"results/metrics/{run}.jsonl").read_text().splitlines()[0])
        answers = json.dumps({**first("memorybench-answer-h492-20261224"), "input_snapshot": name}) + "\n"
        junk = json.dumps(first("junk-week-chain-h492-20261224")) + "\n"
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "REPORT.md").write_text("RESULT: done\n")
            (tmp / "tmp").mkdir()
            # gh prints every asset name asked for and downloads `asset`; git clones this checkout as a link
            (tmp / "gh").write_text(f'#!/bin/sh\nif [ "$2" = view ]; then cat "{tmp}/names"; exit; fi\n'
                                    f'[ -e "{tmp}/asset" ] || exit 1\nwhile [ "$1" != -O ]; do shift; done\n'
                                    f'cp "{tmp}/asset" "$2"\n')
            (tmp / "git").write_text(f'#!/bin/sh\nfor d; do :; done\nln -s "{ROOT}" "$d"\n')
            for tool in ("gh", "git"):
                (tmp / tool).chmod(0o755)
            (tmp / "names").write_text("".join(f"{a}\n" for a in re.findall(r"grep -qxF '([^']+)'",
                                                                            with_input + without)))

            def accepted(command, asset):
                (tmp / "asset").unlink(missing_ok=True)
                if asset is not None:
                    (tmp / "asset").write_text(asset)
                done = subprocess.run(["bash", "-c", command], cwd=tmp, capture_output=True, text=True, timeout=60,
                                      env={**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}", "TMPDIR": str(tmp / "tmp")})
                self.assertEqual(list((tmp / "tmp").iterdir()), [])
                # the Hive compares the output of two failures, so the temporary directory must not be in it
                self.assertNotIn(str(tmp / "tmp"), done.stdout + done.stderr)
                return done.returncode == 0
            for command, good in ((with_input, answers), (without, junk)):
                self.assertTrue(accepted(command, good))
                for case, asset in (("failed download", None), ("empty", ""), ("blank", "\n \n"),
                                    ("broken line", good + '{"kind": "paseka-me\n'), ("no record", "{}\n")):
                    with self.subTest(case, input=command is with_input):
                        self.assertFalse(accepted(command, asset))
            self.assertFalse(accepted(with_input, answers.replace(name, "bench-search-other")))

    def test_an_error_of_one_request_does_not_stop_the_others(self):
        asset = "abcd1234-memorybench.answer.jsonl"

        class Refusing(FakeHive):
            def create(self, **kw):
                if "refused1" in kw["idem"]:
                    raise InputError("paseka-hive create: no")
                return super().create(**kw)
        gh = FakeGh([issue(request="refused1", number=6), issue(labels=("site-run", "site-run:card"))],
                    assets={asset: "2026-12-20T12:00:00Z"}, deploys=["2026-12-20T11:00:00Z"])
        out, errors = site_host.poll(self.regs, gh, Refusing("done"), "o/r", "o/site")
        self.assertEqual(errors, ["#6: paseka-hive create: no"])
        self.assertIn(("PATCH", "repos/o/r/issues/7", {"state": "closed"}), gh.calls)
        self.assertNotIn(("PATCH", "repos/o/r/issues/6", {"state": "closed"}), gh.calls)
        self.assertTrue(any("dispatch deploy.yml" in line for line in out), out)
        # so does a GitHub call that failed, and the command ends with an error
        gh = FakeGh([issue(number=6), issue(request="abcd5678")], assets={}, fails={"/issues/6/comments": [502]})
        with mock.patch.object(site_host, "Gh", lambda: gh), mock.patch.object(site_host, "Hive", lambda _: FakeHive()):
            code, printed, stderr = run_main(["site", "poll", "--repo", "o/r", "--site-repo", "o/site"])
        self.assertEqual(code, 2)
        self.assertIn("#7: card h_00000001 queued", printed)
        self.assertIn("error: #6: HTTP 502", stderr)

    def test_the_hive_that_does_not_answer_is_an_error_of_the_request(self):
        hive = site_host.Hive("paseka-hive")
        with mock.patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("paseka-hive", 120)), \
                self.assertRaisesRegex(InputError, "no answer in 120 s"):
            hive.create(title="t")
        for answer in ("h_1 created", '{"id": "h_1"}', "[]"):
            done = subprocess.CompletedProcess([], 0, stdout=answer, stderr="")
            with self.subTest(answer), mock.patch.object(subprocess, "run", return_value=done), \
                    self.assertRaisesRegex(InputError, "not a card"):
                hive.create(title="t")
        with self.assertRaisesRegex(InputError, "cannot run /nonexistent/paseka-hive"):
            site_host.Hive("/nonexistent/paseka-hive").create(title="t")

    def test_a_failing_deploy_is_started_again_after_a_growing_pause(self):
        def dispatched(now, failed, deploys=("2026-12-20T11:00:00Z",)):
            gh = FakeGh([], assets={"x.jsonl": "2026-12-20T12:00:00Z"}, deploys=deploys, failed=failed)
            at = datetime.fromisoformat(now).timestamp()
            out, errors = site_host.poll(self.regs, gh, FakeHive(), "o/r", "o/site", now=at)
            self.assertEqual(errors, [])
            return any(c[1].endswith("/dispatches") for c in gh.calls), out
        once = ["2026-12-20T12:02:00Z"]
        blocked, out = dispatched("2026-12-20T12:04:00Z", once)
        self.assertFalse(blocked)
        self.assertIn("1 failed since, no deploy.yml before 2026-12-20T12:12:00Z", out[0])
        self.assertTrue(dispatched("2026-12-20T12:12:00Z", once)[0])
        four = [f"2026-12-20T12:{m}:00Z" for m in ("50", "30", "13", "02")]
        self.assertFalse(dispatched("2026-12-20T14:09:00Z", four)[0])
        self.assertTrue(dispatched("2026-12-20T14:10:00Z", four)[0])
        many = [f"2026-12-20T{h}:00:00Z" for h in range(13, 24)]
        self.assertFalse(dispatched("2026-12-21T04:59:00Z", many)[0])
        self.assertTrue(dispatched("2026-12-21T05:00:00Z", many)[0])
        # failures before the newest asset say nothing about it
        self.assertTrue(dispatched("2026-12-20T12:01:00Z", ["2026-12-20T11:59:00Z"])[0])
        self.assertFalse(dispatched("2026-12-20T15:00:00Z", once, deploys=["2026-12-20T12:14:00Z"])[0])

    def test_a_request_with_a_bad_input_is_closed(self):
        given = {"kind": "snapshot", "pin_line": "evil/repo snapshots-x " + "a" * 64, "stage": "S3"}
        gh, hive = FakeGh([issue(given=given)]), FakeHive()
        site_host.poll(self.regs, gh, hive, "o/r", "o/site")
        self.assertEqual(hive.created, [])
        self.assertIn(("POST", "repos/o/r/issues/7/labels", {"labels": ["site-run:failed"]}), gh.calls)

    def test_a_new_snapshot_set_rebuilds_the_site(self):
        gh = FakeGh([], assets={"x.jsonl": "2026-12-20T10:00:00Z"}, deploys=["2026-12-20T11:00:00Z"],
                    sets=[("snapshots-site-7a4cde35", "2026-12-20T12:00:00Z"), ("v1", "2026-12-21T00:00:00Z")])
        out, _ = site_host.poll(self.regs, gh, FakeHive(), "o/r", "o/site")
        self.assertIn(("POST", "repos/o/site/actions/workflows/deploy.yml/dispatches", {"ref": "main"}), gh.calls)
        self.assertTrue(any("snapshots-* release 2026-12-20T12:00:00Z" in line for line in out), out)
        gh = FakeGh([], assets={}, deploys=["2026-12-20T13:00:00Z"],
                    sets=[("snapshots-site-7a4cde35", "2026-12-20T12:00:00Z")])
        site_host.poll(self.regs, gh, FakeHive(), "o/r", "o/site")
        self.assertFalse(any(c[1].endswith("/dispatches") for c in gh.calls))

    def test_a_fresh_request_waits_for_its_part_then_its_set_then_makes_the_card(self):
        fresh = issue(given=site.FRESH)
        fresh["created_at"] = "2026-12-20T10:00:00Z"
        at = datetime(2026, 12, 20, 10, 30, tzinfo=timezone.utc).timestamp()
        index = json.dumps({"snapshots": [{"stage": "S3", "name": "bench-search-x-s1"}]}).encode()
        urls = []

        def unpublished(url):
            urls.append(url)
            raise OSError("HTTP Error 404")

        def published(url):
            return index

        def poll(gh, fetcher=unpublished, now=at, repo="o/r"):
            hive = FakeHive()
            out, _ = site_host.poll(self.regs, gh, hive, repo, "o/site", now=now, fetcher=fetcher)
            return hive, out
        title = "site-run abcd1234 memorybench.search-rerun"
        # the part has not started yet: wait, no card, the issue stays open
        gh = FakeGh([fresh])
        hive, out = poll(gh)
        self.assertEqual(hive.created, [])
        self.assertTrue(any("waiting for the fresh run of memorybench.search-rerun (not started)" in x for x in out), out)
        self.assertNotIn("PATCH", [c[0] for c in gh.calls])
        self.assertEqual(urls, ["https://github.com/o/r/releases/download/snapshots-site-abcd1234/index.json"])
        # it never started: failed after FRESH_PATIENCE_S
        gh = FakeGh([fresh])
        poll(gh, now=at + site_host.FRESH_PATIENCE_S)
        self.assertIn(("POST", "repos/o/r/issues/7/labels", {"labels": ["site-run:failed"]}), gh.calls)
        # the part runs, then fails
        gh = FakeGh([fresh], runs={"site-run.yml": [{"display_title": title, "status": "in_progress"}]})
        hive, out = poll(gh)
        self.assertEqual(hive.created, [])
        self.assertNotIn("PATCH", [c[0] for c in gh.calls])
        failed = {"display_title": title, "status": "completed", "conclusion": "failure", "html_url": "u"}
        gh = FakeGh([fresh], runs={"site-run.yml": [failed]})
        poll(gh)
        self.assertIn(("POST", "repos/o/r/issues/7/labels", {"labels": ["site-run:failed"]}), gh.calls)
        self.assertTrue(any(c[2] and "упал" in c[2].get("body", "") for c in gh.calls))
        # the part kept S3: dispatch the build once
        kept = {"abcd1234-memorybench.search-rerun-S3.tar.gz": "t", "abcd1234-memorybench.search-rerun-S3.json": "t"}
        gh = FakeGh([fresh], assets=kept)
        hive, _ = poll(gh)
        self.assertEqual(hive.created, [])
        self.assertIn(("POST", "repos/o/r/dispatches", {"event_type": "snapshot-build", "client_payload": {
            "request": "abcd1234fresh", "source": "abcd1234", "subeval": "memorybench.search-rerun"}}), gh.calls)
        build = "snapshot-build abcd1234fresh abcd1234 memorybench.search-rerun"
        gh = FakeGh([fresh], assets=kept, runs={"snapshot-build.yml": [{"display_title": build, "status": "queued"}]})
        hive, _ = poll(gh)
        self.assertEqual(hive.created, [])
        self.assertFalse(any(c[1].endswith("/dispatches") and c[1].startswith("repos/o/r/") for c in gh.calls))
        gh = FakeGh([fresh], assets=kept, runs={"snapshot-build.yml": [
            {"display_title": build, "status": "completed", "conclusion": "failure", "html_url": "b"}]})
        poll(gh)
        self.assertIn(("POST", "repos/o/r/issues/7/labels", {"labels": ["site-run:failed"]}), gh.calls)
        # the set is published: the card runs on it (the input's set is of the evals repository)
        gh = FakeGh([fresh], assets=kept)
        hive, _ = poll(gh, fetcher=published, repo=site.EVALS_REPO)
        goal = hive.created[0]["goal"]
        pin = f"{site.EVALS_REPO} snapshots-site-abcd1234 {hashlib.sha256(index).hexdigest()}"
        self.assertIn(f"--pin-line '{pin}'", goal)
        self.assertIn("свежий прогон части «memorybench.search-rerun»", goal)
        self.assertIn("abcd1234-memorybench.answer-S5.json", hive.created[0]["acceptance"])
        # the card names the S3 snapshot of the set, and its acceptance checks each record's input_snapshot
        self.assertIn("input_snapshot ровно bench-search-x-s1", goal)
        self.assertIn("'bench-search-x-s1'", hive.created[0]["acceptance"])
        # a sub-eval without fresh parts refuses the fresh input
        gh, hive = FakeGh([{**issue(sub_id="junk-week.chain", given=site.FRESH), "created_at": ""}]), FakeHive()
        site_host.poll(self.regs, gh, hive, "o/r", "o/site", now=at, fetcher=unpublished)
        self.assertEqual(hive.created, [])
        self.assertIn(("POST", "repos/o/r/issues/7/labels", {"labels": ["site-run:failed"]}), gh.calls)

    def test_runner_or_malformed_request_is_closed_without_a_card(self):
        for bad in (issue(sub_id="memorybench.search-rerun"), issue(sub_id="retrieval-gold.lexical"),
                    {**issue(), "body": "no block"}, issue(sub_id="memorybench.gone", given=site.FRESH),
                    issue(sub_id=["memorybench.answer"]), issue(request=7)):
            gh, hive = FakeGh([bad]), FakeHive()
            site_host.poll(self.regs, gh, hive, "o/r", "o/site")
            self.assertEqual(hive.created, [])
            self.assertIn(("POST", "repos/o/r/issues/7/labels", {"labels": ["site-run:failed"]}), gh.calls)


if __name__ == "__main__":
    unittest.main()
