"""memorybench/run.sh starts only on routes that run the models it names (route_model.py), without a model."""
import json
import os
import socketserver
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path

MB = Path(__file__).resolve().parent.parent / "memorybench"
RUNS = {"small": "claude-sonnet-5-6", "main": "claude-opus-5-6"}


class Handler(BaseHTTPRequestHandler):
    """The C4G turn of a gateway whose route `small` is busy once."""
    def do_POST(self):
        route = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["route"]
        self.server.asked.append(route)
        if route not in RUNS:
            events = [{"type": "error", "error": {"class": "bad_request", "retryable": False}}]
        elif self.server.asked == ["small"]:
            events = [{"type": "error", "error": {"class": "overloaded", "retryable": True}}]
        else:
            events = [{"type": "text_delta", "text": "OK"}, {"type": "stop", "reason": "end", "model": RUNS[route]}]
        body = b"".join(json.dumps(e).encode() + b"\n" for e in events)
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def address_string(self):
        return "stub"

    def log_message(self, *a):
        pass


class Gateway(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


class Run(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "src" / "memorybench").mkdir(parents=True)
        bun = self.root / "src" / "tools" / "node_modules" / ".bin" / "bun"
        bun.parent.mkdir(parents=True)
        bun.write_text(f'#!/bin/sh\necho "$@" > {self.root}/bun-args\n')
        bun.chmod(0o755)
        token = self.root / ".config" / "paseka" / "secrets" / "hive-gateway.token"
        token.parent.mkdir(parents=True)
        token.write_text("t")
        (self.root / "adapter").symlink_to(MB)
        self.gateway = Gateway(str(self.root / "gw.sock"), Handler)
        self.gateway.asked = []
        threading.Thread(target=self.gateway.serve_forever, daemon=True).start()
        self.addCleanup(self.gateway.server_close)
        self.addCleanup(self.gateway.shutdown)

    def run_sh(self, **env):
        return subprocess.run([str(self.root / "adapter" / "run.sh"), "r1", "locomo", "sel.txt", "--limit", "1"],
                              capture_output=True, text=True, timeout=60,
                              env={"PATH": os.environ["PATH"], "HOME": str(self.root), "PASEKA_EVAL_ROOT": str(self.root),
                                   "PSTACK_GATEWAY": str(self.root / "gw.sock"), **env})

    def test_a_run_goes_to_the_routes_it_names_and_keeps_the_models(self):
        p = self.run_sh(MB_ANSWER="main=claude-opus-5-6")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("-j route:small -m route:main -r r1 --limit 1", (self.root / "bun-args").read_text())
        self.assertEqual(json.loads((self.root / "logs" / "r1.models.json").read_text()),
                         {"main": "claude-opus-5-6", "small": "claude-sonnet-5-6"})
        self.assertEqual(self.gateway.asked.count("main"), 1)

    def test_a_route_on_another_model_or_unknown_starts_no_run(self):
        for judge, why in (("small=claude-sonnet-5-5", "route small runs claude-sonnet-5-6, not claude-sonnet-5-5"),
                           ("old=claude-sonnet-5-5", "route old gives no answer"), ("small", "usage: route_model.py")):
            with self.subTest(judge=judge):
                p = self.run_sh(MB_JUDGE=judge)
                self.assertNotEqual(p.returncode, 0)
                self.assertIn(why, p.stderr)
                self.assertFalse((self.root / "bun-args").exists())

    def test_a_linked_adapter_finds_the_recording_proxy(self):
        code = "import sys; sys.path.insert(0, sys.argv[1]); import pstack; print(pstack.C4G_PROXY)"
        proxy = subprocess.run([sys.executable, "-I", "-c", code, str(self.root / "adapter")],
                               capture_output=True, text=True, check=True).stdout.strip()
        self.assertTrue(Path(proxy).is_file(), proxy)


if __name__ == "__main__":
    unittest.main()
