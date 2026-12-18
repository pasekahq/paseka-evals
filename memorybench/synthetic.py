#!/usr/bin/env python3
"""A synthetic MemoryBench snapshot set for the night replay: fictional people, no benchmark data.

  synthetic.py build  --bin DIR --model FILE --out ASSETS_DIR
  synthetic.py record --bin DIR --model FILE

`synthetic/corpus.json` holds the sessions (every turn with its `at`), the questions with their
gold evidence turns, and the facts and judge verdicts the stub gateway answers with. `build`
writes the set as `snapshots.py build` does (`<name>.tar.gz` per stage, `index.json`,
`NOTICE.md`; `snapshots.py extract` unpacks it): S0 the corpus and its questions; S1 each
container's turns put through `pstack.py put` with the caller's binaries, the archive's `put_at`
set to each item's `at`, so a rebuild with the same binaries gives the same bytes; S2 only the
committed night cassettes `synthetic/cassettes/<container>.jsonl`, the input of
`night_replay.py`. `record` builds S1 in a temporary root and records its nights through
`pstack.py night --record` against `StubGateway`, a night after each that asked the model, into
those cassettes.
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
CASSETTES = HERE / "cassettes"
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

    def history(self, prompt: str) -> dict:
        session = self.sessions[re.search(r"^Session: (.+)$", prompt, re.M).group(1)]
        facts = {t["text"]: t.get("facts", []) for t in session["turns"]}
        candidates = []
        for line in prompt.splitlines():
            m = TURN_LINE.fullmatch(line)
            if m:
                candidates += [{**f, "message": int(m.group(1))} for f in facts[m.group(2)]]
        return {"summary": session["summary"], "candidates": candidates}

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
            return self.history(prompt)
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


def build(bin_dir: Path, model: Path, out: Path) -> dict:
    """Writes S0, S1 and the cassettes' S2 into `out` as assets with `index.json`; returns the index."""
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

        d1 = tmp / "S1"
        with Stack(tmp / "stack", bin_dir, model) as stack:
            for tag, sessions in sorted(corpus["containers"].items()):
                build_archive(stack, tag, sessions, d1 / "containers" / tag)
        inputs1 = {"parent": n0, "binaries": binaries, "corpus": sha256_file(CORPUS)}
        n1 = snapshot_name("bench-archive", identity, inputs1)
        entries.append({"stage": "S1", **finish(d1, "bench-archive", n1, {
            **common, "identity": identity, "stage": "S1", "parent": n0, "inputs": inputs1,
            "note": "memory.archive per container (one item per turn, put_at = at) and items.jsonl"}, out)})

        d2 = tmp / "S2"
        cassettes = {}
        for tag in sorted(corpus["containers"]):
            dest = d2 / "containers" / tag / "night"
            dest.mkdir(parents=True)
            shutil.copyfile(CASSETTES / f"{tag}.jsonl", dest / "cassette.jsonl")
            cassettes[tag] = sha256_file(dest / "cassette.jsonl")
        inputs2 = {"parent": n1, "cassette": cassettes}
        n2 = snapshot_name("bench-garden", identity, inputs2)
        entries.append({"stage": "S2", **finish(d2, "bench-garden", n2, {
            **common, "identity": identity, "stage": "S2", "parent": n1, "inputs": inputs2,
            "cassette": cassettes, "model": meta["models"]["night"],
            "note": "only the night cassette per container, recorded against the synthetic stub gateway; "
                    "night_replay.py builds the garden"}, out)})
    notice = out / "NOTICE.md"
    notice.write_text(NOTICE)
    index = {"kind": SET_KIND, "version": 1, "set": meta["run"]["id"], "release": None,
             "builder": {"name": "paseka-evals memorybench/synthetic.py", "commit": None},
             "subject": subject, "identity": identity, "licences": "NOTICE.md",
             "notice_sha256": sha256_file(notice), "snapshots": entries}
    (out / "index.json").write_text(json.dumps(index, indent=1) + "\n")
    return index


def record(bin_dir: Path, model: Path) -> dict:
    """Records the nights of every container into `CASSETTES`; returns each container's calls."""
    corpus = json.loads(CORPUS.read_text())
    calls = {}
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        with Stack(tmp / "stack", bin_dir, model) as stack, \
                StubGateway(str(stack.run / "stub.sock"), corpus) as stub:
            CASSETTES.mkdir(exist_ok=True)
            for tag, sessions in sorted(corpus["containers"].items()):
                build_archive(stack, tag, sessions, tmp / "S1" / tag)
                shutil.rmtree(stack.cdir(tag))
                cassette = CASSETTES / f"{tag}.jsonl"
                cassette.unlink(missing_ok=True)
                restore(stack, tag, tmp / "S1" / tag / "memory.archive")
                try:
                    nights = 0
                    while nights < MAX_NIGHTS:
                        before = night_calls(stack.cdir(tag))
                        code, out = stack.pstack(["night", tag, "--record", str(cassette)], gateway=stub.server_address)
                        nights += 1
                        if code or out["proxy"]["unrecorded"]:
                            raise SystemExit(f"container {tag}: {out['proxy']['unrecorded']} turn(s) unrecorded, "
                                             f"see {out['proxy']['unrecorded_file']}")
                        if night_calls(stack.cdir(tag)) == before:
                            break
                finally:
                    stack.down(tag)
                calls[tag] = {"nights": nights, "calls": night_calls(stack.cdir(tag)),
                              "recorded": sum(1 for _ in open(cassette))}
    return calls


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="synthetic.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("build", "record"):
        p = sub.add_parser(name)
        p.add_argument("--bin", required=True, type=Path, help="directory holding " + ", ".join(BINARIES))
        p.add_argument("--model", required=True, type=Path, help="the embedder's model.paseka-infer")
        if name == "build":
            p.add_argument("--out", required=True, type=Path)
    a = ap.parse_args(argv)
    if a.cmd == "build":
        for s in build(a.bin, a.model, a.out)["snapshots"]:
            print(f"{s['stage']} {s['name']} {s['bytes']} {s['sha256']}")
    else:
        for tag, c in record(a.bin, a.model).items():
            print(f"{tag}: {c['nights']} nights, {c['calls']} calls, {c['recorded']} recorded")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
