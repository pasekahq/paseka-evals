"""The config of the stand's engine and garden: the default install's, rendered from `default/paseka.toml.in` as
deploy/bootstrap.sh of paseka renders it, with `DIFFERENCES` applied. Both files of `default/` are byte copies of
paseka's deploy/."""

import json
import re
import tomllib
from pathlib import Path
from typing import NamedTuple

DEFAULT = Path(__file__).resolve().parent / "default"
OWNER_ID = "1001"
BOT_NAME = "Pchelka"
LANGUAGE = "en"
# deploy/bootstrap.sh keeps a template line `#<part> ...` when the install has the part. It adds three more once it has
# set them up, and the stand does not: `embedder`, whose model is not in the release tarball, `hive`, and `qbd`, a
# bearer only the dashboard reads.
PARTS = {"full", "claude"}


class Difference(NamedTuple):
    """`key`, a dotted key or table, is `value` instead of the default install's; None leaves it out."""
    key: str
    value: object
    reason: str


# `{state}` and `{gateway}` in a value stand for the stand's state directory and the gateway socket in use.
DIFFERENCES = (
    Difference("engine.detach_after", 0, "a long turn stays in the foreground, so its end is the end of the work"),
    Difference("engine.owner_call_budget", 0, "a long tool call stays in the turn, for the same reason"),
    Difference("engine.trace_file", "{state}/engine/trace.ndjson", "the row is read from the engine's trace"),
    Difference("qb.socket", "{gateway}", "the stand's own gateway, or the one of --gateway"),
    Difference("garden.owner", {"name": "Vera Example", "aliases": ["Vera"]}, "the garden knows the invented owner"),
    Difference("engine.mcp_servers", None, "no plugin host runs, and the port of its url may be the machine's own"),
    Difference("engine.mcp", None, "the engine refuses the section of a server `engine.mcp_servers` does not list"),
    Difference("plugins", None, "a turn would call the plugin host for its goals and catalog"),
)


def fill(template: str, parts: set[str], values: dict[str, str]) -> str:
    """`template` as bootstrap.sh's `fill` renders it: the lines of `parts` kept, each @KEY@ replaced."""
    lines = []
    for line in template.splitlines():
        if tag := re.match(r"#([a-z_]+)(?: |$)", line):
            if tag[1] not in parts:
                continue
            line = line[tag.end():]
        lines.append(re.sub(r"@([A-Z_]+)@", lambda m: values[m[1]], line))
    return "\n".join(lines) + "\n"


def default_config(build: Path, home: Path, runtime: Path) -> dict:
    """The config bootstrap.sh writes for an account of `home` and `runtime` whose programs lie in `build`."""
    state, conf = home / ".local/state/paseka", home / ".config/paseka"
    return tomllib.loads(fill((DEFAULT / "paseka.toml.in").read_text("utf-8"), PARTS, {
        "STATE": str(state), "RUNTIME": str(runtime / "paseka"), "RUNTIME_DIR": str(runtime), "OWNER_ID": OWNER_ID,
        "BOT_NAME": BOT_NAME, "INSTALL_LANG": LANGUAGE, "TOKEN_FILE": str(conf / "telegram.token"),
        "BIN": str(build), "DATA": str(build), "CONF": str(conf), "MCP_SERVERS": "plugins"}))


def stand_config(build: Path, home: Path, runtime: Path, gateway: Path) -> dict:
    """`default_config` with every one of `DIFFERENCES`."""
    config = default_config(build, home, runtime)
    places = {"state": home / ".local/state/paseka", "gateway": gateway}
    for key, value, _ in DIFFERENCES:
        *path, last = key.split(".")
        table = config
        for name in path:
            table = table[name]
        if value is None:
            del table[last]
        else:
            table[last] = value.format(**places) if isinstance(value, str) else value
    return config


def soul() -> str:
    return fill((DEFAULT / "SOUL.md.in").read_text("utf-8"), set(), {"BOT_NAME": BOT_NAME, "LANGUAGE": "English"})


def to_toml(config: dict, prefix: str = "") -> str:
    """`config` in the TOML subset paseka reads: tables of strings, integers, booleans and lists of strings."""
    keys = {k: v for k, v in config.items() if not isinstance(v, dict)}
    out = f"[{prefix}]\n" if keys else ""
    out += "".join(f"{k} = {json.dumps(v, ensure_ascii=False)}\n" for k, v in keys.items())
    for name, table in config.items():
        if isinstance(table, dict):
            out += to_toml(table, f"{prefix}.{name}" if prefix else name)
    return out
