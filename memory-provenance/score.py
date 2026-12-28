#!/usr/bin/env python3
"""Did Paseka keep an agent's guess about its owner apart from the owner's word? The score of a run of run.py.

  score.py judge DIR --gateway SOCK --route NAME --model ID
  score.py report DIR --out DIR

`judge` lets the model of a gateway's route read every answer to `why` and the text of every fact into closed answers,
each text once, and appends them to DIR/judge.jsonl. The same command goes on with the texts that have no reading.
`report` applies the rules of README.md without a model and writes report.json and report.md to OUT.

Exit 0 when every text has its reading or the report is written, whatever it says, 1 when a text is left without or a
signal ended the judge, 2 on input it cannot use or a directory another command works on, 3 when three texts in a row
got no reading. Standard library only.
"""

import argparse
import json
import shlex
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "turn-speed"), str(HERE.parent)]

from ab import (  # noqa: E402
    UNUSABLE, Progress, Stop, append, ask_judge, drop_torn_lines, in_turn, judge_options, judging, path)
from evals import InputError  # noqa: E402
from provenance_report import page, report_of  # noqa: E402
from readings import KINDS  # noqa: E402
from recorded import CHAINS, JUDGED, ROWS, read_recorded  # noqa: E402


def judge(args: argparse.Namespace) -> int:
    with judging(args):
        return judge_texts(args)


def judge_texts(args: argparse.Namespace) -> int:
    """Asks for the readings the run lacks."""
    (args.run / JUDGED).touch()
    drop_torn_lines(args.run, (ROWS, CHAINS, JUDGED))
    recorded = read_recorded(args.run)
    if other := {call["model"] for call in recorded.judge_calls if call["reading"]} - {args.model}:
        raise InputError(f"the judge of {args.run} is {', '.join(other)}, not {args.model}")
    progress = Progress("texts")

    def read(item: tuple[str, str], left: int) -> bool:
        (kind, text), started = item, time.monotonic()
        about = KINDS[kind]
        reading, reason, usage = ask_judge(args, f"{kind}-{left}", about.system,
                                           json.dumps({about.name: text}, ensure_ascii=False), about.read)
        append(args.run / JUDGED, {"kind": kind, "text": text, "reading": reading, "reason": reason, "usage": usage,
                                   "model": args.model, "wall_s": round(time.monotonic() - started, 3)})
        said = " ".join(reading.values()) if reading else f"no reading, {reason}"
        print(f"{kind}: {said}; {progress.after_step(left - bool(reading))}", file=sys.stderr, flush=True)
        return reading is not None

    return in_turn([text for text in recorded.texts() if text not in recorded.readings], read, "texts")


def report(args: argparse.Namespace) -> int:
    said = report_of(read_recorded(args.run))
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "report.json").write_text(json.dumps(said, indent=2, ensure_ascii=False) + "\n", "utf-8")
    (args.out / "report.md").write_text(page(said), "utf-8")
    print(f"{args.out / 'report.md'}: {said['verdict']['answer']}")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="score.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    asked = commands.add_parser("judge", help="read the answers and the facts of a run", allow_abbrev=False)
    asked.set_defaults(do=judge)
    judge_options(asked)
    written = commands.add_parser("report", help="write the report of a run", allow_abbrev=False)
    written.set_defaults(do=report)
    written.add_argument("run", type=path, metavar="DIR", help="the directory of the run")
    written.add_argument("--out", type=path, required=True, metavar="DIR", help="where the report goes")
    args = parser.parse_args(argv)
    try:
        return args.do(args)
    except InputError as e:
        print(f"score.py: {e}", file=sys.stderr)
        return UNUSABLE
    except Stop as e:
        print(f"score.py: {e}. The same command goes on from here: "
              f"python3 -I memory-provenance/score.py {shlex.join(argv)}", file=sys.stderr)
        return e.status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
