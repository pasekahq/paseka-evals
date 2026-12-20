"""Whether the metric records of a replayed run give the committed run's: the same records by
comparison key and stage, each compared without the fields of `--without`, records of a `--skip`
metric prefix left out.

  python3 -I tests/same_records.py REPLAYED COMMITTED [--without FIELD ...] [--skip PREFIX ...]

Exit 0 when they match, 1 when they do not, with one line per differing record on stdout.
"""
import argparse
import json
import sys
from pathlib import Path

# `python3 -I` leaves the script's own directory off sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from evals.records import comparison_key  # noqa: E402


def records(path: Path, without: list[str], skip: list[str]) -> dict[str, dict]:
    out = {}
    for line in path.read_text("utf-8").splitlines():
        rec = json.loads(line)
        if rec["metric"].startswith(tuple(skip)):
            continue
        key = f"{comparison_key(rec)} {rec['stage']}"
        if key in out:
            raise ValueError(f"{path}: two records of {key}")
        for field in without:
            rec.pop(field, None)
        out[key] = rec
    return out


def differences(replayed: Path, committed: Path, without: list[str], skip: list[str]) -> list[str]:
    got, want = records(replayed, without, skip), records(committed, without, skip)
    out = [f"missing {k}" for k in sorted(want.keys() - got.keys())]
    out += [f"unexpected {k}" for k in sorted(got.keys() - want.keys())]
    for k in sorted(want.keys() & got.keys()):
        fields = sorted(f for f in want[k].keys() | got[k].keys() if want[k].get(f) != got[k].get(f))
        out += [f"{k} {f}: {json.dumps(got[k].get(f))}, committed {json.dumps(want[k].get(f))}" for f in fields]
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="same_records.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("replayed", type=Path)
    ap.add_argument("committed", type=Path)
    ap.add_argument("--without", action="append", default=[], help="a field left out of every record")
    ap.add_argument("--skip", action="append", default=[], help="a metric id prefix whose records are left out")
    a = ap.parse_args(argv)
    diff = differences(a.replayed, a.committed, a.without, a.skip)
    print("\n".join(diff) if diff else "the records match")
    return 1 if diff else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
