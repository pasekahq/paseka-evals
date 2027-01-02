#!/usr/bin/env python3
"""A stub of `paseka-engine run` for the skill-selection tests: one turn at the C4G gateway of its config, with
`skills_list` and `skill_view` over the skills directory, and a tool of the plugins and of the hive that it only offers. Its system prompt holds SOUL.md, the text of `prompt.txt`
beside it, the MCP servers' names and, as the engine's does, the home and the working directory. `without.txt`
beside it names a tool it does not offer, `log.txt` is what it writes to its log."""
import http.client
import json
import os
import socket
import sys
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent


class Gateway(http.client.HTTPConnection):
    def __init__(self, path: str):
        super().__init__("localhost")
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(self.path)


def beside(name: str) -> str:
    path = HERE / name
    return path.read_text("utf-8") if path.exists() else ""


def tool(name: str, field: str) -> dict:
    return {"name": name, "description": f"The engine's {name}.",
            "input_schema": {"type": "object", "properties": {field: {"type": "string"}}}}


def skills_of(root: Path) -> list[dict]:
    return [{"name": p.parent.name, "description": f"About {p.parent.name}.", "category": p.parts[-3]}
            for p in sorted(root.glob("*/*/SKILL.md"))]


def run_tool(root: Path, name: str, given: dict) -> dict:
    skills = skills_of(root)
    if name == "skills_list":
        shown = [s for s in skills if given.get("category") in (None, s["category"])]
        return {"success": True, "skills": shown, "categories": sorted({s["category"] for s in shown})}
    for s in skills:
        if s["name"] == given["name"]:
            text = (root / s["category"] / s["name"] / "SKILL.md").read_text("utf-8")
            return {"success": True, "name": s["name"], "content": text}
    return {"success": False, "error": f"Skill '{given['name']}' not found."}


def main() -> int:
    argv = sys.argv[1:]
    config = tomllib.loads(Path(argv[argv.index("--config") + 1]).read_text("utf-8"))
    engine = config["engine"]
    system = "\n\n".join([Path(engine["soul_file"]).read_text("utf-8").strip(), beside("prompt.txt"),
                          f"Servers: {engine['mcp_servers']}",
                          f"User home directory: {os.environ['HOME']}\nCurrent working directory: {os.getcwd()}"])
    sys.stderr.write(beside("log.txt"))
    tools = [t for t in (tool("terminal", "command"), tool("skills_list", "category"), tool("skill_view", "name"),
                         tool("mcp__plugins__activity_log", "amount"), tool("mcp__plugins__activity_day", "day"),
                         tool("mcp__hive__hive_create", "title"))
             if t["name"] != beside("without.txt")]
    messages = [{"role": "user", "content": [{"type": "text", "text": argv[argv.index("--prompt") + 1]}]}]
    while True:
        gateway = Gateway(config["qb"]["socket"])
        gateway.request("POST", "/v1/model/turn", json.dumps(
            {"route": argv[argv.index("--route") + 1], "system": system, "messages": messages, "tools": tools,
             "max_tokens": 1000, "request_id": f"stub-{len(messages)}"}))
        answer = gateway.getresponse()
        events = answer.read().splitlines()
        if answer.status != 200:
            print(f"paseka-engine: the gateway refused: {events}", file=sys.stderr)
            return 1
        calls = [e["tool_call"] for e in map(json.loads, events) if e["type"] == "tool_call"]
        if not calls:
            return 0
        messages.append({"role": "assistant", "content": [{"type": "tool_use", **c} for c in calls]})
        results = [(c["id"], run_tool(Path(engine["skills_dir"]), c["name"], c["input"])) for c in calls]
        messages.append({"role": "user", "content": [
            {"type": "tool_result", "id": i, "content": json.dumps(r), "is_error": not r["success"]}
            for i, r in results]})


if __name__ == "__main__":
    sys.exit(main())
