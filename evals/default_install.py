"""What the stands share to run a build of paseka as its installer sets it up. Standard library only."""

import re
from collections.abc import Collection

from evals import InputError

# The engine's line when the plugin host did not give it the plugin catalog in time for the prompt.
CATALOG_UNREAD = "plugins catalog:"


def fill(template: str, parts: Collection[str], values: dict[str, str]) -> str:
    """`template` as `fill` of paseka's deploy/bootstrap.sh writes it: a line `#<part> ...` only for one of `parts`,
    each `@KEY@` replaced. A key that `values` lacks is an InputError."""
    lines = []
    for line in template.splitlines():
        if tag := re.match(r"#([a-z_]+)(?: |$)", line):
            if tag[1] not in parts:
                continue
            line = line[tag.end():]
        lines.append(line)
    text = "\n".join(lines) + "\n"
    if unknown := sorted(set(re.findall(r"@([A-Z_]+)@", text)) - values.keys()):
        raise InputError(f"the template has placeholders without a value: {', '.join(f'@{key}@' for key in unknown)}")
    return re.sub(r"@([A-Z_]+)@", lambda m: values[m[1]], text)


def catalog_unread(engine_log: str) -> str | None:
    """The line of `engine_log` that says a prompt was sent without the plugin catalog."""
    return next((line for line in engine_log.splitlines() if CATALOG_UNREAD in line), None)
