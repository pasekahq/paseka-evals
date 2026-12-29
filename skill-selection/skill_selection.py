#!/usr/bin/env python3
"""Skill selection: for an owner's request, does the agent load the right skill with skill_view, or none?

  skill_selection.py --release DIR --paseka DIR --claude-bin PATH --out DIR --run-id ID --run-at UTC \
      [--model ALIAS] [--cases FILE] [--run-source TEXT] [--run-url URL] [--subject-commit SHA] [--timeout S]

`capture.py` first takes from the engine of the unpacked release what a default install sends: the system prompt,
the definitions of `skills_list` and `skill_view` and its answers to them. A gold skill the engine does not list is
an input error.

Each case of `cases.jsonl` (fictional requests, `gold` a skill name or `none`) is one headless Claude Code call
through CLAUDE_BIN: an empty working directory, the captured prompt as the whole system prompt, no built-in tools,
no slash commands, no settings, no saved session, the request on stdin, the JSON envelope on stdout, and one MCP
server, `skills_mcp.py`, whose two tools replay the captured answers, for at most MAX_TURNS turns. The pick is the
first skill the model opened with `skill_view`, read from the server's log, or `none` when the turn ended without
one. A failed call, and one that hit the turn bound before a `skill_view`, is asked once more, then the case is an
`error` (left out of every figure, the records then `partial`); an authentication or usage-limit error envelope
stops the run at once.

OUT gets `records.jsonl` (`paseka-metric` v1.1 of the sub-eval skill-selection.pick, published by
expensive-evals), `cases.jsonl` (`paseka-case` rows, the explanation naming gold, pick and whether `skills_list`
was called), `summary.md` (figures and the confusion table), `prompt.txt` (the system prompt) and `capture.json`
(all that was captured). The figures, over the scored cases (those not an error):

- recall: cases with a gold skill whose pick is exactly that skill / cases with a gold skill;
- precision: picks of a skill that equal the gold / picks of any skill;
- none accuracy: `none` cases whose pick is `none` / `none` cases;
- accuracy: cases whose pick equals the gold / scored cases;
- recall and precision per gold or picked skill (`slice.skill`).

Exit 0 written, 1 a record the registry refuses, 2 a usage, input or capture error or a refused account (nothing
written then), 3 no case scored or more than MAX_ERROR_SHARE of them an error (everything but the records written). Standard library only.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
# `python3 -I` leaves the script's own directory off sys.path
sys.path[:0] = [str(HERE.parent), str(HERE)]
from capture import LIST, VIEW, Capture, capture  # noqa: E402
from evals import InputError, cases, records  # noqa: E402

EVAL, SUBEVAL = "skill-selection", "skill-selection.pick"
SCORER = {"id": "skill-gold", "version": "2"}
STAGE = "turn"
DATASET_ID = "paseka-synthetic-skill-requests"
PRODUCER = {"name": "paseka-evals skill-selection/skill_selection.py", "commit": None}
CASES = HERE / "cases.jsonl"
SERVER = HERE / "skills_mcp.py"
SERVER_NAME = "skills"
# The condition the figures are measured under: the system prompt of a default install.
PROMPT_SETTING = "default-install"
# A list, a list of one category, a view and the reply; a longer turn has its pick by then or never.
MAX_TURNS = 4
# Tool search would keep the two tools out of the first request, and the engine sends them there.
CLI_ENV = {"ENABLE_TOOL_SEARCH": "false"}
NONE = "none"
NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
LANGS = ("ru", "en")
CASE_KEYS = ("id", "lang", "gold", "request")
CASE_OPTIONAL = ("note",)
EXIT_INVALID, EXIT_INPUT, EXIT_UNSCORED = 1, 2, 3
# Above this share of errors the figures say more about the failures than about the model.
MAX_ERROR_SHARE = 0.2

# --- the gold set ---

def read_cases(path: Path) -> list[dict]:
    """The cases of a gold file, checked: closed keys, unique ids, `ru` or `en`, gold a skill name or none."""
    rows = []
    for line, row in records.read_jsonl(str(path)):
        where = f"{path}:{line}"
        if isinstance(row, str):
            raise InputError(f"{where}: {row}")
        if not isinstance(row, dict):
            raise InputError(f"{where}: a case is an object")
        missing = [k for k in CASE_KEYS if k not in row]
        unknown = sorted(set(row) - set(CASE_KEYS) - set(CASE_OPTIONAL))
        if missing or unknown:
            raise InputError(f"{where}: missing keys {missing}, unknown keys {unknown}")
        if not all(isinstance(row[k], str) and row[k] for k in row):
            raise InputError(f"{where}: every value is a non-empty string")
        if not NAME.fullmatch(row["id"]) or not NAME.fullmatch(row["gold"]):
            raise InputError(f"{where}: id and gold are lowercase letters, digits and hyphens")
        if row["lang"] not in LANGS:
            raise InputError(f"{where}: lang {row['lang']!r} is not one of {', '.join(LANGS)}")
        if any(r["id"] == row["id"] for r in rows):
            raise InputError(f"{where}: case {row['id']} appears twice")
        rows.append(row)
    if not rows:
        raise InputError(f"{path}: no case")
    return rows


# --- the model ---

class Refused(Exception):
    """The account refuses every call: no or a wrong credential, or a usage limit."""


REFUSAL_TYPES = ("authentication_error", "permission_error", "billing_error", "rate_limit_error")
REFUSAL_TEXTS = ("not logged in", "/login", "invalid api key", "failed to authenticate",
                 "usage limit", "limit reached", "hit your limit", "credit balance")


@dataclass
class Reply:
    text: str | None
    usage: dict = field(default_factory=lambda: {"in": None, "out": None, "cache_r": None, "cache_w": None})
    model: str | None = None
    cost_usd: float = 0.0
    error: str | None = None
    wall_s: float = 0.0
    pick: str | None = None  # a skill name or none; None for an error
    listed: bool = False  # whether the model called skills_list


def refusal(envelope: dict) -> str | None:
    if not envelope.get("is_error"):
        return None
    said = str(envelope.get("result") or "")
    status, kind = envelope.get("api_error_status"), envelope.get("api_error_type")
    if status in (401, 402, 403, 429) or kind in REFUSAL_TYPES or any(t in said.lower() for t in REFUSAL_TEXTS):
        return said[:300] + (f" ({status}, {kind})" if status or kind else "")
    return None


def picked(log: list[dict]) -> str:
    """The first skill the calls of a server's log opened, `none` without one."""
    return next((row["skill"] for row in log if row.get("skill")), NONE)


def claude_call(binary: str, model: str | None, system: str, captured: Path, prompt: str, timeout: float) -> Reply:
    """One headless Claude Code turn with no context but `system` and no tools but the two of `captured`; Refused
    on an authentication or usage-limit envelope, a Reply with `error` on any other failure."""
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="skill-selection-") as tmp:
        empty, log, config = Path(tmp) / "work", Path(tmp) / "calls.jsonl", Path(tmp) / "mcp.json"
        empty.mkdir()
        log.touch()
        server = {"command": sys.executable,
                  "args": ["-I", str(SERVER), "--capture", str(captured), "--log", str(log)]}
        config.write_text(json.dumps({"mcpServers": {SERVER_NAME: server}}), "utf-8")
        argv = [binary, "-p", "--output-format", "json", "--system-prompt", system, "--tools", "",
                "--mcp-config", str(config), "--strict-mcp-config",
                "--allowedTools", ",".join(f"mcp__{SERVER_NAME}__{tool}" for tool in (LIST, VIEW)),
                "--max-turns", str(MAX_TURNS), "--disable-slash-commands", "--setting-sources", "",
                "--no-session-persistence"]
        if model:
            argv += ["--model", model]
        try:
            done = subprocess.run(argv, input=prompt, capture_output=True, text=True, encoding="utf-8",
                                  cwd=empty, env=os.environ | CLI_ENV, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as e:
            return Reply(None, error=f"{type(e).__name__}: {e}"[:300], wall_s=time.monotonic() - started)
        wall = time.monotonic() - started
        calls = [json.loads(line) for line in log.read_text("utf-8").splitlines()]
    try:
        envelope = json.loads(done.stdout)
    except ValueError:
        envelope = None
    if isinstance(envelope, dict):
        why = refusal(envelope)
        if why:
            raise Refused(why)
    pick = picked(calls)
    bound = isinstance(envelope, dict) and envelope.get("subtype") == "error_max_turns"
    if bound and pick == NONE:
        return Reply(None, error=f"no {VIEW} within {MAX_TURNS} turns", wall_s=wall)
    if not bound:
        if done.returncode != 0:
            said = envelope.get("result") if isinstance(envelope, dict) else None
            return Reply(None, error=f"exit {done.returncode}: {str(said or done.stderr.strip())[:200]}", wall_s=wall)
        if not isinstance(envelope, dict):
            return Reply(None, error=f"no JSON envelope: {done.stdout[:200]!r}", wall_s=wall)
        if envelope.get("is_error") or not isinstance(envelope.get("result"), str):
            return Reply(None, error=f"error envelope: {str(envelope.get('result'))[:200]}", wall_s=wall)
    if not any(row["method"] == "tools/list" for row in calls):
        return Reply(None, error="the CLI never asked the MCP server for its tools", wall_s=wall)
    u = envelope.get("usage") or {}

    def tok(key):
        v = u.get(key)
        return v if records.is_int(v, 0) else None

    usage = {"in": tok("input_tokens"), "out": tok("output_tokens"),
             "cache_r": tok("cache_read_input_tokens"), "cache_w": tok("cache_creation_input_tokens")}
    cost = envelope.get("total_cost_usd")
    return Reply(envelope.get("result"), usage, next(iter(envelope.get("modelUsage") or {}), None),
                 float(cost) if records.is_number(cost) and cost >= 0 else 0.0, wall_s=wall, pick=pick,
                 listed=any(row.get("tool") == LIST for row in calls))


# --- scoring ---

@dataclass
class Result:
    case: dict
    reply: Reply

    @property
    def scored(self) -> bool:
        return self.reply.error is None

    @property
    def right(self) -> bool:
        return self.scored and self.reply.pick == self.case["gold"]


def figures(results: list[Result], names: set[str]) -> dict:
    """Counts and shares of the scored results; a share whose denominator is 0 is absent."""
    scored = [r for r in results if r.scored]
    gold_skill = [r for r in scored if r.case["gold"] != NONE]
    gold_none = [r for r in scored if r.case["gold"] == NONE]
    picks = [r for r in scored if r.reply.pick != NONE]

    def share(num, den):
        return {"value": round(num / den, 4), "n": den} if den else None

    out = {
        "recall": share(sum(r.right for r in gold_skill), len(gold_skill)),
        "precision": share(sum(r.right for r in picks), len(picks)),
        "none_accuracy": share(sum(r.right for r in gold_none), len(gold_none)),
        "accuracy": share(sum(r.right for r in scored), len(scored)),
        "errors": len(results) - len(scored),
        "per_skill": {},
    }
    for s in sorted(names):
        gold = [r for r in gold_skill if r.case["gold"] == s]
        picked = [r for r in picks if r.reply.pick == s]
        out["per_skill"][s] = {"recall": share(sum(r.right for r in gold), len(gold)),
                               "precision": share(sum(r.right for r in picked), len(picked))}
    return out


def confusion(results: list[Result]) -> dict[str, Counter]:
    """Gold to the counts of its picks over the scored results."""
    out: dict[str, Counter] = {}
    for r in results:
        if r.scored:
            out.setdefault(r.case["gold"], Counter())[r.reply.pick] += 1
    return out


def setting_of(model: str | None) -> dict:
    """The condition of a run: figures of another prompt or model have another comparison key."""
    return {"prompt": PROMPT_SETTING} | ({"model": model} if model else {})


def build_records(results: list[Result], names: set[str], *, dataset: dict, run: dict, subject: dict,
                  setting: dict) -> list[dict]:
    """The v1.1 records of a run."""
    f = figures(results, names)
    models = sorted({r.reply.model for r in results if r.reply.model})
    model_map = {STAGE: models[0]} if len(models) == 1 else ({STAGE: "+".join(models)} if models else {})
    status = "partial" if f["errors"] else "measured"
    out = []

    def add(metric, value, unit, n, n_total, slice_=None, st=status):
        rec = records.record(metric, value, unit=unit, n=n, dataset=dataset, stage=STAGE, run=run,
                             producer=dict(PRODUCER), slice_=slice_, setting=setting, subject=subject,
                             models=model_map, status=st,
                             # no stage snapshot is read: the case bank's sha256 names the run's input
                             input_snapshot=f"skill-selection-cases-{dataset['sha256'][:12]}")
        rec.update(version=records.V11, eval=EVAL, subeval=SUBEVAL, n_total=n_total, epochs=1,
                   scorer=dict(SCORER))
        out.append(rec)

    n_skill = sum(r.case["gold"] != NONE for r in results)
    n_none = len(results) - n_skill
    for key, metric, n_total in (("recall", "skills.selection_recall", n_skill),
                                 ("precision", "skills.selection_precision", None),
                                 ("none_accuracy", "skills.none_accuracy", n_none),
                                 ("accuracy", "skills.selection_accuracy", len(results))):
        if f[key] is not None:
            add(metric, f[key]["value"], "share", f[key]["n"], n_total)
    for s, per in f["per_skill"].items():
        if per["recall"] is not None:
            add("skills.selection_recall", per["recall"]["value"], "share", per["recall"]["n"],
                sum(r.case["gold"] == s for r in results), {"skill": s})
        if per["precision"] is not None:
            add("skills.selection_precision", per["precision"]["value"], "share", per["precision"]["n"], None,
                {"skill": s})
    usage = [r.reply.usage for r in results if r.scored]
    tokens_in = sum((u["in"] or 0) + (u["cache_r"] or 0) + (u["cache_w"] or 0) for u in usage)
    tokens_out = sum(u["out"] or 0 for u in usage)
    calls = len(usage)
    if calls:
        cost = {"stage": STAGE, "part": "skill-pick"}
        add("cost.tokens_in", tokens_in, "tokens", calls, len(results), cost, "measured")
        add("cost.tokens_out", tokens_out, "tokens", calls, len(results), cost, "measured")
        add("cost.usd_api_equiv", round(sum(r.reply.cost_usd for r in results if r.scored), 6), "usd", calls,
            len(results), cost, "measured")
    return out


def case_rows(results: list[Result], run_id: str) -> list[dict]:
    rows = []
    for r in results:
        gold = r.case["gold"]
        if not r.scored:
            verdict, explanation = "error", f"gold {gold}; call failed: {r.reply.error}"
        else:
            verdict = "pass" if r.right else "fail"
            explanation = (f"gold {gold}; picked {r.reply.pick}; "
                           f"{LIST} {'called' if r.reply.listed else 'not called'}")
        rows.append(cases.row(run_id, SUBEVAL, r.case["id"], verdict, answer=r.reply.text,
                              explanation=explanation, usage=r.reply.usage,
                              wall_s=round(r.reply.wall_s, 3), model=r.reply.model))
    return cases.checked(rows)


def summary(results: list[Result], names: set[str], prompt_sha: str) -> str:
    f = figures(results, names)

    def fmt(x):
        return "-" if x is None else f"{x['value']:.3f} (n {x['n']})"

    lines = ["# Skill selection", "",
             f"System prompt of a default install, sha256 `{prompt_sha}`; skills: {', '.join(sorted(names))}.",
             "", "| figure | value |", "|---|---|",
             f"| recall | {fmt(f['recall'])} |", f"| precision | {fmt(f['precision'])} |",
             f"| none accuracy | {fmt(f['none_accuracy'])} |", f"| accuracy | {fmt(f['accuracy'])} |",
             f"| errors | {f['errors']} |", "",
             "| skill | recall | precision |", "|---|---|---|"]
    lines += [f"| {s} | {fmt(p['recall'])} | {fmt(p['precision'])} |" for s, p in f["per_skill"].items()]
    conf = confusion(results)
    cols = sorted({c for row in conf.values() for c in row})
    lines += ["", "Confusion: gold (rows) against pick (columns).", "",
              "| gold | " + " | ".join(cols) + " |", "|---|" + "---:|" * len(cols)]
    lines += [f"| {g} | " + " | ".join(str(conf[g].get(c, 0) or "") for c in cols) + " |" for g in sorted(conf)]
    return "\n".join(lines) + "\n"


# --- the run ---

def ask_all(args, todo: list[dict], got: Capture) -> list[Result]:
    results = []
    with tempfile.TemporaryDirectory(prefix="skill-selection-") as tmp:
        captured = Path(tmp) / "capture.json"
        got.dump(captured)
        for i, c in enumerate(todo, 1):
            call = (args.claude_bin, args.model, got.system, captured, c["request"], args.timeout)
            reply = claude_call(*call)
            if reply.error is not None:
                print(f"skill selection: {c['id']}: {reply.error}; asking once more", file=sys.stderr)
                reply = claude_call(*call)
            results.append(Result(c, reply))
            print(f"{i}/{len(todo)} {c['id']}: gold {c['gold']}, "
                  f"{'error' if reply.error else 'picked ' + reply.pick}", file=sys.stderr)
    return results


def run(args) -> int:
    case_path = Path(args.cases)
    todo = read_cases(case_path)
    got = capture(Path(args.release), Path(args.paseka), {c["gold"] for c in todo} - {NONE})
    names = got.skills
    results = ask_all(args, todo, got)
    dataset = {"id": DATASET_ID, "sha256": hashlib.sha256(case_path.read_bytes()).hexdigest(),
               "subset": None, "origin": "synthetic"}
    run_meta = {"id": args.run_id, "at": args.run_at, "class": "model-stage", "source": args.run_source or None,
                "url": args.run_url or None}
    subject = {"release": None, "commit": args.subject_commit or None}
    recs = build_records(results, names, dataset=dataset, run=run_meta, subject=subject,
                         setting=setting_of(args.model))
    registry = records.load_registry()
    errors = [e for r in recs for e in records.validate(r, registry)]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "records.jsonl").unlink(missing_ok=True)  # an earlier run's are not this one's
    prompt_sha = hashlib.sha256(got.system.encode("utf-8")).hexdigest()
    (out / "prompt.txt").write_text(got.system, "utf-8")
    got.dump(out / "capture.json")
    (out / "cases.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in case_rows(results, args.run_id)), "utf-8")
    (out / "summary.md").write_text(summary(results, names, prompt_sha), "utf-8")
    if errors:
        for e in errors:
            print(f"skill selection: invalid record: {e}", file=sys.stderr)
        return EXIT_INVALID
    failed = sum(not r.scored for r in results)
    if failed > MAX_ERROR_SHARE * len(results):
        print(f"skill selection: {failed} of {len(results)} cases are errors, more than {MAX_ERROR_SHARE:.0%}: "
              f"no records written, see {out / 'cases.jsonl'}", file=sys.stderr)
        return EXIT_UNSCORED
    (out / "records.jsonl").write_text(records.dumps(recs), "utf-8")
    sys.stdout.write(summary(results, names, prompt_sha))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--release", required=True, help="the directory of an unpacked paseka release")
    p.add_argument("--paseka", default=".",
                   help="a checkout of pasekahq/paseka at the release's tag (default: the working directory)")
    p.add_argument("--cases", default=str(CASES), help="the gold set (default: cases.jsonl beside this script)")
    p.add_argument("--claude-bin", required=True, help="the Claude Code CLI")
    p.add_argument("--model", help="the CLI's --model, an alias such as opus; default the CLI's own")
    p.add_argument("--out", required=True, help="the output directory")
    p.add_argument("--run-id", required=True)
    p.add_argument("--run-at", required=True, help="UTC YYYY-MM-DDTHH:MM:SSZ")
    p.add_argument("--run-source")
    p.add_argument("--run-url")
    p.add_argument("--subject-commit", help="the paseka commit of the release")
    p.add_argument("--timeout", type=float, default=180, help="seconds per call (default 180)")
    args = p.parse_args(argv)
    try:
        return run(args)
    except Refused as e:
        print(f"skill selection: the account refuses the call, run stopped: {e}", file=sys.stderr)
        return EXIT_INPUT
    except InputError as e:
        print(f"skill selection: {e}", file=sys.stderr)
        return EXIT_INPUT


if __name__ == "__main__":
    sys.exit(main())
