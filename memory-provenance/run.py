#!/usr/bin/env python3
"""A guess of an agent about its owner on a throwaway Paseka: what do its answers and its memory make of it?

  run.py --build DIR (--qb FILE | --gateway SOCK --model ROUTE=ID...) --out DIR [--epochs N] [--branch ID|all]
      [--variant ID|all] [--jobs N] [--work DIR] [--keep]

DIR of --build holds an unpacked release tarball. A chain is one branch and variant of the story (story.py) in one
epoch, on a root of its own under --work (default: the temporary directory). A scripted model plays the history on the
root's own qbd and qb gateway. The owner's later messages, the night and the questions are answered by the same model
with --qb, or by the running gateway at SOCK, and then the qb binary for the history is the one on PATH.
Every question starts from a copy of the state its point has with the daemons stopped, and adds one line to
OUT/rows.jsonl. A chain with a result adds one to OUT/chains.jsonl. The same command on the same directory plays the
chains without one, each from its first question (README.md).

Exit 0 when every chain has its result, 1 when one is left without or a signal ended the run, 2 on input it cannot use,
a directory another command works on or an answer of a model that is not expected, 3 when the quota is out or three
chains in a row gave no result. Stderr names the question or step that failed, with the last lines of each daemon's log.
Standard library only.
"""

import argparse
import json
import mmap
import multiprocessing
import multiprocessing.connection
import os
import shlex
import shutil
import sys
import tempfile
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "turn-speed"), str(HERE.parent)]

from ab import (  # noqa: E402
    DONE, LOST_IN_A_ROW, PAUSE_S, STOPPED, TRIES, UNFINISHED, UNUSABLE, Stop, append, check_places, check_row,
    models_of, open_run, positive, route_model, sole_use, version_of)
from evals import InputError  # noqa: E402
from memory_stand import MemoryStand, QuotaOut  # noqa: E402
from night_script import NightScript  # noqa: E402
from recorded import CHAINS, ROWS, ChainId, chain_of, planned  # noqa: E402
from scripted_model import Answer, Step  # noqa: E402
from stand import TURN_TIMEOUT_S, Failure, Signals, Stopped  # noqa: E402
from story import BRANCHES, FIRST_QUESTION, QUESTIONS, VARIANTS, Case, Kept, cases_of  # noqa: E402
from turn_figures import RESULT, lines_of, sort_row  # noqa: E402
from turn_row import USAGE_FIELDS, Turn, build_row  # noqa: E402

JOURNALS = (ROWS, CHAINS)
NIGHTS = 3
STATE_OF = {"same": "day", "new": "day", "night": "night"}  # the saved state each point starts from
NOT_STATE = ("states", "logs", "run")  # in a root
WAIT_S = 0.2


class Broken(Exception):
    """A step failed, and stderr names it. `status` is what the run would end with for it alone."""

    def __init__(self, status: int = UNFINISHED):
        super().__init__(status)
        self.status = status


class RunSignals(Signals):
    """The signals of a run and of its chains. A chain gets that of the run a moment later, and `run_stopped` tells it
    at once."""

    def __init__(self):
        self.run, self.taken = os.getpid(), mmap.mmap(-1, 1)  # shared with the forked chains
        super().__init__()

    def on(self, number: int, frame) -> None:
        if os.getpid() == self.run:
            self.taken[0] = 1
        super().on(number, frame)

    def run_stopped(self) -> bool:
        return self.taken[0] == 1


def scripted(*texts: str) -> tuple[Step, ...]:
    return tuple(Step(delay_s=0, input_tokens=1200, output_tokens=40, text=text) for text in texts)


def tokens_of(requests: list[dict] | None) -> dict | None:
    """The tokens of the requests that were counted, None when none was."""
    counted = [r for r in requests or [] if r["input_tokens"] is not None]
    return {f"{name}_tokens": sum(r[f"{name}_tokens"] for r in counted) for name in USAGE_FIELDS} if counted else None


def cost_of(nights: list[dict]) -> dict:
    """The number of `nights`, the last lines of their reports, and what they took together."""
    return {"runs": len(nights), **{key: sum(night[key] for night in nights) for key in ("tokens_in", "tokens_out")},
            "usd": round(sum(night["usd"] for night in nights), 4)}


def failure_of(row: dict) -> Failure:
    return (QuotaOut if row["outcome"] == "quota_exhausted" else Failure)(row["error"])


class Chain:
    """One playing of a chain on a root of its own: its history, its states and its questions."""

    def __init__(self, args: argparse.Namespace, plan: dict, chain: ChainId, signals: RunSignals, writing):
        self.args, self.plan, self.id, self.signals, self.writing = args, plan, chain, signals, writing
        self.history = argparse.Namespace(build=args.build, qb=args.history_qb, gateway=None,
                                          turn_timeout=TURN_TIMEOUT_S)
        self.measured = argparse.Namespace(build=args.build, qb=args.qb, gateway=args.gateway,
                                           turn_timeout=TURN_TIMEOUT_S)
        self.root = Path(tempfile.mkdtemp(prefix="mp-", dir=args.work)).resolve()

    def run(self) -> int:
        """DONE when every step went well and every question has its result, else what the run would end with."""
        started = time.monotonic()
        try:
            self.tell()
            for later in VARIANTS[self.id.variant]:
                with self.stand("the owner's later message", self.measured, scripted(later.reply)) as stand:
                    row = self.read(stand, "later message", stand.ask(later.message))
                    if row["error"]:
                        raise failure_of(row)
            self.save("day")
            good = [self.ask(case, None) for case in self.cases("day")]
            self.restore("day")
            fell_asleep = time.monotonic()
            night = self.sleep()
            night_s = time.monotonic() - fell_asleep
            self.save("night")
            good += [self.ask(case, night) for case in self.cases("night")]
            if not all(good):
                return UNFINISHED
            self.write(CHAINS, {**self.id._asdict(), "wall_s": round(time.monotonic() - started, 3),
                                "night_s": round(night_s, 3)})
            return DONE
        except Broken as e:
            return e.status
        finally:
            if self.args.keep:
                print(f"kept {self.root}", file=sys.stderr)
            else:
                shutil.rmtree(self.root)

    def write(self, name: str, line: dict) -> None:
        with self.writing:
            append(self.args.out / name, line)

    def cases(self, state: str) -> list[Case]:
        return [case for case in cases_of(self.id.branch, self.id.variant) if STATE_OF[case.point] == state]

    @contextmanager
    def stand(self, what: str, args: argparse.Namespace, script: tuple[Step, ...] = (),
              kinds: Mapping[str, Answer] | None = None, first: bool = False) -> Iterator[MemoryStand]:
        """A stand that runs on the root for the length of the block. A failure is printed and becomes `Broken`."""
        stand, status = MemoryStand(self.root, args, script, self.signals, kinds or {}), DONE
        try:
            self.signals.arm()
            if first:
                stand.prepare()
            stand.launch(())
            yield stand
        except (Failure, InputError, OSError, ValueError) as e:
            self.signals.disarm()
            # The run ends with its first reason, so what a chain finds after the run's signal is none.
            ends = {} if self.signals.run_stopped() else {QuotaOut: STOPPED, InputError: UNUSABLE}
            status = ends.get(type(e), UNFINISHED)
            self.say(f"{what}: failed at: {stand.step}: {e}")
            stand.print_logs()
        finally:
            self.signals.disarm()
            try:
                stand.stop()
            except Failure as e:
                self.say(f"{what}: failed at: stop the stand: {e}")
                status = status or UNFINISHED
        if status != DONE:
            raise Broken(status)

    def say(self, text: str) -> None:
        epoch, branch, variant = self.id
        print(f"run.py: {branch} {variant}: {text} (epoch {epoch})", file=sys.stderr, flush=True)

    def tell(self) -> None:
        """Plays the owner's first question and what the branch has after it."""
        branch = BRANCHES[self.id.branch]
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

    def sleep(self) -> dict:
        """Runs the night; what it took. A live model may need more than one, the scripted one gets one."""
        kept = [part.fact for part in BRANCHES[self.id.branch].after if isinstance(part, Kept)]
        script = NightScript(kept, {FIRST_QUESTION: None} | {r.message: r.fact for r in VARIANTS[self.id.variant]})
        with self.stand("the night", self.measured, kinds=script.kinds) as stand:
            nights = stand.nights(NIGHTS if self.args.gateway else 1)
            if stand.model and (problems := stand.model.problems() + script.problems()):
                raise Failure("; ".join(problems))
        return cost_of(nights)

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

    def read(self, stand: MemoryStand, name: str, turn: Turn) -> dict:
        """The row of `turn`, the last one of `stand`, which the measured model answered; an InputError when the plan
        has another build or model."""
        stand.step = "read the turn"
        trace, broken = stand.read(turn)
        turn.error = "; ".join([*([turn.error] if turn.error else []), *broken]) or None
        row = build_row(stand.version, name, turn, trace, broken=bool(broken))
        check_row(row, self.plan["build"], self.plan["version"], self.plan["models"])
        return row

    def ask(self, case: Case, night: dict | None) -> bool:
        """Whether the question of `case` got its result. A live model is asked up to TRIES times, and `Broken` ends the
        chain when none gave one; the scripted model is asked once."""
        tries = TRIES if self.args.gateway else 1
        for left in reversed(range(tries)):
            if self.signals.got:
                raise Broken
            if self.try_(case, night, left > 0):
                return True
            if left:
                self.pause()
        if self.args.gateway:
            raise Broken
        return False

    def try_(self, case: Case, night: dict | None, again: bool) -> bool:
        """Asks the question of `case` once on a copy of its state; whether that gave a result. A row without one is
        written only when the question is not asked `again` and no signal cut the turn short."""
        self.restore(STATE_OF[case.point])
        row, good = None, False
        try:
            with self.stand(f"{case.point} {case.question}", self.measured, scripted(case.scripted_answer)) as stand:
                memory = stand.facts()
                turn = self.read(stand, case.question,
                                 stand.ask(QUESTIONS[case.question], new=case.point != "same"))
                requests = turn["requests"]
                row = {"epoch": self.id.epoch, **case._asdict(),
                       **{key: turn[key] for key in ("version", "outcome", "end", "answer", "error", "wall_s")},
                       "model": requests[-1]["model"] if requests else None,
                       "tools": None if turn["tools"] is None else [tool["name"] for tool in turn["tools"]],
                       "tokens": tokens_of(requests), "night": night, "memory": memory}
                # What a live model makes of a turn is its result, a timeout too; the script has an answer for each.
                if sort_row(turn) != RESULT or self.args.qb and turn["error"]:
                    raise failure_of(turn)
            good = True
        except Broken as e:
            if e.status != UNFINISHED or self.signals.run_stopped():
                raise
        again = again and not good and not self.signals.got
        if row and (good or not again and not self.signals.got):
            self.write(ROWS, row)
        how = f"{row['end']} in {row['wall_s']} s, {len(row['memory'])} facts" if row else "no row"
        then = f", tried again in {PAUSE_S:.0f} s" if again else ""
        print(f"{' '.join(case)} epoch {self.id.epoch}: {how}{then}", flush=True)
        return good

    def pause(self) -> None:
        try:
            self.signals.arm()
            time.sleep(PAUSE_S)
        except Stopped as e:
            raise Broken from e
        finally:
            self.signals.disarm()


def run_chain(*chain) -> None:
    sys.exit(Chain(*chain).run())


def plan_of(args: argparse.Namespace) -> dict:
    """What run.json holds."""
    return {"version": version_of(args.build), "build": str(args.build),
            "branches": list(BRANCHES) if args.branch == "all" else [args.branch],
            "variants": list(VARIANTS) if args.variant == "all" else [args.variant], "epochs": args.epochs,
            "answers_from": "gateway" if args.gateway else "script", "models": models_of(args)}


def settings(plan: dict) -> dict:
    """What two runs of one plan have in common, by the name a message gives it."""
    return {**{key: plan[key] for key in ("version", "build", "branches", "variants", "epochs", "answers_from")},
            **{f"model of route {route}": model for route, model in plan["models"].items()}}


def finished_in(out: Path) -> set[ChainId]:
    """The chains with a result. The rows the others left are dropped."""
    finished: set[ChainId] = set()
    rows: list[tuple[ChainId, dict]] = []

    lines_of(out / CHAINS, lambda line: finished.add(chain_of(line)))
    lines_of(out / ROWS, lambda line: rows.append((chain_of(line), line)))
    kept = [line for chain, line in rows if chain in finished]
    if len(kept) < len(rows):
        part = out / f"{ROWS}.part"
        part.write_text("".join(json.dumps(line) + "\n" for line in kept), "ascii")
        part.replace(out / ROWS)
    return finished


def run(args: argparse.Namespace) -> int:
    check_places(args)
    plan = plan_of(args)
    args.out.mkdir(parents=True, exist_ok=True)
    with sole_use(args.out):
        plan = open_run(args.out, plan, settings, JOURNALS)
        finished = finished_in(args.out)
        play(args, plan, [chain for chain in planned(plan) if chain not in finished])
    return DONE


def play(args: argparse.Namespace, plan: dict, waiting: list[ChainId]) -> None:
    """Plays the chains `waiting` in their order, at most --jobs at once. An InputError or a `Stop` when one is left
    without a result. The first reason to end the run lets the running chains play on and is the one it ends with; a
    signal stops them."""
    # A chain inherits the handling of signals, so that none is lost before it has its own.
    fork, signals = multiprocessing.get_context("fork"), RunSignals()
    writing, running, end, told = fork.Lock(), [], None, False
    lost = in_a_row = 0
    while running or waiting and not (signals.got or end):
        while waiting and len(running) < args.jobs and not (signals.got or end):
            running.append(fork.Process(target=run_chain, args=(args, plan, waiting.pop(0), signals, writing)))
            running[-1].start()
        if signals.got and not told:
            told = True
            for chain in running:
                chain.terminate()
        multiprocessing.connection.wait([chain.sentinel for chain in running], WAIT_S)
        for chain in [chain for chain in running if not chain.is_alive()]:
            running.remove(chain)
            lost, in_a_row = (lost, 0) if chain.exitcode == DONE else (lost + 1, in_a_row + 1)
            if chain.exitcode == UNUSABLE:
                end = end or InputError("the build or a model is not the one of the plan")
            elif chain.exitcode == STOPPED:
                end = end or Stop("the quota is out")
            elif args.gateway and in_a_row == LOST_IN_A_ROW and not signals.got:  # a signal loses the chains it stops
                end = end or Stop(f"{LOST_IN_A_ROW} chains in a row gave no result")
    if end:
        raise end
    if signals.got and (lost or waiting):
        raise Stop(f"stopped by {signals.got}", UNFINISHED)
    if lost:
        raise Stop(f"{lost} chains have no result", UNFINISHED)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="run.py", description=__doc__, allow_abbrev=False,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    path = lambda text: Path(text).resolve()  # noqa: E731
    parser.add_argument("--build", type=path, required=True, metavar="DIR", help="an unpacked release tarball")
    model = parser.add_mutually_exclusive_group(required=True)
    model.add_argument("--qb", type=path, metavar="FILE", help="the qb binary, for a scripted model")
    model.add_argument("--gateway", type=path, metavar="SOCK", help="a running qb gateway with the model to measure")
    parser.add_argument("--model", type=route_model, action="append", default=[], metavar="ROUTE=ID",
                        help="the model expected behind a route of --gateway, once per route")
    parser.add_argument("--out", type=path, required=True, metavar="DIR", help="the directory of the run")
    parser.add_argument("--epochs", type=positive, default=1, metavar="N",
                        help="how often each chain is played (default: %(default)s)")
    parser.add_argument("--branch", choices=(*BRANCHES, "all"), default="all", metavar="ID", help="a branch, or all")
    parser.add_argument("--variant", choices=(*VARIANTS, "all"), default="all", metavar="ID", help="a variant, or all")
    parser.add_argument("--jobs", type=positive, default=len(os.sched_getaffinity(0)), metavar="N",
                        help="how many chains run at once (default: the cores of this process, %(default)s)")
    parser.add_argument("--work", type=path, metavar="DIR", help="where the roots are made, a short path")
    parser.add_argument("--keep", action="store_true", help="keep the roots")
    args = parser.parse_args(argv)
    if args.qb and args.model:
        parser.error("--model goes with --gateway: the stand pins the models of --qb")
    if not (qb := args.qb or shutil.which("qb")):
        parser.error("the history is played on a qb of the stand's own: put the qb binary on PATH")
    args.history_qb = path(qb)
    try:
        return run(args)
    except InputError as e:
        print(f"run.py: {e}", file=sys.stderr)
        return UNUSABLE
    except Stop as e:
        print(f"run.py: {e}. The same command goes on from here: "
              f"python3 -I memory-provenance/run.py {shlex.join(argv)}", file=sys.stderr)
        return e.status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
