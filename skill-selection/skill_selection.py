#!/usr/bin/env python3
"""Skill selection: for an owner's request, does the agent load the right skill with skill_view, or none, and does it
make the right call of a plugin's tool?

  skill_selection.py --release DIR --paseka DIR (--gateway URL | --claude-bin PATH) --out DIR --run-id ID --run-at UTC \
      [--model ALIAS] [--cases FILE] [--run-source TEXT] [--run-url URL] [--subject-commit SHA] [--timeout S]

`capture.py` first takes from the engine of the unpacked release what a default install sends: the system prompt,
the definitions of all its tools and its answers to `skills_list` and `skill_view`. A gold skill the engine does not
list is an input error.

Each case of `cases.jsonl` (fictional requests, `gold` a skill name or `none`, `image` the photo it comes with) is one
turn of at most MAX_TURNS model requests, by one of two ways:

- `--gateway URL`, the Messages front of a qb gateway with the key of ANTHROPIC_AUTH_TOKEN: the requests are the
  engine's own, its prompt, tools and message and nothing else. Before every request the gateway's ladder must say that
  the subscription serves it, or the run stops;
- `--claude-bin PATH`, where there is no gateway: one headless Claude Code call, with an empty working directory, the captured prompt as the whole system prompt, no built-in tools, no slash commands, no settings, no
  saved session and every tool of the engine behind the MCP servers of `tools_mcp.py`. The CLI adds a message of its own
  about its environment, and with it the model opens skills that it does not open on the engine, so these figures are
  too good and comparable only among themselves (`setting.client`).

Either way the two skill tools replay the captured answers, a plugin's tool runs in the plugin host of a fresh install
of the case's own, and any other tool answers that it is unavailable.

The pick is the first skill the model opened with `skill_view`, or `none`. A case with
`calls` is about a plugin: with its tools at hand the assistant calls them and rarely opens the plugin's skill, so the
case is right when the turn made one of these calls with the right data and no call of the same tool with other data
(`made`), whatever skill it opened. A failed call is asked once more, then the case is an `error` (left out of every
figure, the records then `partial`); a turn cut off at MAX_TURNS is scored by what it did; an authentication or
usage-limit error stops the run at once.

OUT gets `records.jsonl` (`paseka-metric` v1.1 of the sub-eval skill-selection.pick, published by
expensive-evals), `cases.jsonl` (`paseka-case` rows, the explanation naming gold, pick, whether `skills_list`
was called and the calls of plugins' tools), `summary.md` (figures and the confusion table), `prompt.txt` (the system
prompt), `capture.json` (all that was captured) and `calls.jsonl` (every tool call of every case). The figures, over
the scored cases (those not an error):

- recall: cases with a gold skill and no `calls` whose pick is exactly that skill / such cases;
- precision: picks of a skill that equal the gold / picks of any skill, in the cases without `calls`;
- none accuracy: `none` cases whose pick is `none` / `none` cases;
- call accuracy: cases with `calls` that are right / such cases;
- accuracy: right cases / scored cases;
- recall, precision and call accuracy per gold or picked skill (`slice.skill`).

Exit 0 written, 1 a record the registry refuses, 2 a usage, input or capture error or a refused account (nothing
written then), 3 no case scored or more than MAX_ERROR_SHARE of them an error (everything but the records written). Standard library only.
"""
import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
# `python3 -I` leaves the script's own directory off sys.path
sys.path[:0] = [str(HERE.parent), str(HERE)]
from capture import LIST, Capture, Install, capture, installed, plugins_of  # noqa: E402
from evals import InputError, cases, records  # noqa: E402
from tools_mcp import PLUGINS, BadCall, Tools, servers, split  # noqa: E402

EVAL, SUBEVAL = "skill-selection", "skill-selection.pick"
SCORER = {"id": "skill-gold", "version": "3"}
STAGE = "turn"
DATASET_ID = "paseka-synthetic-skill-requests"
PRODUCER = {"name": "paseka-evals skill-selection/skill_selection.py", "commit": None}
CASES = HERE / "cases.jsonl"
SERVER = HERE / "tools_mcp.py"
# The conditions the figures are measured under: the system prompt of a default install, and all the engine's tools.
PROMPT_SETTING, TOOLS_SETTING = "default-install", "engine"
# On the engine itself the skill was open by the fourth request and the last call of a plugin made by the fifth.
MAX_TURNS = 8
# Tool search would keep the tools out of the first request, and the engine sends them there.
# The engine names no effort, the CLI has one of its own.
CLI_ENV = {"ENABLE_TOOL_SEARCH": "false", "CLAUDE_CODE_EFFORT_LEVEL": "unset"}
LADDER_TRIES, LADDER_PAUSE_S = 6, 5
NONE = "none"
NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
LANGS = ("ru", "en")
CASE_KEYS = ("id", "lang", "gold", "request")
CASE_OPTIONAL = ("note", "image", "calls")
CALL_KEYS = {"tool", "input"}
EXIT_INVALID, EXIT_INPUT, EXIT_UNSCORED = 1, 2, 3
# Above this share of errors the figures say more about the failures than about the model.
MAX_ERROR_SHARE = 0.2

# --- the gold set ---

def read_cases(path: Path) -> list[dict]:
    """The cases of a gold file, checked: closed keys, unique ids, `ru` or `en`, gold a skill name or none, `image` a
    PNG beside the file, `calls` as `made` reads them."""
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
        if not all(isinstance(row[k], str) and row[k] for k in row if k != "calls"):
            raise InputError(f"{where}: every value is a non-empty string")
        if not NAME.fullmatch(row["id"]) or not NAME.fullmatch(row["gold"]):
            raise InputError(f"{where}: id and gold are lowercase letters, digits and hyphens")
        if row["lang"] not in LANGS:
            raise InputError(f"{where}: lang {row['lang']!r} is not one of {', '.join(LANGS)}")
        if any(r["id"] == row["id"] for r in rows):
            raise InputError(f"{where}: case {row['id']} appears twice")
        if "image" in row and not (path.parent / row["image"]).is_file():
            raise InputError(f"{where}: no file {row['image']}")
        if "calls" in row and (row["gold"] == NONE or not valid_calls(row["calls"])):
            raise InputError(f"{where}: calls is a list of {{tool, input[, answer]}} of a case with a gold skill")
        rows.append(row)
    if not rows:
        raise InputError(f"{path}: no case")
    return rows


def valid_calls(calls) -> bool:
    def valid(call) -> bool:
        if not isinstance(call, dict) or not CALL_KEYS <= set(call) <= CALL_KEYS | {"answer"}:
            return False
        if not isinstance(call["tool"], str) or not isinstance(call["input"], dict):
            return False
        wanted = [*call["input"].values(), call.get("answer", "")]
        try:
            return all(records.is_number(w) or re.compile(w) for w in wanted)
        except (TypeError, re.error):
            return False

    return isinstance(calls, list) and bool(calls) and all(map(valid, calls))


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
    cost_usd: float | None = None  # None when the way to the model names none
    error: str | None = None
    wall_s: float = 0.0
    pick: str | None = None  # a skill name or none; None for an error
    calls: list[dict] = field(default_factory=list)  # the tool calls, rows of the log of tools_mcp.py

    @property
    def listed(self) -> bool:
        return any(row["tool"] == LIST for row in self.calls)


def refusal(envelope: dict) -> str | None:
    if not envelope.get("is_error"):
        return None
    said = str(envelope.get("result") or "")
    status, kind = envelope.get("api_error_status"), envelope.get("api_error_type")
    if status in (401, 402, 403, 429) or kind in REFUSAL_TYPES or any(t in said.lower() for t in REFUSAL_TEXTS):
        return said[:300] + (f" ({status}, {kind})" if status or kind else "")
    return None


USAGE_KEYS = {"in": "input_tokens", "out": "output_tokens", "cache_r": "cache_read_input_tokens",
              "cache_w": "cache_creation_input_tokens"}


def picked(log: list[dict]) -> str:
    """The first skill the calls of a server's log opened, `none` without one."""
    return next((row["skill"] for row in log if row.get("skill")), NONE)


def message(case: dict, folder: Path, home: Path) -> dict:
    """The owner's message, a photo as the engine sends one: the text, the label of the image and the image."""
    if "image" not in case:
        return {"role": "user", "content": [{"type": "text", "text": case["request"]}]}
    data = base64.b64encode((folder / case["image"]).read_bytes()).decode()
    path = home / ".local/state/paseka/telegram/attachments/img_1.png"
    text = f"{case['request']}\n\n[Image img1: attached below; saved at {path}]"
    return {"role": "user", "content": [
        {"type": "text", "text": text},
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": data}}]}


class Gateway:
    """The Messages front of a qb gateway, for requests that only the subscription may serve."""

    def __init__(self, url: str, key: str, timeout: float):
        self.url, self.timeout = url.rstrip("/"), timeout
        self.headers = {"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"}

    def ask(self, path: str, body: dict | None = None) -> dict:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.url + path, data, self.headers)
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            return json.load(response)

    def check(self) -> None:
        """Refused unless the first candidate of the main route is the subscription, and ready."""
        for left in reversed(range(LADDER_TRIES)):
            try:
                first = self.ask("/v1/model/ladder?route=main")["steps"][0]["candidates"][0]
                break
            except OSError as e:
                if not left:
                    raise Refused(f"the gateway does not tell its ladder: {e}") from e
                time.sleep(LADDER_PAUSE_S)
        if (first["vendor"], first["tier"], first["state"]) != ("anthropic", 1, "ready"):
            raise Refused(f"the subscription does not serve the main route now: {first}")

    def messages(self, body: dict) -> dict:
        self.check()
        try:
            return self.ask("/v1/messages", body)
        except urllib.error.HTTPError as e:
            said = e.read().decode("utf-8", errors="replace")[:300]
            if e.code in (401, 402, 403, 429):
                raise Refused(f"{said} ({e.code})") from e
            raise InputError(f"the gateway answers {e.code}: {said}") from e


def gateway_call(gateway: Gateway, model: str, got: Capture, case: dict, folder: Path, install: Install) -> Reply:
    """One turn of the engine's requests, the model's tool calls answered in between."""
    started = time.monotonic()
    tools = Tools(got, install.plugins_url, install.plugins_env)
    body = {"model": model, "max_tokens": got.max_tokens,
            "system": [{"type": "text", "text": got.system, "cache_control": {"type": "ephemeral"}}],
            "tools": [{key: t[key] for key in ("name", "description", "input_schema")} for t in got.tools],
            "messages": [message(case, folder, install.home)]}
    calls, usage, answer = [], dict.fromkeys(USAGE_KEYS, 0), {}
    for _ in range(MAX_TURNS):
        try:
            answer = gateway.messages(body)
        except (OSError, InputError) as e:
            return Reply(None, error=f"{type(e).__name__}: {e}"[:300], wall_s=time.monotonic() - started)
        for key, name in USAGE_KEYS.items():
            usage[key] += answer["usage"].get(name) or 0
        results = []
        for block in answer["content"]:
            if block["type"] != "tool_use":
                continue
            try:
                row = tools.call(*split(block["name"]), block["input"])
                calls.append(row)
            except BadCall as e:
                row = {"answer": str(e), "is_error": True}
            results.append({"type": "tool_result", "tool_use_id": block["id"], "content": row["answer"] or " ",
                            "is_error": row["is_error"]})
        if not results:
            break
        body["messages"] += [{"role": "assistant", "content": answer["content"]}, {"role": "user", "content": results}]
    text = "".join(block["text"] for block in answer["content"] if block["type"] == "text")
    return Reply(text, usage, answer["model"], wall_s=time.monotonic() - started, pick=picked(calls), calls=calls)


def claude_call(binary: str, model: str | None, got: Capture, captured: Path, case: dict, folder: Path,
                install: Install, timeout: float) -> Reply:
    """One headless Claude Code turn with no context but the prompt of `got` and no tools but those of `captured`, the
    plugins' in the host of `install`; Refused on an authentication or usage-limit envelope, a Reply with `error` on
    any other failure."""
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="skill-selection-") as tmp:
        empty, log, config = Path(tmp) / "work", Path(tmp) / "calls.jsonl", Path(tmp) / "mcp.json"
        empty.mkdir()
        log.touch()
        names = servers(got)
        plugins = ["--plugins-url", install.plugins_url, "--plugins-env", str(install.plugins_env)]
        config.write_text(json.dumps({"mcpServers": {
            name: {"command": sys.executable,
                   "args": ["-I", str(SERVER), "--capture", str(captured), "--log", str(log), "--server", name,
                            *(plugins if name == PLUGINS else [])]} for name in names}}), "utf-8")
        argv = [binary, "-p", "--output-format", "stream-json", "--verbose",
                "--system-prompt", got.system, "--tools", "",
                "--mcp-config", str(config), "--strict-mcp-config",
                "--allowedTools", ",".join(f"mcp__{name}" for name in names),
                "--max-turns", str(MAX_TURNS), "--disable-slash-commands", "--setting-sources", "",
                "--no-session-persistence"]
        prompt = case["request"]
        if "image" in case:  # only this format of the input takes an image
            argv += ["--input-format", "stream-json"]
            prompt = json.dumps({"type": "user", "message": message(case, folder, install.home)}) + "\n"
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
        events = [json.loads(line) for line in done.stdout.splitlines() if line.strip()]
    except ValueError:
        events = []
    envelope = next((e for e in events if e.get("type") == "result"), None)
    if isinstance(envelope, dict):
        why = refusal(envelope)
        if why:
            raise Refused(why)
    if not (isinstance(envelope, dict) and envelope.get("subtype") == "error_max_turns"):
        if done.returncode != 0:
            said = envelope.get("result") if isinstance(envelope, dict) else None
            return Reply(None, error=f"exit {done.returncode}: {str(said or done.stderr.strip())[:200]}", wall_s=wall)
        if not isinstance(envelope, dict):
            return Reply(None, error=f"no result event: {done.stdout[:200]!r}", wall_s=wall)
        if envelope.get("is_error") or not isinstance(envelope.get("result"), str):
            return Reply(None, error=f"error envelope: {str(envelope.get('result'))[:200]}", wall_s=wall)
    # A server that connects late leaves its tools out of the first request.
    offered = next((e.get("tools") or [] for e in events if e.get("subtype") == "init"), [])
    if missing := {"mcp__{}__{}".format(*split(t["name"])) for t in got.tools} - set(offered):
        return Reply(None, error=f"the CLI began without {len(missing)} of the {len(got.tools)} tools", wall_s=wall)
    u = envelope.get("usage") or {}

    usage = {key: u.get(name) if records.is_int(u.get(name), 0) else None for key, name in USAGE_KEYS.items()}
    cost = envelope.get("total_cost_usd")
    return Reply(envelope.get("result"), usage, next(iter(envelope.get("modelUsage") or {}), None),
                 float(cost) if records.is_number(cost) and cost >= 0 else None, wall_s=wall,
                 pick=picked(calls), calls=calls)


# --- scoring ---

def fits(wanted: dict, call: dict) -> bool:
    """Whether the plugin took `call` and it is the `wanted` one: the same tool, each value of `input` the same number
    or matched by the expression (a missing one is an empty text), the tool's answer matched by `answer`."""
    def same(want, given) -> bool:
        if isinstance(want, str):
            text = given if isinstance(given, str) else "" if given is None else json.dumps(given, ensure_ascii=False)
            return re.search(want, text, re.IGNORECASE) is not None
        try:
            return float(str(given).replace(",", ".")) == want
        except ValueError:
            return False

    return (taken(call) and call["tool"] == wanted["tool"]
            and all(same(want, call["input"].get(key)) for key, want in wanted["input"].items())
            and same(wanted.get("answer", ""), call["answer"]))


def taken(call: dict) -> bool:
    return call["server"] == PLUGINS and not call["is_error"]


def made(wanted: list[dict], calls: list[dict]) -> bool:
    """Whether `calls` hold a wanted call, and none of a tool whose data matter with other data."""
    strict = {w["tool"] for w in wanted if w["input"] or "answer" in w}
    right = [any(fits(w, call) for w in wanted) for call in calls]
    return any(right) and all(ok or not taken(call) or call["tool"] not in strict
                              for ok, call in zip(right, calls, strict=True))


@dataclass
class Result:
    case: dict
    reply: Reply

    @property
    def scored(self) -> bool:
        return self.reply.error is None

    @property
    def right(self) -> bool:
        if not self.scored:
            return False
        if "calls" in self.case:
            return made(self.case["calls"], self.reply.calls)
        return self.reply.pick == self.case["gold"]


def figures(results: list[Result], names: set[str]) -> dict:
    """Counts and shares of the scored results; a share whose denominator is 0 is absent."""
    scored = [r for r in results if r.scored]
    gold_call = [r for r in scored if "calls" in r.case]
    by_pick = [r for r in scored if "calls" not in r.case]
    gold_skill = [r for r in by_pick if r.case["gold"] != NONE]
    gold_none = [r for r in by_pick if r.case["gold"] == NONE]
    picks = [r for r in by_pick if r.reply.pick != NONE]

    def share(num, den):
        return {"value": round(num / den, 4), "n": den} if den else None

    out = {
        "recall": share(sum(r.right for r in gold_skill), len(gold_skill)),
        "precision": share(sum(r.right for r in picks), len(picks)),
        "none_accuracy": share(sum(r.right for r in gold_none), len(gold_none)),
        "call_accuracy": share(sum(r.right for r in gold_call), len(gold_call)),
        "accuracy": share(sum(r.right for r in scored), len(scored)),
        "errors": len(results) - len(scored),
        "per_skill": {},
    }
    for s in sorted(names):
        gold = [r for r in gold_skill if r.case["gold"] == s]
        picked = [r for r in picks if r.reply.pick == s]
        called = [r for r in gold_call if r.case["gold"] == s]
        out["per_skill"][s] = {"recall": share(sum(r.right for r in gold), len(gold)),
                               "precision": share(sum(r.right for r in picked), len(picked)),
                               "call_accuracy": share(sum(r.right for r in called), len(called))}
    return out


def confusion(results: list[Result]) -> dict[str, Counter]:
    """Gold to the counts of its picks over the scored results without `calls`."""
    out: dict[str, Counter] = {}
    for r in results:
        if r.scored and "calls" not in r.case:
            out.setdefault(r.case["gold"], Counter())[r.reply.pick] += 1
    return out


def setting_of(model: str | None, client: str) -> dict:
    """The condition of a run: figures of another prompt, model or way to it have another comparison key."""
    return {"prompt": PROMPT_SETTING, "tools": TOOLS_SETTING, "client": client} | ({"model": model} if model else {})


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

    n_call = sum("calls" in r.case for r in results)
    n_none = sum(r.case["gold"] == NONE for r in results)
    n_skill = len(results) - n_call - n_none
    for key, metric, n_total in (("recall", "skills.selection_recall", n_skill),
                                 ("precision", "skills.selection_precision", None),
                                 ("none_accuracy", "skills.none_accuracy", n_none),
                                 ("call_accuracy", "skills.plugin_call_accuracy", n_call),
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
        if per["call_accuracy"] is not None:
            add("skills.plugin_call_accuracy", per["call_accuracy"]["value"], "share", per["call_accuracy"]["n"],
                sum(r.case["gold"] == s for r in results), {"skill": s})
    usage = [r.reply.usage for r in results if r.scored]
    tokens_in = sum((u["in"] or 0) + (u["cache_r"] or 0) + (u["cache_w"] or 0) for u in usage)
    tokens_out = sum(u["out"] or 0 for u in usage)
    calls = len(usage)
    if calls:
        cost = {"stage": STAGE, "part": "skill-pick"}
        add("cost.tokens_in", tokens_in, "tokens", calls, len(results), cost, "measured")
        add("cost.tokens_out", tokens_out, "tokens", calls, len(results), cost, "measured")
        costs = [r.reply.cost_usd for r in results if r.scored]
        if None not in costs:
            add("cost.usd_api_equiv", round(sum(costs), 6), "usd", calls, len(results), cost, "measured")
    return out


def said(calls: list[dict]) -> str:
    """The calls of plugins' tools, one after another."""
    return ", ".join(f"{c['tool']} {json.dumps(c['input'], ensure_ascii=False)}{' (refused)' if c['is_error'] else ''}"
                     for c in calls if c["server"] == PLUGINS) or "no call of a plugin"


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
            if "calls" in r.case:
                explanation += f"; {'the right call' if r.right else 'not the right call'} among {said(r.reply.calls)}"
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
             f"| none accuracy | {fmt(f['none_accuracy'])} |",
             f"| plugin call accuracy | {fmt(f['call_accuracy'])} |", f"| accuracy | {fmt(f['accuracy'])} |",
             f"| errors | {f['errors']} |", "",
             "| skill | recall | precision | plugin call accuracy |", "|---|---|---|---|"]
    lines += [f"| {s} | {fmt(p['recall'])} | {fmt(p['precision'])} | {fmt(p['call_accuracy'])} |"
              for s, p in f["per_skill"].items()]
    conf = confusion(results)
    cols = sorted({c for row in conf.values() for c in row})
    lines += ["", "Confusion: gold (rows) against pick (columns), the cases about a plugin left out.", "",
              "| gold | " + " | ".join(cols) + " |", "|---|" + "---:|" * len(cols)]
    lines += [f"| {g} | " + " | ".join(str(conf[g].get(c, 0) or "") for c in cols) + " |" for g in sorted(conf)]
    return "\n".join(lines) + "\n"


# --- the run ---

def ask(args, case: dict, got: Capture, captured: Path, plugins: list[str]) -> Reply:
    """One call for a case, on an install of its own: what a plugin stores is gone with it."""
    try:
        with installed(Path(args.release), Path(args.paseka), plugins) as install:
            folder = Path(args.cases).parent
            if args.gateway:
                gateway = Gateway(args.gateway, os.environ.get("ANTHROPIC_AUTH_TOKEN", ""), args.timeout)
                return gateway_call(gateway, args.model, got, case, folder, install)
            return claude_call(args.claude_bin, args.model, got, captured, case, folder, install, args.timeout)
    except InputError as e:
        return Reply(None, error=f"no install: {e}"[:300])


def ask_all(args, todo: list[dict], got: Capture, plugins: list[str]) -> list[Result]:
    results = []
    with tempfile.TemporaryDirectory(prefix="skill-selection-") as tmp:
        captured = Path(tmp) / "capture.json"
        got.dump(captured)
        for i, c in enumerate(todo, 1):
            reply = ask(args, c, got, captured, plugins)
            if reply.error is not None:
                print(f"skill selection: {c['id']}: {reply.error}; asking once more", file=sys.stderr)
                reply = ask(args, c, got, captured, plugins)
            result = Result(c, reply)
            results.append(result)
            print(f"{i}/{len(todo)} {c['id']}: gold {c['gold']}, "
                  f"{'error' if reply.error else f'picked {reply.pick}, ' + ('right' if result.right else 'wrong')}",
                  file=sys.stderr)
    return results


def run(args) -> int:
    case_path = Path(args.cases)
    todo = read_cases(case_path)
    golds = {c["gold"] for c in todo} - {NONE}
    got = capture(Path(args.release), Path(args.paseka), golds)
    names = got.skills
    results = ask_all(args, todo, got, plugins_of(Path(args.release), golds))
    dataset = {"id": DATASET_ID, "sha256": hashlib.sha256(case_path.read_bytes()).hexdigest(),
               "subset": None, "origin": "synthetic"}
    run_meta = {"id": args.run_id, "at": args.run_at, "class": "model-stage", "source": args.run_source or None,
                "url": args.run_url or None}
    subject = {"release": None, "commit": args.subject_commit or None}
    recs = build_records(results, names, dataset=dataset, run=run_meta, subject=subject,
                         setting=setting_of(args.model, "gateway" if args.gateway else "claude-cli"))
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
    (out / "calls.jsonl").write_text("".join(json.dumps({"case": r.case["id"]} | c, ensure_ascii=False) + "\n"
                                             for r in results for c in r.reply.calls), "utf-8")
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
    way = p.add_mutually_exclusive_group(required=True)
    way.add_argument("--gateway", metavar="URL", help="the Messages front of a qb gateway")
    way.add_argument("--claude-bin", help="the Claude Code CLI")
    p.add_argument("--model", help="a model of the gateway, which needs one, or the CLI's --model, an alias such as "
                                   "opus; default the CLI's own")
    p.add_argument("--out", required=True, help="the output directory")
    p.add_argument("--run-id", required=True)
    p.add_argument("--run-at", required=True, help="UTC YYYY-MM-DDTHH:MM:SSZ")
    p.add_argument("--run-source")
    p.add_argument("--run-url")
    p.add_argument("--subject-commit", help="the paseka commit of the release")
    p.add_argument("--timeout", type=float, default=300, help="seconds per call (default 300)")
    args = p.parse_args(argv)
    if args.gateway and not args.model:
        p.error("--gateway needs --model")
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
