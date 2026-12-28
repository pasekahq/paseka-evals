#!/usr/bin/env python3
"""Is build B faster than build A and not less accurate? The report of recorded turns.

  report.py DIR [--noise DIR] --out DIR

DIR holds run.json, turns.jsonl and judge.jsonl of one run (README.md); --noise is such a run with one build on both
sides. Writes report.md and report.json to OUT. Exit 0 whatever the verdict is, 2 on input it cannot use. Standard
library only.
"""

import argparse
import json
import math
import sys
from pathlib import Path
from statistics import fmean, median

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]

from evals import InputError  # noqa: E402
from token_prices import SOURCE, TOKENS, cost  # noqa: E402
from turn_figures import (  # noqa: E402
    ACCURACY, FAILED_CALL, JUDGE, JUDGE_MEASURE, MEASURES, SIDES, STAND_FAILURE, TIME, TIME_PASSED,
    Effect, Result, Run, check_noise, decide, false_claims, judge_shortage, measured, read_run, reading,
    shortage, side_mean, smallest_speedup)

TARGET_S = 40
WORK = ("requests", "output_tokens", "requests_s", "tools_s", "neither_s")


# --- the figures ---

def at_rank(results: list[Result], share: float) -> dict | None:
    """The time of the turn at the nearest rank of `share`; at the timeout it is a lower bound."""
    if not results:
        return None
    r = sorted(results, key=lambda r: r.time_s)[math.ceil(share * len(results)) - 1]
    return {"s": round(r.time_s, 1), "lower_bound": r.timed_out}


def speed_of(results: list[Result]) -> dict:
    return {"turns": len(results), "timeouts": sum(r.timed_out for r in results),
            "under_target": round(fmean(r.time_s < TARGET_S and not r.timed_out for r in results), 4)
            if results else None,
            "median": at_rank(results, 0.5), "p90": at_rank(results, 0.9)}


def turns_of(run: Run, side: str, cases: list[str]) -> dict:
    planned = len(cases) * run.epochs
    lost = {kind: sum(run.left_out[side, case, kind] for case in cases) for kind in (FAILED_CALL, STAND_FAILURE)}
    got = sum(len(run.of(side, case)) for case in cases)
    return {"planned": planned, "results": got, "without_result": planned - got, **lost}


def scaled(effect: Effect, unit: str) -> dict:
    """An effect as the report shows it: a ratio as such, not as its logarithm."""
    back = math.exp if unit == "ratio" else float
    return {"value": round(back(effect.value), 4), "low": round(back(effect.low), 4),
            "high": round(back(effect.high), 4), "cases": effect.cases, "pairs": effect.pairs}


def compare(run: Run, noise: Run | None) -> tuple[dict, dict]:
    """Every measure both sides have, and the reading of each. `noise` is how far the measure gets between two sides
    that are the same, in an aa run its own two; of a ratio, the factor either way."""
    out, readings = {}, {}
    for name in (*MEASURES, JUDGE):
        effect = measured(run, name)
        if effect is None:
            continue
        measure = MEASURES.get(name, JUDGE_MEASURE)
        same = effect if run.mode == "aa" else measured(noise, name) if noise else None
        readings[name] = None if run.mode == "aa" else reading(name, effect, same)
        reach = same and round(math.exp(same.reach) if measure.unit == "ratio" else same.reach, 4)
        sides = {side: None if name == JUDGE else round(side_mean(run, side, name), 4) for side in SIDES}
        out[name] = {"title": measure.title, "unit": measure.unit, **sides, **scaled(effect, measure.unit),
                     "noise": reach, "reading": readings[name]}
        if name == TIME:
            out[name]["smallest_speedup"] = round(smallest_speedup(effect, same), 4)
    return out, readings


def judge_of(run: Run, cases: list[str]) -> dict:
    won = [w for (case, _), w in run.winners.items() if case in cases]
    return {"wins": won.count("b"), "losses": won.count("a"), "ties": won.count("tie")}


def case_of(run: Run, case: str) -> dict:
    out = {}
    for side in SIDES:
        results = run.of(side, case)
        failed = sorted({f"{c['name']} ({c['kind']})" for r in results for c in r.checks if not c["ok"]})
        works = [r.work for r in results if r.work]
        out[side] = {**turns_of(run, side, [case]), **speed_of(results), "passed": sum(r.passed for r in results),
                     "failed_checks": failed,
                     **{part: round(fmean(w[part] for w in works), 2) if works else None for part in WORK}}
    return {**out, "judge": judge_of(run, [case])}


def added_time(run: Run) -> dict | None:
    """Per case and side the medians over the epochs of the time of a turn without its tools and its script's delays,
    and of the time in neither; `all` has the medians over the cases. None for a run on a live model."""
    if run.scripted_delay_s is None:
        return None

    def medians(figures: list[dict]) -> dict | None:
        return {key: round(median(f[key] for f in figures), 3) for key in ("added_s", "neither_s")} if figures else None

    by_case = {}
    for case in run.cases:
        delay = run.scripted_delay_s[case]
        by_case[case] = {"scripted_delay_s": delay, **{side: medians([
            {"added_s": r.time_s - r.work["tools_s"] - delay, "neither_s": r.work["neither_s"]}
            for r in run.of(side, case) if r.work and not r.timed_out]) for side in SIDES}}
    return {"by_case": by_case,
            "all": {side: medians([c[side] for c in by_case.values() if c[side]]) for side in SIDES}}


def report_of(run: Run, noise: Run | None) -> dict:
    """Everything report.json holds."""
    short, claims = shortage(run), false_claims(run)
    new = [case for case in claims["b"] if case not in claims["a"]]
    comparisons, readings = compare(run, noise)
    verdict = None
    if run.mode == "ab":
        no_noise = shortage(noise) + judge_shortage(noise) if noise else ["no A/A run was given (--noise)"]
        answer, reasons = decide(short, judge_shortage(run), [f"the noise run: {r}" for r in no_noise] if noise
                                 else no_noise, new, readings)
        verdict = {"answer": answer, "reasons": reasons}
    return {
        "mode": run.mode, "sides": run.sides, "models": run.models, "cases": run.cases, "epochs": run.epochs,
        "noise_run": noise and {"version": noise.sides["a"]["version"], "epochs": noise.epochs},
        "verdict": verdict, "shortage": short + judge_shortage(run),
        "turns": {side: turns_of(run, side, run.cases) for side in SIDES},
        "speed": {"target_s": TARGET_S, "timeout_s": run.turn_timeout_s,
                  **{side: speed_of(run.of_side(side)) for side in SIDES}},
        "comparisons": comparisons,
        "added_time": added_time(run),
        "false_claims": {**claims, "new": new},
        "judge": {**judge_of(run, run.cases), "failed_calls": len(run.judge_calls) - len(run.winners)},
        "cost": {"prices": SOURCE,
                 **{side: cost([(q["model"], q) for r in run.of_side(side) for q in r.requests]) for side in SIDES},
                 "judge": cost([(call["model"], call["usage"]) for call in run.judge_calls])},
        "by_case": {case: case_of(run, case) for case in run.cases},
    }


# --- the page ---

def table(head: list[str], rows: list[list[str]]) -> list[str]:
    return ["| " + " | ".join(cells) + " |" for cells in (head, ["---"] * len(head), *rows)] + [""]


def seconds(at: dict | None) -> str:
    return "none" if at is None else f"{'at least ' if at['lower_bound'] else ''}{at['s']:.1f} s"


def share(value: float | None) -> str:
    return "none" if value is None else f"{value:.0%}"


def amount(value: float | None, unit: str, signed: bool = False) -> str:
    if value is None:
        return ""
    sign = "+" if signed else ""
    if unit == "share":
        return f"{100 * value:{sign}.1f}" + (" points" if signed else " %")
    return f"{value:{sign},.1f}" + (" s" if unit == "s" else "")


def difference(c: dict) -> list[str]:
    """The cells of a comparison: the difference with its interval, the noise and the reading."""
    if c["unit"] == "ratio":
        cells = [f"×{c['value']:.2f} (×{c['low']:.2f} to ×{c['high']:.2f})",
                 c["noise"] and f"×{c['noise']:.2f} either way"]
    else:
        cells = [f"{amount(c['value'], c['unit'], True)} ({amount(c['low'], c['unit'], True)} to "
                 f"{amount(c['high'], c['unit'], True)})",
                 c["noise"] is not None and amount(c["noise"], c["unit"], True).replace("+", "±")]
    return [cells[0], cells[1] or "unknown", c["reading"] or "not read"]


def added_section(added: dict) -> list[str]:
    def row(name: str, delay: str, sides: dict) -> list[str]:
        return [name, delay, *("none" if sides[side] is None else f"{sides[side][key]:.2f} s"
                               for key in ("added_s", "neither_s") for side in SIDES)]

    return ["## Time added by the engine", "",
            "The time of a turn without its tools and the delays of the scripted model: what the engine, qb and the "
            "stand's polling add. The median over the epochs; the last row is the median over the cases. A negative "
            "figure is an error of the measurement.", "",
            *table(["Case", "Delays of the script", "A adds", "B adds", "A in neither", "B in neither"],
                   [*(row(case, f"{c['scripted_delay_s']:.2f} s", c) for case, c in added["by_case"].items()),
                    row("all cases", "", added["all"])])]


def cost_table(costs: dict[str, dict]) -> list[str]:
    """The tokens and the price of every model of `costs`, by the name each has in the table."""
    return table(["Who", "Model", "Input", "Cache read", "Cache write", "Output", "API price"], [
        [name, model, *(f"{m[kind]:,}" for kind in TOKENS), "no price" if m["usd"] is None else f"${m['usd']:.2f}"]
        for name, c in costs.items() for model, m in c["by_model"].items()])


def cost_line(name: str, c: dict) -> str:
    total = f"no total price, without a price for {', '.join(c['models_without_price'])}" if c["usd"] is None \
        else f"${c['usd']:.2f}"
    return f"- {name}: {total}; {c['calls']} calls, {c['calls_without_tokens']} without token counts"


def headline(report: dict) -> list[str]:
    speed = report["comparisons"].get(TIME)
    if report["verdict"]:
        lines = [f"# Turn speed: {report['verdict']['answer']}", ""]
        lines += [f"- {reason}" for reason in report["verdict"]["reasons"]]
        if speed and speed["noise"] is None:
            lines.append("- without the noise no verdict is possible; the figures follow")
    else:
        lines = ["# Turn speed: the noise of one build", "",
                 "- both sides are the same build, so every difference below is noise and says nothing about a build"]
        lines += [f"- {reason}" for reason in report["shortage"]]
    if speed:
        basis = "" if speed["noise"] is not None else ", by its own interval alone"
        lines.append(f"- the smallest speed-up this run could have shown is {speed['smallest_speedup']:.0%}{basis}")
    return lines + [""]


def page(report: dict) -> str:
    """report.md."""
    both = {side: report["sides"][side] for side in SIDES}
    lines = headline(report)
    lines += [f"{side.upper()} is {s['label']}, version {s['version']}." for side, s in both.items()]
    lines += ["", f"{len(report['cases'])} cases, {report['epochs']} epochs. Models: "
              + ", ".join(f"{role} {model}" for role, model in report["models"].items()) + "."]
    if report["noise_run"]:
        lines.append(f"The noise comes from an A/A run of version {report['noise_run']['version']}, "
                     f"{report['noise_run']['epochs']} epochs.")

    lines += ["", "## Turns", ""]
    lines += table(["Side", "Planned", "Results", "Without a result", "Failed model calls", "Stand failures"],
                   [[side.upper(), *(str(t[k]) for k in ("planned", "results", "without_result", FAILED_CALL,
                                                         STAND_FAILURE))] for side, t in report["turns"].items()])

    lines += ["## Speed", ""]
    lines += table(["Side", f"Under {TARGET_S} s", "Median", "p90", "Timeouts"], [
        [side.upper(), share(s["under_target"]), seconds(s["median"]), seconds(s["p90"]), str(s["timeouts"])]
        for side in SIDES for s in [report["speed"][side]]])
    timed = [name for name in (TIME, TIME_PASSED) if name in report["comparisons"]]
    lines += table(["B against A", "Pairs", "Ratio (95 % interval)", "Noise", "B is"], [
        [c["title"], f"{c['pairs']} in {c['cases']} cases", *difference(c)]
        for name in timed for c in [report["comparisons"][name]]])
    if any(report["speed"][side]["timeouts"] for side in SIDES):
        lines += [f"A turn that ran into the timeout counts as {report['speed']['timeout_s']} s, a lower bound of its "
                  "time.", ""]

    def compared(names: tuple[str, ...]) -> list[str]:
        return table(["Figure", "A", "B", "B minus A (95 % interval)", "Noise", "B is"], [
            [c["title"], amount(c["a"], c["unit"]), amount(c["b"], c["unit"]), *difference(c)]
            for name in names if (c := report["comparisons"].get(name))])

    lines += ["## Where the time goes", "", "Per turn, each case with the same weight.", "", *compared(WORK)]
    if report["added_time"]:
        lines += added_section(report["added_time"])
    lines += ["## Accuracy", "", *compared(ACCURACY)]
    judge, claims = report["judge"], report["false_claims"]
    claimed = [side.upper() + " in " + (", ".join(f"{c} ({n} turns)" for c, n in claims[side].items()) or "no case")
               for side in SIDES]
    lines += [f"Judge: B wins {judge['wins']}, loses {judge['losses']}, ties {judge['ties']}; "
              f"{judge['failed_calls']} calls failed.", "",
              f"False claims of done work: {'; '.join(claimed)}. New with B: {', '.join(claims['new']) or 'none'}.", ""]

    lines += ["## Cost", "", "Of the turns that count and of every judge call.", ""]
    costs = report["cost"]
    lines += cost_table({"A": costs["a"], "B": costs["b"], "judge": costs["judge"]})
    lines += [cost_line(name, costs[who]) for who, name in (("a", "A"), ("b", "B"), ("judge", "The judge"))]
    lines += ["", f"The list prices are of {report['cost']['prices']}, a cache write at the one-hour rate.", ""]

    lines += ["## By case", ""]
    for case, c in report["by_case"].items():
        def row(name: str, show) -> list[str]:
            return [name, *(show(c[side]) for side in SIDES)]

        lines += [f"### {case}", ""]
        lines += table(["Figure", "A", "B"], [
            row("results of planned", lambda s: f"{s['results']} of {s['planned']}"),
            row("failed model calls, stand failures", lambda s: f"{s[FAILED_CALL]}, {s[STAND_FAILURE]}"),
            row("median", lambda s: seconds(s["median"])), row("p90", lambda s: seconds(s["p90"])),
            row(f"under {TARGET_S} s", lambda s: share(s["under_target"])),
            row("timeouts", lambda s: str(s["timeouts"])),
            row("passed", lambda s: str(s["passed"])),
            row("failed checks", lambda s: ", ".join(s["failed_checks"]) or "none"),
            *(row(MEASURES[part].title, lambda s, part=part: amount(s[part], MEASURES[part].unit) or "none")
              for part in WORK),
            ["preferred by the judge", str(c["judge"]["losses"]), str(c["judge"]["wins"])]])
        lines += [f"The judge saw {c['judge']['ties']} ties.", ""]
    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run", type=Path, metavar="DIR")
    parser.add_argument("--noise", type=Path, metavar="DIR")
    parser.add_argument("--out", type=Path, metavar="DIR", required=True)
    args = parser.parse_args(argv)
    try:
        run = read_run(args.run)
        noise = read_run(args.noise) if args.noise else None
        if noise:
            check_noise(run, noise)
    except InputError as e:
        print(f"report.py: {e}", file=sys.stderr)
        return 2
    report = report_of(run, noise)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", "utf-8")
    (args.out / "report.md").write_text(page(report), "utf-8")
    print(f"{args.out / 'report.md'}: {report['verdict']['answer'] if report['verdict'] else 'noise of one build'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
