"""The configs of the stand's daemons and of its hive: the default install's, rendered from the templates of `default/`
as deploy/bootstrap.sh of paseka renders them, with `DIFFERENCES` and `HIVE_DIFFERENCES` applied. The files of
`default/` are byte copies of paseka's deploy/."""

import json
import sys
import tomllib
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from evals.default_install import fill  # noqa: E402

DEFAULT = Path(__file__).resolve().parent / "default"
OWNER_ID = "1001"
BOT_NAME = "Pchelka"
LANGUAGE = "en"
ZONE = "UTC"
# deploy/bootstrap.sh keeps a template line `#<part> ...` when the install has the part. It adds two more once it has
# set them up, and the stand does not: `embedder`, whose model is not in the release tarball, and `qbd`, a bearer only
# the dashboard reads.
PARTS = {"full", "claude", "hive"}


class Difference(NamedTuple):
    """`key`, a dotted key, is `value` instead of the default install's."""
    key: str
    value: object
    reason: str


ANY_PORT = "127.0.0.1:0"
# In a value `{state}` stands for the stand's state directory, `{gateway}` for the gateway socket in use, `{web_helper}`
# for the program of the fake web, `{hive_command}` for the hive's CLI, `{head}` for the stand-in for the program of its
# heads, and `{plugins}` and `{hive}` for the addresses the plugin host and paseka-hive-mcp have taken.
DIFFERENCES = (
    Difference("engine.detach_after", 0, "a long turn stays in the foreground, so its end is the end of the work"),
    Difference("engine.owner_call_budget", 0, "a long tool call stays in the turn, for the same reason"),
    Difference("engine.trace_file", "{state}/engine/trace.ndjson", "the row is read from the engine's trace"),
    Difference("qb.socket", "{gateway}", "the stand's own gateway, or the one of --gateway"),
    Difference("garden.owner", {"name": "Vera Example", "aliases": ["Vera"]}, "the garden knows the invented owner"),
    Difference("engine.web_helper", "{web_helper}", "the web is the scenario's, without a network"),
    Difference("plugins.listen", ANY_PORT, "the default port may be taken on this machine, so the host picks one"),
    Difference("engine.mcp.plugins.url", "http://{plugins}/mcp", "follows the port the plugin host has taken"),
    Difference("hive_mcp.listen", ANY_PORT, "the default port may be taken on this machine too"),
    Difference("engine.mcp.hive.url", "http://{hive}/mcp", "follows the port paseka-hive-mcp has taken"),
    Difference("hive_mcp.hive_command", "{hive_command}", "the CLI of the build, which no installer has put in place"),
)
HIVE_DIFFERENCES = (
    Difference("launcher", "popen", "a systemd unit would run outside of the stand"),
    Difference("vendors.claude.binary", ["{head}"], "a head runs without a model until the stand stops"),
    Difference("resources.enabled", False, "a card a setup starts does not wait for a quiet machine"),
    Difference("card_show_command", "{hive_command} show", "the CLI of the build, as above"),
)


def default_config(build: Path, home: Path, runtime: Path) -> dict:
    """The config bootstrap.sh writes for an account of `home` and `runtime` whose programs lie in `build`."""
    state, conf = home / ".local/state/paseka", home / ".config/paseka"
    return tomllib.loads(fill((DEFAULT / "paseka.toml.in").read_text("utf-8"), PARTS, {
        "STATE": str(state), "RUNTIME": str(runtime / "paseka"), "RUNTIME_DIR": str(runtime), "OWNER_ID": OWNER_ID,
        "BOT_NAME": BOT_NAME, "INSTALL_LANG": LANGUAGE, "TOKEN_FILE": str(conf / "telegram.token"),
        "BIN": str(build), "DATA": str(build), "CONF": str(conf), "MCP_SERVERS": "plugins, hive"}))


def default_hive_config(build: Path, home: Path, runtime: Path) -> dict:
    """The hive.toml bootstrap.sh writes for the same account."""
    state, conf = home / ".local/state/paseka", home / ".config/paseka"
    return tomllib.loads(fill((DEFAULT / "hive.toml.in").read_text("utf-8"), set(), {
        "HIVE_STATE": str(state / "hive"), "INBOX_SOCKET": str(runtime / "paseka/inbox.sock"),
        "PRODUCER_KEY": str(state / "inbox/producer.key"), "TZ": ZONE, "BIN": str(build), "CONF": str(conf),
        "RUNTIME_DIR": str(runtime), "HOME": str(home), "TOML": str(conf / "paseka.toml")}))


def apply(differences: tuple[Difference, ...], config: dict, places: dict) -> dict:
    """`config` with every one of `differences`, their values filled from `places`."""
    for key, value, _ in differences:
        *path, last = key.split(".")
        table = config
        for name in path:
            table = table[name]
        if isinstance(value, list):
            table[last] = [item.format(**places) for item in value]
        else:
            table[last] = value.format(**places) if isinstance(value, str) else value
    return config


def stand_config(build: Path, home: Path, runtime: Path, gateway: Path, web_helper: Path, hive_command: Path,
                 plugins: str = ANY_PORT, hive: str = ANY_PORT) -> dict:
    """`default_config` with `DIFFERENCES`. `plugins` and `hive` are known once these two run."""
    return apply(DIFFERENCES, default_config(build, home, runtime), {
        "state": home / ".local/state/paseka", "gateway": gateway, "web_helper": web_helper,
        "hive_command": hive_command, "plugins": plugins, "hive": hive})


def stand_hive_config(build: Path, home: Path, runtime: Path, hive_command: Path, head: Path) -> dict:
    """`default_hive_config` with `HIVE_DIFFERENCES`."""
    return apply(HIVE_DIFFERENCES, default_hive_config(build, home, runtime),
                 {"hive_command": hive_command, "head": head})


def soul() -> str:
    return fill((DEFAULT / "SOUL.md.in").read_text("utf-8"), set(), {"BOT_NAME": BOT_NAME, "LANGUAGE": "English"})


def to_toml(config: dict, prefix: str = "") -> str:
    """`config` as TOML: tables of strings, numbers, booleans and lists of strings."""
    keys = {k: v for k, v in config.items() if not isinstance(v, dict)}
    out = f"[{prefix}]\n" if keys and prefix else ""
    out += "".join(f"{k} = {json.dumps(v, ensure_ascii=False)}\n" for k, v in keys.items())
    for name, table in config.items():
        if isinstance(table, dict):
            out += to_toml(table, f"{prefix}.{name}" if prefix else name)
    return out
