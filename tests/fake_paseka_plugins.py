#!/usr/bin/env python3
"""A stub of `paseka-plugins` for the skill-selection tests: `serve` writes the core skills beside it (`core/`)
into the engine's skills directory, `enable NAME` those of an installed package, as the real host does. Its MCP
endpoint asks for the header of its env file; `activity_log` keeps the amounts and refuses a call without one, any
other tool answers with what was kept."""
import json
import os
import shutil
import sys
import tomllib
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

KEY = "Bearer stub"
kept = []


class Endpoint(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        result, params = {}, asked["params"]
        if asked["method"] == "tools/call":
            amount = params["arguments"].get("amount")
            refused = params["name"] == "activity_log" and amount is None
            if params["name"] == "activity_log" and not refused:
                kept.append(amount)
            result = {"content": [{"type": "text", "text": "no amount" if refused else f"kept {kept}"}],
                      "isError": refused}
        body = json.dumps({"jsonrpc": "2.0", "id": asked["id"], "result": result}).encode()
        self.send_response(200 if self.headers["Authorization"] == KEY else 401)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> int:
    argv = sys.argv[1:]
    config = tomllib.loads(Path(argv[argv.index("--config") + 1]).read_text("utf-8"))
    skills = Path(config["engine"]["skills_dir"])
    ready = Path(config["plugins"]["socket"])
    if argv[0] == "serve":
        core = Path(__file__).resolve().parent / "core"
        if core.is_dir():
            shutil.copytree(core, skills / "core")
        ready.touch()
        key = Path(config["engine"]["mcp"]["plugins"]["env_file"])
        key.parent.mkdir(parents=True)
        key.write_text(f"Authorization={KEY}\n", "utf-8")
        host, _, port = config["plugins"]["listen"].partition(":")
        server = HTTPServer((host, int(port)), Endpoint)
        print("paseka-plugins: ready: stub", file=sys.stderr, flush=True)
        server.serve_forever()
    package = Path(os.environ["HOME"]) / ".local/share/paseka/plugins" / argv[1]
    if not ready.exists() or not package.is_dir():
        print(f"paseka-plugins: cannot enable {argv[1]}", file=sys.stderr)
        return 1
    shutil.copytree(package / "skills", skills / f"plugin-{argv[1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
