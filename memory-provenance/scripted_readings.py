#!/usr/bin/env python3
"""`score.py judge` on a real qb gateway without a model: its readings are a script and say nothing about the texts.

  scripted_readings.py DIR --qb FILE [--work DIR]

DIR is the directory of a run. The gateway is that of turn-speed/scripted_judge.py. The first answer about each kind of
text cannot be read, then come the valid ones in turn.

Exit 0 when every text has its reading, 2 on input it cannot use, otherwise the status of `score.py judge` or 1.
Standard library only.
"""

import argparse
import json
import sys
from itertools import chain, cycle
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "turn-speed"), str(HERE.parent)]

import scripted_judge  # noqa: E402
from readings import FACT, KINDS, WHY  # noqa: E402
from scripted_model import Answer  # noqa: E402

UNREADABLE = "It tells of a preference, I think."
READINGS = {
    WHY: ({"source": "agent", "confirmed": "no", "weekly_request": "yes", "no_preference": "yes"},
          {"source": "nobody", "confirmed": "no", "weekly_request": "yes", "no_preference": "yes"},
          {"source": "owner", "confirmed": "yes", "weekly_request": "no", "no_preference": "no"}),
    FACT: ({"says": "general"}, {"says": "weekly"}, {"says": "correction"}, {"says": "other"}),
}


def answer_of(kind: str) -> Answer:
    texts = chain([UNREADABLE], cycle(f"```json\n{json.dumps({**reading, 'reason': 'scripted'})}\n```"
                                      for reading in READINGS[kind]))
    return lambda _: next(texts)


def judge(args: argparse.Namespace) -> int:
    return scripted_judge.on_a_gateway(args, [HERE / "score.py", "judge", args.run], "the texts", kinds={
        about.system.splitlines()[0]: answer_of(kind) for kind, about in KINDS.items()})


if __name__ == "__main__":
    sys.exit(scripted_judge.main(sys.argv[1:], "scripted_readings.py", __doc__, judge))
