#!/usr/bin/env python3
"""An MCP server on stdio that offers the two skill tools of a capture and replays the engine's answers.

  skills_mcp.py --capture FILE --log FILE

`tools/list` gives the captured definitions, `tools/call` the captured answer to the same call. FILE of `--log`
gets one JSON line per `tools/list` (`{"method"}`) and per tool call (`{"method", "tool", "input", "skill"}`,
`skill` the skill a `skill_view` opened, else null). Standard library only.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from capture import LIST, UNKNOWN, VIEW, Capture  # noqa: E402

PROTOCOL = "2025-06-18"
METHOD_NOT_FOUND, INVALID_PARAMS = -32601, -32602
LINKED_FILE = "The linked files of a skill are not available here; its SKILL.md is."


class BadCall(Exception):
    """A call whose arguments do not fit the tool."""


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


def call(capture: Capture, tool: str, tool_input: dict) -> tuple[dict, str | None]:
    """The answer to a call and the skill it opened."""
    if tool == LIST:
        category = argument(tool_input, "category")
        return capture.lists.get(category, capture.lists[UNKNOWN]), None
    if tool != VIEW:
        raise BadCall(f"no tool {tool!r}")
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


def respond(capture: Capture, message: dict, log) -> dict | None:
    """The JSON-RPC response to `message`, None for a notification."""
    if "id" not in message:
        return None
    method, params = message.get("method"), message.get("params") or {}
    row = {"method": method}
    if method == "initialize":
        result = {"protocolVersion": params.get("protocolVersion", PROTOCOL), "capabilities": {"tools": {}},
                  "serverInfo": {"name": "paseka-skills", "version": "1"}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [{"name": t["name"], "description": t["description"], "inputSchema": t["input_schema"]}
                            for t in capture.tools]}
        log(row)
    elif method == "tools/call":
        tool, tool_input = params.get("name"), params.get("arguments") or {}
        try:
            answer, skill = call(capture, tool, tool_input)
        except BadCall as e:
            return failure(message, INVALID_PARAMS, str(e))
        log(row | {"tool": tool, "input": tool_input, "skill": skill})
        result = {"content": [{"type": "text", "text": answer["content"]}], "isError": answer["is_error"]}
    else:
        return failure(message, METHOD_NOT_FOUND, f"no method {method}")
    return {"jsonrpc": "2.0", "id": message["id"], "result": result}


def failure(message: dict, code: int, text: str) -> dict:
    return {"jsonrpc": "2.0", "id": message["id"], "error": {"code": code, "message": text}}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--capture", type=Path, required=True)
    p.add_argument("--log", type=Path, required=True)
    args = p.parse_args()
    capture = Capture.load(args.capture)

    def log(row: dict) -> None:
        with open(args.log, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    for line in sys.stdin:
        if line.strip():
            response = respond(capture, json.loads(line), log)
            if response is not None:
                print(json.dumps(response, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
