#!/usr/bin/env python3
"""A synthetic MemoryBench snapshot set for the night replay: fictional people, no benchmark data.

  synthetic.py build --bin DIR --model FILE --out ASSETS_DIR

`synthetic/corpus.json` holds the sessions (every turn with its `at`), the questions with their
gold evidence turns, and the facts and judge verdicts the stub gateway answers with. `build`
writes the set as `snapshots.py build` does (`<name>.tar.gz` per stage, `index.json`,
`NOTICE.md`; `snapshots.py extract` unpacks it): S0 the corpus and its questions; S1 each
container's turns put through `pstack.py put` with the caller's binaries, the archive's `put_at`
set to each item's `at`, so a rebuild with the same binaries gives the same bytes; S2 only a night
cassette per container, the input of `night_replay.py`: its nights with the caller's binaries
through `pstack.py night --record` against `StubGateway`, a night after each that asked the model.
The stub answers from the corpus, never from a model, so the set follows every release whose
prompts the stub can read. A prompt it cannot read fails the build and names the turn.
"""
import argparse
import json
import re
import shutil
import socketserver
import sqlite3
import sys
import tempfile
import threading
from datetime import datetime
from pathlib import Path

# `python3 -I` leaves the script's own directory off sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from night_replay import BINARIES, MAX_NIGHTS, Stack, night_calls, restore  # noqa: E402
from search_rerun import garden_version  # noqa: E402
from snapshots import SET_KIND, canonical, finish, sha256_bytes, sha256_file, snapshot_name  # noqa: E402

HERE = Path(__file__).resolve().parent / "synthetic"
CORPUS = HERE / "corpus.json"
META = HERE / "meta.json"
SUBSET = "people"
STUB_MODEL = "synthetic-stub"
NOTICE = """# Licences of this snapshot set

The sessions, questions and facts are synthetic text about fictional people, written for
paseka-evals (`memorybench/synthetic/corpus.json`), dedicated to the public domain (CC0-1.0).
No data of a Paseka user and no benchmark data is in this set.
"""


def unix(at: str) -> float:
    return datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp()


def external_id(session: str, n: int) -> str:
    return f"{session}/m{n}"


# --- the stub gateway ---

TURN_LINE = re.compile(r"\[(\d+)\](?: \d{4}-\d\d-\d\d \d\d:\d\d)? [^:]+: (.*)")
# The session of the lines after it: `Session: ` up to v0.1.3, `Unit: ` since, once or once per packed unit
UNIT_LINE = re.compile(r"(?:Session|Unit): (.+)")
# What a candidate says of itself since v0.1.4, beside the corpus's facts: they are kept, not screened
KEPT = {"mine": True, "matters": 3, "close": True}


def verdict_pairs(judge: list[dict]) -> dict[tuple[str, str], str]:
    """The judge's relation per ordered pair of fact texts of each `{"facts", "relation"}` verdict."""
    return {(a, b): v["relation"] for v in judge for a in v["facts"] for b in v["facts"] if a != b}


class StubGateway(socketserver.ThreadingUnixStreamServer):
    """A C4G gateway on a Unix socket that answers the night's prompts from the corpus: the facts
    of each transcript message, the judge's verdicts, `unsure` for an entity pair, nothing for a
    seedbed record. A prompt it does not know is answered 400. An answer is the turn's text as
    JSON, or as is when it is a string."""

    daemon_threads = True

    def __init__(self, path: str, corpus: dict):
        self.sessions = {s["session"]: s for c in corpus["containers"].values() for s in c}
        self.verdicts = verdict_pairs(corpus["judge"])
        self.serve(path)

    def serve(self, path: str) -> None:
        """Listens on `path` and answers in a thread of its own."""
        socketserver.ThreadingUnixStreamServer.__init__(self, path, StubHandler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.shutdown()
        self.server_close()

    def extract(self, prompt: str, extra: dict) -> dict:
        """The facts of every numbered line, each looked up in the session its unit line names."""
        facts, summary, candidates = {}, [], []
        for line in prompt.splitlines():
            unit, turn = UNIT_LINE.fullmatch(line), TURN_LINE.fullmatch(line)
            if unit:
                session = self.sessions[unit.group(1)]
                facts = {t["text"]: t.get("facts", []) for t in session["turns"]}
                summary.append(session["summary"])
            elif turn:
                candidates += [{**f, **extra, "message": int(turn.group(1))} for f in facts[turn.group(2)]]
        return {"summary": " ".join(summary), "candidates": candidates}

    def judge(self, prompt: str) -> dict:
        lines = [json.loads(x) for x in prompt.splitlines() if x.strip()]
        earlier = {o["earlier"]["ref"]: o["earlier"]["text"] for o in lines if "earlier" in o}
        items = []
        for o in (x["new"] for x in lines if "new" in x):
            verdicts = [{"hint": h, "relation": self.verdicts[(o["text"], earlier[h])]}
                        for h in o["hints"] if (o["text"], earlier[h]) in self.verdicts]
            items.append({"ref": o["ref"], "verdicts": verdicts})
        return {"items": items}

    def answer(self, body: dict) -> dict | str | None:
        system, prompt = body["system"], body["messages"][0]["content"][0]["text"]
        lines = [json.loads(x) for x in prompt.splitlines() if x.startswith("{")]
        if system.startswith("You sort the history"):
            return self.extract(prompt, {})
        if system.startswith("You sort a personal archive"):
            return self.extract(prompt, KEPT)
        if system.startswith("You check new facts"):
            return self.judge(prompt)
        if system.startswith("You check whether two entities"):
            return {"items": [{"pair": o["pair"]["id"], "decision": "unsure", "reason": "only the name matches"}
                              for o in lines if "pair" in o]}
        if system.startswith("You sort notes"):
            return {"records": [{"ref": o["ref"], "candidates": []} for o in lines]}
        return None


class StubHandler(socketserver.StreamRequestHandler):
    server: StubGateway

    def handle(self):
        head = b""
        while not head.endswith(b"\r\n\r\n"):
            line = self.rfile.readline()
            if not line:
                return
            head += line
        length = next(int(h.split(b":")[1]) for h in head.split(b"\r\n") if h.lower().startswith(b"content-length"))
        body = json.loads(self.rfile.read(length))
        answer = self.server.answer(body)
        if answer is None:
            data = json.dumps({"class": "bad_request", "retryable": False,
                               "message": "synthetic stub: unknown prompt"}).encode()
            self.wfile.write(b"HTTP/1.1 400 Bad Request\r\nContent-Type: application/json\r\n"
                             b"Content-Length: %d\r\nConnection: close\r\n\r\n%s" % (len(data), data))
            return
        text = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
        prompt_chars = len(body["system"]) + len(body["messages"][0]["content"][0]["text"])
        events = [{"type": "route", "route": {"vendor": "stub", "model": STUB_MODEL, "login_label": "stub",
                                              "lease": "stub"}},
                  {"type": "text_delta", "text": text},
                  {"type": "usage", "usage": {"input": -(-prompt_chars // 4), "output": -(-len(text) // 4),
                                              "cache_read": 0, "cache_write": 0}},
                  {"type": "stop", "reason": "end"}]
        self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/x-ndjson\r\n"
                         b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n")
        for event in events:
            line = json.dumps(event, ensure_ascii=False).encode() + b"\n"
            self.wfile.write(b"%x\r\n%s\r\n" % (len(line), line))
        self.wfile.write(b"0\r\n\r\n")


# --- the set ---

def copy_without_put_clock(archive: Path, dest: Path) -> None:
    """`archive` copied to `dest` with every `put_at` set to the item's `at`: the archive's only
    field of the put's wall clock, so the copy's bytes depend on the items and binaries alone."""
    con = sqlite3.connect(archive)
    try:
        (trigger,) = con.execute("SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = 'entries_immutable'").fetchone()
        with con:
            con.execute("DROP TRIGGER entries_immutable")
            con.execute("UPDATE entries SET put_at = at")
            con.execute(trigger)
        con.execute("VACUUM INTO ?", (str(dest),))
    finally:
        con.close()


def build_archive(stack: Stack, tag: str, sessions: list[dict], dest: Path) -> None:
    """S1 of one container into `dest`: its turns put into a fresh stack, `memory.archive` without the put clock."""
    items = stack.root / f"{tag}.items.jsonl"
    with open(items, "w") as f:
        for s in sessions:
            for n, t in enumerate(s["turns"], 1):
                f.write(json.dumps({"external_id": external_id(s["session"], n), "who": t["who"],
                                    "at": unix(t["at"]), "text": t["text"]}, ensure_ascii=False) + "\n")
    stack.pstack(["up", tag])
    try:
        stack.pstack(["put", tag, str(items)])
    finally:
        stack.down(tag)
    dest.mkdir(parents=True)
    copy_without_put_clock(stack.cdir(tag) / "memory.archive", dest / "memory.archive")
    shutil.copyfile(stack.cdir(tag) / "items.jsonl", dest / "items.jsonl")


def build_sources(corpus: dict, meta: dict, d: Path) -> dict:
    ds = corpus["dataset"]
    (d / "data").mkdir()
    shutil.copyfile(CORPUS, d / "data" / CORPUS.name)
    sha = sha256_file(CORPUS)
    datasets = {ds["id"]: {"id": ds["id"], "file": CORPUS.name, "sha256": sha, "url": ds["url"],
                           "licence": ds["licence"], "origin": "synthetic",
                           "selected_file": f"data/{CORPUS.name}", "selected_sha256": sha}}
    (d / "sources.json").write_text(json.dumps({"datasets": datasets, "runs": meta["runs"]}, indent=1) + "\n")
    (run,) = meta["runs"]
    with open(d / "questions.jsonl", "w") as f:
        for q in corpus["questions"]:
            f.write(json.dumps({"run": run, "dataset": ds["id"], "subset": SUBSET, "questionId": q["id"],
                                "type": q["type"], "container": q["container"], "question": q["question"],
                                "answer": q["answer"], "questionDate": None,
                                "evidence": [external_id(s, n) for s, n in q["evidence"]]}) + "\n")
    return {"datasets": {ds["id"]: sha}}


def record(stack: Stack, stub: StubGateway, tag: str, archive: Path, cassette: Path) -> None:
    """The nights of one container from its S1 `archive` against `stub`, into `cassette`."""
    restore(stack, tag, archive)
    try:
        for _ in range(MAX_NIGHTS):
            before = night_calls(stack.cdir(tag))
            code, out = stack.pstack(["night", tag, "--record", str(cassette)], gateway=stub.server_address)
            if code or out["proxy"]["unrecorded"]:
                failed = Path(out["proxy"]["unrecorded_file"])
                raise SystemExit(f"container {tag}: {out['proxy']['unrecorded']} turn(s) the stub did not answer "
                                 f"(a prompt it cannot read?):\n{failed.read_text() if failed.exists() else ''}")
            if night_calls(stack.cdir(tag)) == before:
                break
    finally:
        stack.down(tag)


def build(bin_dir: Path, model: Path, out: Path) -> dict:
    """Writes S0, S1 and the S2 of the recorded nights into `out` as assets with `index.json`; returns the index."""
    corpus, meta = json.loads(CORPUS.read_text()), json.loads(META.read_text())
    _, subject, identity = garden_version(bin_dir)
    binaries = sha256_bytes(canonical({n: sha256_file(bin_dir / n) for n in BINARIES}))
    common = {"subject": subject, "run": meta["run"]["id"], "date": meta["run"]["at"][:10], "cassette": None,
              "model": None, "cost": None}
    out.mkdir(parents=True, exist_ok=True)
    entries = []
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        tmp = Path(tmp)
        d0 = tmp / "S0"
        d0.mkdir()
        inputs0 = build_sources(corpus, meta, d0)
        n0 = snapshot_name("bench-sources", "data", inputs0)
        entries.append({"stage": "S0", **finish(d0, "bench-sources", n0, {
            **common, "identity": "data", "subject": {"release": None, "commit": None}, "stage": "S0",
            "parent": None, "inputs": inputs0,
            "note": "the synthetic corpus and its questions, evidence turns as archive external ids"}, out)})

        d1, d2 = tmp / "S1", tmp / "S2"
        cassettes = {}
        with Stack(tmp / "stack", bin_dir, model) as stack, StubGateway(str(stack.run / "stub.sock"), corpus) as stub:
            for tag, sessions in sorted(corpus["containers"].items()):
                build_archive(stack, tag, sessions, d1 / "containers" / tag)
                shutil.rmtree(stack.cdir(tag))
                cassette = d2 / "containers" / tag / "night" / "cassette.jsonl"
                cassette.parent.mkdir(parents=True)
                record(stack, stub, tag, d1 / "containers" / tag / "memory.archive", cassette)
                cassettes[tag] = sha256_file(cassette)
        inputs1 = {"parent": n0, "binaries": binaries, "corpus": sha256_file(CORPUS)}
        n1 = snapshot_name("bench-archive", identity, inputs1)
        entries.append({"stage": "S1", **finish(d1, "bench-archive", n1, {
            **common, "identity": identity, "stage": "S1", "parent": n0, "inputs": inputs1,
            "note": "memory.archive per container (one item per turn, put_at = at) and items.jsonl"}, out)})

        inputs2 = {"parent": n1, "cassette": cassettes}
        n2 = snapshot_name("bench-garden", identity, inputs2)
        entries.append({"stage": "S2", **finish(d2, "bench-garden", n2, {
            **common, "identity": identity, "stage": "S2", "parent": n1, "inputs": inputs2,
            "cassette": cassettes, "model": meta["models"]["night"],
            "note": "only the night cassette per container, recorded by these binaries against the synthetic stub "
                    "gateway; night_replay.py builds the garden"}, out)})
    notice = out / "NOTICE.md"
    notice.write_text(NOTICE)
    index = {"kind": SET_KIND, "version": 1, "set": meta["run"]["id"], "release": None,
             "builder": {"name": "paseka-evals memorybench/synthetic.py", "commit": None},
             "subject": subject, "identity": identity, "licences": "NOTICE.md",
             "notice_sha256": sha256_file(notice), "snapshots": entries}
    (out / "index.json").write_text(json.dumps(index, indent=1) + "\n")
    return index


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="synthetic.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("build")
    p.add_argument("--bin", required=True, type=Path, help="directory holding " + ", ".join(BINARIES))
    p.add_argument("--model", required=True, type=Path, help="the embedder's model.paseka-infer")
    p.add_argument("--out", required=True, type=Path)
    a = ap.parse_args(argv)
    for s in build(a.bin, a.model, a.out)["snapshots"]:
        print(f"{s['stage']} {s['name']} {s['bytes']} {s['sha256']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
