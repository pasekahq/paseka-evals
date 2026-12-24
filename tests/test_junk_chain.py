"""memorybench/junk_chain.py without paseka: a slice's items by their Europe/Belgrade day and the
slice of each day as the connectors read it, the replay, record or error choice of each night and
a night's outcome from its runs, a connector run's retry, and the pre-turn guard's night stage
estimates."""

import contextlib
import email.message
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "memorybench"))

import junk_chain  # noqa: E402
import slice_export  # noqa: E402
import slice_google  # noqa: E402
from junk import CapError, Tally  # noqa: E402
from pstack import UnixHTTP  # noqa: E402
from synthetic import StubGateway  # noqa: E402

DAYS = ["2026-11-16", "2026-11-17"]
JUDGE = "You check new facts of a personal knowledge garden."
EXTRACT = "You sort a personal archive into a personal knowledge garden."


def write_slice(root: Path) -> None:
    """A slice whose items sit on both sides of midnight in Europe/Belgrade (UTC+1 in November)."""
    for d in ("telegram/chat", "voice", "notes", "mail", "calendar"):
        (root / d).mkdir(parents=True)
    messages = [{"id": 1, "type": "message", "date_unixtime": "1794869940", "from": "Ana", "text": "before"},
                {"id": 2, "type": "service", "date_unixtime": "1794869950", "action": "pin_message"},
                {"id": 3, "type": "message", "date_unixtime": "1794870060", "from": "Ana", "text": "after",
                 "reply_to_message_id": 1}]
    (root / "telegram/chat/result.json").write_text(json.dumps({"name": "Chat", "type": "personal_chat", "id": 7,
                                                                 "messages": messages}))
    (root / "voice/v1.json").write_text(json.dumps({"id": "v1", "at": "2026-11-16T23:30:00+00:00", "lang": "en",
                                                    "duration_s": 3.0, "text": "a late note"}))
    (root / "notes/early.md").write_text("<!-- at: 2026-11-16T23:59:00+01:00 -->\nearly\n")
    mail = email.message.EmailMessage()
    mail["From"], mail["To"], mail["Subject"] = "a@mail.example", "b@mail.example", "late"
    mail["Date"] = "Mon, 16 Nov 2026 23:45:00 +0000"
    mail.set_content("a mail after midnight in Belgrade")
    (root / "mail/0a1b.eml").write_bytes(mail.as_bytes())
    versions = [{"id": "ev", "updated": "2026-11-16T22:30:00.000Z", "summary": "first"},
                {"id": "ev", "updated": "2026-11-16T23:15:00.000Z", "summary": "moved"}]
    (root / "calendar/events.json").write_text(json.dumps(versions))


class ByDay(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        write_slice(self.dir / "slice")
        self.items = junk_chain.slice_items(self.dir / "slice")

    def keys(self, items):
        return sorted((i["source"], i["external_id"]) for i in items)

    def test_each_item_falls_on_its_day_in_belgrade(self):
        days = junk_chain.partition(self.items, DAYS)
        self.assertEqual(self.keys(days["2026-11-16"]), [("calendar", "ev"), ("slice-notes", "early"),
                                                        ("slice-telegram", "chat/1")])
        self.assertEqual(self.keys(days["2026-11-17"]), [("calendar", "ev"), ("gmail", "0a1b"),
                                                        ("slice-telegram", "chat/3"), ("slice-voice", "v1")])

    def test_an_item_outside_the_window_is_refused_by_name(self):
        with self.assertRaisesRegex(slice_export.ExportError,
                                    r"slice-telegram chat/3: day 2026-11-17 is outside the window 2026-11-16\.\.2026-11-16"):
            junk_chain.partition(self.items, DAYS[:1])

    def test_the_view_of_a_day_holds_that_day_and_the_days_before(self):
        view = self.dir / "view"
        junk_chain.write_view(self.dir / "slice", self.items, view, DAYS[0])
        self.assertEqual(self.keys(junk_chain.slice_items(view)), [("calendar", "ev"), ("slice-notes", "early"),
                                                                   ("slice-telegram", "chat/1")])
        self.assertEqual([e["summary"] for e in slice_google.changes(view)], ["first"])
        junk_chain.write_view(self.dir / "slice", self.items, view, DAYS[1])
        self.assertEqual(self.keys(junk_chain.slice_items(view)), self.keys(self.items))

    def test_the_cursors_of_the_first_day_make_only_the_second_days_items_new(self):
        view = self.dir / "view"
        junk_chain.write_view(self.dir / "slice", self.items, view, DAYS[0])
        cursor = slice_export.export(view, "telegram")["entries"][-1]["cursor"]
        with slice_google.FakeGoogle(view) as google:
            sync = google.event_list({"timeMin": "x"})[1]["nextSyncToken"]
        junk_chain.write_view(self.dir / "slice", self.items, view, DAYS[1])
        self.assertEqual([e["id"] for e in slice_export.export(view, "telegram", after=cursor)["entries"]], ["chat/3"])
        with slice_google.FakeGoogle(view) as google:
            self.assertEqual([e["summary"] for e in google.event_list({"syncToken": sync})[1]["items"]], ["moved"])


class Plan(unittest.TestCase):
    def setUp(self):
        self.nights = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.nights)

    def test_an_accepted_cassette_is_replayed_in_either_mode(self):
        (self.nights / f"{DAYS[0]}.jsonl").write_text("")
        for record in (True, False):
            self.assertEqual(junk_chain.plan(self.nights, DAYS[0], record), ("replay", self.nights / f"{DAYS[0]}.jsonl"))

    def test_a_night_without_one_is_recorded_afresh_over_a_failed_attempts_partial_cassette(self):
        part = self.nights / f"{DAYS[1]}.jsonl.part"
        part.write_text("{}\n")
        self.assertEqual(junk_chain.plan(self.nights, DAYS[1], True), ("record", part))
        self.assertFalse(part.exists())

    def test_a_night_without_one_in_replay_mode_needs_the_model(self):
        with self.assertRaisesRegex(junk_chain.ModelStage, f"night {DAYS[1]}: no cassette"):
            junk_chain.plan(self.nights, DAYS[1], False)


class FakeStack:
    """`night_replay.Stack` as `junk_chain.night` uses it: each `pstack night` writes one run
    report and answers with the exit status and output it is given."""

    def __init__(self, root: Path, code: int, out: dict, total: dict):
        self.root, self.code, self.out, self.total = root, code, out, total
        self.asked: list[tuple[list[str], str | None, dict | None]] = []

    def cdir(self, tag: str) -> Path:
        return self.root / tag

    def pstack(self, args: list[str], gateway: str | None = None, env: dict | None = None):
        self.asked.append((args, gateway, env))
        runs = self.cdir(junk_chain.TAG) / "night" / "runs"
        runs.mkdir(parents=True, exist_ok=True)
        (runs / f"run-{len(list(runs.iterdir()))}.jsonl").write_text(json.dumps({"type": "total", **self.total}) + "\n")
        return self.code, self.out


class Night(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.cassette = self.dir / "night.jsonl"
        self.cassette.write_text("{}\n{}\n")
        self.total = {"calls": 2, "sessions": 3, "accepted": 4, "given_up": 1, "waiting": 0}

    def run_night(self, mode: str, code: int, runs: list[dict], proxy: dict, guard=None, total=None, resume=None):
        stack = FakeStack(self.dir / "stack", code, {"runs": runs, "proxy": proxy}, total or self.total)
        return stack, junk_chain.night(stack, guard, DAYS[0], mode, self.cassette, self.dir / "misses.jsonl", resume)

    def test_a_replayed_night_reports_its_own_runs_and_asks_with_no_gateway(self):
        earlier = self.dir / "stack" / junk_chain.TAG / "night" / "runs" / "run-0.jsonl"
        earlier.parent.mkdir(parents=True)
        earlier.write_text(json.dumps({"type": "total", "calls": 9, "sessions": 9, "accepted": 9}) + "\n")
        stack, result = self.run_night("replay", 0, [{"exit": 0, "waiting": 0}], {"misses": 0})
        self.assertEqual(stack.asked, [(["night", junk_chain.TAG, "--replay", str(self.cassette)], None,
                                        {"PASEKA_NIGHT_CONCURRENCY": "1"})])
        self.assertEqual((result["calls"], result["reports"]), (2, ["run-1.jsonl"]))
        self.assertEqual({k: result["totals"][k] for k in ("sessions", "accepted", "stalled")},
                         {"sessions": 3, "accepted": 4, "stalled": 1})

    def test_a_replay_miss_needs_the_model_and_keeps_the_misses(self):
        misses = self.dir / "proxy-misses.jsonl"
        misses.write_text('{"key": "k"}\n')
        with self.assertRaisesRegex(junk_chain.ModelStage, "1 turn\\(s\\) missed"):
            self.run_night("replay", 3, [{"exit": 1, "stderr": ""}], {"misses": 1, "misses_file": str(misses)})
        self.assertEqual((self.dir / "misses.jsonl").read_text(), '{"key": "k"}\n')

    def test_a_replay_that_asks_fewer_turns_than_recorded_needs_the_model(self):
        with self.assertRaisesRegex(junk_chain.ModelStage, "1 recorded turn\\(s\\) left unasked"):
            self.run_night("replay", 0, [{"exit": 0}], {"misses": 0}, total={**self.total, "calls": 1})

    def test_a_recorded_night_goes_through_the_guard_and_fails_on_a_failed_run(self):
        guard = SimpleNamespace(day=None, stopped=None, server_address="/run/guard.sock", turns=0)
        with self.assertRaisesRegex(junk_chain.NightFailed, "a run exited 1: boom"):
            self.run_night("record", 0, [{"exit": 1, "stderr": "boom"}], {"unrecorded": 0}, guard)
        self.assertEqual(guard.day, DAYS[0])

    def test_a_recorded_night_serves_its_earlier_cassette_through_the_guard_one_call_at_a_time(self):
        guard = SimpleNamespace(day=None, stopped=None, server_address="/run/guard.sock", turns=0)
        earlier = self.dir / "earlier.jsonl"
        stack, _ = self.run_night("record", 0, [{"exit": 0}], {"unrecorded": 0}, guard, resume=earlier)
        self.assertEqual(stack.asked, [(["night", junk_chain.TAG, "--record", str(self.cassette), "--resume",
                                         str(earlier)], "/run/guard.sock", {"PASEKA_NIGHT_CONCURRENCY": "1"})])

    def test_a_recorded_night_reports_the_turns_its_guard_asked_live(self):
        guard = SimpleNamespace(day=None, stopped=None, server_address="/run/guard.sock", turns=5)
        stack = FakeStack(self.dir / "stack", 0, {"runs": [{"exit": 0}], "proxy": {"unrecorded": 0}}, self.total)
        ask = stack.pstack

        def asked_once_live(*args, **kwargs):
            guard.turns += 1
            return ask(*args, **kwargs)
        stack.pstack = asked_once_live
        result = junk_chain.night(stack, guard, DAYS[0], "record", self.cassette, self.dir / "misses.jsonl", None)
        self.assertEqual(result["live"], 1)

    def test_a_recorded_night_the_guard_stopped_at_the_cap_raises_its_cap_error(self):
        guard = SimpleNamespace(day=None, stopped=CapError("over"), server_address="/run/guard.sock", turns=0)
        with self.assertRaisesRegex(CapError, "over"):
            self.run_night("record", 0, [{"exit": 0}], {"unrecorded": 0}, guard)

    def test_a_recorded_night_with_an_unrecorded_turn_fails(self):
        guard = SimpleNamespace(day=None, stopped=None, server_address="/run/guard.sock", turns=0)
        with self.assertRaisesRegex(junk_chain.NightFailed, "1 turn\\(s\\) unrecorded"):
            self.run_night("record", 3, [{"exit": 0}], {"unrecorded": 1}, guard)


class ConnectorRetry(unittest.TestCase):
    """`junk_chain.connector_run` on a fake `paseka-connectors` that writes the run record of each
    outcome it is given, in turn, to the runner's log."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.log, self.outcomes = self.dir / "connectors.log", self.dir / "outcomes.json"
        fake = self.dir / "paseka-connectors"
        fake.write_text(f"""#!/usr/bin/env python3
import json, sys
outcomes = json.load(open({str(self.outcomes)!r}))
outcome, stderr = outcomes.pop(0)
json.dump(outcomes, open({str(self.outcomes)!r}, "w"))
with open({str(self.log)!r}, "a") as f:
    f.write(json.dumps({{"connector": sys.argv[2], "outcome": outcome, "stderr": stderr, "stored": 3}}) + "\\n")
sys.exit(0 if outcome == "ok" else 1)
""")
        fake.chmod(0o755)

    def run_with(self, *outcomes: tuple[str, str]):
        self.outcomes.write_text(json.dumps(outcomes))
        with contextlib.redirect_stderr(io.StringIO()) as err:
            try:
                return junk_chain.connector_run(self.dir, self.dir / "paseka.toml", self.log, "gmail", 1), err.getvalue()
            finally:
                self.left = json.loads(self.outcomes.read_text())

    def test_a_run_whose_archive_put_was_interrupted_runs_once_more(self):
        eintr = ("archive", 'put "6ad5": socket: Interrupted system call (os error 4)')
        (record, again), err = self.run_with(eintr, ("ok", ""))
        self.assertEqual((record["outcome"], again, self.left), ("ok", True, []))
        self.assertIn("gmail runs once more after an interrupted archive put", err)

    def test_a_second_interrupted_put_or_another_failure_stops(self):
        eintr = ("archive", "socket: Interrupted system call (os error 4)")
        with self.assertRaisesRegex(SystemExit, "Interrupted system call"):
            self.run_with(eintr, eintr, ("ok", ""))
        self.assertEqual(self.left, [["ok", ""]])
        with self.assertRaisesRegex(SystemExit, "connection refused"):
            self.run_with(("archive", "socket: connection refused"), ("ok", ""))
        self.assertEqual(self.left, [["ok", ""]])
        self.assertEqual(self.run_with(("ok", ""))[0], ({"connector": "gmail", "outcome": "ok", "stderr": "",
                                                          "stored": 3}, False))


class Upstream(StubGateway):
    """A gateway that answers every turn with the same short JSON; `asked` counts the turns."""

    def __init__(self, path: str):
        self.asked = 0
        self.serve(path)

    def answer(self, body: dict) -> dict:
        self.asked += 1
        return {"items": []}


def ask(sock: str, system: str, max_tokens: int) -> int:
    body = json.dumps({"route": "small", "system": system, "max_tokens": max_tokens, "request_id": "night-1-1",
                       "messages": [{"role": "user", "content": [{"type": "text", "text": "x"}]}]})
    c = UnixHTTP(sock, 10)
    try:
        c.request("POST", "/v1/model/turn", body, {"Content-Type": "application/json"})
        r = c.getresponse()
        r.read()
        return r.status
    finally:
        c.close()


class PreTurnGuard(unittest.TestCase):
    # The upstream's answer `{"items": []}` is 13 characters: 4 output tokens.
    OUT = 4

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="jg-", dir=os.environ.get("XDG_RUNTIME_DIR") or "/tmp"))
        self.addCleanup(shutil.rmtree, self.dir)
        self.upstream = Upstream(str(self.dir / "up.sock"))
        self.addCleanup(self.upstream.__exit__)
        self.tally_file = self.dir / "tally.jsonl"

    def guard(self, max_out: int) -> junk_chain.Guard:
        tally = Tally(self.tally_file, "run", {}, 10**6, max_out, "night")
        guard = junk_chain.Guard(str(self.dir / "guard.sock"), str(self.upstream.server_address), tally)
        self.addCleanup(guard.__exit__)
        guard.day = DAYS[0]
        return guard

    def tallied(self) -> list[dict]:
        return [json.loads(x) for x in self.tally_file.read_text().splitlines()] if self.tally_file.exists() else []

    def test_a_turn_of_a_stage_with_no_tallied_turn_is_estimated_at_its_max_tokens(self):
        guard = self.guard(max_out=100)
        self.assertEqual(ask(guard.server_address, JUDGE, 101), 503)
        self.assertEqual((self.upstream.asked, self.tallied()), (0, []))
        self.assertIsInstance(guard.stopped, CapError)
        self.assertEqual(ask(guard.server_address, JUDGE, 1), 503)

    def test_a_later_turn_of_a_stage_is_estimated_at_the_most_its_stage_took(self):
        guard = self.guard(max_out=100)
        self.assertEqual(ask(guard.server_address, JUDGE, 100), 200)
        self.assertEqual(ask(guard.server_address, JUDGE, 1000), 200)
        self.assertEqual([(x["request_id"], x["tokens_out"]) for x in self.tallied()],
                         [(f"night-judge-{DAYS[0]}-1", self.OUT), (f"night-judge-{DAYS[0]}-2", self.OUT)])
        self.assertEqual(ask(guard.server_address, EXTRACT, 100), 503)
        self.assertEqual(self.upstream.asked, 2)

    def busy_upstream(self, times: int, error: dict, status: int = 200) -> list[float]:
        """The gateway answers `error` alone `times` times before it answers turns; the guard's waits."""
        left, waits, real = [times], [], junk_chain.GuardHandler.forward

        def forward(handler, body):
            if not left[0]:
                return real(handler, body)
            left[0] -= 1
            self.upstream.asked += 1
            raw = json.dumps(error if status != 200 else {"type": "error", "error": error}).encode() + b"\n"
            head = b"HTTP/1.1 %d X\r\nContent-Length: %d\r\n\r\n" % (status, len(raw))
            return head, raw, status, [json.loads(raw)] if status == 200 else []
        for target, name, new in ((junk_chain.GuardHandler, "forward", forward),
                                  (junk_chain.time, "sleep", waits.append)):
            p = mock.patch.object(target, name, new)
            p.start()
            self.addCleanup(p.stop)
        return waits

    def test_a_turn_a_busy_gateway_refused_is_asked_again_and_the_night_goes_on(self):
        for status in (200, 429):
            with self.subTest(status=status):
                waits = self.busy_upstream(2, {"class": "overloaded", "retryable": True, "retry_after": 3}, status)
                guard = self.guard(max_out=10**6)
                self.assertEqual(ask(guard.server_address, JUDGE, 100), 200)
                self.assertEqual(([w for w in waits if w >= 1], guard.stopped), ([3, 4], None))
                self.assertEqual(len(self.tallied()), 1)
                guard.__exit__()
                self.tally_file.unlink()
                (self.dir / "guard.sock").unlink()

    def test_a_gateway_that_stays_busy_or_an_error_that_is_final_stops_the_night(self):
        busy = {"class": "overloaded", "retryable": True}
        for error, asked in ((busy, junk_chain.BUSY_ASKS), ({**busy, "retryable": False}, 1),
                             ({**busy, "class": "quota_exhausted"}, 1)):
            with self.subTest(error=error):
                self.upstream.asked = 0
                self.busy_upstream(100, error)
                guard = self.guard(max_out=10**6)
                ask(guard.server_address, JUDGE, 100)
                self.assertEqual(self.upstream.asked, asked)
                self.assertIsNotNone(guard.stopped)
                guard.__exit__()
                (self.dir / "guard.sock").unlink()

    def test_each_stage_is_tallied_under_its_own_name(self):
        guard = self.guard(max_out=10**6)
        for system in (EXTRACT, "You take stock of a personal archive.", JUDGE,
                       "You check whether two entities are one.", "You sort notes into a garden.", "Unknown."):
            self.assertEqual(ask(guard.server_address, system, 100), 200)
        self.assertEqual([x["request_id"].split("-")[1] for x in self.tallied()],
                         ["extract", "label", "judge", "merge", "extract", "other"])


if __name__ == "__main__":
    unittest.main()
