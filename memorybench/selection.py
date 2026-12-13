#!/usr/bin/env python3
"""Selection files of MemoryBench question ids, one id per line, generated from a dataset file.

  selection.py locomo DATASET --sample SAMPLE_ID --out FILE
  selection.py longmemeval DATASET --type TYPE:N [--type TYPE:N ...] --out FILE

`locomo` selects every question of one dialogue as `<sample_id>-q<index>`, MemoryBench's id.
`longmemeval` selects the first N questions of each TYPE in file order, one block per `--type`
in the order given.
"""
import argparse
import json
import sys
from pathlib import Path

# `python3 -I` leaves the script's own directory off sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from snapshots import sha256_file  # noqa: E402


def locomo(data: list[dict], sample: str) -> list[str]:
    convs = [c for c in data if c["sample_id"] == sample]
    if len(convs) != 1:
        raise SystemExit(f"{len(convs)} dialogues have sample_id {sample!r}, expected 1")
    return [f"{sample}-q{i}" for i in range(len(convs[0]["qa"]))]


def longmemeval(data: list[dict], wanted: list[tuple[str, int]]) -> list[str]:
    ids = []
    for qtype, n in wanted:
        of_type = [it["question_id"] for it in data if it["question_type"] == qtype]
        if len(of_type) < n:
            raise SystemExit(f"{len(of_type)} questions of type {qtype!r}, {n} wanted")
        ids.extend(of_type[:n])
    return ids


def type_count(arg: str) -> tuple[str, int]:
    qtype, sep, n = arg.rpartition(":")
    if not sep or not qtype or not n.isdigit() or int(n) < 1:
        raise argparse.ArgumentTypeError(f"{arg!r} is not TYPE:N")
    return qtype, int(n)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="selection.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="format", required=True)
    lo = sub.add_parser("locomo")
    lo.add_argument("dataset", type=Path)
    lo.add_argument("--sample", required=True)
    lo.add_argument("--out", required=True, type=Path)
    lme = sub.add_parser("longmemeval")
    lme.add_argument("dataset", type=Path)
    lme.add_argument("--type", dest="types", required=True, action="append", type=type_count)
    lme.add_argument("--out", required=True, type=Path)
    a = ap.parse_args(argv)
    data = json.loads(a.dataset.read_text())
    ids = locomo(data, a.sample) if a.format == "locomo" else longmemeval(data, a.types)
    a.out.write_text("".join(f"{i}\n" for i in ids))
    print(f"{len(ids)} ids from {a.dataset.name} (sha256 {sha256_file(a.dataset)}) "
          f"to {a.out} (sha256 {sha256_file(a.out)})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
