#!/usr/bin/env python3
"""Corrections in the garden: does an owner's correction reach the old wrong statement? (paseka#1384)

  correction_run.py --build DIR --embedder FILE --out DIR (--scripted | --gateway SOCK) [--epochs N] [--jobs N]
                    [--case ID]... [--class NAME]...

DIR of --build is an unpacked release of Paseka, FILE its `paseka-garden-e5-small.paseka-infer`. Per case and epoch one
night of the release takes the facts out of the correction; then every arm goes on from a copy of that garden: `night`
with the release's own judges, `pack` and `search` with the prototype of correction_prototype.py for the corrections and
the release's judges for all other facts. OUT/outcomes/<case>-<epoch>.json ends a case of an epoch; the same command goes
on with those that have none. --scripted plays the way without a model: the script reads the correction, the judges of the
night find nothing, and the prototype decides by the gold of the set, on what its pack holds.

Exit 0 when every case has its outcome, 1 when some failed, 3 when the subscription is out or a paid login answered, 2
on input it cannot use. Standard library only.
"""

import argparse
import json
import shutil
import signal
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent), str(HERE.parent / "memorybench")]

import correction_pack as packs  # noqa: E402
import correction_prototype as prototype  # noqa: E402
import correction_set as cases_  # noqa: E402
from correction_model import EXTRACT, SCRIPT, WHOLE, Live, Script, Stopped, corrections_read  # noqa: E402
from correction_stand import CorrectionStand, WordsGarden  # noqa: E402
from evals import InputError  # noqa: E402
from search_rerun import garden_version  # noqa: E402
from snapshots import sha256_file  # noqa: E402

ARMS = ("night", "pack", "search")
LOW = "low_confidence"  # why the edge asks the owner about a claim instead of taking it
TOP = 8  # facts the engine's recall puts before an owner's turn (crates/engine/src/prompt/garden.rs, RECALL_K)
NEAR_CORRECTION = 10  # a later read claim meets an earlier correction among so many nearest facts
OPEN = """SELECT p.fact_id, p.conflicts_with FROM edge_proposal p JOIN reconcile_judgement j ON j.proposal = p.id
WHERE p.status = 'queued' AND p.reason = 'contradiction' AND j.judge <> ? ORDER BY p.id"""


class Runner:
    def __init__(self, args: argparse.Namespace, world: dict):
        self.args, self.world = args, world
        self.live = None if args.scripted else Live(args.gateway)
        self.work = Path(tempfile.mkdtemp(prefix="gc-", dir=args.work))

    def stand(self, tag: str, lang: str, script: Script, begin: Path | None = None) -> CorrectionStand:
        return CorrectionStand(self.work / tag, tag, self.args.build, self.args.embedder, self.world[lang]["owner"], script,
                               self.live, begin)

    # --- the gardens the arms start from ---

    def base(self, lang: str) -> Path:
        """The garden of the world alone, once per language."""
        dest = self.args.out / "base" / lang
        if dest.exists():
            return dest
        script, messages = Script(), cases_.world_messages(self.world, lang)
        script.know(messages)
        with self.stand(f"base-{lang}", lang, script) as stand:
            stand.put(messages)
            stand.night(SCRIPT)
            stand.settle()
            missing = {m.facts[0]["text"] for m in messages} - {f["text"] for f in stand.facts()}
            if missing:
                raise InputError(f"the garden of the world lacks {len(missing)} facts: {sorted(missing)[:3]}")
            stand.keep(dest)
        return dest

    def before(self, case: dict) -> Path:
        """The garden before the correction, once per case: the world and what the case set up."""
        dest = self.args.out / "before" / case["id"]
        if dest.exists():
            return dest
        script, sources = Script(), cases_.units(case["id"], "setup", case["setup"])
        script.know(sources)
        with self.stand(f"b-{case['id']}", case["lang"], script, self.base(case["lang"])) as stand:
            stand.put(sources)
            stand.night(SCRIPT)
            stand.settle()
            held = {f["text"] for f in stand.facts() if packs.current(f, time.time())}
            if missing := [f["text"] for f in cases_.gold_facts(case) if f["text"] not in held]:
                raise InputError(f"{case['id']}: the garden did not take {missing}")
            stand.keep(dest)
        return dest

    # --- one case in one epoch ---

    def play(self, case: dict, epoch: int) -> dict:
        tag, read = f"{case['id']}-{epoch}", {}
        script = Script()
        correction = cases_.units(case["id"], "fix", case["correction"])
        late = cases_.units(case["id"], "late", case["late"])
        script.know([*correction, *late])
        if self.live is None:
            script.facts.update(cases_.scripted_correction(case))
        start = self.before(case)
        fork = self.work / f"{tag}-fork"
        with self.stand(tag, case["lang"], script, start) as stand:
            stand.gateway.read = read
            before = stand.facts()
            asked = [q["id"] for q in stand.questions()]
            stand.put(correction)
            stand.night(SCRIPT if self.live is None else EXTRACT)
            stand.settle()
            extracted, turns = new_facts(stand, before), stand.gateway.turns
            taken = {f["text"] for f in extracted}
            held = [c for c in corrections_read(turns, correction) if c["fact"] not in taken]
            stand.keep(fork)
        out = {"case": case["id"], "epoch": epoch, "extracted": extracted, "extraction": turns, "held": held, "asked_before": asked,
               "before": before, "arms": {}}
        for arm in ARMS:
            with self.stand(f"{tag}-{arm}", case["lang"], script, fork) as stand:
                stand.gateway.read = read
                out["arms"][arm] = Arm(self, stand, case, arm).run(before, held, late)
        shutil.rmtree(fork)
        return out | {"at": time.time()}


def new_facts(stand, before: list[dict]) -> list[dict]:
    known = {f["id"] for f in before}
    return [f for f in stand.facts() if f["id"] not in known]


class Arm:
    """What one arm does with the garden in `stand` after the correction was read."""

    def __init__(self, runner: Runner, stand: CorrectionStand, case: dict, name: str):
        self.runner, self.stand, self.case, self.name = runner, stand, case, name
        self.cases: list[dict] = []
        self.turns: list[dict] = []
        self.own = name != "night"

    def words(self, query: str, k: int) -> list[str]:
        with WordsGarden(self.runner.args.build, self.stand.store, self.stand.stack.run / f"w{len(self.cases)}") as garden:
            return garden.nearest(query, k)

    def decide(self, trigger: dict, why: str) -> dict:
        self.stand.settle()
        case = prototype.Case(self.stand, self.words, trigger, why, self.name == "search")
        if self.runner.live is None:
            outcome = case.outcome | {"verdicts": prototype.told_verdicts(case, cases_.gold_facts(self.case))}
        else:
            outcome = case.ask(self.runner.live)
        self.turns += case.turns
        outcome["written"] = prototype.apply(self.stand, trigger, outcome["verdicts"])
        self.cases.append(outcome)
        return outcome

    def release(self, held: list[dict]) -> None:
        """Gives the garden the corrections that the night holds back, in its ledger for want of a card of that name or in
        the owner's digest for a low confidence: on the card of the one person whose name has all of theirs, else on the
        owner's. The digest's question about one is settled by that."""
        people = [e for e in self.stand.entities() if e["kind"] == "person"]
        for c in held:
            words = packs.words_of(c["entity"])
            named = [e["id"] for e in people
                     if any(all(w in packs.words_of(n) for w in words) for n in e["names"])]
            prototype.propose(self.stand, {"fact": c["fact"], "entity": named[0] if len(named) == 1 else "owner",
                                           "source_ref": c["source_ref"], "source_kind": "raw", "takes_back": True,
                                           "observed_at": c["observed_at"]})
            if any(q["reason"] == LOW for q in self.stand.questions()):
                self.stand.change([("UPDATE edge_proposal SET status = 'accepted', resolved_at = strftime('%s') WHERE "
                                    "status = 'queued' AND reason = ? AND json_extract(candidate, '$.fact') = ?",
                                    (LOW, c["fact"]))])

    def corrections(self, known: set[str]) -> None:
        for f in self.stand.facts():
            if f["id"] not in known and f["takes_back"] and packs.current(f, time.time()):
                self.decide(f, "correction")

    def contradictions(self, seen: set[tuple]) -> None:
        for row in self.stand.read(OPEN, (prototype.JUDGE,)):
            pair = (row["fact_id"], row["conflicts_with"])
            facts = {f["id"]: f for f in self.stand.facts()}
            if pair in seen or not all(packs.current(facts[i], time.time()) for i in pair):
                continue
            seen.add(pair)
            verdicts = self.decide(facts[pair[0]], "contradiction")["verdicts"]
            if verdicts and not any(verdicts.get(i, {}).get("verdict") == prototype.UNKNOWN for i in pair):
                prototype.settle_contradiction(self.stand, *pair)

    def met_again(self, known: set[str]) -> None:
        """A claim read now from a source older than a correction it lies near: that correction is weighed again."""
        facts, vectors, done = self.stand.facts(), self.stand.vectors(), set()
        now = [f for f in facts if packs.current(f, time.time())]
        for f in now:
            if f["id"] in known or f["takes_back"]:
                continue
            near = packs.by_likeness([g["id"] for g in now if g["id"] != f["id"]], f["id"], vectors)[:NEAR_CORRECTION]
            for g in now:
                if g["id"] in near and g["takes_back"] and g["observed_at"] > f["observed_at"] and g["id"] not in done:
                    done.add(g["id"])
                    self.decide(g, "met-again")

    def night(self) -> None:
        self.stand.night(SCRIPT if self.runner.live is None else WHOLE, self.own)

    def run(self, before: list[dict], held: list[dict], late: list) -> dict:
        known, seen, started = {f["id"] for f in before}, set(), time.monotonic()
        if self.own:
            self.release(held)
            self.corrections(known)
        self.night()
        if self.own:
            self.contradictions(seen)
        if late:
            known = {f["id"] for f in self.stand.facts()}
            self.stand.put(late)
            self.night()
            if self.own:
                self.stand.settle()
                self.corrections(known)
                self.met_again(known)
                self.contradictions(seen)
        self.stand.settle()
        wall = round(time.monotonic() - started, 1)
        return {"facts": self.stand.facts(), "questions": self.stand.questions(), "cases": self.cases,
                "found": {name: self.found(q) for name, q in self.case["queries"].items()},
                "turns": self.turns + self.stand.gateway.turns, "wall_s": wall,
                "judged": self.stand.read("SELECT fact, hint, relation, applied, note, judge, undone_at FROM "
                                          "reconcile_judgement ORDER BY id")}

    def found(self, query: str) -> list[dict]:
        facts = self.stand.garden("search", {"q": query, "k": TOP, "private": True, "no_miss": True})["facts"]
        return [{"id": f["fact_id"], "text": f["fact"], "disputed": bool(f.get("disputed")),
                 "agent": f.get("source_kind") == "agent"} for f in facts]


def run(args: argparse.Namespace) -> int:
    cases, world, pin = cases_.load()
    unknown = set(args.case) - {c["id"] for c in cases}
    if unknown:
        raise InputError(f"no case {', '.join(sorted(unknown))}")
    chosen = [c for c in cases if (not args.case or c["id"] in args.case)
              and (not args.classes or c["class"] in args.classes)]
    (args.out / "outcomes").mkdir(parents=True, exist_ok=True)
    plan = {**pin, "subject": garden_version(args.build)[1], "embedder": sha256_file(args.embedder),
            "garden": sha256_file(args.build / "paseka-garden"), "engine": sha256_file(args.build / "paseka-engine"),
            "prototype": prototype.VERSION, "scripted": args.scripted, "route": prototype.ROUTE}
    path = args.out / "run.json"
    if path.exists() and {**json.loads(path.read_text("utf-8")), "epochs": 0, "at": 0} != {**plan, "epochs": 0, "at": 0}:
        raise InputError(f"{args.out} holds a run of another set, build or prototype")
    at = json.loads(path.read_text("utf-8"))["at"] if path.exists() else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    path.write_text(json.dumps({**plan, "epochs": args.epochs, "at": at}, indent=1) + "\n", "utf-8")
    runner, lock, failed = Runner(args, world), threading.Lock(), []
    todo = [(c, e) for e in range(1, args.epochs + 1) for c in chosen
            if not (args.out / "outcomes" / f"{c['id']}-{e}.json").exists()]
    for lang in {c["lang"] for c, _ in todo}:
        runner.base(lang)

    def one(job: tuple[dict, int]) -> None:
        case, epoch = job
        name, started = f"{case['id']}-{epoch}", time.monotonic()
        if runner.live and runner.live.stopped:
            return
        try:
            outcome = runner.play(case, epoch)
        except Stopped:
            return
        except Exception as e:  # noqa: BLE001  one case that failed does not end the others; the next start plays it
            with lock:
                failed.append(name)
                print(f"{name}: {type(e).__name__}: {str(e)[:1500]}", file=sys.stderr, flush=True)
            return
        dest = args.out / "outcomes" / f"{name}.json"
        part = dest.with_suffix(".part")
        part.write_text(json.dumps(outcome, ensure_ascii=False, indent=1) + "\n", "utf-8")
        part.rename(dest)
        with lock:
            print(f"{name}: {time.monotonic() - started:.0f} s", flush=True)

    def end(number: int, _frame) -> None:
        if runner.live is None:
            raise SystemExit(128 + number)
        runner.live.stopped = f"signal {number}"  # the cases in hand end at their next turn and take their stands down

    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, end)

    # every case's own garden first, so that no two epochs make it at once
    try:
        with ThreadPoolExecutor(args.jobs) as pool:
            list(pool.map(runner.before, {c["id"]: c for c, _ in todo}.values()))
            list(pool.map(one, todo))
    finally:
        shutil.rmtree(runner.work, ignore_errors=True)
    if runner.live and runner.live.stopped:
        print(f"stopped: {runner.live.stopped}", file=sys.stderr)
        return 3
    return 1 if failed else 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="correction_run.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    path = lambda text: Path(text).resolve()  # noqa: E731
    parser.add_argument("--build", type=path, required=True, metavar="DIR")
    parser.add_argument("--embedder", type=path, required=True, metavar="FILE")
    parser.add_argument("--out", type=path, required=True, metavar="DIR")
    who = parser.add_mutually_exclusive_group(required=True)
    who.add_argument("--scripted", action="store_true")
    who.add_argument("--gateway", type=path, metavar="SOCK")
    parser.add_argument("--epochs", type=int, default=1)
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--class", action="append", default=[], dest="classes", choices=cases_.CLASSES)
    parser.add_argument("--work", type=path, metavar="DIR", help="where the throwaway stands go (default: a temporary "
                        "directory)")
    try:
        return run(parser.parse_args(argv))
    except InputError as e:
        print(f"correction_run.py: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
