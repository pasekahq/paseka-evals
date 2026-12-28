#!/usr/bin/env python3
"""Owner turns on a throwaway Paseka: was each answer right, and where did its time go?

  stand.py run --build DIR (--qb FILE --answers right|wrong | --gateway SOCK) --out DIR [--case ID|all]
      [--turn-timeout S] [--work DIR] [--keep]

DIR of --build holds an unpacked release tarball. Each scenario (scenarios.py) gets a stand of its own: the garden and
the engine on a new root under --work (default: the temporary directory), in front of them qbd and the qb gateway of
--qb with a model that plays the scenario's right or wrong script, or only the running gateway at SOCK. The stand puts
the scenario's fixtures in place, sends its message as an invented owner over C6, waits for the end of the turn, checks
what happened, writes OUT/ID/row.json, stops every process and removes the root (--keep leaves it).

Exit 0 only when every turn completed and, with `right`, passed every check, with `wrong`, failed the check its scenario
names. Any other end prints the step it failed at and the last lines of each daemon's log. Standard library only.
"""

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from http.client import HTTPException
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "memorybench")]

import scripted_model  # noqa: E402
import stand_config  # noqa: E402
from pstack import post  # noqa: E402
from scenario import Check, Place, Scenario, Seen, changes, files_of  # noqa: E402
from scenarios import SCENARIOS  # noqa: E402
from scripted_model import Step  # noqa: E402
from search_rerun import SUN_PATH_MAX  # noqa: E402
from turn_row import Turn, build_row, read_trace  # noqa: E402

READY_TIMEOUT_S = 30
TURN_TIMEOUT_S = 120.0
CALL_TIMEOUT_S = 10
STOP_TIMEOUT_S = 10
POLL_S = 0.02
LOG_LINES = 40
LOGIN = "scripted"
MODELS = {"main": "claude-opus-5-6", "small": "claude-sonnet-5-6"}

# qbd and the gateway as deploy/qb of paseka sets them up. The models are pinned: a family would read the vendor's list.
QBD_CONFIG = """[journal]
mode = "off"

[[vendors]]
name = "anthropic"
windows = [
  {{ name = "five_hour", length_s = 18000, t_burn_s = 1800 }},
  {{ name = "seven_day", length_s = 604800, t_burn_s = 43200 }},
]

[[logins]]
name = "{login}"
vendor = "anthropic"

[[roles]]
name = "paseka"

[[roles.ladder]]
difficulty = 0
candidates = [{{ vendor = "anthropic", model = "{small}", tier = 1 }}]

[[roles.ladder]]
difficulty = 1
candidates = [{{ vendor = "anthropic", model = "{main}", tier = 1 }}]

[[clients]]
name = "gateway"
uid = {uid}
role = "paseka"
"""
GATEWAY_CONFIG = """socket = "{gateway}"
qbd_socket = "{qbd}"

[[logins]]
name = "{login}"
kind = "oauth_anthropic"
base_url = "{base_url}"
credentials = "{credentials}"

[[routes]]
alias = "main"
role = "paseka"
difficulty = 1

[[routes]]
alias = "compact"
role = "paseka"
difficulty = 0

[[routes]]
alias = "small"
role = "paseka"
difficulty = 0
"""


class Failure(Exception):
    """The run cannot go on."""


class Stopped(Failure):
    """A signal asked the run to end."""


class Signals:
    """SIGTERM and SIGINT of a run. While `armed`, the first one raises `Stopped` in the main thread; at any other time
    it is kept in `got`, so that rows are written and processes stopped."""

    def __init__(self):
        self.got, self.armed = "", False
        for number in (signal.SIGTERM, signal.SIGINT):
            signal.signal(number, self.on)

    def on(self, number: int, _frame) -> None:
        self.got = self.got or signal.Signals(number).name
        if self.armed:
            self.raise_got()

    def raise_got(self) -> None:
        self.armed = False
        raise Stopped(f"stopped by {self.got}")

    def arm(self) -> None:
        self.armed = True
        if self.got:
            self.raise_got()

    def disarm(self) -> None:
        self.armed = False


def write_private(path: Path, data: str | bytes) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.touch(mode=0o600)
    path.write_bytes(data.encode() if isinstance(data, str) else data)


def processes_of(root: Path) -> list[int]:
    """The other processes whose command line or environment names `root`: the daemons and what their tools started."""
    mark, found = os.fsencode(root) + b"/", []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdecimal() or int(entry.name) == os.getpid():
            continue
        for part in ("cmdline", "environ"):
            try:
                named = mark in (entry / part).read_bytes()
            except OSError:  # it ended meanwhile, or is not ours to read
                continue
            if named:
                found.append(int(entry.name))
                break
    return found


class Stand:
    """The daemons of one root. `step` names what the stand is doing, for a failure."""

    def __init__(self, root: Path, args: argparse.Namespace, script: tuple[Step, ...], signals: Signals):
        self.root, self.build, self.qb, self.script, self.signals = root, args.build, args.qb, script, signals
        self.turn_timeout = args.turn_timeout
        self.home, self.runtime, self.github = root / "home", root / "run", root / "gh"
        self.gateway = args.gateway or self.runtime / "qb-gateway/gateway.sock"
        self.config = stand_config.stand_config(self.build, self.home, self.runtime, self.gateway)
        self.c6 = self.config["engine"]["c6_socket"]
        self.place = Place(self.home, self.github, self.call_garden)
        self.model: scripted_model.ScriptedModel | None = None
        self.procs: dict[str, subprocess.Popen] = {}
        self.step = "prepare the root"
        self.version = ""

    def log(self, name: str) -> Path:
        return self.root / "logs" / f"{name}.log"

    def start(self) -> None:
        self.prepare()
        if self.qb:
            self.start_qb()
        engine, state = self.config["engine"], Path(self.config["engine"]["journal"]).parent
        toml = self.home / ".config/paseka/paseka.toml"
        write_private(toml, stand_config.to_toml(self.config))
        write_private(Path(engine["soul_file"]), stand_config.soul())
        write_private(Path(self.config["garden"]["producer_key_file"]), os.urandom(32))
        Path(engine["skills_dir"]).mkdir(parents=True)
        for name in ("garden", "engine"):
            binary = self.build / f"paseka-{name}"
            self.spawn(name, [binary, "serve", "--config", toml], f"paseka-{name} ready ", state / "work")
        self.step = "ask the engine for its version"
        self.version = self.call_engine("is_idle", {})["version"].removeprefix("paseka-engine ")

    def prepare(self) -> None:
        sockets = [self.c6, self.config["garden"]["socket"], str(self.gateway)]
        for path in sockets:
            if len(os.fsencode(path)) > SUN_PATH_MAX:
                raise Failure(f"the socket path {path} is over {SUN_PATH_MAX} bytes: give a shorter --work")
        state = Path(self.config["engine"]["journal"]).parent
        for path in (self.root / "logs", self.root / "tmp", self.github, self.runtime / "paseka", self.runtime / "qb",
                     self.runtime / "qb-gateway", state / "work", Path(self.config["garden"]["store"]).parent):
            path.mkdir(mode=0o700, parents=True)
        fake_gh = self.github / "gh"
        fake_gh.write_text(f"#!{sys.executable} -I\n" + (HERE / "fake_gh.py").read_text("utf-8"), "utf-8")
        fake_gh.chmod(0o755)
        self.place.serve_github({})

    def start_qb(self) -> None:
        self.step = "start the scripted model"
        self.model = scripted_model.for_gateway(self.script)
        conf, qbd = self.home / ".config/qb", self.runtime / "qb/qb.sock"
        credentials = conf / "credentials" / f"{LOGIN}.json"
        write_private(credentials, json.dumps({
            "type": "oauth_anthropic", "access_token": "scripted-access", "refresh_token": "scripted-refresh",
            "expires_at": int(time.time()) + 365 * 86400}))
        write_private(self.home / "qbd/qbd.toml", QBD_CONFIG.format(login=LOGIN, uid=os.getuid(), **MODELS))
        write_private(conf / "gateway.toml", GATEWAY_CONFIG.format(
            gateway=self.gateway, qbd=qbd, login=LOGIN, base_url=self.model.base_url, credentials=credentials))
        self.spawn("qbd", [self.qb, "daemon", "--config", self.home / "qbd/qbd.toml", "--socket", qbd],
                   "qbd: listening on ", self.home)
        self.spawn("qb-gateway", [self.qb, "gateway", "--config", conf / "gateway.toml"],
                   "qb gateway: listening on ", self.home)

    def spawn(self, name: str, argv: list, ready: str, cwd: Path) -> None:
        """Starts `argv` and waits until its log holds `ready`."""
        self.step = f"start {name}"
        env = {"HOME": str(self.home), "PATH": f"{self.github}:{os.environ['PATH']}", "LANG": "C.UTF-8",
               "XDG_RUNTIME_DIR": str(self.runtime), "TMPDIR": str(self.root / "tmp")}
        with self.log(name).open("wb") as log:
            proc = subprocess.Popen(argv, cwd=cwd, env=env, umask=0o077, start_new_session=True,
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        self.procs[name] = proc
        deadline = time.monotonic() + READY_TIMEOUT_S
        while ready not in self.log(name).read_text("utf-8", "replace"):
            if proc.poll() is not None:
                raise Failure(f"{name} exited with status {proc.returncode} before it was ready")
            if time.monotonic() > deadline:
                raise Failure(f"{name} was not ready within {READY_TIMEOUT_S} s")
            time.sleep(POLL_S)

    def call(self, contract: str, socket: str, method: str, body: dict, timeout: float) -> dict:
        try:
            return post(socket, method, body, timeout)
        except TimeoutError as e:
            raise TimeoutError(f"{contract} {method}: no answer within {timeout:.0f} s") from e
        except (OSError, HTTPException, RuntimeError) as e:
            raise Failure(f"{contract} {method}: {e or type(e).__name__}") from e

    def call_engine(self, method: str, body: dict, timeout: float = CALL_TIMEOUT_S) -> dict:
        return self.call("C6", self.c6, method, body, timeout)

    def call_garden(self, method: str, body: dict) -> dict:
        return self.call("C7", self.config["garden"]["socket"], method, body, CALL_TIMEOUT_S)

    def run(self, scenario: Scenario) -> dict:
        """The row of one turn of `scenario`."""
        self.step = "set up the fixtures"
        scenario.setup(self.place)
        before = files_of(self.home)
        turn = self.ask(scenario.message)
        self.step = "read the turn"
        row = self.row(scenario.id, turn)
        calls = self.github / "calls.ndjson"
        seen = Seen(answer=turn.answer or "", home=self.home, tools=tuple(t["name"] for t in row["tools"]),
                    changed=changes(before, files_of(self.home)),
                    gh_calls=tuple(json.loads(line) for line in calls.read_text("utf-8").splitlines())
                    if calls.exists() else ())
        return row | judged(scenario.check(seen), row["error"])

    def ask(self, prompt: str) -> Turn:
        """Runs `prompt` as one owner turn. Every end is a `Turn`; a turn that does not end in time, or a signal,
        is interrupted. The signals are disarmed once it returns, so that the row of the turn is written."""
        self.step = "run the turn"
        turn = Turn(submitted_at=time.time(), ended_at=0.0, outcome="failed")
        try:
            self.follow(turn, prompt, self.turn_timeout)
        except (TimeoutError, Stopped) as e:
            self.signals.disarm()
            turn.outcome = "interrupted"
            turn.error = str(e)
            self.interrupt()
        except Failure as e:
            turn.error = str(e)
        turn.ended_at = turn.ended_at or time.time()
        self.signals.disarm()
        return turn

    def follow(self, turn: Turn, prompt: str, timeout: float) -> None:
        """Submits `prompt` and fills `turn` from its events."""
        deadline = time.monotonic() + timeout
        session = self.config["engine"]["owner_session"]
        accepted = self.call_engine("submit_turn", {
            "session": session, "prompt": prompt, "channel": self.config["engine"]["main_channel"],
            "received_at": int(turn.submitted_at * 1000)})
        if not accepted["accepted"]:
            raise Failure("the engine did not accept the turn")
        after = 0
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError(f"the turn did not end within {timeout:g} s")
            try:
                page = self.call_engine(
                    "turn_events", {"session": session, "turn": accepted["turn"], "after": after}, left)
            except TimeoutError as e:
                raise TimeoutError(f"the turn did not end within {timeout:g} s") from e
            for event in page["events"]:
                after = event["seq"]
                if event["type"] == "final":
                    turn.answer = event["text"]
                elif event["type"] == "end":
                    turn.ended_at, turn.outcome = time.time(), event["outcome"]
                    if turn.outcome != "completed":
                        turn.error = event.get("line", f"the turn ended {turn.outcome}")
                    elif turn.answer is None:
                        turn.error = "the turn completed without an answer"
                    return
            if page["state"] in ("dropped", "unknown"):
                raise Failure(f"the engine reports the turn {page['state']}")

    def interrupt(self) -> None:
        """Stops the running turn and waits until the session is idle, so that its tools are gone and its trace is
        whole. An engine that does not answer is left to `stop`."""
        session = {"session": self.config["engine"]["owner_session"]}
        deadline = time.monotonic() + CALL_TIMEOUT_S
        try:
            self.call_engine("interrupt", session)
            while self.call_engine("status", session)["running"] and time.monotonic() < deadline:
                time.sleep(POLL_S)
        except (TimeoutError, Failure) as e:
            print(f"stand.py: interrupt: {e}", file=sys.stderr)

    def row(self, case: str, turn: Turn) -> dict:
        """The row of `turn` without its checks. A turn whose trace cannot be read, or that left the script, has it as
        its `error`."""
        trace, problems = [], [turn.error] if turn.error else []
        try:
            trace = read_trace(Path(self.config["engine"]["trace_file"]))
        except (OSError, ValueError) as e:
            problems.append(f"the trace: {e}")
        if self.model:
            problems += self.model.problems()
        turn.error = "; ".join(problems) or None
        return build_row(self.version, case, turn, trace)

    def print_logs(self) -> None:
        for name in self.procs:
            lines = self.log(name).read_text("utf-8", "replace").splitlines()
            print(f"--- {name}: last {min(LOG_LINES, len(lines))} of {len(lines)} lines", file=sys.stderr)
            print("\n".join(lines[-LOG_LINES:]), file=sys.stderr)

    def stop(self) -> None:
        for proc in reversed(self.procs.values()):
            proc.terminate()
            try:
                proc.wait(STOP_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        if self.model:
            self.model.close()
        deadline = time.monotonic() + STOP_TIMEOUT_S
        while left := processes_of(self.root):
            if time.monotonic() > deadline:
                raise Failure(f"processes {left} of the stand do not end")
            for pid in left:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            time.sleep(POLL_S)


def judged(checks: list[Check], error: str | None) -> dict:
    """The fields `passed` and `checks` of a row. A row with an error, as of a turn that did not complete, passes no
    check."""
    rows = [{"name": c.name, "kind": c.kind, "ok": c.ok and not error, "detail": None if c.ok else c.detail}
            for c in checks]
    return {"passed": all(c["ok"] for c in rows), "checks": rows}


def problem_of(row: dict, scenario: Scenario, answers: str | None) -> str | None:
    """Why the run of `row` failed; None for a good one."""
    if row["error"]:
        return row["error"]
    failed = {c["name"]: c for c in row["checks"] if not c["ok"]}
    if answers == "right" and failed:
        return "the right answer fails: " + "; ".join(f"{name}: {c['detail']}" for name, c in failed.items())
    if answers == "wrong" and scenario.fails not in failed:
        return f"the wrong answer does not fail the check {scenario.fails!r}"
    return None


def run_case(args: argparse.Namespace, scenario: Scenario, signals: Signals) -> bool:
    """One turn of `scenario` on a stand of its own, into its row; whether it went as `args` ask."""
    root = Path(tempfile.mkdtemp(prefix="ts-", dir=args.work)).resolve()
    stand = Stand(root, args, getattr(scenario, args.answers) if args.answers else (), signals)
    good = False
    try:
        signals.arm()
        stand.start()
        row = stand.run(scenario)
        row_file = row_of(args.out, scenario.id)
        row_file.parent.mkdir(parents=True, exist_ok=True)
        row_file.write_text(json.dumps(row, indent=2, ensure_ascii=False) + "\n", "utf-8")
        if problem := problem_of(row, scenario, args.answers):
            raise Failure(problem)
        print(f"{row_file}: {row['outcome']} in {row['wall_s']} s, {'passed' if row['passed'] else 'not passed'}")
        good = True
    except (Failure, OSError, ValueError) as e:
        signals.disarm()
        print(f"stand.py: {scenario.id}: failed at: {stand.step}: {e}", file=sys.stderr)
        stand.print_logs()
    finally:
        signals.disarm()
        try:
            stand.stop()
        except Failure as e:
            print(f"stand.py: {scenario.id}: failed at: stop the stand: {e}", file=sys.stderr)
            good = False
        finally:
            if args.keep:
                print(f"kept {root}", file=sys.stderr)
            else:
                shutil.rmtree(root)
    return good


def row_of(out: Path, case: str) -> Path:
    return out / case / "row.json"


def run(args: argparse.Namespace) -> int:
    cases = list(SCENARIOS) if args.case == "all" else [args.case]
    if args.work and not args.work.is_dir():
        print(f"stand.py: failed at: make the root: --work {args.work} is not a directory", file=sys.stderr)
        return 1
    for case in cases:
        row_of(args.out, case).unlink(missing_ok=True)
    signals, good = Signals(), True
    for case in cases:
        good = run_case(args, SCENARIOS[case], signals) and good
        if signals.got:
            print(f"stand.py: stopped by {signals.got} at {case}", file=sys.stderr)
            return 1
    return 0 if good else 1


def seconds(text: str) -> float:
    if not 0 < (value := float(text)) < float("inf"):
        raise ValueError(text)
    return value


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="stand.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    command = parser.add_subparsers(dest="command", required=True).add_parser("run", help="one or all scenarios")
    path = lambda text: Path(text).resolve()  # noqa: E731
    command.add_argument("--build", type=path, required=True, metavar="DIR", help="an unpacked release tarball")
    model = command.add_mutually_exclusive_group(required=True)
    model.add_argument("--qb", type=path, metavar="FILE", help="the qb binary, for a scripted model")
    model.add_argument("--gateway", type=path, metavar="SOCK", help="a running qb gateway instead")
    command.add_argument("--answers", choices=("right", "wrong"), help="the script the model of --qb plays")
    command.add_argument("--case", choices=(*SCENARIOS, "all"), default="all", metavar="ID", help="a scenario, or all")
    command.add_argument("--out", type=path, required=True, metavar="DIR", help="where ID/row.json goes")
    command.add_argument("--turn-timeout", type=seconds, default=TURN_TIMEOUT_S, metavar="S",
                         help="seconds a turn may take (default: %(default)g)")
    command.add_argument("--work", type=path, metavar="DIR", help="where the roots are made, a short path")
    command.add_argument("--keep", action="store_true", help="keep the roots")
    args = parser.parse_args(argv)
    if bool(args.qb) != bool(args.answers):
        command.error("--answers goes with --qb, and --qb needs it")
    return run(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
