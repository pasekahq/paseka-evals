"""Whether a recorded directory of cassettes matches the committed one: the same files, each with the
same lines in any order, every line compared as JSON without the keys of `--without`.

  python3 -I tests/same_lines.py RECORDED COMMITTED [--without KEY ...]

Exit 0 when they match, 1 when they do not or COMMITTED is not a directory.
"""
import argparse
import json
import sys
from pathlib import Path


def lines(path: Path, without: list[str]) -> list[str]:
    out = []
    for line in path.read_text("utf-8").splitlines():
        obj = json.loads(line)
        for key in without:
            del obj[key]
        out.append(json.dumps(obj, sort_keys=True, ensure_ascii=False))
    return sorted(out)


def same(recorded: Path, committed: Path, without: list[str]) -> bool:
    if not committed.is_dir():
        return False
    names = sorted(p.relative_to(recorded) for p in recorded.rglob("*") if p.is_file())
    if names != sorted(p.relative_to(committed) for p in committed.rglob("*") if p.is_file()):
        return False
    return all(lines(recorded / n, without) == lines(committed / n, without) for n in names)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="same_lines.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("recorded", type=Path)
    ap.add_argument("committed", type=Path)
    ap.add_argument("--without", action="append", default=[], help="a key left out of every line")
    a = ap.parse_args(argv)
    return 0 if same(a.recorded, a.committed, a.without) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
