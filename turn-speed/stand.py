#!/usr/bin/env python3
"""Owner turns on a throwaway Paseka: was each answer right, and where did its time go?

  stand.py run --build DIR (--qb FILE --answers right|wrong | --gateway SOCK) --out DIR [--case ID|all]
      [--turn-timeout S] [--work DIR] [--keep]

DIR of --build holds an unpacked release tarball. Each scenario (scenarios.py) gets a stand of its own: the garden, the
hive without its daemon, the plugin host and the engine on a new root under --work (default: the temporary directory),
in front of them qbd and the qb gateway of --qb with a model that plays the scenario's right or wrong script, or only
the running gateway at SOCK.
The stand puts the scenario's fixtures in place, sends its message as an invented owner over C6, waits for the end of
the turn, checks what happened, writes OUT/ID/row.json, stops every process and removes the root (--keep leaves it).

Exit 0 only when every turn completed and, with `right`, passed every check, with `wrong`, failed the check its scenario
names. Any other end prints the step it failed at and the last lines of each daemon's log. Standard library only.
"""

import argparse
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from http.client import HTTPException
from pathlib import Path
from types import MappingProxyType

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "memorybench"), str(HERE.parent)]

import scripted_model  # noqa: E402
import stand_config  # noqa: E402
from evals.default_install import catalog_unread  # noqa: E402
from pstack import post  # noqa: E402
from scenario import Check, Place, Scenario, Seen, changes, files_of  # noqa: E402
from scenarios import SCENARIOS  # noqa: E402
from scripted_model import Step  # noqa: E402
from search_rerun import SUN_PATH_MAX  # noqa: E402
from stand_hive import Cards, install  # noqa: E402
from turn_row import Turn, build_row, read_trace  # noqa: E402

READY_TIMEOUT_S = 30
TURN_TIMEOUT_S = 120.0
CALL_TIMEOUT_S = 10
HOST_TIMEOUT_S = 30  # what the plugin host gives one run of a plugin's program
HIVE_TIMEOUT_S = 30
STOP_TIMEOUT_S = 10
POLL_S = 0.02
LOG_LINES = 40
MCP_UNREACHED = "Failed to connect to MCP server"  # the engine's line for a server whose tools the model did not get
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


class NoAnswer(Failure):
    """A daemon did not answer a call in time."""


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
    """The daemons of one root, which `prepare` sets up once and every new stand on it may `launch`. `script` and
    `kinds` are those of the scripted model. `step` names what the stand is doing, for a failure."""

    def __init__(self, root: Path, args: argparse.Namespace, script: tuple[Step, ...], signals: Signals,
                 kinds: Mapping[str, scripted_model.Answer] = MappingProxyType({})):
        self.root, self.build, self.qb, self.script, self.signals = root, args.build, args.qb, script, signals
        self.kinds = kinds
        self.turn_timeout = args.turn_timeout
        self.home, self.runtime, self.github, self.web = root / "home", root / "run", root / "gh", root / "web"
        self.gateway = args.gateway or self.runtime / "qb-gateway/gateway.sock"
        self.hive, self.hive_command = root / "hive", root / "hive/paseka-hive"
        self.taken: dict[str, str] = {}  # the addresses of the MCP servers that run
        self.config = self.render()
        self.c6 = self.config["engine"]["c6_socket"]
        self.place = Place(self.home, self.github, self.web, self.call_garden, self.call_plugin,
                           Cards(self.call_hive, self.hive))
        self.model: scripted_model.ScriptedModel | None = None
        self.procs: dict[str, subprocess.Popen] = {}
        self.step = "prepare the root"
        self.version = ""

    def log(self, name: str) -> Path:
        return self.root / "logs" / f"{name}.log"

    def render(self) -> dict:
        return stand_config.stand_config(self.build, self.home, self.runtime, self.gateway, self.web / "paseka-web",
                                         self.hive_command, **self.taken)

    def launch(self, plugins: tuple[str, ...]) -> None:
        """Starts the daemons, the engine last, with `plugins` turned on."""
        if self.runtime.exists():
            shutil.rmtree(self.runtime)
        for path in (self.runtime / "paseka", self.runtime / "qb", self.runtime / "qb-gateway"):
            path.mkdir(mode=0o700, parents=True)
        if self.qb:
            self.start_qb()
        write_private(self.toml, stand_config.to_toml(self.config))
        self.serve("garden", "paseka-garden ready ")
        self.taken["hive"] = self.serve("hive-mcp", r"^paseka-hive-mcp: ready: (\S+)\n")[1]
        self.start_plugins(plugins)
        self.config = self.render()
        write_private(self.toml, stand_config.to_toml(self.config))
        self.serve("engine", "paseka-engine ready ")
        self.step = "ask the engine for its version"
        self.version = self.call_engine("is_idle", {})["version"].removeprefix("paseka-engine ")

    @property
    def toml(self) -> Path:
        return self.home / ".config/paseka/paseka.toml"

    def serve(self, name: str, ready: str) -> re.Match:
        """Starts the daemon `name` of the build; the match of the pattern `ready` in its log."""
        work = Path(self.config["engine"]["journal"]).parent / "work"
        return self.spawn(name, [self.build / f"paseka-{name}", "serve", "--config", self.toml], ready, work)

    def set_up_hive(self) -> None:
        """Sets the hive up as the installer does, without its units."""
        self.step = "set up the hive"
        head = self.hive / "claude-hive"
        self.hive.mkdir(mode=0o700)
        install(self.build, self.hive, self.hive_command, head)
        hive = stand_config.stand_hive_config(self.build, self.home, self.runtime, self.hive_command, head)
        for path in (Path(hive["db"]).parent, hive["workspaces"], hive["results_dir"], hive["steward_dir"],
                     Path(hive["rotation_log"]).parent):
            Path(path).mkdir(mode=0o700)
        for sample in (self.build / "hive-py/texts").glob("*.sample"):
            _, _, text = sample.read_text("utf-8").partition("\n")  # the first line says that it is a sample
            write_private(self.toml.parent / "hive-texts" / sample.name.removesuffix(".sample"), text)
        write_private(Path(hive["script_env_file"]), "")
        token = secrets.token_hex(32)
        write_private(Path(self.config["hive_mcp"]["token_file"]), token)
        write_private(Path(self.config["engine"]["mcp"]["hive"]["env_file"]), f"Authorization=Bearer {token}\n")
        write_private(Path(self.config["hive_mcp"]["hive_config"]), stand_config.to_toml(hive))
        self.call_hive("migrate")

    def start_plugins(self, plugins: tuple[str, ...]) -> None:
        """Starts the plugin host and turns `plugins` on."""
        self.taken["plugins"] = self.serve("plugins", r"^paseka-plugins: ready: mcp (\S+) socket ")[1]
        for plugin in plugins:
            self.step = f"turn on the plugin {plugin}"
            self.call_host({"op": "toggle", "plugin": plugin, "enabled": True})

    def prepare(self) -> None:
        """Sets up the root, which holds no config of qb and of paseka yet: `launch` writes them."""
        sockets = [self.c6, self.config["garden"]["socket"], self.config["plugins"]["socket"], str(self.gateway)]
        for path in sockets:
            if len(os.fsencode(path)) > SUN_PATH_MAX:
                raise Failure(f"the socket path {path} is over {SUN_PATH_MAX} bytes: give a shorter --work")
        engine = self.config["engine"]
        for path in (self.root / "logs", self.root / "tmp", self.github, self.web,
                     Path(engine["journal"]).parent / "work", Path(self.config["garden"]["store"]).parent):
            path.mkdir(mode=0o700, parents=True)
        for source, program in (("fake_gh.py", self.github / "gh"),
                                ("fake_web.py", Path(self.config["engine"]["web_helper"]))):
            program.write_text(f"#!{sys.executable} -I\n" + (HERE / source).read_text("utf-8"), "utf-8")
            program.chmod(0o755)
        self.place.serve_github({})
        self.place.serve_web([], [])
        # where deploy/install.sh puts the packages
        shutil.copytree(self.build / "plugins", self.home / ".local/share/paseka/plugins")
        write_private(Path(engine["soul_file"]), stand_config.soul())
        write_private(Path(self.config["garden"]["producer_key_file"]), os.urandom(32))
        Path(engine["skills_dir"]).mkdir(parents=True)
        self.set_up_hive()

    def start_qb(self) -> None:
        self.step = "start the scripted model"
        self.model = scripted_model.for_gateway(self.script, self.kinds)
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

    def env(self) -> dict[str, str]:
        return {"HOME": str(self.home), "PATH": f"{self.github}:{os.environ['PATH']}", "LANG": "C.UTF-8",
                "XDG_RUNTIME_DIR": str(self.runtime), "TMPDIR": str(self.root / "tmp")}

    def spawn(self, name: str, argv: list, ready: str, cwd: Path) -> re.Match:
        """Starts `argv` and waits until its log has a match of `ready`, which it returns."""
        self.step = f"start {name}"
        with self.log(name).open("wb") as log:
            proc = subprocess.Popen(argv, cwd=cwd, env=self.env(), umask=0o077, start_new_session=True,
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        self.procs[name] = proc
        deadline = time.monotonic() + READY_TIMEOUT_S
        while not (found := re.search(ready, self.log(name).read_text("utf-8", "replace"), re.MULTILINE)):
            if proc.poll() is not None:
                raise Failure(f"{name} exited with status {proc.returncode} before it was ready")
            if time.monotonic() > deadline:
                raise Failure(f"{name} was not ready within {READY_TIMEOUT_S} s")
            time.sleep(POLL_S)
        return found

    def call(self, contract: str, socket: str, method: str, body: dict, timeout: float) -> dict:
        try:
            return post(socket, method, body, timeout)
        except TimeoutError as e:
            raise NoAnswer(f"{contract} {method}: no answer within {timeout:.0f} s") from e
        except (OSError, HTTPException, RuntimeError) as e:
            raise Failure(f"{contract} {method}: {e or type(e).__name__}") from e

    def call_engine(self, method: str, body: dict, timeout: float = CALL_TIMEOUT_S) -> dict:
        return self.call("C6", self.c6, method, body, timeout)

    def call_garden(self, method: str, body: dict) -> dict:
        return self.call("C7", self.config["garden"]["socket"], method, body, CALL_TIMEOUT_S)

    def call_host(self, request: dict):
        """The result of one request to the plugin host, a line each way."""
        what = " ".join(str(request[key]) for key in ("op", "plugin", "tool") if key in request)
        try:
            with socket.socket(socket.AF_UNIX) as sock, sock.makefile("rwb") as line:
                sock.settimeout(HOST_TIMEOUT_S)
                sock.connect(self.config["plugins"]["socket"])
                line.write(json.dumps(request).encode() + b"\n")
                line.flush()
                answer = json.loads(line.readline())
        except TimeoutError as e:
            raise NoAnswer(f"plugin host: {what}: no answer within {HOST_TIMEOUT_S} s") from e
        except (OSError, ValueError) as e:
            raise Failure(f"plugin host: {what}: {e}") from e
        if not answer["ok"]:
            raise Failure(f"plugin host: {what}: {answer['refusal']['code']}: {answer['refusal']['message']}")
        return answer["result"]

    def call_plugin(self, plugin: str, tool: str, args: dict) -> dict:
        return self.call_host({"op": "call", "plugin": plugin, "tool": tool, "args": args})

    def call_hive(self, *argv: str) -> str:
        """What the hive's CLI prints for `argv`."""
        # A head's own directory in /dev/shm would outlive a head that is killed.
        env = self.env() | {"HIVE_CONFIG": self.config["hive_mcp"]["hive_config"], "HIVE_HEAD_TMPFS": ""}
        try:
            done = subprocess.run([self.hive_command, *argv], cwd=self.root, env=env, umask=0o077,
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=HIVE_TIMEOUT_S)
        except subprocess.TimeoutExpired as e:
            raise NoAnswer(f"paseka-hive {argv[0]}: no answer within {HIVE_TIMEOUT_S} s") from e
        if done.returncode:
            raise Failure(f"paseka-hive {argv[0]}: exit status {done.returncode}: {done.stderr.strip()}")
        return done.stdout

    def run(self, scenario: Scenario) -> dict:
        """The row of one turn of `scenario`."""
        self.step = "set up the fixtures"
        prepared = scenario.setup(self.place)
        before = files_of(self.home)
        turn = self.ask(scenario.message)
        self.step = "read the turn"
        trace, broken = self.read(turn)
        seen = Seen(answer=turn.answer or "", home=self.home, prepared=prepared, call_plugin=self.call_plugin,
                    hive_cards=self.place.hive.all,
                    tools=None if trace is None else tuple(line["name"] for line in trace if line["kind"] == "tool"),
                    changed=changes(before, files_of(self.home)),
                    gh_calls=calls_of(self.github), web_calls=calls_of(self.web))
        checks = []
        try:
            checks = scenario.check(seen)
        except Failure as e:
            broken.append(f"the checks: {e}")
        turn.error = "; ".join([*([turn.error] if turn.error else []), *broken]) or None
        row = build_row(self.version, scenario.id, turn, trace, broken=bool(broken))
        return row | judged(checks, row)

    def ask(self, prompt: str, new: bool = False) -> Turn:
        """Runs `prompt` as one owner turn, as `run_turn`; with `new` it starts a new session."""
        return self.run_turn(lambda turn: self.submit(turn, prompt, new))

    def run_turn(self, start: Callable[[Turn], str]) -> Turn:
        """Follows the turn whose id `start` returns to its end. Every end is a `Turn`; a turn that does not end in
        time, or a signal, is interrupted. The signals are disarmed once it returns, so that the row of the turn is
        written."""
        self.step = "run the turn"
        turn = Turn(submitted_at=time.time(), ended_at=0.0, outcome="failed")
        try:
            self.follow(turn, start(turn), self.turn_timeout)
        except (TimeoutError, Stopped) as e:
            self.signals.disarm()
            turn.outcome, turn.error = "interrupted", str(e)
            turn.cut = "timeout" if isinstance(e, TimeoutError) else "stand"
            try:
                self.interrupt()
            except Failure as unanswered:
                turn.cut, turn.error = "stand", f"{e}; {unanswered}"
        except Failure as e:
            turn.cut, turn.error = "stand", str(e)
        turn.ended_at = turn.ended_at or time.time()
        self.signals.disarm()
        return turn

    @property
    def session(self) -> str:
        return self.config["engine"]["owner_session"]

    def submit(self, turn: Turn, prompt: str, new: bool) -> str:
        """Submits `prompt` of the owner; the id of its turn."""
        accepted = self.call_engine("submit_turn", {
            "session": self.session, "prompt": prompt, "channel": self.config["engine"]["main_channel"],
            "received_at": int(turn.submitted_at * 1000), **({"new": True} if new else {})})
        if not accepted["accepted"]:
            raise Failure("the engine did not accept the turn")
        return accepted["turn"]

    def follow(self, turn: Turn, number: str, timeout: float) -> None:
        """Fills `turn` from the events of the turn with the id `number`."""
        deadline = time.monotonic() + timeout
        after = 0
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError(f"the turn did not end within {timeout:g} s")
            try:
                page = self.call_engine(
                    "turn_events", {"session": self.session, "turn": number, "after": after}, left)
            except NoAnswer as e:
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
        whole. A Failure when the engine does not answer."""
        session = {"session": self.session}
        deadline = time.monotonic() + CALL_TIMEOUT_S
        self.call_engine("interrupt", session)
        while self.call_engine("status", session)["running"] and time.monotonic() < deadline:
            time.sleep(POLL_S)

    def read(self, turn: Turn) -> tuple[list[dict] | None, list[str]]:
        """The trace of `turn`, None when it cannot be read, and how the stand failed the turn. A turn over its time
        may leave a torn trace and unused steps, which are no failure of the stand."""
        trace, broken, late = None, [], turn.cut == "timeout"
        log = self.log("engine").read_text("utf-8", "replace")
        if unread := catalog_unread(log):
            broken.append(f"the prompt lacks the plugin catalog: {unread}")
        broken += [f"the model lacks tools: {line}" for line in log.splitlines() if MCP_UNREACHED in line]
        try:
            trace = read_trace(Path(self.config["engine"]["trace_file"]))
        except (OSError, ValueError) as e:
            if late:
                turn.error = f"{turn.error}; the trace: {e}"
            else:
                broken.append(f"the trace: {e}")
        if self.model:
            broken += self.model.refused if late else self.model.problems()
        return trace, broken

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


def calls_of(fake: Path) -> tuple[dict, ...]:
    """What the program in the directory `fake` has logged."""
    log = fake / "calls.ndjson"
    return tuple(json.loads(line) for line in log.read_text("utf-8").splitlines()) if log.exists() else ()


def judged(checks: list[Check], row: dict) -> dict:
    """The fields `passed` and `checks` of `row`. Without an answer only the checks of kind `extra_action` are judged:
    they read the stand."""
    rows = []
    for c in checks:
        ok = c.ok if row["answer"] is not None or c.kind == "extra_action" else None
        rows.append({"name": c.name, "kind": c.kind, "ok": ok, "detail": c.detail if ok is False else None})
    return {"passed": row["end"] == "answer" and all(c["ok"] for c in rows), "checks": rows}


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
        stand.prepare()
        stand.launch(scenario.plugins)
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
