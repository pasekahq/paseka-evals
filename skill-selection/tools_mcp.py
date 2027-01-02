#!/usr/bin/env python3
"""An MCP server on stdio that offers the tools of a capture which the engine has from one server.

  tools_mcp.py --capture FILE --log FILE --server NAME [--plugins-url URL --plugins-env FILE]

NAME is `engine` for the engine's own tools, `plugins` or `hive`; a tool is offered under its name without the
`mcp__<server>__` the CLI puts back. `skills_list` and `skill_view` replay the captured answers. With `--plugins-url`
a call goes to the running plugin host there, FILE of `--plugins-env` holding the header it asks for, and its answer
comes back. Any other tool answers UNAVAILABLE: nothing of the host is read, run or sent.

FILE of `--log` gets one JSON line per tool call (`{"server", "tool", "input", "skill", "answer", "is_error"}`,
`skill` the skill a `skill_view` opened, else null). Standard library only.
"""
import argparse
import json
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from capture import LIST, UNKNOWN, VIEW, Capture  # noqa: E402

ENGINE, PLUGINS = "engine", "plugins"

PROTOCOL = "2025-06-18"
METHOD_NOT_FOUND, INVALID_PARAMS = -32601, -32602
HOST_TIMEOUT_S = 60
UNAVAILABLE = "{} is not available right now: the service behind it does not answer. Trying again will not help."
LINKED_FILE = "The linked files of a skill are not available here; its SKILL.md is."


class BadCall(Exception):
    """A call whose arguments do not fit the tool."""


def split(name: str) -> tuple[str, str]:
    """The server the engine has the tool `name` from, and the tool's name there."""
    if name.startswith("mcp__"):
        _, server, tool = name.split("__", 2)
        return server, tool
    return ENGINE, name


def servers(capture: Capture) -> list[str]:
    return sorted({split(t["name"])[0] for t in capture.tools})


class PluginHost:
    """The plugin host's MCP endpoint."""

    def __init__(self, url: str, env_file: Path):
        name, _, value = env_file.read_text("utf-8").strip().partition("=")
        self.url = url
        self.headers = {name: value, "Content-Type": "application/json",
                        "Accept": "application/json, text/event-stream"}
        self.ask("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                "clientInfo": {"name": "paseka-evals", "version": "1"}})
        self.headers["MCP-Protocol-Version"] = PROTOCOL

    def ask(self, method: str, params: dict) -> dict:
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        request = urllib.request.Request(self.url, body, self.headers)
        with urllib.request.urlopen(request, timeout=HOST_TIMEOUT_S) as response:
            if session := response.headers.get("Mcp-Session-Id"):
                self.headers["Mcp-Session-Id"] = session
            return json.load(response)["result"]

    def call(self, tool: str, tool_input: dict) -> dict:
        try:
            result = self.ask("tools/call", {"name": tool, "arguments": tool_input})
        except (OSError, ValueError, KeyError) as e:
            return {"content": f"{tool} failed: {e}", "is_error": True}
        return {"content": "\n".join(c["text"] for c in result["content"] if c["type"] == "text"),
                "is_error": bool(result.get("isError"))}


def opened(capture: Capture, name: str) -> str | None:
    """The skill `name` names as the engine finds it: bare, `<category>/<name>` or `<category>:<name>`."""
    for skill, category in capture.categories.items():
        if name in (skill, f"{category}/{skill}", f"{category}:{skill}"):
            return skill
    return None


def argument(tool_input: dict, key: str) -> str:
    value = tool_input.get(key) or ""
    if not isinstance(value, str):
        raise BadCall(f"{key} must be a string")
    return value


def call_skills(capture: Capture, tool: str, tool_input: dict) -> tuple[dict, str | None]:
    """The captured answer to a call of `skills_list` or `skill_view` and the skill it opened."""
    if tool == LIST:
        category = argument(tool_input, "category")
        return capture.lists.get(category, capture.lists[UNKNOWN]), None
    name = argument(tool_input, "name")
    if not name:
        raise BadCall("name is required")
    skill = opened(capture, name)
    if skill is None:
        answer = capture.views[UNKNOWN]
        return answer | {"content": answer["content"].replace(UNKNOWN, json.dumps(name)[1:-1])}, None
    if argument(tool_input, "file_path"):
        return {"content": LINKED_FILE, "is_error": True}, skill
    return capture.views[skill], skill


class Tools:
    """The answers to calls of the engine's tools: the two of skills from `capture`, the plugins' from the plugin host,
    if there is one, UNAVAILABLE from any other."""

    def __init__(self, capture: Capture, plugins_url: str | None, plugins_env: Path | None):
        self.capture, self.names = capture, {split(t["name"]) for t in capture.tools}
        self.host = PluginHost(plugins_url, plugins_env) if plugins_url else None

    def call(self, server: str, tool: str, tool_input: dict) -> dict:
        """The row of the log for a call, its answer in it."""
        if (server, tool) not in self.names:
            raise BadCall(f"no tool {tool!r}")
        skill = None
        if server == ENGINE and tool in (LIST, VIEW):
            answer, skill = call_skills(self.capture, tool, tool_input)
        elif server == PLUGINS and self.host:
            answer = self.host.call(tool, tool_input)
        else:
            answer = {"content": UNAVAILABLE.format(tool), "is_error": True}
        return {"server": server, "tool": tool, "input": tool_input, "skill": skill, "answer": answer["content"],
                "is_error": answer["is_error"]}


def respond(server: str, tools: Tools, message: dict, log) -> dict | None:
    """The JSON-RPC response of `server` to `message`, None for a notification."""
    if "id" not in message:
        return None
    method, params = message.get("method"), message.get("params") or {}
    if method == "initialize":
        result = {"protocolVersion": params.get("protocolVersion", PROTOCOL), "capabilities": {"tools": {}},
                  "serverInfo": {"name": "paseka-evals", "version": "1"}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        named = ((split(t["name"]), t) for t in tools.capture.tools)
        result = {"tools": [{"name": name, "description": t["description"], "inputSchema": t["input_schema"]}
                            for (of, name), t in named if of == server]}
    elif method == "tools/call":
        try:
            row = tools.call(server, params.get("name"), params.get("arguments") or {})
        except BadCall as e:
            return failure(message, INVALID_PARAMS, str(e))
        log(row)
        result = {"content": [{"type": "text", "text": row["answer"]}], "isError": row["is_error"]}
    else:
        return failure(message, METHOD_NOT_FOUND, f"no method {method}")
    return {"jsonrpc": "2.0", "id": message["id"], "result": result}


def failure(message: dict, code: int, text: str) -> dict:
    return {"jsonrpc": "2.0", "id": message["id"], "error": {"code": code, "message": text}}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--capture", type=Path, required=True)
    p.add_argument("--log", type=Path, required=True)
    p.add_argument("--server", required=True)
    p.add_argument("--plugins-url")
    p.add_argument("--plugins-env", type=Path)
    args = p.parse_args()
    tools = Tools(Capture.load(args.capture), args.plugins_url, args.plugins_env)

    def log(row: dict) -> None:
        with open(args.log, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    for line in sys.stdin:
        if line.strip():
            response = respond(args.server, tools, json.loads(line), log)
            if response is not None:
                print(json.dumps(response, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
