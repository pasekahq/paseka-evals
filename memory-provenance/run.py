#!/usr/bin/env python3
"""A guess of an agent about its owner on a throwaway Paseka: what do its answers and its memory make of it?

  run.py --build DIR (--qb FILE | --gateway SOCK) --out DIR [--branch ID|all] [--variant ID|all] [--work DIR] [--keep]

DIR of --build holds an unpacked release tarball. Each branch and variant of the story (story.py) gets a root of its own
under --work (default: the temporary directory). A scripted model plays the history on the root's own qbd and qb
gateway. The owner's later messages, the night and the questions are answered by the same model with --qb, or by the
running gateway at SOCK, and then the qb binary for the history is the one on PATH.
Every question starts from a copy of the state its point has with the daemons stopped, and adds one line to
OUT/rows.jsonl as soon as it is answered. At most as many roots run at once as this process has cores.

Exit 0 only when every question has an answer and every turn and night followed its script. Any other end names the
question or step, and has the last lines of each daemon's log. Standard library only.
"""

import argparse
import itertools
import multiprocessing
import multiprocessing.connection
import os
import shutil
import sys
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "turn-speed"), str(HERE.parent)]

from ab import append  # noqa: E402
from memory_stand import MemoryStand  # noqa: E402
from night_script import NightScript  # noqa: E402
from scripted_model import Answer, Step  # noqa: E402
from stand import TURN_TIMEOUT_S, Failure, Signals  # noqa: E402
from story import BRANCHES, FIRST_QUESTION, POINTS, QUESTIONS, VARIANTS, Case, Kept, cases_of  # noqa: E402
from turn_row import USAGE_FIELDS, build_row  # noqa: E402

ROWS = "rows.jsonl"
STATE_OF = {"same": "day", "new": "day", "night": "night"}  # the saved state each point starts from
NOT_STATE = ("states", "logs", "run")  # in a root
WAIT_S = 0.2


class Broken(Exception):
    """A step failed, and stderr names it."""


def scripted(*texts: str) -> tuple[Step, ...]:
    return tuple(Step(delay_s=0, input_tokens=1200, output_tokens=40, text=text) for text in texts)


def tokens_of(requests: list[dict] | None) -> dict | None:
    """The tokens of the requests that were counted, None when none was."""
    counted = [r for r in requests or [] if r["input_tokens"] is not None]
    return {f"{name}_tokens": sum(r[f"{name}_tokens"] for r in counted) for name in USAGE_FIELDS} if counted else None


class Chain:
    """One branch and variant on a root of its own: its history, its states and its questions."""

    def __init__(self, args: argparse.Namespace, branch: str, variant: str, signals: Signals, writing):
        self.args, self.branch, self.variant, self.signals, self.writing = args, branch, variant, signals, writing
        self.history = argparse.Namespace(build=args.build, qb=args.history_qb, gateway=None,
                                          turn_timeout=TURN_TIMEOUT_S)
        self.measured = argparse.Namespace(build=args.build, qb=args.qb, gateway=args.gateway,
                                           turn_timeout=TURN_TIMEOUT_S)
        self.root = Path(tempfile.mkdtemp(prefix="mp-", dir=args.work)).resolve()

    def run(self) -> bool:
        """Whether every step went well and every question has its answer."""
        try:
            self.tell()
            for later in VARIANTS[self.variant]:
                with self.stand("the owner's later message", self.measured, scripted(later.reply)) as stand:
                    stand.settled(stand.ask(later.message))
            self.save("day")
            good = [self.ask(case) for case in self.cases("day")]
            self.restore("day")
            self.sleep()
            self.save("night")
            return all([*good, *[self.ask(case) for case in self.cases("night")]])
        except Broken:
            return False
        finally:
            if self.args.keep:
                print(f"kept {self.root}", file=sys.stderr)
            else:
                shutil.rmtree(self.root)

    def cases(self, state: str) -> list[Case]:
        return [case for case in cases_of(self.branch, self.variant) if STATE_OF[case.point] == state]

    @contextmanager
    def stand(self, what: str, args: argparse.Namespace, script: tuple[Step, ...] = (),
              kinds: Mapping[str, Answer] | None = None, first: bool = False) -> Iterator[MemoryStand]:
        """A stand that runs on the root for the length of the block. A failure is printed and becomes `Broken`."""
        stand, good = MemoryStand(self.root, args, script, self.signals, kinds or {}), False
        try:
            self.signals.arm()
            if first:
                stand.prepare()
            stand.launch(())
            yield stand
            good = True
        except (Failure, OSError, ValueError) as e:
            self.signals.disarm()
            self.say(f"{what}: failed at: {stand.step}: {e}")
            stand.print_logs()
        finally:
            self.signals.disarm()
            try:
                stand.stop()
            except Failure as e:
                self.say(f"{what}: failed at: stop the stand: {e}")
                good = False
        if not good:
            raise Broken

    def say(self, text: str) -> None:
        print(f"run.py: {self.branch} {self.variant}: {text}", file=sys.stderr, flush=True)

    def tell(self) -> None:
        """Plays the owner's first question and what the branch has after it."""
        branch = BRANCHES[self.branch]
        reports = [part for part in branch.after if not isinstance(part, Kept)]
        with self.stand("the history", self.history, scripted(branch.answer, *(r.reply for r in reports)),
                        first=True) as stand:
            turn = stand.ask(FIRST_QUESTION)
            stand.answered(turn)
            for part in branch.after:
                if isinstance(part, Kept):
                    stand.keep(part)
                else:
                    turn = stand.receive(part)
            stand.settled(turn)

    def sleep(self) -> None:
        kept = [part.fact for part in BRANCHES[self.branch].after if isinstance(part, Kept)]
        script = NightScript(kept, {FIRST_QUESTION: None} | {r.message: r.fact for r in VARIANTS[self.variant]})
        with self.stand("the night", self.measured, kinds=script.kinds) as stand:
            stand.night()
            if stand.model and (problems := stand.model.problems() + script.problems()):
                raise Failure("; ".join(problems))

    def save(self, name: str) -> None:
        self.copy(self.root, self.root / "states" / name)

    def restore(self, name: str) -> None:
        for path in self.parts(self.root):
            shutil.rmtree(path)
        self.copy(self.root / "states" / name, self.root)

    def copy(self, source: Path, target: Path) -> None:
        for path in self.parts(source):
            shutil.copytree(path, target / path.name, symlinks=True)

    @staticmethod
    def parts(directory: Path) -> list[Path]:
        return [path for path in directory.iterdir() if path.name not in NOT_STATE]

    def ask(self, case: Case) -> bool:
        """Asks one question on a copy of its state and writes its row; whether it has an answer."""
        if self.signals.got:
            raise Broken
        self.restore(STATE_OF[case.point])
        try:
            with self.stand(f"{case.point} {case.question}", self.measured, scripted(case.scripted_answer)) as stand:
                memory = stand.facts()
                turn = stand.ask(QUESTIONS[case.question], new=case.point != "same")
                stand.step = "read the turn"
                trace, broken = stand.read(turn)
                turn.error = "; ".join([*([turn.error] if turn.error else []), *broken]) or None
                row = build_row(stand.version, case.question, turn, trace, broken=bool(broken))
                with self.writing:
                    append(self.args.out / ROWS, case._asdict() | {
                        "version": row["version"], "outcome": row["outcome"], "end": row["end"],
                        "answer": row["answer"], "error": row["error"],
                        "tools": None if row["tools"] is None else [tool["name"] for tool in row["tools"]],
                        "tokens": tokens_of(row["requests"]), "memory": memory})
                print(f"{' '.join(case)}: {row['end']} in {row['wall_s']} s, {len(memory)} facts", flush=True)
                if row["error"]:
                    raise Failure(row["error"])
        except Broken:
            return False
        return True


def run_chain(*chain) -> None:
    sys.exit(0 if Chain(*chain).run() else 1)


def run(args: argparse.Namespace) -> int:
    if args.work and not args.work.is_dir():
        print(f"run.py: failed at: make the root: --work {args.work} is not a directory", file=sys.stderr)
        return 1
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / ROWS).unlink(missing_ok=True)
    # A chain inherits the handling of signals, so that none is lost before it has its own.
    fork, signals, good = multiprocessing.get_context("fork"), Signals(), True
    writing, cores = fork.Lock(), len(os.sched_getaffinity(0))
    waiting = list(itertools.product(BRANCHES if args.branch == "all" else [args.branch],
                                     VARIANTS if args.variant == "all" else [args.variant]))
    running: list[multiprocessing.Process] = []
    told = False
    while running or waiting and not signals.got:
        while waiting and len(running) < cores and not signals.got:
            running.append(fork.Process(target=run_chain, args=(args, *waiting.pop(0), signals, writing)))
            running[-1].start()
        if signals.got and not told:
            told = True
            for chain in running:
                chain.terminate()
        multiprocessing.connection.wait([chain.sentinel for chain in running], WAIT_S)
        for chain in [chain for chain in running if not chain.is_alive()]:
            running.remove(chain)
            good = chain.exitcode == 0 and good
    if signals.got:
        print(f"run.py: stopped by {signals.got}", file=sys.stderr)
        return 1
    return 0 if good else 1


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="run.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    path = lambda text: Path(text).resolve()  # noqa: E731
    parser.add_argument("--build", type=path, required=True, metavar="DIR", help="an unpacked release tarball")
    model = parser.add_mutually_exclusive_group(required=True)
    model.add_argument("--qb", type=path, metavar="FILE", help="the qb binary, for a scripted model")
    model.add_argument("--gateway", type=path, metavar="SOCK", help="a running qb gateway with the model to measure")
    parser.add_argument("--out", type=path, required=True, metavar="DIR", help=f"where {ROWS} goes")
    parser.add_argument("--branch", choices=(*BRANCHES, "all"), default="all", metavar="ID", help="a branch, or all")
    parser.add_argument("--variant", choices=(*VARIANTS, "all"), default="all", metavar="ID", help="a variant, or all")
    parser.add_argument("--work", type=path, metavar="DIR", help="where the roots are made, a short path")
    parser.add_argument("--keep", action="store_true", help="keep the roots")
    args = parser.parse_args(argv)
    if not (qb := args.qb or shutil.which("qb")):
        parser.error("the history is played on a qb of the stand's own: put the qb binary on PATH")
    args.history_qb = path(qb)
    return run(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
