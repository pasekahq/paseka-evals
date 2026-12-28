#!/usr/bin/env python3
"""`ab.py judge` on a real qb gateway without a model: its verdicts are a script and say nothing about the answers.

  scripted_judge.py DIR --qb FILE [--work DIR]

DIR is the directory of a run. Starts the qbd and the gateway of FILE as stand.py does, on a new root under --work
(default: the temporary directory) and in front of a scripted model, lets `ab.py judge` compare every pair of DIR that
has no verdict, then stops them and removes the root.

Exit 0 when every pair has its verdict and the judge asked for all of the script and nothing else, 2 on input it cannot
use, otherwise the status of `ab.py judge` or 1. Standard library only.
"""

import argparse
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping
from itertools import cycle, islice
from pathlib import Path
from types import MappingProxyType

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]

import ab  # noqa: E402
import stand  # noqa: E402
from evals import InputError  # noqa: E402
from scripted_model import Answer, Step  # noqa: E402
from turn_figures import read_run  # noqa: E402

ROUTE = "small"  # of the stand's gateway
UNREADABLE = "Both answers would do, and I like the first one."
VERDICTS = ('{"winner": 1, "reason": "scripted: the first answer"}',
            '```json\n{"winner": 2, "reason": "scripted: the second answer"}\n```',
            'My verdict: {"winner": "tie", "reason": "scripted: a tie"}')


def script_for(pairs: int) -> tuple[Step, ...]:
    """The answers a judge of `pairs` pairs gets: an unreadable one first, then the VERDICTS in turn."""
    texts = [UNREADABLE, *islice(cycle(VERDICTS), pairs)] if pairs else []
    return tuple(Step(delay_s=0, input_tokens=900, output_tokens=30, text=text) for text in texts)


def judge_on(host: stand.Stand, judge: list, what: str) -> int:
    """The status of the command `judge` on the gateway of `host`, which it starts."""
    for path in (host.root / "logs", host.root / "tmp", host.runtime / "qb", host.runtime / "qb-gateway"):
        path.mkdir(mode=0o700, parents=True)
    host.start_qb()
    host.step = f"judge {what}"
    asker = subprocess.Popen([sys.executable, "-I", *judge, "--gateway", host.gateway, "--route", ROUTE,
                              "--model", ab.scripted_models()[ROUTE]], stdin=subprocess.DEVNULL)
    try:
        status = asker.wait()
    finally:
        asker.terminate()
        asker.wait()
    if problems := host.model.refused if status else host.model.problems():
        raise stand.Failure("; ".join(problems))
    return status


def judge_pairs(args: argparse.Namespace) -> int:
    with ab.sole_use(args.run):
        ab.drop_torn_lines(args.run, ab.JOURNALS)
        pairs = len(ab.unjudged(read_run(args.run)))
    return on_a_gateway(args, [HERE / "ab.py", "judge", args.run], "the pairs", script_for(pairs))


def on_a_gateway(args: argparse.Namespace, judge: list, what: str, script: tuple[Step, ...] = (),
                 kinds: Mapping[str, Answer] = MappingProxyType({})) -> int:
    """The status of the command `judge`, which judges `what`, on a gateway of its own in front of a model with `script`
    and `kinds`; 1 when the gateway failed or the judge left the script."""
    if args.work and not args.work.is_dir():
        raise InputError(f"--work {args.work} is not a directory")
    signals = stand.Signals()
    root = Path(tempfile.mkdtemp(prefix="sj-", dir=args.work)).resolve()
    status = 1
    try:
        # Only qb runs on this stand, so it needs no build.
        host = stand.Stand(root, argparse.Namespace(build=root, qb=args.qb, gateway=None, turn_timeout=None),
                           script, signals, kinds)
        try:
            signals.arm()
            status = judge_on(host, judge, what)
        except (stand.Failure, OSError) as e:
            signals.disarm()
            print(f"{args.prog}: failed at: {host.step}: {e}", file=sys.stderr)
            host.print_logs()
        finally:
            signals.disarm()
            host.stop()
    except stand.Failure as e:
        print(f"{args.prog}: failed at: stop the gateway: {e}", file=sys.stderr)
        status = 1
    finally:
        shutil.rmtree(root)
    return status


def main(argv: list[str], prog: str = "scripted_judge.py", about: str = __doc__,
         judge: Callable[[argparse.Namespace], int] = judge_pairs) -> int:
    """The command line of a scripted judge `prog`, whose work `judge` does."""
    parser = argparse.ArgumentParser(prog=prog, description=about,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.set_defaults(prog=prog)
    path = lambda text: Path(text).resolve()  # noqa: E731
    parser.add_argument("run", type=path, metavar="DIR", help="the directory of the run")
    parser.add_argument("--qb", type=path, required=True, metavar="FILE", help="the qb binary")
    parser.add_argument("--work", type=path, metavar="DIR", help="where the root is made, a short path")
    try:
        return judge(parser.parse_args(argv))
    except InputError as e:
        print(f"{prog}: {e}", file=sys.stderr)
        return ab.UNUSABLE


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
