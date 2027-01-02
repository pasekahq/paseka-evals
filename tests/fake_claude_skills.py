#!/usr/bin/env python3
"""A fake Claude Code CLI for the skill-selection eval: runs the MCP servers of its `--mcp-config` as the CLI
does, makes the tool calls of a canned answer, prints the events of `claude -p --output-format stream-json`, and never
calls a model.

The request comes on stdin, as text or in the stream format, whose text ends before the label of its image; FAKE_SKILLS_ANSWERS names a JSON file of request to answer (default `none`):

- `<skill>` lists the skills, then views that one; `none` lists them and replies;
- `!view:<skill>` views without a list; `!silent` calls no tool;
- `!call:<tool> <input>;...` makes these calls of plugins' tools; `!late` starts without the plugins' tools;
- `!loop` lists until the turn bound, `!loop:<skill>` views first;
- `!fail` exits 1 without an envelope, `!refuse` prints a usage-limit error envelope and exits 1;
- `!flaky:<answer>` fails the first call of its request (marked by a file beside the answers), then `<answer>`.

FAKE_SKILLS_LOG, when set, gets one JSON line per call: the arguments, the working directory, the request, the
number of its images and the tools the MCP servers offered, named as the CLI names them.
"""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path


class Server:
    """An MCP server on stdio, asked one request at a time."""

    def __init__(self, command: str, args: list[str]):
        self.process = subprocess.Popen([command, *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                        encoding="utf-8")
        self.count = 0

    def ask(self, method: str, params: dict) -> dict:
        self.count += 1
        self.send({"jsonrpc": "2.0", "id": self.count, "method": method, "params": params})
        return json.loads(self.process.stdout.readline())["result"]

    def send(self, message: dict) -> None:
        self.process.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        self.process.stdin.flush()

    def close(self) -> None:
        self.process.stdin.close()
        self.process.wait(10)
        self.process.stdout.close()


def tool_calls(answer: str, turns: int) -> tuple[list[tuple[str, dict]], bool]:
    """The tool calls of `answer`, one a turn, and whether they reach the turn bound."""
    listing = ("skills_list", {})
    if answer.startswith("!call:"):
        calls = (call.partition(" ") for call in answer[len("!call:"):].split(";"))
        return [(f"mcp__plugins__{tool}", json.loads(given)) for tool, _, given in calls], False
    kind, _, skill = answer.partition(":")
    if kind == "!loop":
        calls = [("skill_view", {"name": skill})] if skill else []
        return (calls + [listing] * turns)[:turns], True
    if kind == "!view":
        return [("skill_view", {"name": skill})], False
    if kind in ("!silent", "!late"):
        return [], False
    return [listing] + ([("skill_view", {"name": answer})] if answer != "none" else []), False


def main() -> int:
    argv, request, images = sys.argv[1:], sys.stdin.read(), 0
    if "--input-format" in argv:
        content = json.loads(request)["message"]["content"]
        request = content[0]["text"].partition("\n\n[Image img1: ")[0]
        images = sum(block["type"] == "image" for block in content)
    config = json.loads(Path(argv[argv.index("--mcp-config") + 1]).read_text("utf-8"))
    servers, tools = {}, []
    for of, entry in config["mcpServers"].items():
        servers[of] = server = Server(entry["command"], entry["args"])
        server.ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "fake"}})
        server.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        tools += [t | {"name": f"mcp__{of}__{t['name']}"} for t in server.ask("tools/list", {})["tools"]]

    def close():
        for server in servers.values():
            server.close()

    log = os.environ.get("FAKE_SKILLS_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps({"argv": argv, "cwd": os.getcwd(), "stdin": request, "images": images,
                                "tools": tools},
                               ensure_ascii=False) + "\n")
    answers_path = os.environ.get("FAKE_SKILLS_ANSWERS")
    answers = json.loads(Path(answers_path).read_text("utf-8")) if answers_path else {}
    answer = answers.get(request, "none")
    if answer.startswith("!flaky:"):
        mark = Path(answers_path).with_name("flaky-" + hashlib.sha256(request.encode()).hexdigest()[:12])
        if not mark.exists():
            mark.write_text("", "utf-8")
            answer = "!fail"
        else:
            answer = answer[len("!flaky:"):]
    if answer == "!fail":
        close()
        print("fake claude: failed", file=sys.stderr)
        return 1
    if answer == "!refuse":
        close()
        print(json.dumps({"type": "result", "is_error": True, "result": "Claude AI usage limit reached",
                          "api_error_status": 429}))
        return 1
    calls, bound = tool_calls(answer, int(argv[argv.index("--max-turns") + 1]))
    for name, given in calls:
        of, tool = name.split("__", 2)[1:] if name.startswith("mcp__") else ("engine", name)
        servers[of].ask("tools/call", {"name": tool, "arguments": given})
    close()
    names = [t["name"] for t in tools if answer != "!late" or not t["name"].startswith("mcp__plugins__")]
    print(json.dumps({"type": "system", "subtype": "init", "tools": names}))
    envelope = {"type": "result", "usage": {"input_tokens": 600, "output_tokens": 4, "cache_read_input_tokens": 0,
                                            "cache_creation_input_tokens": 0},
                "modelUsage": {"claude-fake-1": {}}, "total_cost_usd": 0.001}
    if bound:
        print(json.dumps(envelope | {"subtype": "error_max_turns", "is_error": True}))
        return 1
    print(json.dumps(envelope | {"subtype": "success", "is_error": False, "result": "Done."}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
