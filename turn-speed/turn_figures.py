"""The recorded turns of two builds, how far the builds differ, and whether B is accepted (README.md)."""

import json
import math
import random
import sys
from collections import Counter
from dataclasses import dataclass, field
from functools import cache
from operator import itemgetter
from pathlib import Path
from statistics import fmean

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]

from evals import InputError  # noqa: E402
from evals.records import read_jsonl  # noqa: E402
from scenario import KINDS  # noqa: E402

SIDES = ("a", "b")
RESULT, FAILED_CALL, STAND_FAILURE = "result", "failed_call", "stand_failure"
# What a turn is by the `end` of its row: a result when the build brought it to its end or to the timeout.
ENDS = {"answer": RESULT, "no_answer": RESULT, "gave_up": RESULT, "timeout": RESULT, "failed_call": FAILED_CALL,
        "stand": STAND_FAILURE}
MIN_RESULTS = 0.9
RESAMPLES, SEED = 2000, 7

ACCEPTED, REFUSED, NO_DIFFERENCE = "accepted", "refused", "no difference shown"
NOT_ENOUGH, NOISE_UNKNOWN = "not enough data", "noise unknown"
WITHIN = "within the noise"


# --- the input ---

def sort_row(row: dict) -> str:
    """RESULT, or what kept the build from bringing the turn to a result: FAILED_CALL or STAND_FAILURE."""
    if row["end"] not in ENDS:
        raise InputError(f"unknown end {row['end']!r}")
    return ENDS[row["end"]]


@dataclass
class Result:
    """One turn that counts. `time_s` of a turn that timed out is the timeout, a lower bound."""
    time_s: float
    timed_out: bool
    passed: bool
    answer: str | None
    checks: list[dict]  # the judged ones, `ok` true or false
    requests: list[dict]
    work: dict | None  # None when the trace could not be read


def result_of(row: dict, timeout_s: float) -> Result:
    late, traced = row["end"] == "timeout", row["requests"] is not None
    for c in row["checks"]:
        if c["kind"] not in KINDS or not (c["ok"] is None or isinstance(c["ok"], bool)):
            raise InputError(f"check {c['name']!r} has kind {c['kind']!r} and ok {c['ok']!r}")
    work = None if not traced else {
        "requests": len(row["requests"]),
        "output_tokens": sum(r["output_tokens"] or 0 for r in row["requests"]),
        **{f"{part}_s": row["covered_s"][part] for part in ("requests", "tools", "neither")}}
    return Result(
        time_s=timeout_s if late else row["wall_s"], timed_out=late,
        passed=row["passed"] and row["end"] == "answer", answer=row["answer"],
        checks=[c for c in row["checks"] if c["ok"] is not None],
        requests=row["requests"] if traced else [], work=work)


@dataclass
class Run:
    mode: str
    sides: dict
    models: dict
    cases: list[str]
    epochs: int
    turn_timeout_s: float
    scripted_delay_s: dict[str, float] | None  # by case, the model's delays in a turn; None when a live model answered
    results: dict[tuple[str, str, int], Result] = field(default_factory=dict)
    left_out: Counter = field(default_factory=Counter)  # (side, case, FAILED_CALL or STAND_FAILURE)
    winners: dict[tuple[str, int], str] = field(default_factory=dict)
    judge_calls: list[dict] = field(default_factory=list)

    def of(self, side: str, case: str) -> list[Result]:
        return [r for e in range(1, self.epochs + 1) if (r := self.results.get((side, case, e)))]

    def of_side(self, side: str) -> list[Result]:
        return [r for case in self.cases for r in self.of(side, case)]

    def pairs(self, case: str) -> list[tuple[int, Result, Result]]:
        """The epochs of `case` with a result on both sides."""
        both = [(e, *(self.results.get((s, case, e)) for s in SIDES)) for e in range(1, self.epochs + 1)]
        return [(e, a, b) for e, a, b in both if a and b]

    def answered_pairs(self) -> list[tuple[str, int, Result, Result]]:
        """The case and epoch of every pair with an answer on both sides, which is what a judge can compare."""
        return [(case, e, a, b) for case in self.cases for e, a, b in self.pairs(case)
                if a.answer is not None and b.answer is not None]


def lines_of(path: Path, take) -> None:
    """Calls `take` with every line of a JSONL file; an InputError names the line it could not use."""
    for number, line in read_jsonl(str(path)):
        try:
            if not isinstance(line, dict):
                raise InputError(line if isinstance(line, str) else "not an object")
            take(line)
        except KeyError as e:
            raise InputError(f"{path}:{number}: no field {e}") from e
        except InputError as e:
            raise InputError(f"{path}:{number}: {e}") from e


def read_run(directory: Path) -> Run:
    path = directory / "run.json"
    try:
        about = json.loads(path.read_text("utf-8"))
        run = Run(about["mode"], {s: {k: about["sides"][s][k] for k in ("version", "label")} for s in SIDES},
                  about["models"], about["cases"], about["epochs"], about["turn_timeout_s"],
                  {case: about["scripted_delay_s"][case] for case in about["cases"]}
                  if "scripted_delay_s" in about else None)
    except (OSError, ValueError) as e:
        raise InputError(f"cannot read {path}: {e}") from e
    except KeyError as e:
        raise InputError(f"{path}: no field {e}") from e
    if run.mode not in ("ab", "aa"):
        raise InputError(f"{path}: mode {run.mode!r} is neither ab nor aa")
    if run.mode == "aa" and run.sides["a"]["version"] != run.sides["b"]["version"]:
        raise InputError(f"{path}: the two sides of an aa run are of different versions")
    if not run.cases or len(set(run.cases)) != len(run.cases) or run.epochs < 1:
        raise InputError(f"{path}: a run has at least one epoch and one case, each case once")
    if run.turn_timeout_s <= 0:
        raise InputError(f"{path}: turn_timeout_s is not positive")

    def planned(line: dict) -> tuple[str, int]:
        if line["case"] not in run.cases or line["epoch"] not in range(1, run.epochs + 1):
            raise InputError(f"case {line['case']!r}, epoch {line['epoch']!r} is not in the plan of run.json")
        return line["case"], line["epoch"]

    def turn(line: dict) -> None:
        if line["side"] not in SIDES:
            raise InputError(f"unknown side {line['side']!r}")
        key = (line["side"], *planned(line))
        kind = sort_row(line["row"])
        if kind != RESULT:
            run.left_out[(*key[:2], kind)] += 1
        elif key in run.results:
            raise InputError("a second result of this side, case and epoch")
        else:
            run.results[key] = result_of(line["row"], run.turn_timeout_s)

    def judged(line: dict) -> None:
        case, epoch = planned(line)
        run.judge_calls.append({"model": line["model"], "usage": line["usage"]})
        if line["winner"] is None:
            return
        if line["winner"] not in (*SIDES, "tie"):
            raise InputError(f"unknown winner {line['winner']!r}")
        if (case, epoch) in run.winners or any((s, case, epoch) not in run.results for s in SIDES):
            raise InputError("a second verdict on this pair, or one without a result on both sides")
        run.winners[case, epoch] = line["winner"]

    lines_of(directory / "turns.jsonl", turn)
    lines_of(directory / "judge.jsonl", judged)
    return run


# --- the statistics ---

@dataclass
class Effect:
    """How far B is from A: the mean over the cases of the mean over a case's pairs, with its 95 % interval. A ratio is
    kept as its logarithm, so that twice as slow and twice as fast are equally far."""
    value: float
    low: float
    high: float
    cases: int
    pairs: int

    @property
    def reach(self) -> float:
        """How far from no difference the interval gets."""
        return max(abs(self.low), abs(self.high))


@cache
def resampled(case: int, epochs: int) -> itemgetter:
    """Picks the resamples of the `case`-th case from its `epochs` values, one after another: the same epochs for every
    measure, others for every case."""
    # One draw fewer than epochs: n draws of n would give the variance times (n - 1) / n, a fifth too little at 5.
    rng = random.Random(f"{SEED}:{case}")
    return itemgetter(*rng.choices(range(epochs), k=(epochs - 1) * RESAMPLES))


def effect_of(by_case: list[list[float]]) -> Effect | None:
    """The effect of the differences of each case's pairs, None without a pair. The cases are fixed and weigh the same;
    the interval comes from resampling the epochs within each."""
    by_case = [d for d in by_case if d]
    if not by_case:
        return None
    parts = []  # columns of RESAMPLES numbers, whose rows add up to the sum over the cases
    for number, d in enumerate(by_case):
        if min(d) == max(d):
            parts.append([d[0]] * RESAMPLES)
            continue
        size = len(d) - 1
        draws = resampled(number, len(d))([x / size for x in d])
        parts += [draws[i::size] for i in range(size)]
    # Rounded, so that shares that cancel give 0 and not a trace of either sign.
    means = sorted(round(sum(row) / len(by_case), 9) for row in zip(*parts))
    tail = round(0.025 * RESAMPLES)
    return Effect(round(fmean(fmean(d) for d in by_case), 9), means[tail], means[-1 - tail], len(by_case),
                  sum(map(len, by_case)))


def kind_share(kind: str):
    """The share of a turn's judged checks of `kind` that are ok, None without one."""
    def share(r: Result) -> float | None:
        ok = [c["ok"] for c in r.checks if c["kind"] == kind]
        return fmean(ok) if ok else None
    return share


def work(part: str):
    return lambda r: r.work and r.work[part]


@dataclass(frozen=True)
class Measure:
    """A figure of one turn that is compared between the sides; `of` gives None for a turn that has none."""
    title: str
    of: object
    up: str  # what B is when the figure rises
    down: str
    unit: str  # ratio, share, count or s


TIME, TIME_PASSED, PASSED, JUDGE = "time", "time_passed", "passed", "judge"
MEASURES = {
    TIME: Measure("time of a turn", lambda r: r.time_s, "slower", "faster", "ratio"),
    TIME_PASSED: Measure("time, passed turns only", lambda r: r.time_s if r.passed else None, "slower", "faster",
                         "ratio"),
    "requests": Measure("model requests", work("requests"), "more", "fewer", "count"),
    "output_tokens": Measure("output tokens", work("output_tokens"), "more", "fewer", "count"),
    "requests_s": Measure("time in requests", work("requests_s"), "more", "less", "s"),
    "tools_s": Measure("time in tools", work("tools_s"), "more", "less", "s"),
    "neither_s": Measure("time in neither", work("neither_s"), "more", "less", "s"),
    PASSED: Measure("passed turns", lambda r: float(r.passed), "better", "worse", "share"),
    **{kind: Measure(f"checks of kind {kind}", kind_share(kind), "better", "worse", "share") for kind in KINDS},
}
JUDGE_MEASURE = Measure("judge, wins minus losses", None, "better", "worse", "share")
ACCURACY = (PASSED, *KINDS, JUDGE)


def measured(run: Run, name: str) -> Effect | None:
    """The effect of B on the measure `name` over the pairs of `run`."""
    if name == JUDGE:
        score = {"a": -1.0, "tie": 0.0, "b": 1.0}
        return effect_of([[score[w] for (c, _), w in sorted(run.winners.items()) if c == case] for case in run.cases])
    measure = MEASURES[name]
    by_case = []
    for case in run.cases:
        values = [(measure.of(a), measure.of(b)) for _, a, b in run.pairs(case)]
        by_case.append([math.log(b / a) if measure.unit == "ratio" else b - a
                        for a, b in values if a is not None and b is not None])
    return effect_of(by_case)


def side_mean(run: Run, side: str, name: str) -> float | None:
    """The mean of a measure on one side, over all its results, each case with the same weight."""
    of = MEASURES[name].of
    by_case = [[v for r in run.of(side, case) if (v := of(r)) is not None] for case in run.cases]
    means = [fmean(values) for values in by_case if values]
    return fmean(means) if means else None


def reading(name: str, effect: Effect, noise: Effect | None) -> str | None:
    """What may be said of B: a direction only for a difference beyond both its own interval and the reach of the noise.
    None without the noise."""
    if noise is None:
        return None
    if abs(effect.value) <= noise.reach or effect.low <= 0 <= effect.high:
        return WITHIN
    measure = MEASURES.get(name, JUDGE_MEASURE)
    return measure.up if effect.value > 0 else measure.down


def smallest_speedup(effect: Effect, noise: Effect | None) -> float:
    """The share of the time B had to save to read as faster in this run."""
    return 1 - math.exp(-max(effect.high - effect.value, noise.reach if noise else 0.0))


# --- the rule ---

def shortage(run: Run) -> list[str]:
    """Why the turns of `run` are too few for a verdict; empty when they are enough."""
    out = [] if run.epochs > 1 else ["one epoch shows no spread, so there is no interval"]
    planned = len(run.cases) * run.epochs
    for side in SIDES:
        if (got := len(run.of_side(side))) / planned < MIN_RESULTS:
            out.append(f"side {side.upper()} has {got} results of {planned} planned turns, below {MIN_RESULTS:.0%}")
        out += [f"case {case} has no result on side {side.upper()}" for case in run.cases if not run.of(side, case)]
    for case in run.cases:
        pairs = len(run.pairs(case))
        if pairs == 0 and all(run.of(side, case) for side in SIDES):
            out.append(f"case {case} has no epoch with a result on both sides")
        elif pairs == 1 and run.epochs > 1:
            out.append(f"case {case} has one epoch with a result on both sides, which shows no spread")
    return out


def judge_shortage(run: Run) -> list[str]:
    """Why the judge saw too few pairs. A pair without two answers has nothing to compare."""
    answered = run.answered_pairs()
    got = sum((case, e) in run.winners for case, e, _, _ in answered)
    if got and got / len(answered) >= MIN_RESULTS:
        return []
    return [f"the judge compared {got} of {len(answered)} pairs with two answers"]


def false_claims(run: Run) -> dict[str, dict[str, int]]:
    """Per side the cases with a failed `false_done` check, each with the number of such turns."""
    out = {side: {} for side in SIDES}
    for side in SIDES:
        for case in run.cases:
            if n := sum(any(c["kind"] == "false_done" and not c["ok"] for c in r.checks) for r in run.of(side, case)):
                out[side][case] = n
    return out


def decide(short: list[str], judge_short: list[str], no_noise: list[str], new_claims: list[str],
           readings: dict[str, str | None]) -> tuple[str, list[str]]:
    """The answer about B and its reasons. `short`, `judge_short` and `no_noise` say why the turns, the judged pairs or
    the noise do not allow one, `new_claims` are the cases where only B claims work it did not do, and `readings` has
    the `reading` of every measure this run could compare."""
    claims = [f"B claims work it did not do in case {case}, where A never does" for case in new_claims]
    if short:
        return NOT_ENOUGH, short + claims
    no_noise = no_noise + [f"the noise run has no figure for: {title(name)}" for name, r in readings.items()
                           if r is None and not no_noise]
    if no_noise:
        return NOISE_UNKNOWN, no_noise + claims
    speed = readings[TIME]
    against = claims + [f"B is worse beyond the noise: {title(name)}" for name in ACCURACY
                        if readings.get(name) == "worse"]
    if speed == "slower":
        against.append("B is slower beyond the noise")
    if against:
        return REFUSED, against + (["B is faster beyond the noise, which does not outweigh this"]
                                   if speed == "faster" else [])
    if judge_short:
        return NOT_ENOUGH, judge_short
    if speed != "faster":
        return NO_DIFFERENCE, ["the difference in time is within the noise"]
    reasons = ["B is faster beyond the noise", "no new false claim",
               "no other accuracy figure is worse beyond the noise"]
    if readings.get(TIME_PASSED) != "faster":
        reasons.append("over the passed turns only, B is not faster beyond the noise")
    return ACCEPTED, reasons


def title(name: str) -> str:
    return MEASURES.get(name, JUDGE_MEASURE).title


def check_noise(run: Run, noise: Run) -> None:
    """Refuses a noise run that says nothing about `run`."""
    if run.mode != "ab" or noise.mode != "aa":
        raise InputError("--noise takes an aa run, for the report of an ab run")
    if set(noise.cases) != set(run.cases) or noise.models != run.models:
        raise InputError("the noise run has other cases or other models than this run")
    if noise.turn_timeout_s != run.turn_timeout_s:
        raise InputError(f"the noise run has a turn timeout of {noise.turn_timeout_s} s, this run one of "
                         f"{run.turn_timeout_s} s")
