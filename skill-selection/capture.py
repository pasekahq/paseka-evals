"""What a default install of paseka sends a model about skills, taken from the engine itself.

`capture` runs one owner turn of the release's `paseka-engine` at a stub gateway, beside its plugin host, on the
config of paseka's `deploy/paseka.toml.in` in a throwaway home, and returns the system prompt, the definitions of
`skills_list` and `skill_view` and the engine's own answers to them. `deviations` lists every difference from a
default install. No model is called. Standard library only.
"""
import json
import os
import re
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Generator, Iterable
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from http.server import BaseHTTPRequestHandler
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from evals import InputError  # noqa: E402

LIST, VIEW = "skills_list", "skill_view"
TOOLS = (LIST, VIEW)
# The name asked for to learn the engine's answer to a skill or a category it does not have.
UNKNOWN = "no-such-skill"
# The answers deploy/bootstrap.sh takes without being told otherwise (profile full, provider claude, English),
# and the optional lines of the template it keeps then. The embedder's and qbd's lines set other daemons only.
KEPT_LINES = ("full", "claude", "hive")
ANSWERS = {"INSTALL_LANG": "en", "BOT_NAME": "Buzz", "OWNER_ID": "1", "MCP_SERVERS": "plugins, hive"}
SOUL_LANGUAGE = "English"
ENGINE, HOST = "paseka-engine", "paseka-plugins"
HOST_READY = "paseka-plugins: ready:"
HOST_TIMEOUT_S, ENABLE_TIMEOUT_S, TURN_TIMEOUT_S, STOP_TIMEOUT_S = 30, 60, 180, 10
LOG_LINES = 40

Call = tuple[str, dict]
Script = Generator[Call, dict, None]


class CaptureError(InputError):
    """The engine or its plugin host did not give what the eval needs."""


@dataclass
class Capture:
    """`tools` as the engine sent them. An answer is `{"content", "is_error"}`: `lists` by category, "" for none
    given, `views` by skill; UNKNOWN is a key of both. `categories` maps a skill to its category."""

    system: str
    tools: list[dict]
    lists: dict[str, dict]
    views: dict[str, dict]
    categories: dict[str, str]
    logs: str

    @property
    def skills(self) -> set[str]:
        return set(self.views) - {UNKNOWN}

    def dump(self, path: Path) -> None:
        path.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=1) + "\n", "utf-8")

    @classmethod
    def load(cls, path: Path) -> "Capture":
        return cls(**json.loads(path.read_text("utf-8")))


@dataclass
class Deviation:
    """`how`: `fill` a placeholder of the template, `set` a key, or `enable` a plugin as its owner would."""

    how: str
    name: str
    value: str
    reason: str


def deviations(home: Path, runtime: Path, release: Path, plugins: Iterable[str]) -> list[Deviation]:
    """Every difference between the captured install and a default one."""
    listen, closed = free_ports(2)
    state = home / ".local/state/paseka"
    return [
        Deviation("fill", "STATE", str(state), "the state directory of the throwaway home"),
        Deviation("fill", "DATA", str(home / ".local/share/paseka"), "the data directory of the throwaway home"),
        Deviation("fill", "CONF", str(home / ".config/paseka"), "the config directory of the throwaway home"),
        Deviation("fill", "TOKEN_FILE", str(home / ".config/paseka/telegram.token"), "no channel runs, no token"),
        Deviation("fill", "RUNTIME_DIR", str(runtime), "a short path of its own for the Unix sockets"),
        Deviation("fill", "RUNTIME", str(runtime / "paseka"), "a short path of its own for the Unix sockets"),
        Deviation("fill", "BIN", str(release), "the programs run from the unpacked release"),
        Deviation("set", "plugins.listen", f"127.0.0.1:{listen}", "the default port may be taken on this host"),
        Deviation("set", "engine.mcp.plugins.url", f"http://127.0.0.1:{listen}/mcp", "follows plugins.listen"),
        Deviation("set", "engine.mcp.hive.url", f"http://127.0.0.1:{closed}/mcp",
                  "no hive runs here, and the default port may be another install's; the prompt depends on the "
                  "server's name alone"),
        *(Deviation("enable", name, "on", "it owns a gold skill, and a plugin is off until its owner turns it on")
          for name in sorted(plugins)),
    ]


def free_ports(count: int) -> list[int]:
    socks = [socket.socket() for _ in range(count)]
    try:
        for s in socks:
            s.bind(("127.0.0.1", 0))
        return [s.getsockname()[1] for s in socks]
    finally:
        for s in socks:
            s.close()


# --- the config ---

def fill(template: str, values: dict[str, str]) -> str:
    """`template` as `fill` of deploy/bootstrap.sh writes it: a line `#<tag> ...` only for a tag of KEPT_LINES,
    each `@KEY@` replaced."""
    lines = []
    for line in template.splitlines():
        tag = re.match(r"#([a-z_]+)(?: |$)", line)
        if tag:
            if tag.group(1) not in KEPT_LINES:
                continue
            line = line[tag.end():]
        lines.append(re.sub(r"@([A-Z_]+)@", lambda m: values.get(m.group(1), m.group(0)), line))
    text = "\n".join(lines) + "\n"
    left = sorted(set(re.findall(r"@[A-Z_]+@", text)))
    if left:
        raise CaptureError(f"the template has placeholders the capture does not know: {', '.join(left)}")
    return text


def set_key(text: str, name: str, value: str) -> str:
    """`text` with the string key `name` (`<table>.<key>`) of an existing table set to `value`."""
    table, _, key = name.rpartition(".")
    lines = text.splitlines()
    if f"[{table}]" not in lines:
        raise CaptureError(f"the config has no table [{table}] to set {name} in")
    start = lines.index(f"[{table}]") + 1
    end = next((i for i in range(start, len(lines)) if lines[i].startswith("[")), len(lines))
    kept = [line for line in lines[start:end] if not re.match(rf"{key}\s*=", line)]
    return "\n".join(lines[:start] + [f'{key} = "{value}"'] + kept + lines[end:]) + "\n"


def plugins_of(release: Path, golds: Iterable[str]) -> list[str]:
    """The plugins of the release whose package holds a skill of `golds`."""
    return sorted({p.parts[-4] for g in golds for p in release.glob(f"plugins/*/skills/{g}/SKILL.md")})


# --- the stub gateway ---

class Gateway(socketserver.ThreadingUnixStreamServer):
    """A C4G gateway whose model makes the calls `script` yields, one a step, each result sent back into it, and
    then ends the turn. `requests` holds every turn request, `error` why the script stopped early."""

    daemon_threads = True

    def __init__(self, path: Path, script: Script):
        self.script, self.requests, self.error, self.call_id = script, [], None, None
        super().__init__(str(path), GatewayHandler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def __exit__(self, *exc):
        self.shutdown()
        self.server_close()

    def reply(self, request: dict) -> list[dict]:
        """The events that answer `request`."""
        self.requests.append(request)
        result = None
        if self.call_id is not None:
            result = next((b for m in reversed(request["messages"]) for b in m["content"]
                           if b["type"] == "tool_result" and b["id"] == self.call_id), None)
            if result is None:
                raise CaptureError(f"the engine sent no result of the call {self.call_id}")
        try:
            name, tool_input = self.script.send(result)
        except StopIteration:
            return [{"type": "text_delta", "text": "Done."}, {"type": "stop", "reason": "end"}]
        self.call_id = f"call-{len(self.requests)}"
        return [{"type": "tool_call", "tool_call": {"id": self.call_id, "name": name, "input": tool_input}},
                {"type": "stop", "reason": "tool_use"}]


class GatewayHandler(BaseHTTPRequestHandler):
    server: Gateway
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def send(self, status: int, kind: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.send(200, "application/json", b'{"routes": []}')

    def do_POST(self):
        try:
            events = self.server.reply(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        except (InputError, ValueError, KeyError) as e:
            self.server.error = self.server.error or e
            refusal = {"class": "bad_request", "retryable": False, "message": "the capture stopped"}
            self.send(400, "application/json", json.dumps(refusal).encode())
            return
        route = {"type": "route", "route": {"vendor": "stub", "model": "stub", "login_label": "stub", "lease": "stub"}}
        usage = {"type": "usage", "usage": {"input": 1, "output": 1, "cache_read": 0, "cache_write": 0}}
        # C4G streams its events chunked
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Connection", "close")
        self.end_headers()
        for event in (route, *events[:-1], usage, events[-1]):
            line = json.dumps(event).encode() + b"\n"
            self.wfile.write(b"%x\r\n%s\r\n" % (len(line), line))
        self.wfile.write(b"0\r\n\r\n")


# --- the daemons ---

def tail(path: Path) -> str:
    text = path.read_text("utf-8", errors="replace") if path.exists() else ""
    return f"--- {path.name}, last {LOG_LINES} lines\n" + "\n".join(text.splitlines()[-LOG_LINES:]) + "\n"


@contextmanager
def plugin_host(release: Path, config: Path, env: dict, log: Path):
    """The running `paseka-plugins serve`, from its ready line on."""
    with open(log, "wb") as out:
        host = subprocess.Popen([release / HOST, "serve", "--config", config], env=env, stdin=subprocess.DEVNULL,
                                stdout=out, stderr=out, start_new_session=True)
    try:
        deadline = time.monotonic() + HOST_TIMEOUT_S
        while HOST_READY not in log.read_text("utf-8", errors="replace"):
            if host.poll() is not None:
                raise CaptureError(f"{HOST} exited {host.returncode} before it was ready")
            if time.monotonic() > deadline:
                raise CaptureError(f"{HOST} was not ready within {HOST_TIMEOUT_S} s")
            time.sleep(0.05)
        yield
    finally:
        host.terminate()
        try:
            host.wait(STOP_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(host.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        host.wait()


def checked_run(argv: list, env: dict, cwd: Path, timeout: float, log: Path) -> None:
    """Runs a program of the release to its end, its output appended to `log`."""
    name = Path(argv[0]).name
    with open(log, "ab") as out:
        try:
            done = subprocess.run(argv, env=env, cwd=cwd, stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                  timeout=timeout)
        except subprocess.TimeoutExpired:
            raise CaptureError(f"{name} {argv[1]} did not end within {timeout} s") from None
    if done.returncode != 0:
        raise CaptureError(f"{name} {argv[1]} exited {done.returncode}")


def turn(release: Path, paseka: Path, plugins: Iterable[str], script: Script) -> tuple[list[dict], str]:
    """One owner turn of a default install with `plugins` on, its model played by `script`: the turn requests of
    the engine and the end of the daemons' logs."""
    release = release.resolve()
    # The prompt names the home and the working directory, so two captures are equal only at one path.
    home = Path(tempfile.gettempdir()) / "paseka-default"
    try:
        home.mkdir(mode=0o700)
    except FileExistsError:
        raise CaptureError(f"{home} exists: another capture runs, or a killed one left it; remove it") from None
    runtime = Path(tempfile.mkdtemp(prefix="skill-capture-", dir="/tmp"))
    host_log, engine_log = home / "paseka-plugins.log", home / "paseka-engine.log"
    try:
        differences = deviations(home, runtime, release, plugins)
        values = ANSWERS | {d.name: d.value for d in differences if d.how == "fill"}
        text = fill((paseka / "deploy/paseka.toml.in").read_text("utf-8"), values)
        for d in differences:
            if d.how == "set":
                text = set_key(text, d.name, d.value)
        config = home / ".config/paseka/paseka.toml"
        state = Path(values["STATE"])
        work = state / "engine/work"
        for directory in (config.parent, work, state / "engine/brain", runtime / "paseka", runtime / "qb-gateway"):
            directory.mkdir(mode=0o700, parents=True)
        config.write_text(text, "utf-8")
        soul = fill((paseka / "deploy/SOUL.md.in").read_text("utf-8"), values | {"LANGUAGE": SOUL_LANGUAGE})
        (state / "engine/brain/SOUL.md").write_text(soul, "utf-8")
        # where deploy/install.sh puts the packages
        shutil.copytree(release / "plugins", home / ".local/share/paseka/plugins")
        env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
        with (Gateway(runtime / "qb-gateway/gateway.sock", script) as gateway,
              plugin_host(release, config, env, host_log)):
            for d in differences:
                if d.how == "enable":
                    checked_run([release / HOST, "enable", d.name, "--config", config], env, work,
                                ENABLE_TIMEOUT_S, host_log)
            stopped = None
            try:
                checked_run([release / ENGINE, "run", "--session", f"agent:main:telegram:dm:{ANSWERS['OWNER_ID']}",
                             "--route", "main", "--channel", "telegram", "--new", "--prompt", "Hello.",
                             "--config", config], env, work, TURN_TIMEOUT_S, engine_log)
            except CaptureError as e:
                stopped = e
            # why the script stopped says more than how the engine took it
            if gateway.error or stopped:
                raise CaptureError(str(gateway.error or stopped))
        if not gateway.requests:
            raise CaptureError("the engine sent no turn request")
        return gateway.requests, tail(host_log) + tail(engine_log)
    except (OSError, CaptureError) as e:
        raise CaptureError(f"{e}\n{tail(host_log)}{tail(engine_log)}") from e
    finally:
        shutil.rmtree(home)
        shutil.rmtree(runtime)


# --- what is captured ---

def sent(request: dict) -> tuple[str, list[dict]]:
    """The system prompt of a turn request and its definitions of TOOLS."""
    by_name = {t["name"]: t for t in request.get("tools") or []}
    missing = [name for name in TOOLS if name not in by_name]
    if missing or not request.get("system"):
        raise CaptureError(f"the engine's request lacks {', '.join(missing) or 'a system prompt'}")
    return request["system"], [by_name[name] for name in TOOLS]


def first_request(release: Path, paseka: Path, golds: Iterable[str]) -> tuple[str, list[dict], str]:
    """What the engine sends for one owner turn that calls no tool: the system prompt, the definitions of TOOLS,
    and the end of the daemons' logs."""
    def silent() -> Script:
        yield from ()

    requests, logs = turn(release, paseka, plugins_of(release, golds), silent())
    return *sent(requests[0]), logs


def answered(result: dict, what: str) -> dict:
    """The answer of a call that must have succeeded."""
    answer = {"content": result["content"], "is_error": bool(result.get("is_error"))}
    if answer["is_error"] or json.loads(answer["content"]).get("success") is not True:
        raise CaptureError(f"{what} failed: {answer['content'][:300]}")
    return answer


def walk(golds: set[str], lists: dict[str, dict], views: dict[str, dict], categories: dict[str, str]) -> Script:
    """Asks for every list and every skill, filling the three maps; every skill of `golds` must be listed."""
    lists[""] = answered((yield LIST, {}), LIST)
    listed = json.loads(lists[""]["content"])
    categories.update({s["name"]: s["category"] for s in listed["skills"]})
    missing = sorted(golds - set(categories))
    if missing:
        raise CaptureError(f"{LIST} of a default install lacks the gold skills {', '.join(missing)}")
    for category in listed["categories"] + [UNKNOWN]:
        lists[category] = answered((yield LIST, {"category": category}), f"{LIST} of {category}")
    for name in categories:
        views[name] = answered((yield VIEW, {"name": name}), f"{VIEW} of {name}")
    refused = yield VIEW, {"name": UNKNOWN}
    views[UNKNOWN] = {"content": refused["content"], "is_error": bool(refused.get("is_error"))}


def capture(release: Path, paseka: Path, golds: set[str]) -> Capture:
    """The capture of a default install with the plugins that own a skill of `golds` on; a gold skill, tool or
    answer the engine does not give is a CaptureError."""
    lists, views, categories = {}, {}, {}
    requests, logs = turn(release, paseka, plugins_of(release, golds), walk(golds, lists, views, categories))
    if UNKNOWN not in views:
        raise CaptureError(f"the engine ended the turn before it answered every call\n{logs}")
    system, tools = sent(requests[0])
    return Capture(system, tools, lists, views, categories, logs)
