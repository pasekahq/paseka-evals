"""The row of one turn: how it ended and where its time went, from the engine's trace (paseka ADR-0092)."""

import json
from dataclasses import dataclass
from pathlib import Path

TRACE_VERSION = 1
# What `build_row` reads of a line, by its kind.
FIELDS = {"request": ("start", "end", "route", "usage", "stop", "error"), "tool": ("name", "start", "end", "is_error")}
USAGE_FIELDS = ("input", "cache_read", "cache_write", "output")
GAVE_UP = ("max_steps", "halted", "context_exhausted")


@dataclass
class Turn:
    """What the caller of a turn saw. Times are Unix seconds, the clock of the trace. `cut` is `timeout` or `stand` when
    the engine did not report the end itself."""
    submitted_at: float
    ended_at: float
    outcome: str
    answer: str | None = None
    error: str | None = None
    cut: str | None = None


def read_trace(path: Path) -> list[dict]:
    """The lines of the trace at `path`; a ValueError names a line `build_row` could not read."""
    lines = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    for number, line in enumerate(lines, 1):
        where = f"{path.name}: line {number}"
        if not isinstance(line, dict) or "kind" not in line:
            raise ValueError(f"{where} has no 'kind'")
        if line.get("v") != TRACE_VERSION:
            raise ValueError(f"{where} is of version {line.get('v')}, this reader knows {TRACE_VERSION}")
        fields = FIELDS.get(line["kind"], ())
        missing = [name for name in fields if name not in line]
        if "usage" in fields and line.get("usage"):
            missing += [f"usage.{name}" for name in USAGE_FIELDS if name not in line["usage"]]
        if "route" in fields and line.get("route") is not None and not (
                isinstance(line["route"], dict) and isinstance(line["route"].get("model"), str)):
            missing.append("route.model")
        if missing:
            raise ValueError(f"{where}, of kind {line['kind']}, has no {', '.join(missing)}")
    return lines


def covered(intervals: list[tuple[float, float]]) -> float:
    """The length of the union of `intervals`."""
    total, reached = 0.0, float("-inf")
    for start, end in sorted(intervals):
        total += max(0.0, end - max(start, reached))
        reached = max(reached, end)
    return total


def end_of(turn: Turn, trace: list[dict] | None, broken: bool) -> str:
    """The field `end` of a row. `broken`: the stand failed the turn, whatever the engine reported of it."""
    requests = [line for line in trace or [] if line["kind"] == "request"]
    if broken:
        return "stand"
    if turn.cut:
        return turn.cut
    if turn.outcome == "completed":
        return "no_answer" if turn.answer is None else "answer"
    if turn.outcome in GAVE_UP:
        return "gave_up"
    if turn.outcome == "quota_exhausted" or turn.outcome == "failed" and requests and requests[-1]["error"]:
        return "failed_call"
    return "stand"


def build_row(version: str, case: str, turn: Turn, trace: list[dict] | None, broken: bool = False) -> dict:
    """The fields of row.json (README.md) before the checks. Its times are seconds since the submit. `trace` is None
    when it could not be read, `broken` as for `end_of`."""
    wall = turn.ended_at - turn.submitted_at

    def since(at: float) -> float:
        return round(at - turn.submitted_at, 3)

    def spans(lines: list[dict]) -> list[tuple[float, float]]:
        inside = [min(max(at - turn.submitted_at, 0.0), wall) for line in lines for at in (line["start"], line["end"])]
        return list(zip(inside[::2], inside[1::2]))

    row = {
        "version": version, "case": case, "outcome": turn.outcome, "end": end_of(turn, trace, broken),
        "answer": turn.answer, "error": turn.error, "submitted_at": round(turn.submitted_at, 3),
        "wall_s": round(wall, 3), "requests": None, "tools": None, "covered_s": None}
    if trace is None:
        return row
    requests = [line for line in trace if line["kind"] == "request"]
    tools = [line for line in trace if line["kind"] == "tool"]
    rows = []
    for r in requests:
        usage = r["usage"]  # null when the request failed before the model counted
        # The gateway's route, null before the first content. Its login has a name the owner gave: it stays out.
        route = r["route"]
        rows.append({"start_s": since(r["start"]), "end_s": since(r["end"]), "model": route and route["model"],
                     "input_tokens": usage and usage["input"], "cache_read_tokens": usage and usage["cache_read"],
                     "cache_write_tokens": usage and usage["cache_write"], "output_tokens": usage and usage["output"],
                     "stop": r["stop"], "error": r["error"]})
    return row | {
        "requests": rows,
        "tools": [{"name": t["name"], "start_s": since(t["start"]), "end_s": since(t["end"]), "error": t["is_error"]}
                  for t in tools],
        "covered_s": {"requests": round(covered(spans(requests)), 3), "tools": round(covered(spans(tools)), 3),
                      "neither": round(wall - covered(spans(requests + tools)), 3)},
    }
