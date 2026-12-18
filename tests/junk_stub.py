"""A stub C4G gateway that answers memorybench/junk.py's turns from `junk-fixture/answers.json`,
and the fixture's command line.

  python3 -I tests/junk_stub.py    records junk-fixture/cassette.jsonl and junk-fixture/out anew
"""
import json
import os
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "memorybench"))

from synthetic import StubHandler  # noqa: E402

JUNK = REPO / "memorybench" / "junk.py"
FIXTURE = REPO / "tests" / "junk-fixture"
CASSETTE = FIXTURE / "cassette.jsonl"
OUT = FIXTURE / "out"
CAP = 10**6


class JunkStub(socketserver.ThreadingUnixStreamServer):
    """The canned answer of a turn by its request id: the plan, a day's render or the questions;
    `asked` gets the request id of every turn it answers."""

    daemon_threads = True

    def __init__(self, path: str, answers: dict):
        self.answers = answers
        self.asked: list[str] = []
        super().__init__(path, StubHandler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.shutdown()
        self.server_close()

    def answer(self, body: dict) -> dict | None:
        self.asked.append(body["request_id"])
        stage, _, day = body["request_id"].removeprefix("junk-").partition("-")
        return self.answers[stage].get(day) if day else self.answers[stage]


def short_dir() -> Path:
    """A directory whose socket paths stay under the 107 bytes of sun_path."""
    return Path(tempfile.mkdtemp(prefix="junk-", dir=os.environ.get("XDG_RUNTIME_DIR") or "/tmp"))


def run(out: Path, cassette: Path, *mode: str, prompts: Path | None = None) -> subprocess.CompletedProcess:
    """junk.py over the fixture's window in `mode` (`--replay`, or `--record --gateway SOCK` and the tally flags)."""
    argv = [sys.executable, "-I", str(JUNK), "--world", str(REPO / "synth" / "world.json"), "--start", "2026-11-16",
            "--days", "2", "--seed", "7", "--out", str(out), "--cassette", str(cassette), *mode,
            "--prices", str(FIXTURE / "prices.json"), "--run-id", "junk-fixture", "--run-at", "2026-12-18T00:00:00Z",
            "--min-noise", "0.7", "--questions-per-type", "2"]
    if prompts is not None:
        argv += ["--prompts", str(prompts)]
    return subprocess.run(argv, capture_output=True, text=True, timeout=30)


def record(out: Path, cassette: Path, tally: Path | None = None, max_in: int = CAP, max_out: int = CAP,
           resume: Path | None = None, answers: dict | None = None, prompts: Path | None = None,
           asked: list | None = None) -> subprocess.CompletedProcess:
    """A record of the fixture against the stub under the caps, serving from `resume`; `tally` None
    is a fresh one, `answers` None the fixture's, and `asked` gets the request ids the stub answered."""
    work = short_dir()
    try:
        sock = str(work / "stub.sock")
        mode = ["--record", "--gateway", sock, "--tally", str(tally or work / "tally.jsonl"),
                "--max-tokens-in", str(max_in), "--max-tokens-out", str(max_out)]
        if resume is not None:
            mode += ["--resume", str(resume)]
        with JunkStub(sock, answers or json.loads((FIXTURE / "answers.json").read_text("utf-8"))) as stub:
            p = run(out, cassette, *mode, prompts=prompts)
        if asked is not None:
            asked += stub.asked
        return p
    finally:
        shutil.rmtree(work)


def main() -> int:
    CASSETTE.unlink(missing_ok=True)
    shutil.rmtree(OUT, ignore_errors=True)
    p = record(OUT, CASSETTE)
    sys.stderr.write(p.stderr)
    sys.stdout.write(p.stdout)
    return p.returncode


if __name__ == "__main__":
    sys.exit(main())
