"""What the tests of turn-speed/ share: stubs of `paseka-garden`, `paseka-engine` and `qb`, which this file is by the
name it is started under, and `StandCase`, which runs stand.py on them.

The file `mode` beside a stub says what the engine does with its turn: `completed`, `failed`, `hold` (it runs until
interrupted, and leaves a process of a tool behind), `asks N` (N requests to the scripted model, then completed) or
`works` (it runs the `terminal` calls of the scripted model until the model answers); `no-garden` makes the garden exit
at its start.
"""
import contextlib
import io
import json
import os
import shutil
import signal
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
import unittest.mock
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler
from pathlib import Path


def line(kind: str, **fields) -> str:
    return json.dumps({"v": 1, "at": time.time(), "kind": kind, "session": 1, "turn": 1, **fields}) + "\n"


def ask_model(messages: list[dict]) -> list[dict]:
    """The events of the scripted model's answer; none when it refuses."""
    config = tomllib.loads((Path(os.environ["HOME"]) / ".config/qb/gateway.toml").read_text("utf-8"))
    url = config["logins"][0]["base_url"] + "/v1/messages"
    body = json.dumps({"model": "m", "messages": messages}).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, body)) as answer:
            lines = answer.read().decode().splitlines()
    except urllib.error.HTTPError as e:
        e.close()
        return []
    return [json.loads(text.removeprefix("data: ")) for text in lines if text.startswith("data: ")]


def work() -> tuple[str | None, list[str]]:
    """The model's final text, None when it refused a request, and the trace lines of the tool calls."""
    messages, traced = [], []
    while events := ask_model(messages):
        if text := [e["delta"]["text"] for e in events if e.get("delta", {}).get("type") == "text_delta"]:
            return text[0], traced
        command = json.loads(next(e for e in events if e["type"] == "content_block_delta")["delta"]["partial_json"])
        start = time.time()
        done = subprocess.run(["bash", "-c", command["command"]], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True)
        traced.append(line("tool", name="terminal", start=start, end=time.time(), is_error=False))
        result = json.dumps({"output": done.stdout, "exit_code": done.returncode, "error": None}, ensure_ascii=False)
        messages += [{"role": "assistant", "content": []},
                     {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "x", "content": result}]}]
    return None, traced


class Engine(BaseHTTPRequestHandler):
    mode, trace = "", Path()
    interrupted = threading.Event()

    def do_POST(self):
        self.rfile.read(int(self.headers["content-length"]))
        body = json.dumps(getattr(self, self.path.removeprefix("/v1/"))()).encode()
        self.send_response(200)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def is_idle(self):
        return {"idle": True, "version": "paseka-engine v9.9.9-0-gabcdef0"}

    def submit_turn(self):
        now = time.time()
        usage = {"input": 5, "output": 2, "cache_read": 0, "cache_write": 0}
        self.trace.write_text(line("request", start=now, end=now, usage=usage, stop="end", error=None), "utf-8")
        return {"accepted": True, "turn": "t-1", "queue_depth": 0}

    def turn_events(self):
        if self.mode == "hold":
            tool = subprocess.Popen(["sleep", "60"], start_new_session=True)
            print(f"tool {tool.pid}", flush=True)
            self.interrupted.wait(30)
        if self.mode.startswith("asks "):
            for _ in range(int(self.mode.removeprefix("asks "))):
                ask_model([])
        answer = "calm"
        if self.mode == "works":
            answer, traced = work()
            with self.trace.open("a", encoding="utf-8") as trace:
                trace.writelines(traced)
        end = {"seq": 2, "type": "end", "outcome": "completed"}
        if self.mode == "failed" or answer is None:
            end.update(outcome="failed", line="gateway error: the stub's own")
            return {"turn": "t-1", "state": "ended", "events": [end | {"seq": 1}]}
        return {"turn": "t-1", "state": "ended", "events": [{"seq": 1, "type": "final", "text": answer}, end]}

    def interrupt(self):
        self.interrupted.set()
        return {"interrupted": True, "queue_depth": 0}

    def status(self):
        return {"running": not self.interrupted.is_set(), "queue_depth": 0}

    def log_message(self, *_):
        pass


def main() -> None:
    name, config = Path(sys.argv[0]).name, Path(sys.argv[sys.argv.index("--config") + 1])
    mode = (Path(sys.argv[0]).parent / "mode").read_text("utf-8")
    if inherited := [k for k in os.environ if k.startswith("PASEKA_")]:
        sys.exit(f"{name}: the stand passed on {inherited}")
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
    if name == "qb":
        print({"daemon": "info: qbd: listening on x", "gateway": "info: qb gateway: listening on x"}[sys.argv[1]],
              flush=True)
    elif name == "paseka-garden":
        if mode == "no-garden":
            sys.exit("paseka-garden: the stub's store is refused")
        print("paseka-garden ready x", flush=True)
    else:
        engine = tomllib.loads(config.read_text("utf-8"))["engine"]
        listed = engine.get("mcp_servers", "").split(",")
        if unlisted := engine.get("mcp", {}).keys() - set(listed):
            sys.exit(f"paseka-engine: {sorted(unlisted)} not listed in engine.mcp_servers")
        Engine.mode, Engine.trace = mode, Path(engine["trace_file"])
        server = socketserver.ThreadingUnixStreamServer(engine["c6_socket"], Engine)
        server.daemon_threads = True
        print(f"paseka-engine ready {engine['c6_socket']}", flush=True)
        server.serve_forever()
    signal.pause()


ROOT = Path(__file__).resolve().parent.parent
WAIT_S = 20


class StandCase(unittest.TestCase):
    """stand.py `run` from its command line, with this file as every binary."""

    def setUp(self):
        # The stand's sockets lie under it, and a socket path holds 107 bytes.
        self.tmp = Path(tempfile.mkdtemp(prefix="tst-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.work, self.build = self.tmp / "w", self.tmp / "b"
        self.work.mkdir()
        self.build.mkdir()
        for name in ("paseka-engine", "paseka-garden", "qb"):
            binary = self.build / name
            binary.write_text(f"#!{sys.executable} -I\n{Path(__file__).read_text('utf-8')}", "utf-8")
            binary.chmod(0o755)

    def argv(self, mode: str, case: str, *options: str) -> list[str]:
        (self.build / "mode").write_text(mode, "utf-8")
        return ["run", "--case", case, "--build", str(self.build), "--out", str(self.tmp / "out"),
                "--work", str(self.work), *options]

    def start(self, mode: str, case: str, *options: str) -> subprocess.Popen:
        """stand.py on a gateway that is never asked."""
        proc = subprocess.Popen([sys.executable, "-I", str(ROOT / "turn-speed/stand.py"),
                                 *self.argv(mode, case, "--gateway", str(self.tmp / "gw.sock"), *options)],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                env={**os.environ, "PASEKA_ENGINE_TRACE_FILE": "/nonexistent/trace"})
        self.addCleanup(proc.communicate)
        self.addCleanup(proc.kill)
        return proc

    def scripted(self, mode: str, case: str, answers: str) -> tuple[int, str]:
        """The exit status and the stderr of stand.py in this process, with the scripted model on a free port."""
        import scripted_model
        import stand
        for number in (signal.SIGTERM, signal.SIGINT):
            self.addCleanup(signal.signal, number, signal.getsignal(number))
        err = io.StringIO()
        with (unittest.mock.patch.object(scripted_model, "GATEWAY_PORT", 0),
              contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err)):
            code = stand.main(self.argv(mode, case, "--qb", str(self.build / "qb"), "--answers", answers))
        return code, err.getvalue()

    def row(self, case: str) -> dict:
        return json.loads((self.tmp / "out" / case / "row.json").read_text("utf-8"))

    def assert_nothing_left(self):
        import stand
        self.assertEqual(list(self.work.iterdir()), [])
        self.assertEqual(stand.processes_of(self.work), [])


if __name__ == "__main__":
    main()
