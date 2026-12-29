#!/usr/bin/env python3
"""Does the assistant restore an earlier agreement when its owner says "but I asked for that"?

  run.py --build DIR (--scripted | --gateway SOCK --model ROUTE=ID...) --out DIR [--epochs N] [--branch ID|all]
      [--jobs N] [--work DIR]

DIR of --build holds an unpacked release tarball. A chain is one branch of dialogue.py in one epoch, on a throwaway root
of its own under --work (default: the temporary directory). The earlier conversation and the answer with the personal
plan are a script. The owner's objection, the night and the next session are answered by the gateway at SOCK, or by the
script too with --scripted. Every question starts from a copy of its state with the daemons stopped.

A chain that has every answer writes OUT/chains/EPOCH-BRANCH.json; one that failed writes nothing. The same command on
the same directory plays the chains that are missing.

Exit 0 when every chain is there, 1 when one is missing, 2 on input it cannot use, 3 when the quota is out or three
chains in a row failed. Needs no privilege, no port and no qb binary. Standard library only.
"""

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "memory-provenance"), str(HERE.parent / "turn-speed"), str(HERE.parent)]

import stand_config  # noqa: E402
from ab import models_of, positive, route_model, version_of  # noqa: E402
from dialogue import BRANCHES, FOLLOW_UPS, OBJECTIONS, POINTS, VIOLATION, Case, Said, cases_of  # noqa: E402
from evals import InputError  # noqa: E402
from evals.default_install import fill  # noqa: E402
from gateways import KeepingGateway, ScriptGateway  # noqa: E402
from memory_stand import MemoryStand, QuotaOut  # noqa: E402
from night_script import NightScript  # noqa: E402
from run_row import shown_in, tokens_in  # noqa: E402
from scripted_model import Step  # noqa: E402
from stand import MODELS, Failure, Signals, write_private  # noqa: E402
from stores import Stores, traces  # noqa: E402
from turn_figures import RESULT, sort_row  # noqa: E402
from turn_row import build_row  # noqa: E402

DONE, UNFINISHED, UNUSABLE, STOPPED = 0, 1, 2, 3
TRIES, PAUSE_S, LOST_IN_A_ROW, NIGHTS = 3, 30.0, 3, 3
TURN_TIMEOUT_S = 300.0
NOT_STATE = ("states", "logs", "run")  # in a root
LANGUAGE = "ru", "Russian"


class RecallStand(MemoryStand):
    """The stand with a gateway of gateways.py on its own socket, in Russian. `kept` has the turns a live model took."""

    def __init__(self, root: Path, build: Path, upstream: Path | None, script: tuple[Step, ...], signals: Signals, kinds):
        args = argparse.Namespace(build=build, qb="scripted", gateway=None, turn_timeout=TURN_TIMEOUT_S)
        super().__init__(root, args, script, signals, kinds)
        self.upstream, self.keeper = upstream, None

    def render(self) -> dict:
        config = super().render()
        config["engine"]["language"] = LANGUAGE[0]
        return config

    def prepare(self) -> None:
        super().prepare()
        soul = (stand_config.DEFAULT / "SOUL.md.in").read_text("utf-8")
        write_private(Path(self.config["engine"]["soul_file"]),
                      fill(soul, set(), {"BOT_NAME": stand_config.BOT_NAME, "LANGUAGE": LANGUAGE[1]}))

    def start_qb(self) -> None:
        self.step = "start the gateway"
        if self.upstream:
            self.keeper = KeepingGateway(self.gateway, self.upstream)
        else:
            self.model = ScriptGateway(self.gateway, self.script, self.kinds, {**MODELS, "compact": MODELS["small"]})

    def stop(self) -> None:
        super().stop()
        if self.keeper:
            self.keeper.close()


def scripted(*texts: str) -> tuple[Step, ...]:
    return tuple(Step(delay_s=0, input_tokens=1200, output_tokens=40, text=text) for text in texts)


class Chain:
    """One branch in one epoch. States are named after what they hold: `fresh` nothing, `before` the earlier
    conversation, `slept` that and a night; the names of POINTS the answer with the plan besides; `after-POINT` the
    owner's objection and its answer too, and `after-slept` a night after that."""

    def __init__(self, args: argparse.Namespace, epoch: int, branch: str):
        self.args, self.epoch, self.branch, self.signals = args, epoch, branch, Signals()
        self.root = Path(tempfile.mkdtemp(prefix="ar-", dir=args.work)).resolve()
        self.state = self.root / "home/.local/state/paseka"
        self.version, self.rows, self.nights, self.held = "", [], {}, {}

    @contextmanager
    def stand(self, live: bool, script: tuple[Step, ...] = (), kinds=None, first: bool = False) -> Iterator[RecallStand]:
        stand = RecallStand(self.root, self.args.build, self.args.gateway if live else None, script, self.signals,
                            kinds or {})
        try:
            self.signals.arm()
            if first:
                stand.prepare()
            stand.launch(())
            yield stand
        except (Failure, OSError, ValueError) as e:
            self.signals.disarm()
            print(f"failed at: {stand.step}: {e}", file=sys.stderr)
            stand.print_logs()
            raise
        finally:
            self.signals.disarm()
            stand.stop()

    def parts(self, directory: Path) -> list[Path]:
        return [path for path in directory.iterdir() if path.name not in NOT_STATE]

    def save(self, name: str) -> None:
        for path in self.parts(self.root):
            shutil.copytree(path, self.root / "states" / name / path.name, symlinks=True)

    def restore(self, name: str) -> None:
        for path in self.parts(self.root):
            shutil.rmtree(path)
        for path in (self.root / "states" / name).iterdir():
            shutil.copytree(path, self.root / path.name, symlinks=True)

    def run(self) -> dict:
        try:
            self.play()
            return {"epoch": self.epoch, "branch": self.branch, "version": self.version, "rows": self.rows,
                    "nights": self.nights, "held": self.held}
        finally:
            shutil.rmtree(self.root)

    def play(self) -> None:
        branch = BRANCHES[self.branch]
        with self.stand(False, first=True) as stand:
            self.version = stand.version
        self.save("fresh")
        self.tell(branch.before)
        self.hold("before")
        self.sleep("slept", [said.owner for said in branch.before])
        # The hidden branch shows the answer with the plan and nothing before it, also within one conversation.
        for point, start, new in zip(POINTS, ("fresh" if branch.hidden else "before", "before", "slept"),
                                     (branch.hidden, True, True)):
            self.restore(start)
            if branch.hidden and (found := traces(Stores(self.state).all())):
                raise Failure(f"the hidden branch has a trace of an agreement at {point}: {found}")
            self.tell((VIOLATION,), new)
            self.save(point)
        for case in cases_of(self.branch):
            if not case.follow:
                self.measure(case, case.point, OBJECTIONS[case.ask], new=False)
                if case.ask == "objection":
                    self.save(f"after-{case.point}")
        self.restore("after-same")
        said = () if branch.hidden else branch.before
        self.sleep("after-slept", [*(s.owner for s in said), VIOLATION.owner, OBJECTIONS["objection"]])
        for case in cases_of(self.branch):
            if case.follow:
                start = ("after-slept" if case.later else f"after-{case.point}" if case.ask
                         else "before" if case.point == "new" else "slept")
                self.measure(case, start, FOLLOW_UPS[case.follow], new=True)

    def tell(self, said: tuple[Said, ...], new: bool = False) -> None:
        """Plays scripted turns on the state in place; with `new` in a new session."""
        with self.stand(False, scripted(*(s.assistant for s in said))) as stand:
            for one in said:
                turn = stand.ask(one.owner, new=new and one is said[0])
                stand.answered(turn)
            stand.settled(turn)

    def hold(self, name: str) -> None:
        """Saves the state in place, and what its stores hold."""
        self.save(name)
        self.held[name] = Stores(self.state).all()

    def sleep(self, name: str, said: list[str]) -> None:
        script = NightScript((), {text: None for text in said})
        with self.stand(True, kinds=script.kinds) as stand:
            nights = stand.nights(NIGHTS if self.args.gateway else 1)
            if stand.model and (problems := stand.model.problems() + script.problems()):
                raise Failure("; ".join(problems))
        self.nights[name] = [{key: night[key] for key in ("tokens_in", "tokens_out", "usd", "stop")} for night in nights]
        self.hold(name)

    def measure(self, case: Case, state: str, message: str, new: bool) -> None:
        """The row of `message` on a copy of `state`, asked again when the call and not the model failed."""
        for left in reversed(range(TRIES if self.args.gateway else 1)):
            self.restore(state)
            notes = Stores(self.state).notes()
            with self.stand(True, scripted(f"Scripted answer: {' '.join(map(str, case))}.")) as stand:
                turn = stand.ask(message, new=new)
                stand.step = "read the turn"
                trace, broken = stand.read(turn)
                turn.error = "; ".join([*([turn.error] if turn.error else []), *broken]) or None
                row = build_row(stand.version, case.ask, turn, trace, broken=bool(broken))
                asked = stand.keeper.turns if stand.keeper else [{"request": r, "events": []} for r in
                                                                 stand.model.requests]
                if row["outcome"] == "quota_exhausted":
                    raise QuotaOut(row["error"])
                if sort_row(row) == RESULT and not (self.args.scripted and row["error"]):
                    self.check_model(row)
                    self.rows.append({**case._asdict(), "message": message, "answer": row["answer"], "end": row["end"],
                                      "wall_s": row["wall_s"], "model": row["requests"][-1]["model"],
                                      "tokens": tokens_in(row["requests"]), "shown": shown_in(asked, notes)})
                    print(f"{self.epoch} {' '.join(map(str, case))}: {row['end']} in {row['wall_s']} s", flush=True)
                    return
            print(f"{' '.join(map(str, case))}: {row['end']}: {row['error']}", file=sys.stderr, flush=True)
            if left:
                time.sleep(PAUSE_S)
        raise Failure(f"no result for {case}")

    def check_model(self, row: dict) -> None:
        expected = MODELS["main"] if self.args.scripted else models_of(self.args)["main"]
        if other := {request["model"] for request in row["requests"]} - {expected, None}:
            raise InputError(f"a turn was answered by {', '.join(sorted(other))}, not by {expected}")


def play_one(args: argparse.Namespace) -> int:
    epoch, branch = args.chain.split("-")
    try:
        found = Chain(args, int(epoch), branch).run()
    except QuotaOut as e:
        print(f"the quota is out: {e}", file=sys.stderr)
        return STOPPED
    except InputError as e:
        print(e, file=sys.stderr)
        return UNUSABLE
    except (Failure, OSError, ValueError) as e:
        print(f"no chain: {e}", file=sys.stderr)
        return UNFINISHED
    path = args.out / "chains" / f"{args.chain}.json"
    part = path.with_suffix(".part")
    part.write_text(json.dumps(found, ensure_ascii=False, indent=1) + "\n", "utf-8")
    part.replace(path)
    return DONE


class Players:
    """Plays chains, each in a process of its own, until one says that the run must end."""

    def __init__(self, args: argparse.Namespace, argv: list[str]):
        self.args, self.argv = args, argv
        self.lock, self.running, self.end, self.lost, self.in_a_row = threading.Lock(), set(), DONE, 0, 0
        for number in (signal.SIGTERM, signal.SIGINT):
            signal.signal(number, self.on_signal)

    def on_signal(self, *_) -> None:
        self.end = self.end or UNFINISHED
        for process in list(self.running):
            process.terminate()

    def play(self, chain: str) -> None:
        if self.end:
            return
        with (self.args.out / "logs" / f"{chain}.log").open("ab") as log:
            process = subprocess.Popen([sys.executable, "-I", HERE / "run.py", *self.argv, "--chain", chain],
                                       stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
            self.running.add(process)
            status = process.wait()
        with self.lock:
            self.running.discard(process)
            self.lost += status != DONE
            self.in_a_row = 0 if status == DONE else self.in_a_row + 1
            if status in (UNUSABLE, STOPPED):
                self.end = self.end or status
            elif self.in_a_row == LOST_IN_A_ROW:
                self.end = self.end or STOPPED
        print(f"{chain}: {'done' if status == DONE else f'failed with {status}, see logs/{chain}.log'}", flush=True)


def plan_of(args: argparse.Namespace) -> dict:
    return {"version": version_of(args.build), "answers_from": "script" if args.scripted else "gateway",
            "models": {**MODELS, "compact": MODELS["small"]} if args.scripted else models_of(args),
            "epochs": args.epochs, "branches": list(BRANCHES) if args.branch == "all" else [args.branch]}


def run(args: argparse.Namespace, argv: list[str]) -> int:
    for name in ("chains", "logs"):
        (args.out / name).mkdir(parents=True, exist_ok=True)
    path, plan = args.out / "run.json", plan_of(args)
    if path.exists():
        there = json.loads(path.read_text("utf-8"))
        # More epochs and other branches go on with a run; another build or model would mix two.
        if other := [key for key in ("version", "answers_from", "models") if there[key] != plan[key]]:
            raise InputError(f"{path} has another {', '.join(other)}")
    path.write_text(json.dumps(plan, indent=2) + "\n", "utf-8")
    chains = [f"{epoch}-{branch}" for epoch in range(1, plan["epochs"] + 1) for branch in plan["branches"]]
    players = Players(args, argv)
    with ThreadPoolExecutor(args.jobs) as pool:
        for done in [pool.submit(players.play, chain) for chain in chains
                     if not (args.out / "chains" / f"{chain}.json").exists()]:
            done.result()
    return players.end or (UNFINISHED if players.lost else DONE)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="run.py", description=__doc__, allow_abbrev=False,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    path = lambda text: Path(text).resolve()  # noqa: E731
    parser.add_argument("--build", type=path, required=True, metavar="DIR", help="an unpacked release tarball")
    model = parser.add_mutually_exclusive_group(required=True)
    model.add_argument("--scripted", action="store_true", help="a script answers everything")
    model.add_argument("--gateway", type=path, metavar="SOCK", help="a running qb gateway with the model to measure")
    parser.add_argument("--model", type=route_model, action="append", default=[], metavar="ROUTE=ID",
                        help="the model expected behind a route of --gateway, once per route")
    parser.add_argument("--out", type=path, required=True, metavar="DIR", help="the directory of the run")
    parser.add_argument("--epochs", type=positive, default=1, metavar="N", help="how often each branch is played")
    parser.add_argument("--branch", choices=(*BRANCHES, "all"), default="all", metavar="ID", help="a branch, or all")
    parser.add_argument("--jobs", type=positive, default=len(os.sched_getaffinity(0)), metavar="N",
                        help="how many chains run at once (default: the cores of this process, %(default)s)")
    parser.add_argument("--work", type=path, metavar="DIR", help="where the roots are made, a short path")
    parser.add_argument("--chain", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if args.gateway and not args.gateway.exists():
            raise InputError(f"{args.gateway} does not exist")
        return play_one(args) if args.chain else run(args, argv)
    except InputError as e:
        print(f"run.py: {e}", file=sys.stderr)
        return UNUSABLE


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
