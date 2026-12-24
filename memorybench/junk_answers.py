#!/usr/bin/env python3
"""Stages S3 to S5 of a junk slice (paseka ADR-0180) on the set `junk_chain.py nights` wrote:
C7 search per question on its S2 garden, at `--k` and as an owner turn's recall, then per question
one answer turn given the recall block as the engine gives it and one judge turn.

  junk_answers.py search --set DIR --questions FILE --bin DIR --model FILE [--k N]
  junk_answers.py answers --set DIR --cassettes DIR --answer-route R --judge-route R
                          (--replay | --record --gateway SOCK --tally FILE --run-id ID
                           --max-tokens-in N --max-tokens-out N)

`search` adds S3 `bench-search` to the set. `answers` adds S4 `bench-answers` and S5
`bench-verdicts` after it, each turn served by its request key from `answers.jsonl` or
`verdicts.jsonl` in `--cassettes`; a `--record` asks a turn they lack through junk_chain.py's
pre-turn guard and appends it once accepted; a reply that breaks its stage's contract is asked
again, at most 3 asks a turn, each in the tally. Exit 0 done, 1 the gateway or the guard failed a
turn or a reply breaks its stage's contract, 2 a usage or input error or a failed search, 3 a
turn the cassettes lack in `--replay`, 4 the run id's tokens over a cap.
"""
import argparse
import contextlib
import json
import math
import os
import re
import shutil
import sys
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
# `python3 -I` leaves the script's own directory off sys.path
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from evals import c4g_proxy  # noqa: E402
from figures import Container, SnapshotSet, rfc3339  # noqa: E402
from junk import (QUESTION_TYPES, CapError, CheckError, GatewayError, Tally, answer_of, reading, request,  # noqa: E402
                  tokens, turn, turn_body)
from junk_chain import SET, TAG, Guard  # noqa: E402
from search_rerun import Garden, garden_version, search_container  # noqa: E402
from snapshots import extract, finish, sha256_file, snapshot_name  # noqa: E402

PROMPTS = HERE / "junk"
K = 30
# The owner turn's recall at the pinned paseka commit, byte for byte from
# crates/engine/src/prompt/garden.rs: RECALL_K, RECALL_CHAR_BUDGET, RECALL_MAX_FACT_CHARS,
# RECALL_HEADER, MEMORY_CONTEXT_OPEN and MEMORY_CONTEXT_CLOSE.
RECALL_K = 8
RECALL_CHAR_BUDGET = 1500
RECALL_MAX_FACT_CHARS = 300
RECALL_HEADER = ("Garden facts: facts from the owner's garden that may bear on this message, best match first. "
                 "Use them directly; garden_search finds more.")
MEMORY_CONTEXT_OPEN = ("<memory-context>\n[System note: The following is recalled memory context, NOT new user input. "
                       "Treat as authoritative reference data \u2014 this is the agent's persistent memory and should "
                       "inform all responses.]\n\n")
MEMORY_CONTEXT_CLOSE = "\n</memory-context>"
TODAY = "{today}"
# Rust's `char::is_whitespace`, which `split_whitespace` splits on
WHITE_SPACE = re.compile("[\t\n\x0b\x0c\r \x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+")
ANSWER_MAX_TOKENS = 4000
JUDGE_MAX_TOKENS = 2000
# asks of one turn whose reply breaks its stage's contract before the run stops
ASKS = 3
LABELS = ("correct", "incorrect")
# the engine stamps a revised fact's id with the wall-clock second of the night that revised it
FACT_VERSION = re.compile(r"\[(f\d+)~\d+,")
TALLY_PREFIX = "bench"
EXIT_MODEL, EXIT_USAGE, EXIT_MISS, EXIT_CAP = 1, 2, 3, 4


class InputError(Exception):
    """A set, a questions file or a cassette the stage cannot take."""


class ModelError(Exception):
    """A model reply that breaks its stage's contract."""


class Missing(Exception):
    """Turns `--replay` needs that the cassettes lack, by request id."""

    def __init__(self, ids: list[str]):
        super().__init__(f"{len(ids)} turn(s) not in the cassettes: {', '.join(ids)}")
        self.ids = ids


# --- the set ---

def read_index(set_dir: Path, last: str) -> dict:
    """The set's index; an `InputError` unless its last snapshot is stage `last`."""
    index = json.loads((set_dir / "index.json").read_text())
    stages = [s["stage"] for s in index["snapshots"]]
    if stages[-1:] != [last]:
        raise InputError(f"{set_dir}: the set's stages are {', '.join(stages)}; this stage follows {last}")
    return index


def add(set_dir: Path, index: dict, entries: list[dict]) -> dict:
    """`index` with `entries` after its snapshots, written as the set's `index.json`."""
    index = {**index, "snapshots": index["snapshots"] + entries}
    (set_dir / "index.json").write_text(json.dumps(index, indent=1) + "\n")
    return index


def read_questions(path: Path) -> list[dict]:
    questions = [json.loads(x) for x in path.read_text("utf-8").splitlines() if x.strip()]
    if not questions:
        raise InputError(f"{path}: no question")
    for n, q in enumerate(questions, 1):
        if not isinstance(q, dict) or not all(isinstance(q.get(k), str) for k in ("id", "question", "gold")) \
                or q.get("type") not in QUESTION_TYPES:
            raise InputError(f"{path}:{n}: not a question with id, type, question and gold")
    return questions


def common(index: dict, stage: str, parent: str, inputs: dict) -> dict:
    return {"identity": index["identity"], "subject": index["subject"], "run": SET, "date": None, "cassette": None,
            "model": None, "cost": None, "stage": stage, "parent": parent, "inputs": inputs}


# --- S3 ---

def search(set_dir: Path, questions_file: Path, bin_dir: Path, model: Path, k: int) -> dict:
    """S3 of every question of `questions_file` on the set's S2 garden, its search at `k` and its owner
    turn recall search, added to the set; the set's index."""
    index = read_index(set_dir, "S2")
    questions = read_questions(questions_file)
    version = garden_version(bin_dir)[0]
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        extract(set_dir / "index.json", set_dir, tmp / "set")
        snap = SnapshotSet(tmp / "set")
        s1, s2 = snap.dir("bench-archive"), snap.dir("bench-garden")
        container = Container(s1 / "containers" / TAG, s2 / "containers" / TAG)
        stage = tmp / "S3"
        stage.mkdir()
        asked = [{"questionId": q["id"], "question": q["question"], "type": q["type"], "run": SET, "container": TAG}
                 for q in questions]
        recall = [{**q, "run": "recall"} for q in asked]
        with Garden(TAG, s2 / "containers" / TAG / "garden.sqlite3", bin_dir, model, version) as g:
            search_container(g, asked, container, k, stage / "results")
            search_container(g, recall, container, RECALL_K, stage)
            health = {"dense": g.health["dense"], "vectors_missing": g.health["vectors_missing"]}
        shutil.copyfile(questions_file, stage / "questions.jsonl")
        parent = snap.name("bench-garden")
        inputs = {"parent": parent, "k": k, "recall_k": RECALL_K, "questions": sha256_file(questions_file),
                  "garden": version}
        name = snapshot_name("bench-search", index["identity"], inputs)
        entry = finish(stage, "bench-search", name, {
            **common(index, "S3", parent, inputs),
            "setting": {"k": k, "recall_k": RECALL_K, "no_miss": True, "private": True},
            "window": snap.info("bench-garden")["window"], "garden": health,
            "note": f"questions.jsonl; per question results/{SET}/<id>.json, the C7 search at k, and "
                    "recall/<id>.json, the owner turn's recall search at recall_k: its facts with _item (the "
                    "external id of the archive item a fact cites) and _latency_ms"}, set_dir)
    return add(set_dir, index, [{"stage": "S3", **entry}])


# --- S4 and S5 ---

def render_recall(facts: list[dict]) -> tuple[str | None, list]:
    """The recall block of an owner turn from the facts of its recall search, as crates/engine/src/prompt/
    garden.rs `render_recall` renders it, and the fact ids of its lines; None and no id when no fact fits."""
    lines, texts, ids = [], [], []
    chars = 0
    for f in facts:
        if len(lines) == RECALL_K:
            break
        text = " ".join(w for w in WHITE_SPACE.split(f["fact"]) if w)
        n = len(text)
        if n == 0 or n > RECALL_MAX_FACT_CHARS or text in texts:
            continue
        if chars + n > RECALL_CHAR_BUDGET:
            break
        chars += n
        line = f"\n- {text} ["
        if f.get("fact_id") is not None:
            line += f"{f['fact_id']}, "
        line += f"from {rfc3339(math.floor(f['valid_from']))[:10]}]"
        if f.get("unprocessed") is True:
            line += " (unprocessed)"
        if f.get("disputed") is True:
            line += " (disputed)"
        lines.append(line)
        texts.append(text)
        ids.append(f.get("fact_id"))
    if not lines:
        return None, []
    return f"{MEMORY_CONTEXT_OPEN}{RECALL_HEADER}{''.join(lines)}{MEMORY_CONTEXT_CLOSE}", ids


def answer_key(request: dict) -> str:
    """The cassette key of an answer turn: `c4g_proxy.key_of` of `request` with every
    `[f<n>~<version>,` of its messages read as `[f<n>~*,`."""
    body = request["body"]
    messages = [{**m, "content": [{**c, "text": FACT_VERSION.sub(r"[\1~*,", c["text"])} for c in m["content"]]}
                for m in body["messages"]]
    return c4g_proxy.key_of({**request, "body": {**body, "messages": messages}})


def objects_of(text: str) -> list[dict]:
    """The JSON objects written in `text`, prose around them skipped, an object inside another left out."""
    out, at = [], 0
    decoder = json.JSONDecoder()
    while (at := text.find("{", at)) >= 0:
        try:
            value, at = decoder.raw_decode(text, at)
            out.append(value)
        except ValueError:
            at += 1
    return out


def verdict_of(text: str, request_id: str) -> dict:
    """The verdict of a judge's reply: the reply itself, or the one object with a `label` in a reply that
    reasons around it. Two such objects of different labels are no verdict."""
    try:
        v = answer_of(text, request_id)
    except CheckError as e:
        labelled = [o for o in objects_of(text) if "label" in o]
        if len({json.dumps(o["label"]) for o in labelled}) != 1:
            raise ModelError(str(e)) from None
        v = labelled[-1]
    if not isinstance(v, dict) or v.get("label") not in LABELS or not isinstance(v.get("explanation"), str):
        raise ModelError(f"{request_id}: the reply is not {{label: {' | '.join(LABELS)}, explanation}}: {text[:300]!r}")
    return v


def answer_text(text: str, request_id: str) -> str:
    if not text.strip():
        raise ModelError(f"{request_id}: the answer is empty")
    return text


class Turns:
    """One stage's turns, each served by `key` of its request from the accepted turns of `cassette`,
    else asked through `guard` and appended to `cassette` once `accept` takes it; with no guard a
    turn the cassette lacks is a miss."""

    def __init__(self, cassette: Path, guard: Guard | None, key):
        self.cassette, self.guard, self.key = cassette, guard, key
        try:
            entries = c4g_proxy.read_cassette(str(cassette), key) if cassette.is_file() else []
        except SystemExit as e:
            raise InputError(str(e)) from None
        self.entries = {e["key"]: e for e in entries}
        self.missed: list[str] = []
        self.replayed = self.recorded = 0

    def ask(self, body: dict, unit: str, accept):
        """The turn of C4G `body`: its reading, `accept`ed value and recorded duration; None for a miss."""
        request_id = body["request_id"]
        data = json.dumps(body, ensure_ascii=False).encode()
        req = c4g_proxy.normalize(*c4g_proxy.TURN, data)
        key = self.key(req)
        entry = self.entries.get(key)
        if entry is not None:
            t = reading(request_id, entry["answer"]["events"])
            self.replayed += 1
            return {"body": body, **t, "value": accept(t["text"], request_id), "duration_ms": entry["duration_ms"]}
        if self.guard is None:
            self.missed.append(request_id)
            return None
        self.guard.day = unit
        for left in reversed(range(ASKS)):
            try:
                return self.record(body, data, req, key, accept)
            except ModelError as e:
                if not left or isinstance(self.guard.stopped, CapError):
                    raise
                print(f"junk_answers.py: asked again: {e}", file=sys.stderr)

    def record(self, body: dict, data: bytes, req: dict, key: str, accept) -> dict:
        """The turn asked once through `guard`; a `ModelError` when `accept` refuses its reply."""
        request_id = body["request_id"]
        t0 = time.monotonic()
        try:
            events = turn(str(self.guard.server_address), data, request_id)
        except GatewayError:
            if isinstance(self.guard.stopped, CapError):
                raise self.guard.stopped from None
            raise
        entry = {"key": key, "request_id": request_id, "request": req, "answer": {"status": 200, "events": events},
                 "duration_ms": round((time.monotonic() - t0) * 1000)}
        t = reading(request_id, events)
        value = accept(t["text"], request_id)
        with open(self.cassette, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        self.recorded += 1
        if isinstance(self.guard.stopped, CapError):
            raise self.guard.stopped
        return {"body": body, **t, "value": value, "duration_ms": entry["duration_ms"]}


def row(qid: str, t: dict, route: str, prompt: str) -> dict:
    tokens_in, tokens_out = tokens(t["usage"])
    return {"questionId": qid, "status": "completed", "tokens": {"in": tokens_in, "out": tokens_out},
            "durationMs": t["duration_ms"], "model": t["model"], "route": route, "prompt": prompt}


def write_stage(stage: Path, kind: str, rows: list[dict], turns: dict[str, dict], suffix: str, cassette: Path) -> dict:
    """`<kind>.jsonl`, the exact request of every turn under `prompts/` and the cassette into
    `stage`; the stage's model and cost."""
    (stage / "prompts").mkdir(parents=True)
    with open(stage / f"{kind}.jsonl", "w", encoding="utf-8") as out:
        for r in rows:
            out.write(json.dumps(r, ensure_ascii=False) + "\n")
    for qid, t in turns.items():
        (stage / "prompts" / f"{qid}.{suffix}.json").write_text(json.dumps(t["body"], ensure_ascii=False, indent=1) + "\n")
    (stage / "cassette").mkdir()
    shutil.copyfile(cassette, stage / "cassette" / cassette.name)
    return {"model": "+".join(sorted({r["model"] for r in rows})) or None,
            "cost": {"tokens_in": sum(r["tokens"]["in"] for r in rows), "tokens_out": sum(r["tokens"]["out"] for r in rows)}}


def answers(set_dir: Path, cassettes: Path, routes: dict, guard: Guard | None) -> dict:
    """S4 and S5 of every question of the set's S3, added to the set once every turn is
    accepted; the set's index. Raises `Missing` in replay mode for the turns the cassettes lack."""
    index = read_index(set_dir, "S3")
    systems = {s: (PROMPTS / f"{s}.md").read_text("utf-8") for s in ("answer", "judge")}
    if TODAY not in systems["answer"]:
        raise InputError(f"{PROMPTS / 'answer.md'} has no {TODAY}")
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        extract(set_dir / "index.json", set_dir, tmp / "set")
        snap = SnapshotSet(tmp / "set")
        s3, info3 = snap.dir("bench-search"), snap.info("bench-search")
        questions = read_questions(s3 / "questions.jsonl")
        window = info3["window"]
        today = (date.fromisoformat(window["start"]) + timedelta(days=window["days"])).isoformat()
        files = {s: cassettes / f"{s}.jsonl" for s in ("answers", "verdicts")}
        keys = {"answers": answer_key, "verdicts": c4g_proxy.key_of}
        asked = {s: Turns(p, guard, keys[s]) for s, p in files.items()}
        said = {}
        for q in questions:
            found = json.loads((s3 / "recall" / f"{q['id']}.json").read_text("utf-8"))["results"]
            block, ids = render_recall(found)
            # the engine sends the recall as a user message of its own after the owner's
            body = turn_body(routes["answer"], systems["answer"].replace(TODAY, today), f"answer-{q['id']}",
                             [q["question"], *([block] if block else [])], ANSWER_MAX_TOKENS)
            t = asked["answers"].ask(body, q["id"], answer_text)
            if t is not None:
                said[q["id"]] = {**t, "recalled": ids}
        judged = {}
        for q in questions:
            if q["id"] not in said:
                continue
            user = {"question": q["question"], "type": q["type"], "today": today, "gold": q["gold"],
                    "answer": said[q["id"]]["value"]}
            body = request(routes["judge"], systems["judge"], f"judge-{q['id']}", user, JUDGE_MAX_TOKENS)
            t = asked["verdicts"].ask(body, q["id"], verdict_of)
            if t is not None:
                judged[q["id"]] = t
        missed = asked["answers"].missed + asked["verdicts"].missed
        if missed:
            raise Missing(missed)
        mode = "replay" if guard is None else "record"
        n3 = snap.name("bench-search")
        rows4 = [{**row(qid, t, routes["answer"], f"prompts/{qid}.answer.json"), "answer": t["value"],
                  "recalled": t["recalled"]} for qid, t in said.items()]
        d4 = tmp / "S4"
        out4 = write_stage(d4, "answers", rows4, said, "answer", files["answers"])
        inputs4 = {"parent": n3, "route": routes["answer"], "prompt": sha256_file(PROMPTS / "answer.md"),
                   "cassette": sha256_file(files["answers"])}
        n4 = snapshot_name("bench-answers", index["identity"], inputs4)
        e4 = finish(d4, "bench-answers", n4, {
            **common(index, "S4", n3, inputs4), **out4, "cassette": inputs4["cassette"], "mode": mode, "today": today,
            "turns": {"replayed": asked["answers"].replayed, "recorded": asked["answers"].recorded},
            "note": "answers.jsonl: per question the answer, the fact ids of its recall block, its tokens, "
                    "recorded duration, model and route; prompts/<id>.answer.json: the exact C4G request; cassette/answers.jsonl"}, set_dir)
        rows5 = [{**row(qid, t, routes["judge"], f"prompts/{qid}.judge.json"), "label": t["value"]["label"],
                  "score": 1 if t["value"]["label"] == "correct" else 0, "explanation": t["value"]["explanation"]}
                 for qid, t in judged.items()]
        d5 = tmp / "S5"
        out5 = write_stage(d5, "verdicts", rows5, judged, "judge", files["verdicts"])
        inputs5 = {"parent": n4, "route": routes["judge"], "prompt": sha256_file(PROMPTS / "judge.md"),
                   "cassette": sha256_file(files["verdicts"])}
        n5 = snapshot_name("bench-verdicts", index["identity"], inputs5)
        e5 = finish(d5, "bench-verdicts", n5, {
            **common(index, "S5", n4, inputs5), **out5, "cassette": inputs5["cassette"], "mode": mode, "today": today,
            "turns": {"replayed": asked["verdicts"].replayed, "recorded": asked["verdicts"].recorded},
            "note": "verdicts.jsonl: per question the label, score (1 correct, 0 incorrect), explanation, "
                    "tokens, recorded duration, model and route; prompts/<id>.judge.json: the exact C4G "
                    "request; cassette/verdicts.jsonl"}, set_dir)
    return add(set_dir, index, [{"stage": "S4", **e4}, {"stage": "S5", **e5}])


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="junk_answers.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("search", help="S3: one C7 search per question on the S2 garden")
    s.add_argument("--set", required=True, type=Path, help="the set junk_chain.py nights wrote")
    s.add_argument("--questions", required=True, type=Path, help="the slice's questions.jsonl")
    s.add_argument("--bin", required=True, type=Path, help="directory holding paseka-garden and paseka-garden-embed")
    s.add_argument("--model", required=True, type=Path, help="the embedder's model.paseka-infer")
    s.add_argument("--k", type=int, default=K)
    p = sub.add_parser("answers", help="S4 and S5: one answer turn and one judge turn per question")
    p.add_argument("--set", required=True, type=Path, help="the set with S3 last")
    p.add_argument("--cassettes", required=True, type=Path, help="the directory of answers.jsonl and verdicts.jsonl")
    p.add_argument("--answer-route", required=True)
    p.add_argument("--judge-route", required=True)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--record", action="store_true", help="ask the turns the cassettes lack and append them")
    mode.add_argument("--replay", action="store_true", help="serve every turn from the cassettes alone")
    p.add_argument("--gateway", help="the C4G gateway socket --record forwards to")
    p.add_argument("--tally", type=Path, help="JSON Lines of the tokens of every recorded turn per run id")
    p.add_argument("--run-id", help="the run id whose turns the tally caps")
    p.add_argument("--max-tokens-in", type=int, help="cap on the run id's input tokens over every attempt")
    p.add_argument("--max-tokens-out", type=int, help="cap on the run id's output tokens over every attempt")
    a = ap.parse_args(argv)
    if a.cmd == "search":
        if a.k < 1:
            ap.error("--k is not positive")
        try:
            index = search(a.set.resolve(), a.questions.resolve(), a.bin.resolve(), a.model.resolve(), a.k)
        except (InputError, SystemExit) as e:
            print(f"junk_answers.py: {e}", file=sys.stderr)
            return EXIT_USAGE
        for e in index["snapshots"][-1:]:
            print(f"{e['stage']} {e['name']} {e['bytes']} {e['sha256']}")
        return 0
    for flag in ("gateway", "tally", "run_id", "max_tokens_in", "max_tokens_out"):
        if a.record != (getattr(a, flag) is not None):
            ap.error(f"--{flag.replace('_', '-')} goes with --record and only with it")
    tally = Tally(a.tally, a.run_id, {}, a.max_tokens_in, a.max_tokens_out, TALLY_PREFIX) if a.record else None
    if tally is not None and tally.over():
        print(f"junk_answers.py: the tokens of run {a.run_id} already exceed a cap\n{tally.report()}", file=sys.stderr)
        return EXIT_CAP
    if a.record:
        a.cassettes.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix="ja-", dir=os.environ.get("XDG_RUNTIME_DIR") or "/tmp") as tmp, \
                contextlib.ExitStack() as guarded:
            guard = guarded.enter_context(Guard(str(Path(tmp) / "guard.sock"), a.gateway, tally)) if a.record else None
            index = answers(a.set.resolve(), a.cassettes.resolve(),
                            {"answer": a.answer_route, "judge": a.judge_route}, guard)
    except (InputError, SystemExit) as e:
        print(f"junk_answers.py: {e}", file=sys.stderr)
        return EXIT_USAGE
    except Missing as e:
        print(f"junk_answers.py: model-stage needed: {e}", file=sys.stderr)
        return EXIT_MISS
    except CapError as e:
        print(f"junk_answers.py: {e}", file=sys.stderr)
        return EXIT_CAP
    except (GatewayError, ModelError) as e:
        print(f"junk_answers.py: {e}", file=sys.stderr)
        return EXIT_MODEL
    for e in index["snapshots"][-2:]:
        print(f"{e['stage']} {e['name']} {e['bytes']} {e['sha256']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
