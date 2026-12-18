#!/usr/bin/env python3
"""Stages S0 and S1 of a raw export slice (paseka ADR-0180): the slice goes into an isolated
`paseka-memory` archive through Paseka's connector runner, one custom `cli` connector per source
kind (paseka ADR-0193) and the native `gmail` and `calendar` connectors (paseka ADR-0191), never
through `paseka-memory import`.

  slice_import.py --slice DIR --bin DIR --expected FILE --work DIR --out ASSETS_DIR --paseka-commit SHA

BIN holds the binaries of `BINARIES`, `paseka-connectors-https` built with `connectors-loopback-http`.
A `pstack.py` stack in WORK starts `paseka-memory` alone. Each kind of `slice_export.py` is
registered as `connector_custom_add` registers one (directory, own copy of the wrapper, the recipe
of `slice/recipes/`, the marker `custom`) with the owner's `read` grant on DIR only. `gmail` and
`calendar` hold the grant of a synthetic stash, and their holder's calls go to `slice_google.py`
serving DIR's `mail/` and `calendar/`. `paseka-connectors run` runs each connector twice. Exit 1
when a run is not `ok`, the second run stores anything, or the archive's items differ from the
lines of FILE (`source`, `external_id`, `who`, `at`, `text`). Otherwise ASSETS_DIR gets S0
`bench-sources` (the slice's files) and S1 `bench-archive` (`memory.archive` without the put clock
and `items.jsonl`: archive id -> source record), named and described as `snapshots.py` does, with
`index.json`.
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
from pathlib import Path

# `python3 -I` leaves the script's own directory off sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pstack  # noqa: E402
import slice_export  # noqa: E402
import slice_google  # noqa: E402
from night_replay import Stack  # noqa: E402
from snapshots import SET_KIND, canonical, finish, sha256_bytes, sha256_file, snapshot_name  # noqa: E402
from stash_seal import write_stash  # noqa: E402
from synthetic import copy_without_put_clock  # noqa: E402

HERE = Path(__file__).resolve().parent
RECIPES = HERE / "slice" / "recipes"
EXPORT = HERE / "slice_export.py"
GOOGLE_FAKE = HERE / "slice_google.py"
BINARIES = ("paseka-connectors", "paseka-connector-custom", "paseka-memory", "paseka-connectors-https",
            "paseka-connector-gmail", "paseka-connector-calendar")
CONNECTORS = {kind: f"slice-{kind}" for kind in slice_export.KINDS}
# The native connectors by name, as paseka ADR-0191 names their manifests and archive sources.
GOOGLE = {"gmail": "paseka-connector-gmail", "calendar": "paseka-connector-calendar"}
TAG = "slice"
SET = "slice-import"
# Under /usr, the only absolute program path a run's Landlock rules let it execute.
PYTHON = "/usr/bin/python3"
RUN_TIMEOUT = 300
NOTICE = """# Licences of this snapshot set

The slice is synthetic text about fictional people, written for paseka-evals, dedicated to the
public domain (CC0-1.0). No data of a Paseka user is in this set.
"""


def register(connectors: Path, kind: str, slice_dir: Path, custom: Path) -> None:
    """The custom `cli` connector of `kind` in `connectors`, laid out as `connector_custom_add`
    and `connector_custom_recipe` leave it, the marker written last."""
    d = connectors / CONNECTORS[kind]
    (d / "bin").mkdir(parents=True)
    shutil.copy2(custom, d / "bin" / "paseka-connector-custom")
    shutil.copyfile(EXPORT, d / "bin" / EXPORT.name)
    shutil.copyfile(RECIPES / f"{kind}.json", d / "recipe.json")
    command = ["bin/paseka-connector-custom", "--kind", "cli", "--recipe", str(d / "recipe.json"), "--",
               PYTHON, "-I", str(d / "bin" / EXPORT.name), str(slice_dir), kind]
    (d / "connector.json").write_text(json.dumps({
        "name": CONNECTORS[kind], "version": "0.1.0", "contract": "0.1.0", "transport": "mcp",
        "command": command, "schedule": {"every": 3600}, "source": {"addresses": []}}, indent=1) + "\n")
    (d / "custom").touch()


def register_google(connectors: Path, name: str, program: Path) -> None:
    """The native connector `name` in `connectors` with its own copy of `program`, its manifest
    as paseka ADR-0191 gives it."""
    d = connectors / name
    (d / "bin").mkdir(parents=True)
    shutil.copy2(program, d / "bin" / program.name)
    (d / "connector.json").write_text(json.dumps({
        "name": name, "version": "0.0.1", "contract": "0.4.0", "transport": "stdio",
        "command": [f"bin/{program.name}"], "schedule": {"every": 900}, "source": {"addresses": []},
        "key": "google"}, indent=1) + "\n")


def runner_config(memory_socket: Path, work: Path, run_dir: Path, slice_dir: Path) -> str:
    owner = "".join(f'\n[connectors.{name}]\nread = "{slice_dir}"\n' for name in CONNECTORS.values())
    owner += "".join(f'\n[connectors.{name}]\nsecrets = "{",".join(slice_google.SECRETS)}"\n' for name in GOOGLE)
    # A registered custom connector runs without `enabled`; a native one only when it is listed.
    return (f'[memory]\nsocket = "{memory_socket}"\n\n[stash]\ndir = "{work / "stash"}"\n\n'
            f'[connectors]\ndir = "{work / "connectors"}"\nstate = "{work / "state"}"\n'
            f'log = "{work / "connectors.log"}"\nrun_dir = "{run_dir}"\nenabled = "{",".join(GOOGLE)}"\n' + owner)


def run(bin_dir: Path, config: Path, log: Path, name: str, google_port: int) -> dict:
    """The record of one `paseka-connectors run NAME`, the holder's calls sent to the fake Google
    on `google_port`; a run that is not `ok` stops with it."""
    env = {**os.environ, "PASEKA_CONNECTORS_HTTPS_LOOPBACK": f"127.0.0.1:{google_port}"}
    p = subprocess.run([bin_dir / "paseka-connectors", "run", name, "--config", config],
                       capture_output=True, text=True, timeout=RUN_TIMEOUT, env=env)
    records = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
    mine = [r for r in records if r["connector"] == name]
    if not mine:
        raise SystemExit(f"{name}: no run record; exit {p.returncode}: {p.stderr.strip()}")
    record = mine[-1]
    if p.returncode != 0 or record["outcome"] != "ok":
        raise SystemExit(f"{name}: exit {p.returncode}, outcome {record['outcome']}, code {record.get('code')}: "
                         f"{record.get('stderr', '').strip()} {p.stderr.strip()}".rstrip())
    return record


def archived(archive: Path) -> list[dict]:
    """Every entry of `archive` in put order with its id, `who`, `at` and text."""
    con = sqlite3.connect(archive)
    try:
        rows = con.execute("SELECT e.source, e.external_id, e.id, e.who, e.at, f.text FROM entries e "
                           "JOIN blobs b ON b.id = e.id LEFT JOIN item_fts f ON f.rowid = b.row "
                           "ORDER BY e.rowid").fetchall()
    finally:
        con.close()
    return [dict(zip(("source", "external_id", "id", "who", "at", "text"), r)) for r in rows]


def mismatches(expected: list[dict], items: list[dict]) -> list[str]:
    """Why the archive's `items` are not the `expected` ones: each missing, unexpected or
    differing item with its field."""
    want = {(e["source"], e["external_id"]): e for e in expected}
    got = {(i["source"], i["external_id"]): i for i in items}
    out = [f"missing {s} {x}" for s, x in want if (s, x) not in got]
    out += [f"unexpected {s} {x}" for s, x in got if (s, x) not in want]
    for key in want.keys() & got.keys():
        for field in ("who", "at", "text"):
            if want[key][field] != got[key][field]:
                out.append(f"{key[0]} {key[1]}: {field} {got[key][field]!r}, expected {want[key][field]!r}")
    return sorted(out)


def build_sources(slice_dir: Path, d: Path) -> dict:
    files = {p.relative_to(slice_dir).as_posix(): sha256_file(p)
             for p in sorted(x for x in slice_dir.rglob("*") if x.is_file())}
    shutil.copytree(slice_dir, d / "slice")
    return {"slice": sha256_bytes(canonical(files))}


def slice_records(slice_dir: Path) -> dict[tuple[str, str], dict]:
    """Per `(archive source, external id)` of the slice the record its item comes from."""
    records = {(CONNECTORS[k], e["id"]): e["record"]
               for k in slice_export.KINDS for e in slice_export.export(slice_dir, k)["entries"]}
    records.update(slice_google.records(slice_dir))
    return records


def build_archive(archive: Path, items: list[dict], records: dict[tuple[str, str], dict], d: Path) -> None:
    """`memory.archive` without the put clock and `items.jsonl`: per archive entry its id and
    the slice record of `records` it came from."""
    dest = d / "containers" / TAG
    dest.mkdir(parents=True)
    copy_without_put_clock(archive, dest / "memory.archive")
    with open(dest / "items.jsonl", "w") as f:
        for i in items:
            f.write(json.dumps({"source": i["source"], "external_id": i["external_id"], "id": i["id"],
                                "record": records[(i["source"], i["external_id"])]}, ensure_ascii=False) + "\n")


def archive_inputs(parent: str, bin_dir: Path, commit: str) -> dict:
    """The inputs of an S1 put through the connectors: its S0, the paseka commit, the binaries,
    the export program, the fake Google and the recipes."""
    return {"parent": parent, "paseka_commit": commit,
            "binaries": sha256_bytes(canonical({n: sha256_file(bin_dir / n) for n in BINARIES})),
            "export": sha256_file(EXPORT), "google_fake": sha256_file(GOOGLE_FAKE),
            "recipes": {k: sha256_file(RECIPES / f"{k}.json") for k in slice_export.KINDS}}


def write_set(slice_dir: Path, bin_dir: Path, commit: str, archive: Path, items: list[dict], out: Path) -> dict:
    subject = {"release": None, "commit": commit}
    identity = f"paseka-{commit[:8]}"
    common = {"subject": subject, "run": SET, "date": None, "cassette": None, "model": None, "cost": None}
    out.mkdir(parents=True, exist_ok=True)
    entries = []
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        tmp = Path(tmp)
        d0 = tmp / "S0"
        d0.mkdir()
        inputs0 = build_sources(slice_dir, d0)
        n0 = snapshot_name("bench-sources", "data", inputs0)
        entries.append({"stage": "S0", **finish(d0, "bench-sources", n0, {
            **common, "identity": "data", "subject": {"release": None, "commit": None}, "stage": "S0",
            "parent": None, "inputs": inputs0,
            "note": "the raw export slice: telegram/, voice/, notes/, mail/, calendar/"}, out)})

        d1 = tmp / "S1"
        build_archive(archive, items, slice_records(slice_dir), d1)
        inputs1 = archive_inputs(n0, bin_dir, commit)
        n1 = snapshot_name("bench-archive", identity, inputs1)
        entries.append({"stage": "S1", **finish(d1, "bench-archive", n1, {
            **common, "identity": identity, "stage": "S1", "parent": n0, "inputs": inputs1,
            "note": "memory.archive (one item per message, transcript, note, mail and event, put by "
                    "paseka-connectors through paseka-connector-custom --kind cli and through "
                    "paseka-connector-gmail and paseka-connector-calendar against slice_google.py; "
                    "put_at = at) and items.jsonl: archive id -> slice record"}, out)})
    notice = out / "NOTICE.md"
    notice.write_text(NOTICE)
    index = {"kind": SET_KIND, "version": 1, "set": SET, "release": None,
             "builder": {"name": "paseka-evals memorybench/slice_import.py", "commit": None},
             "subject": subject, "identity": identity, "licences": "NOTICE.md",
             "notice_sha256": sha256_file(notice), "snapshots": entries}
    (out / "index.json").write_text(json.dumps(index, indent=1) + "\n")
    return index


def connectors(stack: Stack, bin_dir: Path, slice_dir: Path) -> tuple[Path, Path, list[str]]:
    """Registers every connector of `slice_dir` for the archive of `TAG` in `stack`; the runner's
    config, its log and the connectors' names."""
    work = stack.root / "connectors-work"
    (work / "connectors").mkdir(parents=True)
    for kind in slice_export.KINDS:
        register(work / "connectors", kind, slice_dir, bin_dir / "paseka-connector-custom")
    for name, program in GOOGLE.items():
        register_google(work / "connectors", name, bin_dir / program)
    write_stash(work / "stash", slice_google.SECRETS)
    config = work / "paseka.toml"
    config.write_text(runner_config(Path(pstack.rdir(TAG, str(stack.run))) / "memory.sock", work,
                                    stack.run / "c", slice_dir))
    return config, work / "connectors.log", [*CONNECTORS.values(), *GOOGLE]


def import_slice(slice_dir: Path, bin_dir: Path, expected: list[dict], work: Path, out: Path, commit: str) -> dict:
    """Runs every connector twice into a fresh archive, checks it and writes the set; the runs'
    counts and the snapshot names."""
    with slice_google.FakeGoogle(slice_dir) as google, Stack(work / "stack", bin_dir, None) as stack:
        stack.pstack(["up", TAG, "--services", "memory"])
        config, log, names = connectors(stack, bin_dir, slice_dir)
        runs = {name: [run(bin_dir, config, log, name, google.port)] for name in names}
        # a run's unit and broker socket are named by its connector and Unix second
        time.sleep(1.1)
        for name in names:
            runs[name].append(run(bin_dir, config, log, name, google.port))
        stack.down(TAG)
        archive = stack.cdir(TAG) / "memory.archive"
        items = archived(archive)
        counts = {n: [{k: r[k] for k in ("stored", "duplicate", "conflict", "cursor_moved")} for r in rs]
                  for n, rs in runs.items()}
        wrong = mismatches(expected, items)
        first = sum(rs[0]["stored"] for rs in runs.values())
        wrong += [f"{n}: the second run stored {rs[1]['stored']}" for n, rs in runs.items() if rs[1]["stored"]]
        if len(items) != first:
            wrong.append(f"the archive holds {len(items)} items, the first runs stored {first}")
        if wrong:
            raise SystemExit("slice_import.py: " + "; ".join(wrong) + f"\nruns: {json.dumps(counts)}")
        index = write_set(slice_dir, bin_dir, commit, archive, items, out)
    return {"items": len(items), "runs": counts, "snapshots": {s["stage"]: s["name"] for s in index["snapshots"]}}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="slice_import.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("--slice", required=True, type=Path)
    ap.add_argument("--bin", required=True, type=Path, help="directory holding " + ", ".join(BINARIES))
    ap.add_argument("--expected", required=True, type=Path)
    ap.add_argument("--work", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--paseka-commit", required=True)
    a = ap.parse_args(argv)
    expected = [json.loads(x) for x in a.expected.read_text().splitlines()]
    result = import_slice(a.slice.resolve(), a.bin.resolve(), expected, a.work.resolve(), a.out, a.paseka_commit)
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
