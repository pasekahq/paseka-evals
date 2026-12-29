#!/usr/bin/env python3
"""Stage S3 (search) of a MemoryBench snapshot set rerun from its S2 with any paseka build's binaries.

  search_rerun.py --set DIR --bin DIR --model FILE [--selection FILE] [--k N] --out DIR

DIR of `--set` is a set unpacked by `snapshots.py extract`. For each container of the selected
questions one `paseka-garden serve` runs on a 0600 copy of the container's S2 garden in its own
temporary directory and answers the C7 search `{q, k, private: true, no_miss: true}` of each
question. `--out` (a new directory) becomes a set for `figures.py --set`: the new `bench-search`
snapshot, `index.json` naming it as S3, and links to the input set's other snapshots.
"""
import argparse
import http.client
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

# `python3 -I` leaves the script's own directory off sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from figures import Container, SnapshotSet, read_selection  # noqa: E402
from pstack import SETTLE_TIMEOUT_S, paseka_env, post  # noqa: E402
from snapshots import canonical, sha256_bytes, sha256_file, snapshot_name, write_snapshot_json  # noqa: E402

KIND = "bench-search"
VERSION = re.compile(r"paseka-garden (\S+?)(?:-\d+-g([0-9a-f]{7,40}))?")
SUN_PATH_MAX = 107
START_TIMEOUT_S = 60.0
STOP_TIMEOUT_S = 10.0
# the fields figures.py reads of a fact (figures.tool_fact)
FACT_FIELDS = ("fact", "entity", "valid_from", "source_ref", "score")


def garden_version(bin_dir: Path) -> tuple[str, dict, str]:
    """(the `--version` line, subject {release, commit}, snapshot identity) of `bin_dir`'s garden."""
    line = subprocess.run([bin_dir / "paseka-garden", "--version"], capture_output=True, text=True,
                          check=True).stdout.strip()
    m = VERSION.fullmatch(line)
    if m is None:
        raise SystemExit(f"{bin_dir}/paseka-garden --version printed {line!r}, not 'paseka-garden <release>'")
    release, commit = m.groups()
    return line, {"release": release, "commit": commit}, f"{release}-{commit[:8]}" if commit else release


def config(d: Path, bin_dir: Path, model_dir: Path) -> str:
    # search contacts none of inbox, qb, engine and memory, but the config needs them; qb points at
    # a path with nothing behind it
    return f"""[inbox]
socket = "{d}/inbox.sock"

[qb]
socket = "{d}/qb.sock"

[engine]
c6_socket = "{d}/c6.sock"

[garden]
store = "{d}/garden.sqlite3"
socket = "{d}/garden.sock"
producer_key_file = "{d}/producer.key"
core_file = "{d}/core.md"

[garden.embedder]
enabled = true
helper = "{bin_dir}/paseka-garden-embed"
model_dir = "{model_dir}"
ort_library = "{d}/no-onnxruntime.so"

[memory]
archive = "{d}/memory.archive"
socket = "{d}/memory.sock"
"""


class Garden:
    """One `paseka-garden serve` on a private copy of a container's S2 garden; stopped on exit."""

    def __init__(self, tag: str, garden: Path, bin_dir: Path, model: Path, version: str):
        self.tag, self.garden, self.bin_dir, self.model, self.version = tag, garden, bin_dir, model, version
        self.proc = None
        self.dir = None

    def fail(self, why: str) -> SystemExit:
        log = self.dir / "garden.log" if self.dir else None
        tail = log.read_bytes()[-800:].decode(errors="replace") if log and log.exists() else ""
        return SystemExit(f"container {self.tag}: {why}\n{tail}".rstrip())

    def __enter__(self):
        # a Unix socket path is at most 107 bytes, so the directory stays short
        self.dir = Path(tempfile.mkdtemp(prefix="sr-", dir=os.environ.get("XDG_RUNTIME_DIR") or "/tmp"))
        try:
            self.sock = self.dir / "garden.sock"
            if len(os.fsencode(self.sock)) > SUN_PATH_MAX:
                raise self.fail(f"socket path {self.sock} is longer than {SUN_PATH_MAX} bytes")
            shutil.copyfile(self.garden, self.dir / "garden.sqlite3")
            os.chmod(self.dir / "garden.sqlite3", 0o600)
            fd = os.open(self.dir / "producer.key", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.write(fd, os.urandom(32))
            os.close(fd)
            (self.dir / "model").mkdir()
            (self.dir / "model" / "model.paseka-infer").symlink_to(self.model.resolve())
            cfg = self.dir / "paseka.toml"
            cfg.write_text(config(self.dir, self.bin_dir.resolve(), self.dir / "model"))
            with open(self.dir / "garden.log", "wb") as log:
                binary = self.bin_dir / "paseka-garden"
                self.proc = subprocess.Popen([binary, "serve", "--config", cfg],
                                             stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                             start_new_session=True, env=paseka_env(binary))
            self.wait_ready()
            self.health = self.wait_embedded()
        except BaseException:
            self.stop()
            raise
        return self

    def wait_ready(self) -> None:
        deadline = time.monotonic() + START_TIMEOUT_S
        health = None
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise self.fail(f"paseka-garden exited {self.proc.returncode} at start")
            if self.sock.exists():
                try:
                    health = post(str(self.sock), "health", {})
                except ConnectionRefusedError:  # bound, not yet listening
                    time.sleep(0.05)
                    continue
                if health["version"] != self.version:
                    raise self.fail(f"the garden reports {health['version']!r}, --version printed {self.version!r}")
                if health["dense"] == "ready":
                    return
            time.sleep(0.05)
        raise self.fail(f"not ready after {START_TIMEOUT_S:.0f} s; last health {health}")

    def wait_embedded(self, timeout: float | None = None) -> dict:
        """The garden's health once no fact lacks a vector of its model: with another model than the store's
        vectors the garden embeds every fact again in the background, and a search meanwhile misses the rest."""
        timeout = SETTLE_TIMEOUT_S if timeout is None else timeout
        deadline = time.monotonic() + timeout
        while True:
            try:
                health = post(str(self.sock), "health", {})
            except (OSError, RuntimeError, ValueError, http.client.HTTPException) as e:
                raise self.fail(f"no health while it embeds its facts: {e!r}, exit code {self.proc.poll()}") from e
            missing = health.get("vectors_missing")
            if health["dense"] == "ready":
                if missing == 0:
                    return health
                if missing is None:
                    raise self.fail(f"its health has no vectors_missing: {health}")
                if missing == health.get("passages_skipped"):
                    raise self.fail(f"{missing} facts it gave up on have no vector: {health}")
            if time.monotonic() > deadline:
                raise self.fail(f"not ready with a vector of every fact after {timeout:g} s: {health}")
            time.sleep(0.05)

    def search(self, q: str, k: int) -> tuple[dict, float]:
        t0 = time.perf_counter()
        res = post(str(self.sock), "search", {"q": q, "k": k, "private": True, "no_miss": True})
        return res, (time.perf_counter() - t0) * 1000

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGTERM)
            try:
                self.proc.wait(STOP_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)
                self.proc.wait()
        if self.dir is not None:
            shutil.rmtree(self.dir)

    def __exit__(self, *exc):
        self.stop()


def reply_facts(res) -> list[dict] | None:
    """The facts of a search reply, or None when the reply is not `{facts: [fact, ...]}`."""
    facts = res.get("facts") if isinstance(res, dict) else None
    if not isinstance(facts, list):
        return None
    ok = all(isinstance(f, dict) and all(k in f for k in FACT_FIELDS) and isinstance(f["source_ref"], str)
             for f in facts)
    return facts if ok else None


def search_container(g: Garden, qs: list[dict], container: Container, k: int, dest: Path) -> None:
    for q in qs:
        try:
            res, ms = g.search(q["question"], k)
        except (OSError, RuntimeError, ValueError, http.client.HTTPException) as e:
            raise g.fail(f"search of {q['questionId']} failed: {e}") from e
        facts = reply_facts(res)
        if facts is None:
            raise g.fail(f"search of {q['questionId']} replied without facts carrying "
                         f"{', '.join(FACT_FIELDS)}: {json.dumps(res)[:300]}")
        if res.get("lexical_only"):
            raise g.fail(f"search of {q['questionId']} fell back to lexical only")
        facts = [{**f, "_item": container.item(f["source_ref"]), "_latency_ms": ms} for f in facts]
        (dest / q["run"]).mkdir(parents=True, exist_ok=True)
        (dest / q["run"] / f"{q['questionId']}.json").write_text(json.dumps(
            {"questionId": q["questionId"], "question": q["question"], "questionType": q["type"],
             "containerTag": q["container"], "latencyMs": ms, "results": facts}, ensure_ascii=False) + "\n")


def rerun(set_dir: Path, bin_dir: Path, model: Path, selection: Path | None, k: int, out: Path) -> dict:
    """Write the rerun set into `out` (which must not exist) and return its S3 `snapshot.json`."""
    if out.exists():
        raise SystemExit(f"{out} exists")
    snap = SnapshotSet(set_dir)
    s0, s1, s2 = (snap.dir(kind) for kind in ("bench-sources", "bench-archive", "bench-garden"))
    if s0 is None or s1 is None or s2 is None:
        raise SystemExit(f"{set_dir}: the set needs S0, S1 and S2")
    questions = [json.loads(x) for x in (s0 / "questions.jsonl").read_text().splitlines() if x.strip()]
    if selection is not None:
        questions = read_selection(selection, questions)
    version, subject, identity = garden_version(bin_dir)
    binaries = {n: sha256_file(bin_dir / n) for n in ("paseka-garden", "paseka-garden-embed")}
    setting = {"k": k, "no_miss": True, "private": True, "method": "C7 search"}
    inputs = {"parent": snap.name("bench-garden"), "binaries": sha256_bytes(canonical(binaries)),
              "embedder": sha256_file(model), "setting": setting,
              "selection": sha256_file(selection) if selection is not None else None}
    name = snapshot_name(KIND, identity, inputs)
    out.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=f".{out.name}-", dir=out.parent))
    try:
        stage = work / name
        by_tag = {}
        for q in sorted(questions, key=lambda q: (q["container"], q["run"], q["questionId"])):
            by_tag.setdefault(q["container"], []).append(q)
        containers = {}
        for tag, qs in by_tag.items():
            garden = s2 / "containers" / tag / "garden.sqlite3"
            if not garden.is_file():
                raise SystemExit(f"container {tag}: no garden.sqlite3 in S2")
            if not (s1 / "containers" / tag / "items.jsonl").is_file():
                raise SystemExit(f"container {tag}: no items.jsonl in S1")
            container = Container(s1 / "containers" / tag, s2 / "containers" / tag)
            with Garden(tag, garden, bin_dir, model, version) as g:
                search_container(g, qs, container, k, stage / "results")
                containers[tag] = {"questions": len(qs), "dense": g.health["dense"],
                                   "vectors_missing": g.health["vectors_missing"]}
        info = {"identity": identity, "subject": subject, "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                "cassette": None, "stage": "S3", "parent": inputs["parent"], "inputs": inputs,
                "binaries": {"version": version, **binaries},
                "selection": {"file": selection.name, "sha256": inputs["selection"]} if selection else None,
                "containers": containers, "model": None, "cost": None,
                "note": "per question the top k facts with source_ref, _item (the cited turn), score and "
                        "_latency_ms, rerun from the parent garden; no context tokens, no isolated latency"}
        write_snapshot_json(stage, KIND, name, info)
        entries = [s for s in snap.index["snapshots"] if s["kind"] != KIND]
        for s in entries:
            (work / s["name"]).symlink_to((set_dir / s["name"]).resolve())
        after_s2 = 1 + next(i for i, s in enumerate(entries) if s["kind"] == "bench-garden")
        entries.insert(after_s2, {"stage": "S3", "kind": KIND, "name": name, "asset": None, "sha256": None,
                                  "bytes": None, "parent": inputs["parent"],
                                  "inputs_sha256": sha256_bytes(canonical(inputs))})
        (work / "index.json").write_text(json.dumps({**snap.index, "snapshots": entries}, indent=1) + "\n")
        work.rename(out)
    finally:
        if work.exists():
            shutil.rmtree(work)
    return json.loads((out / name / "snapshot.json").read_text())


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="search_rerun.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("--set", required=True, type=Path)
    ap.add_argument("--bin", required=True, type=Path, help="directory holding paseka-garden and paseka-garden-embed")
    ap.add_argument("--model", required=True, type=Path, help="the embedder's model.paseka-infer")
    ap.add_argument("--selection", type=Path, help="question ids, one per line; default every question of S0")
    ap.add_argument("--k", type=int, default=30)
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args(argv)
    t0 = time.monotonic()
    s = rerun(a.set, a.bin, a.model, a.selection, a.k, a.out)
    n = sum(c["questions"] for c in s["containers"].values())
    print(f"{s['name']}: {n} questions in {len(s['containers'])} containers, {time.monotonic() - t0:.1f} s, "
          f"into {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
