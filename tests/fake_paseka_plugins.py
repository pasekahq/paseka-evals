#!/usr/bin/env python3
"""A stub of `paseka-plugins` for the skill-selection tests: `serve` writes the core skills beside it (`core/`)
into the engine's skills directory, `enable NAME` those of an installed package, as the real host does."""
import os
import shutil
import sys
import time
import tomllib
from pathlib import Path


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
        print("paseka-plugins: ready: stub", file=sys.stderr, flush=True)
        time.sleep(600)
    package = Path(os.environ["HOME"]) / ".local/share/paseka/plugins" / argv[1]
    if not ready.exists() or not package.is_dir():
        print(f"paseka-plugins: cannot enable {argv[1]}", file=sys.stderr)
        return 1
    shutil.copytree(package / "skills", skills / f"plugin-{argv[1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
