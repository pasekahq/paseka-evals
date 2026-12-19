"""`workflows check`: a workflow that reaches the expensive-evals environment or the Claude token starts only by hand.

A workflow is guarded when a line sets `environment`, or an environment's `name`, to `expensive-evals`, or
when its text names `CLAUDE_CODE_OAUTH_TOKEN`. A guarded workflow's `on:` lists only `workflow_dispatch`.
`triggers` reads the scalar, flow list, block list and block mapping forms of `on:` and refuses others.
"""

import re
from pathlib import Path

from evals import InputError

ENVIRONMENT = "expensive-evals"
TOKEN = "CLAUDE_CODE_OAUTH_TOKEN"
ALLOWED = ("workflow_dispatch",)
GUARD = re.compile(rf"""^\s*(environment|name)\s*:\s*(["']?){ENVIRONMENT}\2\s*(#.*)?$""", re.M)
ON = re.compile(r"""(on|"on"|'on')\s*:(.*)""")
KEY = re.compile(r"""(["']?)([A-Za-z_][A-Za-z0-9_-]*)\1\s*:.*""")
EVENT = re.compile(r"[a-z_]+")


def guarded(text: str) -> bool:
    return TOKEN in text or GUARD.search(text) is not None


def _uncomment(value: str) -> str:
    return re.sub(r"(^|\s)#.*", "", value).strip()


def _name(value: str) -> str:
    name = value.strip().strip("'\"")
    if not EVENT.fullmatch(name):
        raise InputError(f"on: {value.strip()!r} is not an event name")
    return name


def triggers(text: str) -> list[str]:
    """The event names of the workflow's top-level `on:`."""
    lines = text.splitlines()
    starts = [i for i, line in enumerate(lines) if ON.fullmatch(line.rstrip())]
    if len(starts) != 1:
        raise InputError(f"{'no' if not starts else 'more than one'} top-level on:")
    value = _uncomment(ON.fullmatch(lines[starts[0]].rstrip()).group(2))
    if value.startswith("["):
        if not value.endswith("]"):
            raise InputError("on: a flow list on more than one line")
        return [_name(v) for v in value[1:-1].split(",") if v.strip()]
    if value.startswith("{"):
        raise InputError("on: a flow mapping; write it as a block")
    if value:
        return [_name(value)]
    names, indent = [], None
    for line in lines[starts[0] + 1:]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        depth = len(line) - len(line.lstrip(" "))
        if depth == 0:
            break
        indent = depth if indent is None else indent
        if depth < indent:
            raise InputError(f"on: line {line.strip()!r} is indented less than the first event")
        if depth > indent:
            continue
        item = _uncomment(line)
        if item.startswith("- "):
            names.append(_name(item[2:]))
        elif KEY.fullmatch(item):
            names.append(_name(KEY.fullmatch(item).group(2)))
        else:
            raise InputError(f"on: line {item!r} is no event")
    if not names:
        raise InputError("on: lists no event")
    return names


def check(root: Path) -> tuple[int, int, list[str]]:
    """Workflows read, guarded workflows, and an error per guarded workflow that may start otherwise than by hand."""
    paths = sorted(p for p in (root / ".github" / "workflows").glob("*") if p.suffix in (".yml", ".yaml"))
    count, errors = 0, []
    for path in paths:
        try:
            text = path.read_text("utf-8")
        except (OSError, UnicodeDecodeError) as e:
            raise InputError(f"cannot read {path}: {e}") from e
        if not guarded(text):
            continue
        count += 1
        try:
            bad = [t for t in triggers(text) if t not in ALLOWED]
        except InputError as e:
            errors.append(f"{path}: {e}")
            continue
        if bad:
            errors.append(f"{path}: reaches environment {ENVIRONMENT} or {TOKEN} and starts on "
                          f"{', '.join(bad)}; only {', '.join(ALLOWED)} may start it")
    return len(paths), count, errors
