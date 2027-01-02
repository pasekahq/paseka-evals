#!/usr/bin/env python3
"""Do the eval's CLI calls send what the engine sends?

  prompt_check.py --release DIR --paseka DIR --calls FILE --eval-out DIR [--cases FILE]

FILE is the call log of the fake CLI (`tests/fake_claude_skills.py`), DIR of `--eval-out` the eval's output of that
run. A turn request of the engine of its own, on the config of a default install, is compared with every call: the
system prompt byte for byte and the definitions of every tool; the prompt may hold no skills index. Exit
0 equal, 1 a difference, printed with the ends of the daemons' logs of both captures, 2 an input or capture error.
"""
import argparse
import difflib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]
from capture import Capture, first_request  # noqa: E402
from evals import InputError, records  # noqa: E402
from skill_selection import CASES, NONE, read_cases  # noqa: E402
from tools_mcp import split  # noqa: E402

INDEX = "<available_skills>"


def diff(engine: str, cli: str, what: str) -> str:
    return "\n".join(difflib.unified_diff(engine.splitlines(), cli.splitlines(), f"engine: {what}", f"CLI: {what}",
                                          lineterm=""))


def listing(tools: list[dict]) -> str:
    """The definitions by name: the CLI asks each of its servers, the engine's request has an order of its own."""
    return json.dumps(sorted(tools, key=lambda t: t["name"]), ensure_ascii=False, indent=1, sort_keys=True)


def differences(system: str, tools: list[dict], calls: list[dict]) -> list[str]:
    """What the calls of the CLI and the engine's request do not share; each difference once."""
    if not calls:
        return ["the CLI was not called"]
    expected = listing([{"name": "mcp__{}__{}".format(*split(t["name"])), "description": t["description"],
                         "inputSchema": t["input_schema"]} for t in tools])
    found = [f"the system prompt holds {INDEX}"] if INDEX in system else []
    for call in calls:
        argv = call["argv"]
        got = argv[argv.index("--system-prompt") + 1]
        offered = listing(call["tools"])
        if got != system:
            found.append(diff(system, got, "system prompt") or "the system prompts differ in their line ends")
        if offered != expected:
            found.append(diff(expected, offered, "tools"))
    return list(dict.fromkeys(found))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--release", type=Path, required=True)
    p.add_argument("--paseka", type=Path, required=True)
    p.add_argument("--calls", type=Path, required=True)
    p.add_argument("--eval-out", type=Path, required=True)
    p.add_argument("--cases", type=Path, default=CASES)
    args = p.parse_args(argv)
    try:
        calls = [row for _, row in records.read_jsonl(str(args.calls))]
        golds = {c["gold"] for c in read_cases(args.cases)} - {NONE}
        system, tools, logs = first_request(args.release, args.paseka, golds)
    except InputError as e:
        print(f"prompt check: {e}", file=sys.stderr)
        return 2
    found = differences(system, tools, calls)
    if found:
        print("\n\n".join(found))
        print(f"\nThe eval's capture:\n{Capture.load(args.eval_out / 'capture.json').logs}")
        print(f"The check's own request:\n{logs}")
        return 1
    print(f"{len(calls)} calls sent the engine's system prompt ({len(system.encode())} bytes) and tool definitions")
    return 0


if __name__ == "__main__":
    sys.exit(main())
