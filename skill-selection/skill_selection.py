#!/usr/bin/env python3
"""Skill selection: for an owner's request, does the agent load the right skill with skill_view, or none?

  skill_selection.py --paseka DIR --claude-bin PATH --out DIR --run-id ID --run-at UTC \
      [--model ALIAS] [--cases FILE] [--run-source TEXT] [--run-url URL] [--subject-commit SHA] [--timeout S]

The catalog is read at run time from a checkout of pasekahq/paseka (DIR): the core skills
`crates/core/src/plugins/core_skills/*/SKILL.md` (else `skills/*/SKILL.md`) and the plugin skills
`plugins/*/skills/*/SKILL.md`, name and description of the YAML frontmatter. The system prompt is the skills index
the engine puts into the owner's turn (`crates/engine/src/prompt/skills.rs`: the same head and tail, the core
skills under the category `core` and a plugin's under `plugin-<plugin>`, where the plugin host writes them,
descriptions cut to 60 characters), then one paragraph asking for exactly one skill name or `none` instead of a
reply.

Each case of `cases.jsonl` (fictional requests, `gold` a skill name or `none`) is one headless Claude Code
call through CLAUDE_BIN with the flags of paseka's `ci/judge_eval.py`: an empty working directory, the prompt
above as the whole system prompt, no tools, no slash commands, no MCP servers, no settings, no saved session,
the request on stdin, the JSON envelope on stdout. A case whose gold skill the checkout's catalog does not hold
is skipped and counted (`skills.skipped_cases`), never failed; `none` cases always run. A failed call is asked
once more, then the case is an `error` (left out of every figure, the records then `partial`); an
authentication or usage-limit error envelope stops the run at once.

OUT gets `records.jsonl` (`paseka-metric` v1.1 of the sub-eval skill-selection.pick, published by
expensive-evals), `cases.jsonl` (`paseka-case` rows, the explanation naming gold and pick for the per-skill
confusion), `summary.md` (figures and the confusion table) and `prompt.txt` (the system prompt used). The
figures, over the scored cases (those not skipped and not an error):

- recall: cases with a gold skill whose pick is exactly that skill / cases with a gold skill;
- precision: picks of a skill that equal the gold / picks of any skill (an invalid answer is no pick);
- none accuracy: `none` cases answered `none` / `none` cases;
- accuracy: cases whose pick equals the gold / scored cases;
- recall and precision per gold or picked skill (`slice.skill`); invalid answers and skipped cases as counts.

Exit 0 written, 1 a record the registry refuses, 2 a usage or input error or a refused account (nothing
written then). Standard library only.
"""
import argparse
import hashlib
import json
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
sys.path.insert(0, str(HERE.parent))
from evals import InputError, cases, records  # noqa: E402

EVAL, SUBEVAL = "skill-selection", "skill-selection.pick"
SCORER = {"id": "skill-gold", "version": "1"}
STAGE = "turn"
DATASET_ID = "paseka-synthetic-skill-requests"
PRODUCER = {"name": "paseka-evals skill-selection/skill_selection.py", "commit": None}
CASES = HERE / "cases.jsonl"
NONE = "none"
NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
LANGS = ("ru", "en")
CASE_KEYS = ("id", "lang", "gold", "request")
CASE_OPTIONAL = ("note",)
EXIT_INVALID, EXIT_INPUT = 1, 2

# --- the skills index of the engine's system prompt (crates/engine/src/prompt/skills.rs) ---

DESC_LIMIT = 60
HEAD = (
    "## Skills (mandatory)\n"
    "Before replying, scan the skills below. If a skill matches or is even partially relevant to your task, you "
    "MUST load it with skill_view(name) and follow its instructions. Err on the side of loading — it is always "
    "better to have context you don't need than to miss critical steps, pitfalls, or established workflows. "
    "Skills contain specialized knowledge — API endpoints, tool-specific commands, and proven workflows that "
    "outperform general-purpose approaches. Load the skill even if you think you could handle the task with basic "
    "tools like web_search or terminal. Skills also encode the user's preferred approach, conventions, and quality "
    "standards for tasks like code review, planning, and testing — load them even for tasks you already know "
    "how to do, because the skill defines how it should be done here.\n"
    "After difficult/iterative tasks, offer to save as a skill. If a skill you loaded was missing steps, had wrong "
    "commands, or needed pitfalls you discovered, update it before finishing.\n"
    "\n"
    "<available_skills>\n"
)
TAIL = ("\n</available_skills>\n"
        "\n"
        "Only proceed without loading a skill if genuinely none are relevant to the task.")
ASK = ("\n\n## This turn\n"
       "This is a check of which skill you load, not a conversation: do not reply to the owner's message and do "
       "not carry it out. Answer with exactly one line holding only the name of the one skill of "
       "<available_skills> you would load with skill_view before replying to it, or the word none when you would "
       "load no skill.")


@dataclass
class Skill:
    name: str
    description: str
    category: str
    path: str


def _unquote(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] == "'":
        return v[1:-1].replace("''", "'")
    if len(v) >= 2 and v[0] == v[-1] == '"':
        try:
            return json.loads(v)
        except ValueError:
            return v[1:-1]
    return v


def frontmatter(text: str) -> dict[str, str]:
    """The top-level scalar keys of the YAML between a leading `---` and the next `---` line: plain and
    quoted scalars, plain scalars continued on indented lines, and `|` and `>` block scalars."""
    text = text.lstrip("﻿")
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return {}
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        return {}
    out: dict[str, str] = {}
    key, block, parts = None, None, []

    def flush():
        if key is None:
            return
        if block is None:
            out[key] = _unquote(" ".join(p.strip() for p in parts if p.strip()))
        elif block.startswith("|"):
            out[key] = "\n".join(p.strip() for p in parts).strip("\n")
        else:
            out[key] = " ".join(p.strip() for p in parts if p.strip())

    for line in lines[1:end]:
        m = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_-]*)\s*:(?:\s+(.*))?\s*", line)
        if m and not line[:1].isspace():
            flush()
            key, value = m.group(1), (m.group(2) or "").strip()
            block = value if re.fullmatch(r"[|>][+-]?", value) else None
            parts = [] if block is not None else [value]
        elif key is not None and (line[:1].isspace() or not line.strip()):
            parts.append(line)
    flush()
    return out


def _index_description(raw: str) -> str:
    """The description as the index shows it: stripped of whitespace and quotes, cut to DESC_LIMIT."""
    text = raw.strip().strip("'\"")
    return text if len(text) <= DESC_LIMIT else text[:DESC_LIMIT - 3] + "..."


def _category(parts: tuple[str, ...]) -> str:
    """The engine's category of a SKILL.md at `parts` below the skills directory."""
    return "/".join(parts[:-2]) if len(parts) > 2 else parts[0]


CORE_DIRS = ("crates/core/src/plugins/core_skills", "skills")
CORE_CATEGORY = "core"


def catalog(paseka: Path) -> tuple[list[Skill], dict[str, str]]:
    """The skills of a paseka checkout as the engine indexes them once installed, and the category
    descriptions (`DESCRIPTION.md`). The core skills are the first of CORE_DIRS holding a `*/SKILL.md`; the plugin
    host writes them into `core/` of the skills directory, so their category is `core`. A plugin's
    `plugins/<plugin>/skills/` goes under `plugin-<plugin>/`."""
    found: list[tuple[tuple[str, ...], Path]] = []
    descs: list[tuple[str, Path]] = []
    for rel in CORE_DIRS:
        core = paseka / rel
        paths = sorted(core.glob("*/SKILL.md"))
        if paths:
            found += [((CORE_CATEGORY,) + p.relative_to(core).parts, p) for p in paths]
            if (core / "DESCRIPTION.md").is_file():
                descs.append((CORE_CATEGORY, core / "DESCRIPTION.md"))
            break
    for plugin in sorted(p for p in (paseka / "plugins").glob("*") if p.is_dir()):
        base = plugin / "skills"
        for path in sorted(base.glob("*/SKILL.md")):
            found.append((("plugin-" + plugin.name,) + path.relative_to(base).parts, path))
        if (base / "DESCRIPTION.md").is_file():
            descs.append(("plugin-" + plugin.name, base / "DESCRIPTION.md"))
    skills = []
    for parts, path in found:
        try:
            fm = frontmatter(path.read_text("utf-8"))
        except (OSError, UnicodeDecodeError) as e:
            raise InputError(f"cannot read {path}: {e}") from e
        skills.append(Skill(fm.get("name") or parts[-2], _index_description(fm.get("description", "")),
                            _category(parts), str(path.relative_to(paseka))))
    categories = {}
    for category, path in descs:
        d = frontmatter(path.read_text("utf-8")).get("description", "").strip().strip("'\"")
        if d:
            categories[category] = d
    return skills, categories


def index(skills: list[Skill], categories: dict[str, str]) -> str:
    """The `## Skills (mandatory)` block of the engine's system prompt; empty without a skill."""
    if not skills:
        return ""
    by_cat: dict[str, list[Skill]] = {}
    for s in skills:
        by_cat.setdefault(s.category or "general", []).append(s)
    lines = []
    for category in sorted(by_cat):
        d = categories.get(category)
        lines.append(f"  {category}: {d}" if d else f"  {category}:")
        seen = set()
        for s in sorted(by_cat[category], key=lambda s: s.name):
            if s.name in seen:
                continue
            seen.add(s.name)
            lines.append(f"    - {s.name}: {s.description}" if s.description else f"    - {s.name}")
    return HEAD + "\n".join(lines) + TAIL


def system_prompt(skills: list[Skill], categories: dict[str, str]) -> str:
    return index(skills, categories) + ASK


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


# --- the answer ---

VIEW = re.compile(r"skill_view\(\s*(?:name\s*=\s*)?[\"']?([A-Za-z0-9_-]+)[\"']?\s*\)")


def parse_answer(text: str, names: set[str]) -> str | None:
    """The pick of an answer: a skill name of `names`, `none`, or None for an invalid answer. The first
    non-empty line counts, without Markdown emphasis, code marks, quotes and a final full stop;
    `skill_view(name)` stands for its name."""
    line = next((x.strip() for x in (text or "").splitlines() if x.strip()), "")
    m = VIEW.search(line)
    if m:
        line = m.group(1)
    word = line.strip().strip("*_`'\"«»").strip().rstrip(".!").strip().strip("*_`'\"«»").strip().lower()
    if word == NONE or word in names:
        return word
    return None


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


def refusal(envelope: dict) -> str | None:
    if not envelope.get("is_error"):
        return None
    said = str(envelope.get("result") or "")
    status, kind = envelope.get("api_error_status"), envelope.get("api_error_type")
    if status in (401, 402, 403, 429) or kind in REFUSAL_TYPES or any(t in said.lower() for t in REFUSAL_TEXTS):
        return said[:300] + (f" ({status}, {kind})" if status or kind else "")
    return None


def claude_call(binary: str, model: str | None, system: str, prompt: str, timeout: float) -> Reply:
    """One headless Claude Code turn with no tools and no context but `system`; Refused on an
    authentication or usage-limit envelope, a Reply with `error` on any other failure."""
    argv = [binary, "-p", "--output-format", "json", "--system-prompt", system, "--tools", "",
            "--disable-slash-commands", "--strict-mcp-config", "--setting-sources", "",
            "--no-session-persistence"]
    if model:
        argv += ["--model", model]
    started = time.monotonic()
    try:
        with tempfile.TemporaryDirectory(prefix="skill-selection-") as empty:
            done = subprocess.run(argv, input=prompt, capture_output=True, text=True, encoding="utf-8",
                                  cwd=empty, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return Reply(None, error=f"{type(e).__name__}: {e}"[:300], wall_s=time.monotonic() - started)
    wall = time.monotonic() - started
    try:
        envelope = json.loads(done.stdout)
    except ValueError:
        envelope = None
    if isinstance(envelope, dict):
        why = refusal(envelope)
        if why:
            raise Refused(why)
    if done.returncode != 0:
        said = envelope.get("result") if isinstance(envelope, dict) else None
        return Reply(None, error=f"exit {done.returncode}: {str(said or done.stderr.strip())[:200]}", wall_s=wall)
    if not isinstance(envelope, dict):
        return Reply(None, error=f"no JSON envelope: {done.stdout[:200]!r}", wall_s=wall)
    if envelope.get("is_error") or not isinstance(envelope.get("result"), str):
        return Reply(None, error=f"error envelope: {str(envelope.get('result'))[:200]}", wall_s=wall)
    u = envelope.get("usage") or {}

    def tok(key):
        v = u.get(key)
        return v if records.is_int(v, 0) else None

    usage = {"in": tok("input_tokens"), "out": tok("output_tokens"),
             "cache_r": tok("cache_read_input_tokens"), "cache_w": tok("cache_creation_input_tokens")}
    cost = envelope.get("total_cost_usd")
    return Reply(envelope["result"], usage, next(iter(envelope.get("modelUsage") or {}), None),
                 float(cost) if records.is_number(cost) and cost >= 0 else 0.0, wall_s=wall)


# --- scoring ---

@dataclass
class Result:
    case: dict
    reply: Reply
    pick: str | None  # a skill name, none, or None for an invalid answer or an error

    @property
    def scored(self) -> bool:
        return self.reply.error is None

    @property
    def right(self) -> bool:
        return self.scored and self.pick == self.case["gold"]


def figures(results: list[Result], names: set[str]) -> dict:
    """Counts and shares of the scored results; a share whose denominator is 0 is absent."""
    scored = [r for r in results if r.scored]
    gold_skill = [r for r in scored if r.case["gold"] != NONE]
    gold_none = [r for r in scored if r.case["gold"] == NONE]
    picks = [r for r in scored if r.pick in names]

    def share(num, den):
        return {"value": round(num / den, 4), "n": den} if den else None

    out = {
        "recall": share(sum(r.right for r in gold_skill), len(gold_skill)),
        "precision": share(sum(r.right for r in picks), len(picks)),
        "none_accuracy": share(sum(r.right for r in gold_none), len(gold_none)),
        "accuracy": share(sum(r.right for r in scored), len(scored)),
        "invalid": sum(r.pick is None for r in scored),
        "errors": len(results) - len(scored),
        "per_skill": {},
    }
    for s in sorted(names):
        gold = [r for r in gold_skill if r.case["gold"] == s]
        picked = [r for r in picks if r.pick == s]
        out["per_skill"][s] = {"recall": share(sum(r.right for r in gold), len(gold)),
                               "precision": share(sum(r.right for r in picked), len(picked))}
    return out


def confusion(results: list[Result]) -> dict[str, Counter]:
    """Gold to the counts of its picks (`invalid` for an invalid answer) over the scored results."""
    out: dict[str, Counter] = {}
    for r in results:
        if r.scored:
            out.setdefault(r.case["gold"], Counter())[r.pick or "invalid"] += 1
    return out


def build_records(results: list[Result], skipped: list[dict], total: int, names: set[str], *, dataset: dict,
                  run: dict, subject: dict, setting: dict) -> list[dict]:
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

    ran = results
    ran_skill = sum(r.case["gold"] != NONE for r in ran)
    ran_none = len(ran) - ran_skill
    for key, metric, n_total in (("recall", "skills.selection_recall", ran_skill),
                                 ("precision", "skills.selection_precision", None),
                                 ("none_accuracy", "skills.none_accuracy", ran_none),
                                 ("accuracy", "skills.selection_accuracy", len(ran))):
        if f[key] is not None:
            add(metric, f[key]["value"], "share", f[key]["n"], n_total)
    for s, per in f["per_skill"].items():
        if per["recall"] is not None:
            add("skills.selection_recall", per["recall"]["value"], "share", per["recall"]["n"],
                sum(r.case["gold"] == s for r in ran), {"skill": s})
        if per["precision"] is not None:
            add("skills.selection_precision", per["precision"]["value"], "share", per["precision"]["n"], None,
                {"skill": s})
    scored = len(ran) - f["errors"]
    add("skills.invalid_answers", f["invalid"], "count", scored, len(ran))
    add("skills.skipped_cases", len(skipped), "count", total, total, st="measured")
    usage = [r.reply.usage for r in results if r.scored]
    tokens_in = sum((u["in"] or 0) + (u["cache_r"] or 0) + (u["cache_w"] or 0) for u in usage)
    tokens_out = sum(u["out"] or 0 for u in usage)
    calls = len(usage)
    if calls:
        cost = {"stage": STAGE, "part": "skill-pick"}
        add("cost.tokens_in", tokens_in, "tokens", calls, len(ran), cost, "measured")
        add("cost.tokens_out", tokens_out, "tokens", calls, len(ran), cost, "measured")
        add("cost.usd_api_equiv", round(sum(r.reply.cost_usd for r in results if r.scored), 6), "usd", calls,
            len(ran), cost, "measured")
    return out


def case_rows(results: list[Result], run_id: str) -> list[dict]:
    rows = []
    for r in results:
        gold = r.case["gold"]
        if not r.scored:
            verdict, explanation = "error", f"gold {gold}; call failed: {r.reply.error}"
        else:
            verdict = "pass" if r.right else "fail"
            explanation = f"gold {gold}; picked {r.pick or 'an invalid answer'}"
        rows.append(cases.row(run_id, SUBEVAL, r.case["id"], verdict, answer=r.reply.text,
                              explanation=explanation, usage=r.reply.usage,
                              wall_s=round(r.reply.wall_s, 3), model=r.reply.model))
    return cases.checked(rows)


def summary(results: list[Result], skipped: list[dict], names: set[str], prompt_sha: str) -> str:
    f = figures(results, names)

    def fmt(x):
        return "-" if x is None else f"{x['value']:.3f} (n {x['n']})"

    lines = ["# Skill selection", "", f"System prompt sha256 `{prompt_sha}`; catalog: {', '.join(sorted(names))}.",
             "", "| figure | value |", "|---|---|",
             f"| recall | {fmt(f['recall'])} |", f"| precision | {fmt(f['precision'])} |",
             f"| none accuracy | {fmt(f['none_accuracy'])} |", f"| accuracy | {fmt(f['accuracy'])} |",
             f"| invalid answers | {f['invalid']} |", f"| errors | {f['errors']} |",
             f"| skipped (gold skill not in the catalog) | {len(skipped)} |", "",
             "| skill | recall | precision |", "|---|---|---|"]
    lines += [f"| {s} | {fmt(p['recall'])} | {fmt(p['precision'])} |" for s, p in f["per_skill"].items()]
    conf = confusion(results)
    cols = sorted({c for row in conf.values() for c in row})
    lines += ["", "Confusion: gold (rows) against pick (columns).", "",
              "| gold | " + " | ".join(cols) + " |", "|---|" + "---:|" * len(cols)]
    lines += [f"| {g} | " + " | ".join(str(conf[g].get(c, 0) or "") for c in cols) + " |" for g in sorted(conf)]
    if skipped:
        lines += ["", "Skipped: " + ", ".join(c["id"] for c in skipped) + "."]
    return "\n".join(lines) + "\n"


# --- the run ---

def run(args) -> int:
    paseka = Path(args.paseka)
    skills, categories = catalog(paseka)
    if not skills:
        raise InputError(f"{paseka}: no {'/*/SKILL.md, '.join(CORE_DIRS)}/*/SKILL.md or plugins/*/skills/*/SKILL.md")
    names = {s.name for s in skills}
    case_path = Path(args.cases)
    all_cases = read_cases(case_path)
    system = system_prompt(skills, categories)
    todo = [c for c in all_cases if c["gold"] == NONE or c["gold"] in names]
    skipped = [c for c in all_cases if c not in todo]
    results = []
    for i, c in enumerate(todo, 1):
        reply = claude_call(args.claude_bin, args.model, system, c["request"], args.timeout)
        if reply.error is not None:
            print(f"skill selection: {c['id']}: {reply.error}; asking once more", file=sys.stderr)
            reply = claude_call(args.claude_bin, args.model, system, c["request"], args.timeout)
        pick = parse_answer(reply.text, names) if reply.error is None else None
        results.append(Result(c, reply, pick))
        print(f"{i}/{len(todo)} {c['id']}: gold {c['gold']}, "
              f"{'error' if reply.error else 'picked ' + (pick or 'invalid')}", file=sys.stderr)
    missing = sorted({c["gold"] for c in skipped})
    dataset = {"id": DATASET_ID, "sha256": hashlib.sha256(case_path.read_bytes()).hexdigest(),
               "subset": ("without " + ",".join(missing)) if missing else None, "origin": "synthetic"}
    run_meta = {"id": args.run_id, "at": args.run_at, "class": "model-stage", "source": args.run_source or None,
                "url": args.run_url or None}
    subject = {"release": None, "commit": args.subject_commit or None}
    setting = {"model": args.model} if args.model else {}
    recs = build_records(results, skipped, len(all_cases), names, dataset=dataset, run=run_meta,
                         subject=subject, setting=setting)
    registry = records.load_registry()
    errors = [e for r in recs for e in records.validate(r, registry)]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    prompt_sha = hashlib.sha256(system.encode("utf-8")).hexdigest()
    (out / "prompt.txt").write_text(system, "utf-8")
    (out / "cases.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in case_rows(results, args.run_id)), "utf-8")
    (out / "summary.md").write_text(summary(results, skipped, names, prompt_sha), "utf-8")
    if errors:
        for e in errors:
            print(f"skill selection: invalid record: {e}", file=sys.stderr)
        return EXIT_INVALID
    (out / "records.jsonl").write_text(records.dumps(recs), "utf-8")
    sys.stdout.write(summary(results, skipped, names, prompt_sha))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--paseka", default=".", help="a checkout of pasekahq/paseka (default: the working directory)")
    p.add_argument("--cases", default=str(CASES), help="the gold set (default: cases.jsonl beside this script)")
    p.add_argument("--claude-bin", required=True, help="the Claude Code CLI")
    p.add_argument("--model", help="the CLI's --model, an alias such as opus; default the CLI's own")
    p.add_argument("--out", required=True, help="the output directory")
    p.add_argument("--run-id", required=True)
    p.add_argument("--run-at", required=True, help="UTC YYYY-MM-DDTHH:MM:SSZ")
    p.add_argument("--run-source")
    p.add_argument("--run-url")
    p.add_argument("--subject-commit", help="the paseka commit of the catalog")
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
