#!/usr/bin/env python3
"""Stage S2 (night) of a MemoryBench snapshot set replayed from its S1 and the night cassettes of its
S2 with any paseka build's binaries (paseka ADR-0180 section 3, run class `replay`): no model call.

  night_replay.py --set DIR --bin DIR --model FILE --out DIR

Every container of S1 whose S2 holds `night/cassette.jsonl` gets a fresh `pstack.py` stack in a
temporary root: a copy of its S1 archive, no garden, roles the archive's authors. `pstack.py night
--replay` runs on the cassette until every recorded answer was served; `qb.socket` of every config
of the stack is the replay proxy's own socket. `--out` (a new directory) holds `outcomes/<container>.json`
(`replayed`, `miss` with `<container>.misses.jsonl`, or `no-cassette`). When every container
replayed it is also a set for `figures.py --set`: the replayed `bench-garden` snapshot, `index.json`
naming it as S2 after the input's S0 and S1 (linked), and no later stage. Exit 0 then; otherwise
exit 3 with the line `model-stage needed: <n> container(s) ...`.
"""
import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

# `python3 -I` leaves the script's own directory off sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pstack  # noqa: E402
from figures import SnapshotSet  # noqa: E402
from search_rerun import garden_version  # noqa: E402
from snapshots import canonical, sha256_bytes, sha256_file, snapshot_name, write_snapshot_json  # noqa: E402

KIND = "bench-garden"
PSTACK = Path(pstack.__file__).resolve()
BINARIES = ("paseka-engine", "paseka-memory", "paseka-garden", "paseka-garden-embed")
EXIT_MODEL_STAGE = 3
# a night that serves recorded answers is followed by another while answers wait (the judge asks
# in the night after the one that proposed the facts)
MAX_NIGHTS = 6
SETTLE_TIMEOUT_S = 120.0


class Stack:
    """`pstack.py` stacks with the caller's binaries and embedder: data under `root`, sockets in a
    short temporary directory; every stack is stopped and both are removed on exit."""

    def __init__(self, root: Path, bin_dir: Path, model: Path):
        self.root, self.bin_dir, self.model = root, bin_dir.resolve(), model.resolve()
        self.up_tags: list[str] = []
        self.run = None

    def __enter__(self):
        self.root.mkdir(parents=True)
        (self.root / "bin").symlink_to(self.bin_dir)
        (self.root / "model").mkdir()
        (self.root / "model" / "model.paseka-infer").symlink_to(self.model)
        # a Unix socket path is at most 107 bytes
        self.run = Path(tempfile.mkdtemp(prefix="pst-", dir=os.environ.get("XDG_RUNTIME_DIR") or "/tmp"))
        return self

    def cdir(self, tag: str) -> Path:
        return self.root / "containers" / tag

    def proxy_socket(self, tag: str) -> str:
        return pstack.proxy_socket(tag, str(self.run))

    def pstack(self, args: list[str], gateway: str | None = None) -> tuple[int, dict | None]:
        """Exit status and printed JSON of `pstack.py ARGS`; `gateway` is the container's
        `qb.socket`, by default its replay proxy's socket. Exit 3 is a replay miss or an
        unrecorded turn; any other failure stops with pstack's stderr."""
        tag = args[1]
        env = {**os.environ, "PSTACK_ROOT": str(self.root), "PSTACK_RUN": str(self.run),
               "PSTACK_GATEWAY": gateway or self.proxy_socket(tag),
               "PSTACK_EMBED_MODEL": str(self.root / "model"),
               "PSTACK_ORT": str(self.root / "no-onnxruntime.so")}
        if args[0] == "up":
            self.up_tags.append(tag)
        p = subprocess.run([sys.executable, "-I", str(PSTACK), *args], env=env, capture_output=True, text=True)
        if p.returncode not in (0, EXIT_MODEL_STAGE) or (p.returncode and args[0] != "night"):
            raise SystemExit(f"container {tag}: pstack.py {' '.join(args)} exited {p.returncode}\n"
                             f"{p.stderr[-1500:]}".rstrip())
        return p.returncode, json.loads(p.stdout) if p.stdout.strip() else None

    def settle(self, tag: str) -> None:
        """Waits until `tag`'s garden has a vector and judge hints for every fact: its worker gives
        them in the background, and a night's judge asks only about facts already hinted."""
        sock = os.path.join(pstack.rdir(tag, str(self.run)), "garden.sock")
        deadline = time.monotonic() + SETTLE_TIMEOUT_S
        while True:
            h = pstack.post(sock, "health", {})
            if h.get("vectors_missing") == 0 and h.get("reconcile", {}).get("waiting") == 0:
                return
            if time.monotonic() > deadline:
                raise SystemExit(f"container {tag}: the garden did not settle in {SETTLE_TIMEOUT_S:.0f} s: {h}")
            time.sleep(0.05)

    def down(self, tag: str) -> None:
        self.pstack(["down", tag])
        self.up_tags.remove(tag)

    def __exit__(self, *exc):
        try:
            for tag in list(self.up_tags):
                self.down(tag)
        finally:
            if self.run is not None:
                shutil.rmtree(self.run)
            shutil.rmtree(self.root)


def authors(archive: Path) -> list[str]:
    """The night's roles for an archive: every `who` of its entries, then user and assistant."""
    con = sqlite3.connect(f"file:{archive}?mode=ro&immutable=1", uri=True)
    try:
        who = [w for (w,) in con.execute("SELECT who FROM entries WHERE who IS NOT NULL ORDER BY rowid")]
    finally:
        con.close()
    return list(dict.fromkeys(who + ["user", "assistant"]))


def night_calls(container: Path) -> int:
    """Model calls of every night run of a container, from its night reports."""
    calls = 0
    for rep in sorted((container / "night" / "runs").glob("*.jsonl")):
        for line in rep.read_text().splitlines():
            o = json.loads(line)
            if o.get("type") == "total":
                calls += o["calls"]
    return calls


def restore(stack: Stack, tag: str, archive: Path) -> None:
    """Starts `tag` in `stack` on a copy of its S1 `archive` and no garden."""
    c = stack.cdir(tag)
    (c / "night").mkdir(parents=True)
    shutil.copyfile(archive, c / "memory.archive")
    os.chmod(c / "memory.archive", 0o600)
    stack.pstack(["up", tag, "--roles", ",".join(authors(archive))])


def replay_container(stack: Stack, tag: str, archive: Path, cassette: Path, outcomes: Path) -> dict:
    """Replays the night of one container in `stack`; its outcome, the misses copied into `outcomes`."""
    c = stack.cdir(tag)
    restore(stack, tag, archive)
    recorded = sum(1 for _ in open(cassette))
    nights, served = [], 0
    outcome = {"container": tag, "cassette_sha256": sha256_file(cassette), "recorded": recorded}
    try:
        while len(nights) < MAX_NIGHTS:
            stack.settle(tag)
            code, out = stack.pstack(["night", tag, "--replay", str(cassette)])
            nights.append({"runs": [{k: r[k] for k in ("exit", "waiting")} for r in out["runs"]],
                           "misses": out["proxy"]["misses"]})
            if code == EXIT_MODEL_STAGE:
                shutil.copyfile(out["proxy"]["misses_file"], outcomes / f"{tag}.misses.jsonl")
                return {**outcome, "outcome": "miss", "misses": out["proxy"]["misses"],
                        "misses_file": f"{tag}.misses.jsonl", "nights": nights}
            before, served = served, night_calls(c)
            if served >= recorded or served == before:
                break
    finally:
        stack.down(tag)
    outcome = {**outcome, "served": served, "nights": nights}
    if served < recorded:
        # the release asked fewer turns than the recorded night: not the recorded night either
        return {**outcome, "outcome": "miss", "misses": 0, "unasked": recorded - served}
    return {**outcome, "outcome": "replayed"}


def garden_dir(stack: Stack, tag: str, dest: Path, cassette: Path) -> None:
    """The replayed garden of `tag` (WAL checkpointed), its night state and the cassette, into `dest`."""
    c = stack.cdir(tag)
    con = sqlite3.connect(c / "garden.sqlite3")
    try:
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        con.close()
    (dest / "night" / "runs").mkdir(parents=True)
    shutil.copyfile(c / "garden.sqlite3", dest / "garden.sqlite3")
    if (c / "night" / "cursor.json").exists():
        shutil.copyfile(c / "night" / "cursor.json", dest / "night" / "cursor.json")
    for rep in sorted((c / "night" / "runs").glob("*.jsonl")):
        shutil.copyfile(rep, dest / "night" / "runs" / rep.name)
    shutil.copyfile(cassette, dest / "night" / "cassette.jsonl")


def write_set(snap: SnapshotSet, stack: Stack, outcomes: list[dict], cassettes: dict, bin_dir: Path,
              model: Path, work: Path) -> str:
    """The replayed S2 of every container in `stack`, links to the input's S0 and S1 and the set's
    `index.json`, into `work`; the S2's name."""
    version, subject, identity = garden_version(bin_dir)
    binaries = {n: sha256_file(bin_dir / n) for n in BINARIES}
    recorded = snap.info(KIND)
    cassette_sha = {o["container"]: o["cassette_sha256"] for o in outcomes}
    inputs = {"parent": snap.name("bench-archive"), "binaries": sha256_bytes(canonical(binaries)),
              "embedder": sha256_file(model), "cassette": cassette_sha, "pstack": sha256_file(PSTACK),
              "replay": True}
    name = snapshot_name(KIND, identity, inputs)
    for tag in cassette_sha:
        garden_dir(stack, tag, work / name / "containers" / tag, cassettes[tag])
    info = {"identity": identity, "subject": subject, "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            "cassette": cassette_sha, "replay": True, "stage": "S2", "parent": inputs["parent"],
            "inputs": inputs, "binaries": {"version": version, **binaries},
            "recorded": {"snapshot": recorded["name"], "subject": recorded["subject"]},
            "containers": {o["container"]: {"nights": len(o["nights"]), "calls": o["served"]} for o in outcomes},
            "model": recorded["model"], "cost": None,
            "note": "garden.sqlite3 per container after the night replayed from S1 and the recorded night's "
                    "C4G cassette with these binaries, WAL checkpointed; the replayed night's reports and the "
                    "cassette. No model call, no tokens spent"}
    write_snapshot_json(work / name, KIND, name, info)
    # S3 to S5 descend from the recorded garden, not from this one
    kept = [s for s in snap.index["snapshots"] if s["kind"] in ("bench-sources", "bench-archive")]
    for s in kept:
        (work / s["name"]).symlink_to((snap.root / s["name"]).resolve())
    kept.append({"stage": "S2", "kind": KIND, "name": name, "asset": None, "sha256": None, "bytes": None,
                 "parent": inputs["parent"], "inputs_sha256": sha256_bytes(canonical(inputs))})
    (work / "index.json").write_text(json.dumps({**snap.index, "snapshots": kept}, indent=1) + "\n")
    return name


def replay(set_dir: Path, bin_dir: Path, model: Path, out: Path) -> tuple[list[dict], dict | None]:
    """Writes `out` (which must not exist): the outcome of every S1 container and, when all
    replayed, the set with the replayed S2. Returns the outcomes and the S2 `snapshot.json`."""
    if out.exists():
        raise SystemExit(f"{out} exists")
    snap = SnapshotSet(set_dir)
    s1, s2 = snap.dir("bench-archive"), snap.dir(KIND)
    if s1 is None:
        raise SystemExit(f"{set_dir}: the set needs S1")
    tags = sorted(p.name for p in (s1 / "containers").iterdir() if p.is_dir())
    cassettes = {t: s2 / "containers" / t / "night" / "cassette.jsonl" for t in tags} if s2 else {}
    cassettes = {t: p for t, p in cassettes.items() if p.is_file()}
    out.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=f".{out.name}-", dir=out.parent))
    name = None
    try:
        (work / "outcomes").mkdir()
        outcomes = []
        with Stack(work / "stack", bin_dir, model) as stack:
            for tag in tags:
                if tag in cassettes:
                    o = replay_container(stack, tag, s1 / "containers" / tag / "memory.archive", cassettes[tag],
                                         work / "outcomes")
                else:
                    o = {"container": tag, "outcome": "no-cassette"}
                (work / "outcomes" / f"{tag}.json").write_text(json.dumps(o, indent=1) + "\n")
                outcomes.append(o)
            if all(o["outcome"] == "replayed" for o in outcomes):
                name = write_set(snap, stack, outcomes, cassettes, bin_dir, model, work)
        work.rename(out)
    finally:
        if work.exists():
            shutil.rmtree(work)
    return outcomes, None if name is None else json.loads((out / name / "snapshot.json").read_text())


def summary(outcomes: list[dict], info: dict | None, out: Path) -> str:
    if info is not None:
        return f"replayed: {len(outcomes)} container(s), 0 misses; {info['name']} into {out}"
    by = {k: sum(1 for o in outcomes if o["outcome"] == k) for k in ("miss", "no-cassette")}
    return (f"model-stage needed: {by['miss'] + by['no-cassette']} container(s) of {len(outcomes)} "
            f"({by['miss']} miss, {by['no-cassette']} no-cassette); outcomes in {out / 'outcomes'}")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="night_replay.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("--set", required=True, type=Path)
    ap.add_argument("--bin", required=True, type=Path,
                    help="directory holding " + ", ".join(BINARIES))
    ap.add_argument("--model", required=True, type=Path, help="the embedder's model.paseka-infer")
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args(argv)
    outcomes, info = replay(a.set, a.bin, a.model, a.out)
    print(summary(outcomes, info, a.out))
    return 0 if info is not None else EXIT_MODEL_STAGE


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
