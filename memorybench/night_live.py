#!/usr/bin/env python3
"""Stage S2 (night) of a MemoryBench snapshot set run live from its S1 with any paseka build's binaries and a
route of the qb gateway (paseka ADR-0180, run class `model-stage`): the night_replay.py of a new model or prompt.

  night_live.py --set DIR --bin DIR --model FILE --route ALIAS --out DIR [--gateway SOCK] [--only TAG,TAG]
                [--meta RUN_META.json [--run-id ID] [--run-source S]]

Every container of S1 gets a fresh `pstack.py` stack in `--out`/stack (a copy of its S1 archive, no garden, roles
the archive's authors) and one night on `--route`, recorded into a cassette. The engine ends a night when the
gateway fails; it is then run again and goes on from its queue, at most MAX_RESUMES times. A night that ends with
units waiting is followed by another, at most MAX_NIGHTS, as `pstack.py night` does. `--out` becomes a set for
`figures.py --set` and `search_rerun.py --set`: the input's S0 and S1 (linked), the new S2 (gardens, night reports,
cassettes) and `index.json`. Its model is the one the vendor names in every answer (`stop.model`), or the gateway's
`route` event where the stop names none; answers of two models are refused. With `--meta`, the run meta of the input
set, `--out`/meta.json is the meta of this run for `figures.py --meta`: the same data, this run and the model that
answered. A run cut short goes on with the containers left when started again with the same arguments.
"""
import argparse
import collections
import json
import os
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

# `python3 -I` leaves the script's own directory off sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pstack  # noqa: E402
from figures import SnapshotSet  # noqa: E402
from night_replay import BINARIES, KIND, PSTACK, Stack, authors, garden_dir  # noqa: E402
from search_rerun import garden_version  # noqa: E402
from snapshots import canonical, sha256_bytes, sha256_file, snapshot_name, write_snapshot_json  # noqa: E402

MAX_NIGHTS = 4
MAX_RESUMES = 100
RESUME_WAIT_S = 20
# a wait of MAX_RESUMES * RESUME_WAIT_S outlasts neither
REFUSALS = ("gateway bad_request", "gateway quota_exhausted")


def last_total(night: Path) -> dict:
    """The `total` line of the newest night report under `night`/runs, or {}."""
    reports = sorted((night / "runs").glob("*.jsonl"))
    lines = [json.loads(x) for x in reports[-1].read_text().splitlines() if x.strip()] if reports else []
    return next((x for x in reversed(lines) if x.get("type") == "total"), {})


def gateway_error(total: dict) -> str | None:
    """The error of a night the gateway ended and a later one may get past, else None."""
    error = total.get("error") or ""
    if error.startswith(REFUSALS):
        return None
    return error if any(w in error for w in ("gateway", "overloaded", "unavailable")) else None


def turns(cassette: Path) -> collections.Counter:
    """Recorded turns by (the model that answered, stop reason): the one its stop names, else its `route` event."""
    out = collections.Counter()
    for line in cassette.read_text().splitlines():
        events = json.loads(line)["answer"].get("events", [])
        stop = next((e for e in events if e.get("type") == "stop"), None)
        if stop:
            routed = next((e["route"]["model"] for e in events if e.get("type") == "route"), None)
            out[(stop.get("model") or routed, stop.get("reason"))] += 1
    return out


def one_model(counts: collections.Counter, where: str) -> str:
    models = {m for m, _ in counts}
    if len(models) != 1 or None in models:
        raise SystemExit(f"{where}: answered by {sorted(map(str, models))}, not by one named model")
    return models.pop()


def run_nights(stack: Stack, tag: str, cassette: Path, gateway: str) -> tuple[int, int, dict]:
    """Nights of `tag` recorded into `cassette` until no unit waits, at most MAX_NIGHTS; a night the gateway ended goes
    on. The nights, the gateway's failures and the last night's `total`."""
    nights = failures = 0
    while True:
        stack.pstack(["night", tag, "--record", str(cassette)], gateway=gateway)
        total = last_total(stack.cdir(tag) / "night")
        error = gateway_error(total)
        if error:
            failures += 1
            print(f"{tag}: {error}; the night goes on", file=sys.stderr, flush=True)
            if failures > MAX_RESUMES:
                raise SystemExit(f"container {tag}: the gateway failed {failures} nights: {error}")
            time.sleep(RESUME_WAIT_S)
            continue
        nights += 1
        if total.get("error"):
            raise SystemExit(f"container {tag}: the night failed: {total['error']}")
        if not total.get("waiting") or nights >= MAX_NIGHTS:
            return nights, failures, total


def live_container(stack: Stack, tag: str, archive: Path, route: str, gateway: str) -> dict:
    """The night of one container in `stack`, recorded into night/cassette.jsonl of its directory; its outcome."""
    c = stack.cdir(tag)
    if c.exists():
        shutil.rmtree(c)  # a container cut short starts again
    (c / "night").mkdir(parents=True)
    shutil.copyfile(archive, c / "memory.archive")
    os.chmod(c / "memory.archive", 0o600)
    cassette = c / "cassette.jsonl"
    stack.pstack(["up", tag, "--roles", ",".join(authors(archive)), "--route", route], gateway=gateway)
    try:
        nights, failures, total = run_nights(stack, tag, cassette, gateway)
    finally:
        stack.down(tag)
    counts = turns(cassette)
    return {"container": tag, "outcome": "live", "nights": nights, "gateway_failures": failures,
            "waiting": total.get("waiting"), "calls": sum(counts.values()), "model": one_model(counts, tag),
            "stops": dict(collections.Counter(r for _, r in counts.elements())),
            "cassette_sha256": sha256_file(cassette)}


def live(set_dir: Path, bin_dir: Path, model: Path, route: str, out: Path, gateway: str,
         only: list[str] | None = None) -> dict:
    """Runs the containers `out` lacks and, when every one is done, writes the set; the S2's `snapshot.json`."""
    snap = SnapshotSet(set_dir)
    s1 = snap.dir("bench-archive")
    if s1 is None:
        raise SystemExit(f"{set_dir}: the set needs S1")
    if (out / "index.json").exists():
        raise SystemExit(f"{out} holds a finished set")
    version, subject, identity = garden_version(bin_dir)
    binaries = {n: sha256_file(bin_dir / n) for n in BINARIES}
    asked = {"route": route, "binaries": binaries, "embedder": sha256_file(model), "archive": snap.name("bench-archive")}
    (out / "outcomes").mkdir(parents=True, exist_ok=True)
    plan = out / "asked.json"
    if plan.exists() and json.loads(plan.read_text()) != asked:
        raise SystemExit(f"{out} holds a run of another route, build or set")
    plan.write_text(json.dumps(asked, indent=1) + "\n")
    tags = sorted(p.name for p in (s1 / "containers").iterdir() if p.is_dir() and (only is None or p.name in only))
    if only is not None and set(only) - set(tags):
        raise SystemExit(f"--only: {', '.join(sorted(set(only) - set(tags)))} not in {set_dir}")
    todo = [t for t in tags if not (out / "outcomes" / f"{t}.json").exists()]
    if todo:
        root = out / "stack"
        shutil.rmtree(root, ignore_errors=True)
        with Stack(root, bin_dir, model) as stack:
            for tag in todo:
                o = live_container(stack, tag, s1 / "containers" / tag / "memory.archive", route, gateway)
                dest = out / "gardens" / tag
                shutil.rmtree(dest, ignore_errors=True)
                garden_dir(stack, tag, dest)
                shutil.copyfile(stack.cdir(tag) / "cassette.jsonl", dest / "night" / "cassette.jsonl")
                (out / "outcomes" / f"{tag}.json").write_text(json.dumps(o, indent=1) + "\n")
                shutil.rmtree(stack.cdir(tag))
                print(f"{tag}: {o['calls']} calls, {o['nights']} night(s), {o['gateway_failures']} gateway failure(s)",
                      file=sys.stderr, flush=True)
    outcomes = [json.loads((out / "outcomes" / f"{t}.json").read_text()) for t in tags]
    models = {o["model"] for o in outcomes}
    if len(models) != 1:
        raise SystemExit(f"{out}: containers answered by {sorted(models)}, not by one model")
    cassettes = {o["container"]: o["cassette_sha256"] for o in outcomes}
    inputs = {"parent": snap.name("bench-archive"), "binaries": sha256_bytes(canonical(binaries)),
              "embedder": asked["embedder"], "cassette": cassettes, "pstack": sha256_file(PSTACK), "route": route}
    name = snapshot_name(KIND, identity, inputs)
    (out / name).mkdir()
    shutil.move(str(out / "gardens"), str(out / name / "containers"))
    info = {"identity": identity, "subject": subject, "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            "cassette": cassettes, "stage": "S2", "parent": inputs["parent"], "inputs": inputs,
            "binaries": {"version": version, **binaries},
            "containers": {o["container"]: {k: o[k] for k in ("nights", "calls", "gateway_failures", "waiting")}
                           for o in outcomes},
            "model": models.pop(), "cost": None,
            "note": "garden.sqlite3 per container after one live night from S1, its reports and its C4G cassette"}
    write_snapshot_json(out / name, KIND, name, info)
    kept = [s for s in snap.index["snapshots"] if s["kind"] in ("bench-sources", "bench-archive")]
    for s in kept:
        (out / s["name"]).symlink_to((snap.root / s["name"]).resolve())
    kept.append({"stage": "S2", "kind": KIND, "name": name, "asset": None, "sha256": None, "bytes": None,
                 "parent": inputs["parent"], "inputs_sha256": sha256_bytes(canonical(inputs))})
    (out / "index.json").write_text(json.dumps({**snap.index, "snapshots": kept}, indent=1) + "\n")
    shutil.rmtree(out / "stack", ignore_errors=True)
    return json.loads((out / name / "snapshot.json").read_text())


def run_meta(meta: dict, info: dict, route: str, run_id: str, at: str, source: str | None) -> dict:
    """The input set's run `meta` as the meta of this live night: its run, subject and the model that answered."""
    return {**meta, "run": {"id": run_id, "at": at, "class": "model-stage", "source": source, "url": None},
            "subject": {**info["subject"], "identity": info["identity"]},
            "models": {"night": info["model"]}, "night_route": route}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="night_live.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("--set", required=True, type=Path)
    ap.add_argument("--bin", required=True, type=Path, help="directory holding " + ", ".join(BINARIES))
    ap.add_argument("--model", required=True, type=Path, help="the embedder's model.paseka-infer")
    ap.add_argument("--route", required=True, help="the gateway's route of the night's model")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--gateway", default=pstack.GATEWAY, help="the qb gateway's socket")
    ap.add_argument("--only", help="containers to run, comma separated; default every one of S1")
    ap.add_argument("--meta", type=Path, help="the run meta of --set")
    ap.add_argument("--run-id", help="default the name of --out")
    ap.add_argument("--run-source")
    a = ap.parse_args(argv)
    at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    info = live(a.set, a.bin, a.model, a.route, a.out.resolve(), a.gateway, a.only.split(",") if a.only else None)
    if a.meta:
        meta = run_meta(json.loads(a.meta.read_text()), info, a.route, a.run_id or a.out.resolve().name, at, a.run_source)
        (a.out / "meta.json").write_text(json.dumps(meta, indent=1) + "\n")
    print(f"live: {len(info['containers'])} container(s) on {info['model']}; {info['name']} into {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
