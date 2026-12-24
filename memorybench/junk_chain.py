#!/usr/bin/env python3
"""Stages S1 and S2 of a junk slice, one night per day (paseka ADR-0180): for each day of the
window the slice's items of that day and before reach an isolated archive through Paseka's
connectors, whose cursors make only that day's items new, then the gardener runs one night.

  junk_chain.py nights --slice DIR --start YYYY-MM-DD --days N --work DIR --bin DIR --model FILE
                       --paseka-commit SHA [--route R]
                       (--replay | --record --gateway SOCK --tally FILE --run-id ID
                        --max-tokens-in N --max-tokens-out N [--resume DIR])

Every night runs with one stage-c call in flight. Night d replays its accepted cassette
`WORK/nights/<d>.jsonl` with no gateway; without one it is recorded through `--gateway` behind the
tally's pre-turn guard, each turn `--resume`'s `<d>.jsonl` answers served from it, or stops a
`--replay` with exit 3. A connector run whose archive put was interrupted runs once more. Only a
night whose runs all succeed with nothing missed, unrecorded or refused becomes accepted.
`WORK/nights.jsonl` gets one line per night, its `served` the turns of its cassette not asked live
(all of a replayed night's). After the last night `WORK/set/` holds S0, S1 and
S2 named and described as `snapshots.py` does, with `index.json`. Exit 0 done, 1 a connector run,
the archive's check or a night failed, 2 a usage or input error, 3 a night needs the model (no
cassette in `--replay`, a miss, or fewer turns asked than recorded), 4 the run id's tokens over a
cap or short of a turn's estimate.
"""
import argparse
import contextlib
import json
import os
import re
import shutil
import socket
import socketserver
import sqlite3
import sys
import tempfile
import threading
import time
from datetime import date, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
# `python3 -I` leaves the script's own directory off sys.path
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import night_replay  # noqa: E402
import slice_export  # noqa: E402
import slice_google  # noqa: E402
import slice_import  # noqa: E402
from evals import c4g_proxy  # noqa: E402
from figures import night_totals  # noqa: E402
from junk import TZ, CapError, GatewayError, Tally, reading, window_dates  # noqa: E402
from night_replay import Stack, garden_dir  # noqa: E402
from search_rerun import garden_version  # noqa: E402
from snapshots import SET_KIND, canonical, finish, sha256_bytes, sha256_file, snapshot_name  # noqa: E402

TAG = slice_import.TAG
SET = "junk-nights"
ROUTE = "small"
# Stage c walks every source of the archive (paseka ADR-0186), as an owner's night does.
SOURCES = "*"
BINARIES = tuple(dict.fromkeys(slice_import.BINARIES + night_replay.BINARIES))
EXIT_FAILED, EXIT_USAGE, EXIT_MODEL_STAGE, EXIT_CAP = 1, 2, 3, 4
# Stage c numbers new facts in the order its calls answer, and judge and merge requests carry those
# numbers, so only one call in flight makes a night's requests, and its replay, deterministic.
SERIAL = {"PASEKA_NIGHT_CONCURRENCY": "1"}
INTERRUPTED = "Interrupted system call"
# The system prompts of the night and of junk_answers.py by their opening words, and the stage
# the guard tallies them under.
STAGES = {"You sort a personal archive": "extract", "You sort the history": "extract",
          "You sort notes": "extract", "You take stock": "label", "You check new facts": "judge",
          "You check whether two entities": "merge", "You answer a question": "answer",
          "You grade an answer": "verdict"}


class NightFailed(Exception):
    """A connector run, the archive's check or a night that failed."""


class ModelStage(Exception):
    """A night its cassette cannot serve: none in replay mode, a miss, or turns left unasked."""


# --- the slice by day ---

def day_of(at: float) -> str:
    """The Europe/Belgrade date of Unix time `at`."""
    return datetime.fromtimestamp(at, TZ).date().isoformat()


def slice_items(slice_dir: Path) -> list[dict]:
    """Every item of the slice the connectors put, each version of an event apart: `source` (the
    archive source), `external_id`, `day` it was said, written, sent or (an event) updated in
    Europe/Belgrade, and `record` (the file, Telegram's message id, the event version)."""
    out = [{"source": slice_import.CONNECTORS[kind], "external_id": e["id"], "at": e["at"], "record": e["record"]}
           for kind in slice_export.KINDS for e in slice_export.export(slice_dir, kind)["entries"]]
    out += [{"source": "gmail", "external_id": m["id"], "at": m["internalDate"] / 1000, "record": {"file": m["file"]}}
            for m in slice_google.messages(slice_dir)]
    out += [{"source": "calendar", "external_id": e["id"],
             "at": slice_export.rfc3339(e["updated"], f"calendar/events.json: event {e['id']} updated"),
             "record": {"event": e}} for e in slice_google.changes(slice_dir)]
    for i in out:
        i["day"] = day_of(i.pop("at"))
    return out


def partition(items: list[dict], dates: list[str]) -> dict[str, list[dict]]:
    """`items` by day over the window `dates`; an item of another day is an `ExportError`."""
    out: dict[str, list[dict]] = {d: [] for d in dates}
    for i in items:
        if i["day"] not in out:
            raise slice_export.ExportError(f"{i['source']} {i['external_id']}: day {i['day']} is outside the "
                                           f"window {dates[0]}..{dates[-1]}")
        out[i["day"]].append(i)
    return out


def write_view(slice_dir: Path, items: list[dict], view: Path, day: str) -> None:
    """`view` made the slice of the `items` of `day` and before: their chat messages, transcript,
    note and mail files, and the event versions updated by then."""
    shutil.rmtree(view, ignore_errors=True)
    for d in (*slice_export.KINDS, "mail", "calendar"):
        (view / d).mkdir(parents=True)
    kept = [i for i in items if i["day"] <= day]
    messages: dict[str, set[int]] = {}
    for i in kept:
        r = i["record"]
        if i["source"] == slice_import.CONNECTORS["telegram"]:
            messages.setdefault(r["file"], set()).add(r["message"])
        elif i["source"] != "calendar":
            (view / r["file"]).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(slice_dir / r["file"], view / r["file"])
    for rel, ids in messages.items():
        export = json.loads((slice_dir / rel).read_text("utf-8"))
        (view / rel).parent.mkdir(parents=True)
        (view / rel).write_text(json.dumps({**export, "messages": [m for m in export["messages"] if m["id"] in ids]},
                                           ensure_ascii=False, indent=1) + "\n", "utf-8")
    events = [i["record"]["event"] for i in kept if i["source"] == "calendar"]
    (view / "calendar" / "events.json").write_text(json.dumps(events, ensure_ascii=False, indent=1) + "\n", "utf-8")


# --- the pre-turn guard ---

def stage_of(system: str) -> str:
    """The night stage of a turn by its system prompt; `other` for a prompt of no known stage."""
    return next((stage for words, stage in STAGES.items() if system.startswith(words)), "other")


class Guard(socketserver.ThreadingUnixStreamServer):
    """A C4G forwarder on `path` to the gateway `upstream` that adds every answered turn to
    `tally` as `<tally prefix>-<stage>-<day>-<n>` before the caller gets the answer (`day` is the
    night's day, or the question id of a junk_answers.py turn), and refuses, with a
    503, any turn once the output left under the cap is short of it and the turns in flight at
    their stages' estimates, or once a total exceeded a cap or an answer could not be tallied."""

    daemon_threads = True

    def __init__(self, path: str, upstream: str, tally: Tally):
        self.upstream, self.tally = upstream, tally
        self.day = ""
        self.turns = 0
        self.flight: list[str] = []
        self.stopped: Exception | None = None
        self.lock = threading.Lock()
        super().__init__(path, GuardHandler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.shutdown()
        self.server_close()

    def admit(self, stage: str, ceiling: int) -> str:
        """The tally's request id of a turn of `stage`; raises the guard's stop or `CapError`."""
        with self.lock:
            if self.stopped is not None:
                raise self.stopped
            try:
                self.tally.cover([*self.flight, stage], ceiling)
            except CapError as e:
                self.stopped = e
                raise
            self.turns += 1
            self.flight.append(stage)
            return f"{self.tally.prefix}-{stage}-{self.day}-{self.turns}"

    def settle(self, stage: str, request_id: str, events: list | None) -> None:
        """Adds an answered turn's events to the tally, none for an answer that is not a turn
        stream; a stream that is cut or lacks usage or route stops the guard."""
        with self.lock:
            self.flight.remove(stage)
            try:
                if events is None:
                    raise GatewayError(f"{request_id}: the answer is cut or breaks C4G")
                if events:
                    self.tally.add(request_id, reading(request_id, events))
            except (CapError, GatewayError) as e:
                self.stopped = self.stopped or e


# A turn the gateway refuses as busy is asked again this many times, after 2, 4, ... at most 60 s.
BUSY_ASKS = 8


def busy(status: int, events: list | None, raw: bytes) -> dict | None:
    """The error of an answer that is one retryable error and nothing else, so no output was spent; None for
    any other answer and for a used-up quota, which outlasts the wait here."""
    if status == 200:
        error = events[0].get("error") if events and len(events) == 1 else None
    else:
        try:
            error = json.loads(raw)
        except ValueError:
            return None
        if isinstance(error, dict):
            error = error.get("error", error)
    if isinstance(error, dict) and error.get("retryable") is True and error.get("class") != "quota_exhausted":
        return error
    return None


class GuardHandler(socketserver.StreamRequestHandler):
    server: Guard

    def handle(self) -> None:
        _, lines = c4g_proxy.read_head(self.rfile)
        body = self.rfile.read(int(c4g_proxy.headers_of(lines)["content-length"]))
        turn = json.loads(body)
        stage = stage_of(turn["system"])
        try:
            request_id = self.server.admit(stage, turn["max_tokens"])
        except (CapError, GatewayError) as e:
            self.refuse(f"junk_chain guard: {str(e).splitlines()[0]}")
            return
        head, raw, events, failure = b"", b"", None, None
        try:
            for asked in range(1, BUSY_ASKS + 1):
                head, raw, status, events = self.forward(body)
                error = busy(status, events, raw)
                if error is None or asked == BUSY_ASKS:
                    break
                wait = max(min(60, 2 ** asked), error.get("retry_after") or 0)
                print(f"junk_chain.py: {request_id}: the gateway is busy, asked again in {wait} s: {json.dumps(error)}",
                      file=sys.stderr)
                time.sleep(wait)
        except (OSError, c4g_proxy.Refused) as e:
            failure = e
        finally:
            self.server.settle(stage, request_id, events)
        if head:
            self.wfile.write(head + raw)
        else:
            self.refuse(f"junk_chain guard: gateway {self.server.upstream}: {failure}")

    def forward(self, body: bytes) -> tuple[bytes, bytes, int, list | None]:
        """One ask of the gateway: the answer's head, body and status, and its events, [] for an answer other
        than 200, which spent no model output, and None for a 200 that cannot be read."""
        raw = bytearray()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as up:
            up.connect(self.server.upstream)
            up.sendall(b"POST /v1/model/turn HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\n"
                       b"Content-Length: %d\r\nConnection: close\r\n\r\n" % len(body) + body)
            with up.makefile("rb", buffering=0) as rfile:
                head, lines = c4g_proxy.read_head(rfile)
                while chunk := rfile.read(64 * 1024):
                    raw += chunk
        status = c4g_proxy.status_of(lines[0])
        chunked = "chunked" in c4g_proxy.headers_of(lines).get("transfer-encoding", "").lower()
        return head, bytes(raw), status, c4g_proxy.complete_events(bytes(raw)) if status == 200 and chunked else []

    def refuse(self, message: str) -> None:
        data = json.dumps({"class": "unavailable", "retryable": False, "message": message}).encode()
        self.wfile.write(b"HTTP/1.1 503 Service Unavailable\r\nContent-Type: application/json\r\n"
                         b"Content-Length: %d\r\nConnection: close\r\n\r\n%s" % (len(data), data))


# --- the nights ---

def plan(nights: Path, day: str, record: bool) -> tuple[str, Path]:
    """How night `day` runs: `replay` of its accepted cassette, else `record` into a fresh partial
    one; `ModelStage` without a cassette in replay mode."""
    cassette = nights / f"{day}.jsonl"
    if cassette.is_file():
        return "replay", cassette
    if not record:
        raise ModelStage(f"night {day}: no cassette {cassette}")
    part = nights / f"{day}.jsonl.part"
    part.unlink(missing_ok=True)
    return "record", part


def cassette_usage(path: Path) -> tuple[int, int, list[str]]:
    """The input (with cache reads and writes) and output tokens of the last usage event of
    every answered turn of a cassette, and the models of their route events."""
    tokens_in = tokens_out = 0
    models = set()
    for entry in c4g_proxy.read_cassette(str(path)):
        events = entry["answer"]["events"] if entry["answer"]["status"] == 200 else []
        usage = [e["usage"] for e in events if e["type"] == "usage"]
        if usage:
            tokens_in += usage[-1]["input"] + usage[-1]["cache_read"] + usage[-1]["cache_write"]
            tokens_out += usage[-1]["output"]
        models |= {e["route"]["model"] for e in events if e["type"] == "route"}
    return tokens_in, tokens_out, sorted(models)


def cited(garden: Path, ids: set[str]) -> int:
    """The facts of `garden` whose `source_ref` cites an archive item of `ids`."""
    con = sqlite3.connect(f"file:{garden}?mode=ro", uri=True)
    try:
        refs = [r for (r,) in con.execute("SELECT source_ref FROM facts")]
    finally:
        con.close()
    return sum(1 for r in refs if r.startswith("archive:") and r.split(":", 1)[1] in ids)


def connector_run(bin_dir: Path, config: Path, log: Path, name: str, port: int) -> tuple[dict, bool]:
    """The record of connector `name`'s run and whether it ran twice: a run whose archive put was
    interrupted runs once more, and any other failure or a second one stops."""
    try:
        return slice_import.run(bin_dir, config, log, name, port), False
    except SystemExit as e:
        if INTERRUPTED not in str(e):
            raise
        print(f"junk_chain.py: {name} runs once more after an interrupted archive put: {e}", file=sys.stderr)
    return slice_import.run(bin_dir, config, log, name, port), True


def import_day(bin_dir: Path, config: Path, log: Path, names: list[str], view: Path, archive: Path,
               day_items: list[dict], before: dict) -> list[dict]:
    """Runs every connector once on `view` and checks that the archive, which held `before`
    (archive entries by source and external id), gained exactly the day's items of a new source
    and external id and that no run met a duplicate; the new entries. A connector's name is its
    archive source."""
    runs, retried = {}, set()
    with slice_google.FakeGoogle(view) as google:
        for name in names:
            runs[name], again = connector_run(bin_dir, config, log, name, google.port)
            if again:
                retried.add(name)
    after = {(i["source"], i["external_id"]): i for i in slice_import.archived(archive)}
    want = {(i["source"], i["external_id"]) for i in day_items} - before.keys()
    new = after.keys() - before.keys()
    wrong = [f"missing {s} {x}" for s, x in sorted(want - new)] + [f"unexpected {s} {x}" for s, x in sorted(new - want)]
    # a retry puts again what the interrupted run stored, so the archive counts a retried source
    wrong += [f"{n}: a duplicate put" for n, r in runs.items() if r["duplicate"] and n not in retried]
    stored = sum(r["stored"] for n, r in runs.items() if n not in retried) + sum(1 for s, _ in new if s in retried)
    if stored != len(new):
        wrong.append(f"the runs stored {stored}, the archive gained {len(new)}")
    if wrong:
        counts = {n: {k: r[k] for k in ("stored", "duplicate", "conflict")} for n, r in runs.items()}
        raise NightFailed("; ".join(wrong) + f"; runs: {json.dumps(counts)}")
    before.update(after)
    return [after[k] for k in sorted(new)]


def night(stack: Stack, guard: Guard | None, day: str, mode: str, cassette: Path, keep: Path,
          resume: Path | None) -> dict:
    """Runs night `day` in `stack` with one stage-c call in flight, a record serving `resume`'s
    answers by key; its runs, reports, model calls and the turns its guard asked live. A miss or turns left unasked raise
    `ModelStage` with the misses copied to `keep`; a failed run, an unrecorded turn or a stopped
    guard raise `NightFailed` or the guard's `CapError`."""
    runs_dir = stack.cdir(TAG) / "night" / "runs"
    seen = set(runs_dir.glob("*.jsonl"))
    if guard is not None:
        guard.day = day
    asked = guard.turns if guard is not None else 0
    t0 = time.monotonic()
    args = ["night", TAG, f"--{mode}", str(cassette)] + (["--resume", str(resume)] if resume else [])
    code, out = stack.pstack(args, gateway=str(guard.server_address) if mode == "record" else None, env=SERIAL)
    wall = round(time.monotonic() - t0, 1)
    reports = sorted(set(runs_dir.glob("*.jsonl")) - seen)
    lines = [[json.loads(x) for x in p.read_text().splitlines() if x.strip()] for p in reports]
    calls = sum(o["calls"] for rep in lines for o in rep if o.get("type") == "total")
    if mode == "replay":
        if code == EXIT_MODEL_STAGE:
            shutil.copyfile(out["proxy"]["misses_file"], keep)
            raise ModelStage(f"night {day}: {out['proxy']['misses']} turn(s) missed, see {keep}")
        recorded = len(cassette.read_text().splitlines())
        if calls < recorded:
            raise ModelStage(f"night {day}: {recorded - calls} recorded turn(s) left unasked")
    elif guard.stopped is not None:
        if isinstance(guard.stopped, CapError):
            raise guard.stopped
        raise NightFailed(f"night {day}: {guard.stopped}")
    elif code:
        raise NightFailed(f"night {day}: {out['proxy']['unrecorded']} turn(s) unrecorded")
    failed = [r for r in out["runs"] if r["exit"]]
    if failed:
        raise NightFailed(f"night {day}: a run exited {failed[0]['exit']}: {failed[0]['stderr'][-500:]}")
    return {"runs": len(out["runs"]), "calls": calls, "wall_s": wall, "reports": [p.name for p in reports],
            "totals": night_totals(lines), "live": (guard.turns if guard is not None else 0) - asked}


def nights(slice_dir: Path, start: date, days: int, work: Path, bin_dir: Path, model: Path, commit: str,
           route: str, guard: Guard | None, resume: Path | None) -> dict:
    """Imports and gardens every day of the window in a fresh stack, replaying each accepted
    night and recording the others through `guard` (none in replay mode), served from
    `resume/<day>.jsonl` where it answers; writes `WORK/nights.jsonl` and, after the last night, the
    set `WORK/set/`. Returns the set's index."""
    dates = window_dates(start, days)
    items = slice_items(slice_dir)
    by_day = partition(items, dates)
    out = work / "set"
    if out.exists():
        raise slice_export.ExportError(f"{out} exists")
    lacking = [d for d in dates if resume is not None and not (resume / f"{d}.jsonl").is_file()]
    if lacking:
        raise slice_export.ExportError(f"{resume} has no cassette of {', '.join(lacking)}")
    for d in ("nights", "misses"):
        (work / d).mkdir(parents=True, exist_ok=True)
    lines_file = work / "nights.jsonl"
    lines_file.write_text("")
    with Stack(work / "stack", bin_dir, model) as stack:
        stack.pstack(["up", TAG, "--route", route, "--sources", SOURCES])
        view = stack.root / "view"
        config, log, names = slice_import.connectors(stack, bin_dir, view)
        archive, garden = stack.cdir(TAG) / "memory.archive", stack.cdir(TAG) / "garden.sqlite3"
        stored: dict = {}
        records: dict = {}
        for n, day in enumerate(dates):
            if n:
                # a run's unit and broker socket are named by its connector and Unix second
                time.sleep(1.1)
            write_view(slice_dir, items, view, day)
            new = import_day(bin_dir, config, log, names, view, archive, by_day[day], stored)
            for key, record in slice_import.slice_records(view).items():
                records.setdefault(key, record)
            mode, cassette = plan(work / "nights", day, guard is not None)
            earlier = resume / f"{day}.jsonl" if resume is not None and mode == "record" else None
            result = night(stack, guard, day, mode, cassette, work / "misses" / f"{day}.jsonl", earlier)
            if mode == "record":
                cassette = cassette.rename(work / "nights" / f"{day}.jsonl")
            tokens_in, tokens_out, _ = cassette_usage(cassette)
            line = {"day": day, "mode": mode, "items": len(new), "runs": result["runs"],
                    "sessions": result["totals"]["sessions"], "accepted": result["totals"]["accepted"],
                    "stalled": result["totals"]["stalled"], "tokens_in": tokens_in, "tokens_out": tokens_out,
                    "wall_s": result["wall_s"],
                    "served": len(cassette.read_text().splitlines()) - result["live"], "cited": cited(garden, {i["id"] for i in new}),
                    "reports": result["reports"], "cassette_sha256": sha256_file(cassette)}
            with open(lines_file, "a") as f:
                f.write(json.dumps(line) + "\n")
            print(f"junk_chain.py: night {day} {mode}: {len(new)} new items, {line['accepted']} accepted, "
                  f"{line['cited']} facts cite the day's items", file=sys.stderr)
        stack.down(TAG)
        items_put = slice_import.archived(archive)
        return write_set(slice_dir, dates, bin_dir, model, commit, route, stack, items_put, records, work)


def write_set(slice_dir: Path, dates: list[str], bin_dir: Path, model: Path, commit: str, route: str,
              stack: Stack, items: list[dict], records: dict, work: Path) -> dict:
    """S0 the slice, S1 the final archive and `items.jsonl`, S2 the garden (WAL checkpointed),
    the night state with every night's reports, the night cassettes and `nights.jsonl`, into
    `WORK/set/` with `index.json`."""
    out = work / "set"
    subject = {"release": None, "commit": commit}
    identity = f"paseka-{commit[:8]}"
    window = {"start": dates[0], "days": len(dates)}
    common = {"subject": subject, "run": SET, "date": None, "cassette": None, "model": None, "cost": None}
    cassettes = {d: work / "nights" / f"{d}.jsonl" for d in dates}
    usage = {d: cassette_usage(p) for d, p in cassettes.items()}
    out.mkdir()
    entries = []
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        tmp = Path(tmp)
        d0 = tmp / "S0"
        d0.mkdir()
        inputs0 = slice_import.build_sources(slice_dir, d0)
        n0 = snapshot_name("bench-sources", "data", inputs0)
        entries.append({"stage": "S0", **finish(d0, "bench-sources", n0, {
            **common, "identity": "data", "subject": {"release": None, "commit": None}, "stage": "S0",
            "parent": None, "inputs": inputs0,
            "note": "the raw export slice: telegram/, voice/, notes/, mail/, calendar/"}, out)})

        d1 = tmp / "S1"
        slice_import.build_archive(stack.cdir(TAG) / "memory.archive", items, records, d1)
        inputs1 = {**slice_import.archive_inputs(n0, bin_dir, commit), "window": window}
        n1 = snapshot_name("bench-archive", identity, inputs1)
        entries.append({"stage": "S1", **finish(d1, "bench-archive", n1, {
            **common, "identity": identity, "stage": "S1", "parent": n0, "inputs": inputs1,
            "note": "memory.archive after the last day (each day's items put by paseka-connectors through "
                    "paseka-connector-custom --kind cli and through paseka-connector-gmail and "
                    "paseka-connector-calendar against slice_google.py; put_at = at) and items.jsonl: "
                    "archive id -> slice record of the version put"}, out)})

        d2 = tmp / "S2"
        dest = d2 / "containers" / TAG
        garden_dir(stack, TAG, dest)
        (dest / "nights").mkdir()
        for p in cassettes.values():
            shutil.copyfile(p, dest / "nights" / p.name)
        shutil.copyfile(work / "nights.jsonl", dest / "nights.jsonl")
        sha = {d: sha256_file(p) for d, p in cassettes.items()}
        binaries = {n: sha256_file(bin_dir / n) for n in night_replay.BINARIES}
        inputs2 = {"parent": n1, "binaries": sha256_bytes(canonical(binaries)), "embedder": sha256_file(model),
                   "cassette": sha, "pstack": sha256_file(night_replay.PSTACK), "route": route, "sources": SOURCES}
        n2 = snapshot_name("bench-garden", identity, inputs2)
        models = sorted({m for u in usage.values() for m in u[2]})
        entries.append({"stage": "S2", **finish(d2, "bench-garden", n2, {
            **common, "identity": identity, "stage": "S2", "parent": n1, "inputs": inputs2, "cassette": sha,
            "binaries": {"version": garden_version(bin_dir)[0], **binaries}, "window": window,
            "model": "+".join(models) or None,
            "cost": {"tokens_in": sum(u[0] for u in usage.values()), "tokens_out": sum(u[1] for u in usage.values())},
            "note": "garden.sqlite3 after one night per day of the window (WAL checkpointed), the night state "
                    "with every run's report, each night's C4G cassette nights/<day>.jsonl and nights.jsonl; "
                    "cost is the cassettes' recorded usage"}, out)})
    notice = out / "NOTICE.md"
    notice.write_text(slice_import.NOTICE)
    index = {"kind": SET_KIND, "version": 1, "set": SET, "release": None,
             "builder": {"name": "paseka-evals memorybench/junk_chain.py", "commit": None},
             "subject": subject, "identity": identity, "licences": "NOTICE.md",
             "notice_sha256": sha256_file(notice), "snapshots": entries}
    (out / "index.json").write_text(json.dumps(index, indent=1) + "\n")
    return index


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="junk_chain.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("nights", help="S1 and S2: one import and one night per day")
    p.add_argument("--slice", required=True, type=Path)
    p.add_argument("--start", required=True, type=date.fromisoformat)
    p.add_argument("--days", required=True, type=int)
    p.add_argument("--work", required=True, type=Path)
    p.add_argument("--bin", required=True, type=Path, help="directory holding " + ", ".join(BINARIES))
    p.add_argument("--model", required=True, type=Path, help="the embedder's model.paseka-infer")
    p.add_argument("--paseka-commit", required=True)
    p.add_argument("--route", default=ROUTE, help="the night's route alias")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--record", action="store_true", help="record each night without a cassette")
    mode.add_argument("--replay", action="store_true", help="serve every night from its cassette alone")
    p.add_argument("--gateway", help="the C4G gateway socket --record forwards to")
    p.add_argument("--tally", type=Path, help="JSON Lines of the tokens of every recorded turn per run id")
    p.add_argument("--run-id", help="the run id whose turns the tally caps")
    p.add_argument("--max-tokens-in", type=int, help="cap on the run id's input tokens over every attempt")
    p.add_argument("--max-tokens-out", type=int, help="cap on the run id's output tokens over every attempt")
    p.add_argument("--resume", type=Path, help="earlier night cassettes <day>.jsonl whose answers a record serves")
    a = ap.parse_args(argv)
    if a.days < 1:
        ap.error("--days is not positive")
    for flag in ("gateway", "tally", "run_id", "max_tokens_in", "max_tokens_out"):
        if a.record != (getattr(a, flag) is not None):
            ap.error(f"--{flag.replace('_', '-')} goes with --record and only with it")
    if a.resume is not None and not a.record:
        ap.error("--resume goes with --record")
    if not re.fullmatch(r"[0-9a-f]{40}", a.paseka_commit):
        ap.error("--paseka-commit is not a 40-character commit SHA")
    tally = Tally(a.tally, a.run_id, {}, a.max_tokens_in, a.max_tokens_out, "night") if a.record else None
    if tally is not None and tally.over():
        print(f"junk_chain.py: the tokens of run {a.run_id} already exceed a cap\n{tally.report()}", file=sys.stderr)
        return EXIT_CAP
    try:
        with tempfile.TemporaryDirectory(prefix="jg-", dir=os.environ.get("XDG_RUNTIME_DIR") or "/tmp") as tmp, \
                contextlib.ExitStack() as guarded:
            guard = guarded.enter_context(Guard(str(Path(tmp) / "guard.sock"), a.gateway, tally)) if a.record else None
            index = nights(a.slice.resolve(), a.start, a.days, a.work.resolve(), a.bin.resolve(), a.model.resolve(),
                           a.paseka_commit, a.route, guard, a.resume.resolve() if a.resume else None)
    except slice_export.ExportError as e:
        print(f"junk_chain.py: {e}", file=sys.stderr)
        return EXIT_USAGE
    except ModelStage as e:
        print(f"junk_chain.py: model-stage needed: {e}", file=sys.stderr)
        return EXIT_MODEL_STAGE
    except CapError as e:
        print(f"junk_chain.py: {e}", file=sys.stderr)
        return EXIT_CAP
    except (NightFailed, SystemExit) as e:
        print(f"junk_chain.py: {e}", file=sys.stderr)
        return EXIT_FAILED
    for s in index["snapshots"]:
        print(f"{s['stage']} {s['name']} {s['bytes']} {s['sha256']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
