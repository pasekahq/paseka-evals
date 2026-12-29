#!/usr/bin/env python3
"""Publish a snapshot set as a paseka-evals pre-release and fetch it back by its pin.

  publish.py fetch    (--pin FILE | --pin-line LINE) --dest DIR [--base-url URL]
  publish.py run-meta --set DIR [--runs DIR]
  publish.py publish  --assets DIR [--dry-run] [--api-url URL]

A pin is one line `<repo> <tag> <sha256 of index.json>`, in a file or given as the line. `fetch`
downloads `index.json`, `NOTICE.md` and every asset from `<base-url>/<repo>/releases/download/<tag>/`,
checks each against the pin and the index, and extracts the set into DIR, a new directory, or leaves
nothing behind. `run-meta` prints the path of the fetched set's run meta, `<runs>/<index set>.json`.
`publish` checks the assets, `NOTICE.md` and the datasets' licences, refuses a tag that exists,
runs `gh release create --prerelease` and prints the set's pin line.
"""
import argparse
import hashlib
import http.client
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path
from typing import NamedTuple

# `python3 -I` leaves the script's own directory off sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from snapshots import SET_KIND, extract, sha256_file  # noqa: E402

GITHUB = "https://github.com"
GITHUB_API = "https://api.github.com"
RUNS = Path(__file__).resolve().parent / "runs"
MAX_INDEX_BYTES = 1 << 20
REPO_RE = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+")
TAG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
SHA256_RE = re.compile(r"[0-9a-f]{64}")

# SPDX id -> the name NOTICE.md gives it. Each allows sharing the data and what is derived from it;
# a no-derivatives licence is absent because every stage after S0 is derived.
SHAREABLE_LICENCES = {
    "CC0-1.0": "CC0 1.0",
    "CC-BY-4.0": "CC BY 4.0",
    "CC-BY-SA-4.0": "CC BY-SA 4.0",
    "CC-BY-NC-4.0": "CC BY-NC 4.0",
    "CC-BY-NC-SA-4.0": "CC BY-NC-SA 4.0",
    "MIT": "MIT",
    "Apache-2.0": "Apache 2.0",
    "BSD-2-Clause": "BSD 2-Clause",
    "BSD-3-Clause": "BSD 3-Clause",
}


class Pin(NamedTuple):
    repo: str
    tag: str
    index_sha256: str

    def line(self) -> str:
        return f"{self.repo} {self.tag} {self.index_sha256}"


def parse_pin(text: str, where: str) -> Pin:
    """The pin in `text`, read from `where` (named by every error): exactly one line of repo, tag and
    the lowercase sha256 of `index.json`."""
    lines = text.splitlines()
    if len(lines) != 1:
        raise SystemExit(f"{where}: a pin is one line `<repo> <tag> <sha256>`, found {len(lines)} lines")
    fields = lines[0].split(" ")
    if len(fields) != 3:
        raise SystemExit(f"{where}: a pin line has 3 fields `<repo> <tag> <sha256>`, found {len(fields)}: "
                         f"{lines[0]!r}")
    return checked_pin(Pin(*fields), where)


def checked_pin(pin: Pin, where: Path | str) -> Pin:
    if not REPO_RE.fullmatch(pin.repo):
        raise SystemExit(f"{where}: repository {pin.repo!r} is not `<owner>/<name>`")
    if not TAG_RE.fullmatch(pin.tag):
        raise SystemExit(f"{where}: tag {pin.tag!r} is not a release tag")
    if not SHA256_RE.fullmatch(pin.index_sha256):
        if SHA256_RE.fullmatch(pin.index_sha256.lower()):
            raise SystemExit(f"{where}: sha256 {pin.index_sha256!r} has uppercase digits")
        raise SystemExit(f"{where}: sha256 {pin.index_sha256!r} is not 64 lowercase hex digits")
    return pin


# --- fetch ---

def download(url: str, dest: Path, limit: int, label: str) -> tuple[str, int]:
    """Write `url` to `dest`, refusing more than `limit` bytes; its sha256 and size."""
    h = hashlib.sha256()
    n = 0
    try:
        with urllib.request.urlopen(url, timeout=60) as r, open(dest, "wb") as f:
            while chunk := r.read(1 << 20):
                n += len(chunk)
                if n > limit:
                    raise SystemExit(f"{label}: more than {limit} bytes at {url}")
                h.update(chunk)
                f.write(chunk)
    except (OSError, http.client.HTTPException) as e:
        raise SystemExit(f"{label}: download of {url} failed: {e}") from e
    return h.hexdigest(), n


def check_download(url: str, dest: Path, sha256: str, size: int, label: str) -> None:
    got_sha, got_size = download(url, dest, size, label)
    if got_size != size:
        raise SystemExit(f"{label}: {got_size} bytes, the index says {size}")
    if got_sha != sha256:
        raise SystemExit(f"{label}: sha256 {got_sha} is not the index's {sha256}")


def plain_name(name: str, field: str) -> str:
    if name != Path(name).name or name in ("", ".", ".."):
        raise SystemExit(f"index.json: {field} {name!r} is not a plain file name")
    return name


def fetch(pin: Pin, dest: Path, base_url: str) -> dict:
    """Download the pinned set and extract it into `dest`, a new directory; its index."""
    if dest.exists():
        raise SystemExit(f"{dest} exists; fetch writes a new directory")
    url = f"{base_url.rstrip('/')}/{pin.repo}/releases/download/{pin.tag}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{dest.name}.", dir=dest.parent))
    try:
        assets = staging / "assets"
        assets.mkdir()
        index_path = assets / "index.json"
        got, _ = download(f"{url}/index.json", index_path, MAX_INDEX_BYTES, "index.json")
        if got != pin.index_sha256:
            raise SystemExit(f"index.json: sha256 {got} is not the pin's {pin.index_sha256}")
        index = json.loads(index_path.read_text())
        if index["kind"] != SET_KIND:
            raise SystemExit(f"index.json: kind {index['kind']!r} is not {SET_KIND!r}")
        if index["release"] != {"repo": pin.repo, "tag": pin.tag}:
            raise SystemExit(f"index.json: release {index['release']} is not the pin's {pin.repo} {pin.tag}")
        notice = assets / "NOTICE.md"
        got, _ = download(f"{url}/NOTICE.md", notice, MAX_INDEX_BYTES, "NOTICE.md")
        if got != index["notice_sha256"]:
            raise SystemExit(f"NOTICE.md: sha256 {got} is not the index's {index['notice_sha256']}")
        for s in index["snapshots"]:
            name = plain_name(s["asset"], "asset")
            check_download(f"{url}/{name}", assets / name, s["sha256"], s["bytes"], name)
        out = staging / "set"
        extract(index_path, assets, out)
        shutil.copyfile(notice, out / "NOTICE.md")
        out.rename(dest)
    finally:
        shutil.rmtree(staging)
    return index


def run_meta(set_dir: Path, runs: Path) -> Path:
    """The run meta of the set extracted in `set_dir`: `<runs>/<name>.json`, `name` its index's `run_meta` or,
    without one, its `set`."""
    index = json.loads((set_dir / "index.json").read_text())
    # a derived set (snapshots.py derive) names the run meta of the set its first stages come from
    name = plain_name(index.get("run_meta") or index["set"], "set")
    meta = runs / f"{name}.json"
    if not meta.is_file():
        raise SystemExit(f"{set_dir / 'index.json'}: set {name} has no run meta, {meta} is missing")
    return meta


# --- publish ---

def check_assets(assets: Path, index: dict) -> None:
    for s in index["snapshots"]:
        path = assets / plain_name(s["asset"], "asset")
        if not path.is_file():
            raise SystemExit(f"{path}: missing")
        size = path.stat().st_size
        if size != s["bytes"]:
            raise SystemExit(f"{path}: {size} bytes, the index says {s['bytes']}")
        got = sha256_file(path)
        if got != s["sha256"]:
            raise SystemExit(f"{path}: sha256 {got} is not the index's {s['sha256']}")


def check_notice(assets: Path, index: dict) -> str:
    """The text of `NOTICE.md`, whose sha256 is the index's."""
    path = assets / "NOTICE.md"
    if not path.is_file():
        raise SystemExit(f"{path}: missing")
    got = sha256_file(path)
    if got != index["notice_sha256"]:
        raise SystemExit(f"{path}: sha256 {got} is not the index's notice_sha256 {index['notice_sha256']}")
    return path.read_text()


def read_sources(assets: Path, index: dict) -> dict:
    """`sources.json` of the set's S0 asset."""
    s0 = [s for s in index["snapshots"] if s["stage"] == "S0"]
    if len(s0) != 1:
        raise SystemExit(f"{assets / 'index.json'}: {len(s0)} S0 snapshots, expected 1")
    with tarfile.open(assets / s0[0]["asset"], "r:gz") as tar:
        member = tar.extractfile("sources.json")
        if member is None:
            raise SystemExit(f"{s0[0]['asset']}: sources.json is not a file")
        return json.load(member)


def names(heading: str, name: str) -> bool:
    """Whether `heading` has `name` as whole words, in any case: `MIT` is not in `Summit`, nor in `MIT-0`,
    another licence."""
    return re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", heading, re.IGNORECASE) is not None


def check_licences(sources: dict, notice: str) -> list[tuple[str, str, str]]:
    """(dataset, licence, url) of every dataset; each licence shareable and named with its dataset
    in a `## ` heading of NOTICE.md."""
    headings = [line for line in notice.splitlines() if line.startswith("## ")]
    out = []
    for ds_id, ds in sorted(sources["datasets"].items()):
        licence = ds.get("licence")
        if licence not in SHAREABLE_LICENCES:
            raise SystemExit(f"S0 sources.json: dataset {ds_id} has licence {licence!r}, not one that "
                             f"allows sharing: {', '.join(SHAREABLE_LICENCES)}")
        if not any(names(h, ds_id) and (names(h, licence) or names(h, SHAREABLE_LICENCES[licence]))
                   for h in headings):
            raise SystemExit(f"NOTICE.md: no `## ` heading names dataset {ds_id} with its licence "
                             f"{SHAREABLE_LICENCES[licence]} ({licence})")
        out.append((ds_id, licence, ds["url"]))
    return out


def gh(*args: str) -> str:
    done = subprocess.run(["gh", *args], capture_output=True, text=True)
    if done.returncode != 0:
        raise SystemExit(f"gh {shlex.join(args)} failed ({done.returncode}): {done.stderr.strip()}")
    return done.stdout


def check_tag_absent(api_url: str, repo: str, tag: str) -> None:
    """Refuse a tag the repository has. A public repository needs no login; with GH_TOKEN set (a workflow's
    token) the lookup carries it, so it does not share the runner address's 60 unauthenticated calls an hour."""
    url = f"{api_url.rstrip('/')}/repos/{repo}/git/matching-refs/tags/{tag}"
    headers = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GH_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['GH_TOKEN']}"
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=60) as r:
            refs = json.load(r)
    except (OSError, http.client.HTTPException) as e:
        raise SystemExit(f"tag {tag}: the lookup {url} failed: {e}") from e
    if any(r["ref"] == f"refs/tags/{tag}" for r in refs):
        raise SystemExit(f"tag {tag} exists in {repo}; a published set is never replaced")


def release_notes(index: dict, pin: Pin, licences: list[tuple[str, str, str]]) -> str:
    lines = [f"Snapshot set {index['set']}: {len(index['snapshots'])} stage snapshots, index.json and NOTICE.md.",
             "", f"Pin: `{pin.line()}`", "", "Dataset licences:"]
    lines += [f"- {ds}: {SHAREABLE_LICENCES[lic]} ({lic}), {url}" for ds, lic, url in licences]
    lines += ["", "Attribution and the licence terms of each piece: NOTICE.md."]
    return "\n".join(lines) + "\n"


def publish(assets: Path, dry_run: bool, api_url: str) -> Pin:
    """Check the set in `assets`, then create its pre-release unless `dry_run`; the set's pin."""
    index_path = assets / "index.json"
    index = json.loads(index_path.read_text())
    if index["kind"] != SET_KIND:
        raise SystemExit(f"{index_path}: kind {index['kind']!r} is not {SET_KIND!r}")
    repo, tag = index["release"]["repo"], index["release"]["tag"]
    pin = checked_pin(Pin(repo, tag, sha256_file(index_path)), index_path)
    check_assets(assets, index)
    print(f"assets: {len(index['snapshots'])} match the index's sha256 and bytes")
    notice = check_notice(assets, index)
    print(f"NOTICE.md: sha256 {index['notice_sha256']} is the index's")
    licences = check_licences(read_sources(assets, index), notice)
    print("licences: " + ", ".join(f"{ds} {lic}" for ds, lic, _ in licences) + ", each named in NOTICE.md")
    check_tag_absent(api_url, repo, tag)
    print(f"tag {tag}: absent from {repo}")
    files = [str(index_path), str(assets / "NOTICE.md")] + [str(assets / s["asset"]) for s in index["snapshots"]]
    args = ["release", "create", tag, "--repo", repo, "--prerelease", "--title", tag,
            "--notes", release_notes(index, pin, licences), *files]
    if dry_run:
        print("dry run, nothing uploaded: " + shlex.join(["gh", *args]))
    else:
        gh(*args)
        print(f"published {repo} {tag}")
    return pin


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="publish.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    pin = f.add_mutually_exclusive_group(required=True)
    pin.add_argument("--pin", type=Path, help="pin file")
    pin.add_argument("--pin-line", help="the pin line itself")
    f.add_argument("--dest", required=True, type=Path)
    f.add_argument("--base-url", default=GITHUB, help=f"release download host, default {GITHUB}")
    m = sub.add_parser("run-meta")
    m.add_argument("--set", required=True, type=Path, help="a set `fetch` extracted")
    m.add_argument("--runs", default=RUNS, type=Path, help=f"directory of run metas, default {RUNS}")
    p = sub.add_parser("publish")
    p.add_argument("--assets", required=True, type=Path)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--api-url", default=GITHUB_API, help=f"GitHub REST API for the tag lookup, default {GITHUB_API}")
    a = ap.parse_args(argv)
    if a.cmd == "fetch":
        pin = parse_pin(a.pin.read_text(), str(a.pin)) if a.pin else parse_pin(a.pin_line, "pin-line")
        index = fetch(pin, a.dest, a.base_url)
        print(f"{index['set']}: {len(index['snapshots'])} snapshots, index.json and NOTICE.md checked, "
              f"extracted into {a.dest}")
    elif a.cmd == "run-meta":
        print(run_meta(a.set, a.runs))
    else:
        print(publish(a.assets, a.dry_run, a.api_url).line())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
