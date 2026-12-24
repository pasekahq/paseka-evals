"""LLM calls through the Claude Code CLI on a subscription login (``claude setup-token`` →
``CLAUDE_CODE_OAUTH_TOKEN``), never an API key: ``claude -p`` with no tools, no MCP servers, no
session file and a short system prompt. Returns the parsed JSON answer, the token usage and the
wall and API times."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from dataclasses import dataclass, field

MODELS = {"sonnet": "claude-sonnet-5-5", "opus": "claude-opus-5-5", "haiku": "claude-haiku-5-5"}


@dataclass
class Call:
    ok: bool
    data: object
    text: str
    wall_ms: float
    api_ms: float
    usage: dict = field(default_factory=dict)
    model: str = ""
    error: str = ""


def _json_in(text: str):
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m.group(1)
    for opener, closer in (("{", "}"), ("[", "]")):
        i, j = text.find(opener), text.rfind(closer)
        if i != -1 and j > i:
            try:
                return json.loads(text[i:j + 1])
            except ValueError:
                continue
    raise ValueError("no JSON in the answer")


def call(model: str, system: str, prompt: str, timeout: float = 300, retries: int = 2,
         claude: str = "claude") -> Call:
    if "ANTHROPIC_API_KEY" in os.environ:
        raise RuntimeError("unset ANTHROPIC_API_KEY: these runs use the subscription login only")
    argv = [claude, "-p", "--model", MODELS.get(model, model), "--output-format", "json", "--tools", "",
            "--system-prompt", system, "--no-session-persistence", "--strict-mcp-config",
            # nothing of the host's own Claude Code setup (user settings, CLAUDE.md, skills) reaches the call
            "--setting-sources", "", "--disable-slash-commands"]
    last = ""
    for attempt in range(retries + 1):
        t0 = time.perf_counter()
        try:
            p = subprocess.run(argv, input=prompt, capture_output=True, text=True, timeout=timeout,
                               cwd=os.environ.get("LMEVAL_CLAUDE_CWD", "/tmp"))
        except subprocess.TimeoutExpired:
            last = "timeout"
            continue
        wall = (time.perf_counter() - t0) * 1000
        try:
            out = json.loads(p.stdout)
        except ValueError:
            last = f"exit {p.returncode}: {(p.stdout or p.stderr)[:300]}"
            time.sleep(5 * (attempt + 1))
            continue
        text = out.get("result") or ""
        usage = out.get("usage") or {}
        u = {k: usage.get(k, 0) for k in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                                          "cache_creation_input_tokens")}
        if out.get("is_error"):
            last = text[:300]
            time.sleep(5 * (attempt + 1))
            continue
        try:
            data = _json_in(text)
        except ValueError:
            last = "unparsed: " + text[:200]
            continue
        return Call(True, data, text, wall, float(out.get("duration_api_ms") or 0), u,
                    ",".join(out.get("modelUsage", {}).keys()))
    return Call(False, None, "", 0.0, 0.0, {}, "", last)
