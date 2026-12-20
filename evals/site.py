"""Runs started from the site: the button «Прогнать евал» of paseka-site's /evals/ pages.

A sub-eval's optional `launch` in evals.toml names where a run of it goes; without one the site shows no
button. The path follows the sub-eval's placement and model:

- `runner` (placement runner, model none or replay): a job of `.github/workflows/site-run.yml` on a GitHub
  runner with the binaries of the newest paseka release; no model call, no secret. Only the sub-evals of
  RUNNER_JOBS have such a job.
- `subscription` (placement runner, model live, a `command`): site-run.yml dispatches `expensive-evals.yml`,
  which starts at once (the environment expensive-evals allows main only, no reviewer), stops at the weekly
  ceiling and runs the command with the subscription token of that environment.
- `host` (placement bitlaunch, the rented host): an issue of the evals repository labelled `site-run`, which
  the host's poller (`site_host.py`) turns into a Hive card; the card runs the sub-eval on a clean stack with
  the owner's subscription through the host's model gateway, never on the live garden.

A private eval has no `launch`: its input or its figures stay on the host.

Every path ends with the run's `paseka-metric` records as the asset `<request>-<sub-eval>.jsonl` of the
pre-release RELEASE, which the site reads.

The input of a run. A sub-eval with `input_stage` reads a stage snapshot S0-S5 of a MemoryBench snapshot set;
`default_pin` (a pin file of this repository) names the set it reads when the request names none. A request
may name another published set: its `input` is `{"kind": "snapshot", "pin_line": "<repo> <tag> <sha256>",
"stage": "S3", "name": "<snapshot name>"}` (`name` optional), checked by `check_input` here and, with the
network, by `check_published` against the set's index.json. `fresh` lists the sub-evals of the same eval
whose output is this one's input: a request of a `host` sub-eval may take the input `{"kind": "fresh"}` (FRESH),
and the site starts those parts in the same request; the host's poller waits for the stage they keep, has
snapshot-build.yml publish it as the set `snapshots-site-<request>` and only then makes the card, on that set
(`site_host.fresh_input`). `output_stages` names the stage snapshots a run writes, `snapshot_launch = "runner"`
that `snapshot-build.yml` turns the stages a site run kept (`<request>-<sub-eval>-<stage>.tar.gz` of each output
stage and the last stage's `.json`) into a published set (`snapshot_route`). `no_launch` is the reason the site
shows for a sub-eval without `launch`.
"""

import hashlib
import json
import re
import urllib.request
from pathlib import Path

from evals import InputError

LAUNCHES = ("runner", "subscription", "host")
RUNNER_JOBS = ("memorybench.search-rerun", "memorybench.night-replay")
REQUEST = re.compile(r"[a-z0-9]{8,40}")
RELEASE = "site-runs"
LABEL = "site-run"
EVALS_REPO = "pasekahq/paseka-evals"
SNAPSHOT_STAGES = ("S0", "S1", "S2", "S3", "S4", "S5")
SNAPSHOT_JOBS = ("memorybench.search-rerun", "memorybench.answer")
FRESH = {"kind": "fresh"}
SNAPSHOT_LAUNCHES = ("runner",)
INPUT_KEYS = ("kind", "pin_line", "stage", "name")
PIN_TAG = re.compile(r"snapshots-[a-z0-9][a-z0-9.-]*")
SHA256 = re.compile(r"[0-9a-f]{64}")
SNAPSHOT_NAME = re.compile(r"bench-[a-z]+-[A-Za-z0-9._-]+-s[0-9]+")
PIN_REPO = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+")
PIN_ANY_TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
MAX_INDEX_BYTES = 1 << 20
ROOT = Path(__file__).resolve().parent.parent  # default_pin paths are relative to the registry's directory
DOWNLOAD = "https://github.com"


def read_pin(path: Path, where: str) -> str:
    """The one pin line `<owner/name> <tag> <sha256>` of a pin file (the rules of memorybench/publish.py)."""
    try:
        lines = path.read_text("utf-8").splitlines()
    except OSError as e:
        raise InputError(f"{where}: default_pin {path} cannot be read: {e}") from e
    fields = lines[0].split(" ") if len(lines) == 1 else []
    if len(fields) != 3 or not PIN_REPO.fullmatch(fields[0]) or not PIN_ANY_TAG.fullmatch(fields[1]) \
            or not SHA256.fullmatch(fields[2]):
        raise InputError(f"{where}: default_pin {path} is not one line `<owner/name> <tag> <64 lowercase hex>`")
    return lines[0]


def _stage_list(u: dict, key: str, where: str) -> list[str]:
    v = u[key]
    if not isinstance(v, list) or not v or not all(isinstance(s, str) and s in SNAPSHOT_STAGES for s in v) \
            or len(set(v)) != len(v):
        raise InputError(f"{where}: {key} is a non-empty list of distinct stages of {', '.join(SNAPSHOT_STAGES)}")
    return v


def check_input_fields(u: dict, where: str, root: Path) -> None:
    """The input fields of one sub-eval on their own: input_stage, output_stages, default_pin, snapshot_launch,
    no_launch; `fresh` needs the whole eval, see check_fresh."""
    stage = u.get("input_stage")
    if stage is not None and stage not in SNAPSHOT_STAGES:
        raise InputError(f"{where}: input_stage {stage!r} is not one of {', '.join(SNAPSHOT_STAGES)}")
    if "output_stages" in u:
        outs = _stage_list(u, "output_stages", where)
        if stage is not None and any(SNAPSHOT_STAGES.index(o) <= SNAPSHOT_STAGES.index(stage) for o in outs):
            raise InputError(f"{where}: output_stages {outs} must all come after input_stage {stage}")
    for key in ("default_pin", "fresh"):
        if key in u and stage is None:
            raise InputError(f"{where}: {key} needs input_stage")
    if "default_pin" in u:
        pin = u["default_pin"]
        if not isinstance(pin, str) or not pin.endswith(".pin") or Path(pin).is_absolute() or ".." in Path(pin).parts:
            raise InputError(f"{where}: default_pin {pin!r} is not a relative path of a *.pin file in the repository")
        read_pin(root / pin, where)
    if "snapshot_launch" in u:
        if u["snapshot_launch"] not in SNAPSHOT_LAUNCHES:
            raise InputError(f"{where}: snapshot_launch {u['snapshot_launch']!r} is not one of "
                             f"{', '.join(SNAPSHOT_LAUNCHES)}")
        if not (u.get("launch") in ("runner", "host") and stage is not None and "output_stages" in u
                and "default_pin" in u and u["id"] in SNAPSHOT_JOBS):
            raise InputError(f"{where}: snapshot_launch runner needs launch runner or host, input_stage, "
                             f"output_stages, default_pin and a job in snapshot-build.yml ({', '.join(SNAPSHOT_JOBS)})")
    if "no_launch" in u:
        if "launch" in u:
            raise InputError(f"{where}: no_launch on a sub-eval with launch; the reason is for one without")
        if not isinstance(u["no_launch"], str) or not u["no_launch"].strip():
            raise InputError(f"{where}: no_launch is a non-empty string")


def check_fresh(e: dict, where: str) -> None:
    """`fresh` of every sub-eval of the eval: ids of its own sub-evals with a launch whose output_stages hold
    this one's input_stage."""
    own = {u["id"]: u for u in e.get("subeval", [])}
    for j, u in enumerate(e.get("subeval", []), 1):
        if "fresh" not in u:
            continue
        sub_where = f"{where} subeval {j}"
        v = u["fresh"]
        if not isinstance(v, list) or not v or not all(isinstance(s, str) for s in v) or len(set(v)) != len(v):
            raise InputError(f"{sub_where}: fresh is a non-empty list of distinct sub-eval ids")
        for fid in v:
            f = own.get(fid)
            if f is None or fid == u["id"]:
                raise InputError(f"{sub_where}: fresh {fid!r} is not another sub-eval of eval {e['id']}")
            if "launch" not in f:
                raise InputError(f"{sub_where}: fresh {fid} has no launch")
            if u["input_stage"] not in f.get("output_stages", []):
                raise InputError(f"{sub_where}: fresh {fid} does not write {u['input_stage']} (its output_stages)")
            if f.get("launch") != "runner" or f.get("snapshot_launch") != "runner" \
                    or f["output_stages"][-1] != u["input_stage"]:
                raise InputError(f"{sub_where}: fresh {fid} needs launch runner and snapshot_launch runner with "
                                 f"{u['input_stage']} its last output stage: the chain publishes what it kept")
        if v and u.get("launch") != "host":
            raise InputError(f"{sub_where}: fresh needs launch host: the host's poller runs the parts first")


def check(u: dict, where: str, visibility: str, root: Path | None = None) -> None:
    """Refuse a `launch` that does not fit the sub-eval's placement, model, command or eval visibility, and
    malformed input fields (`root` holds the default_pin files, the registry's directory)."""
    check_input_fields(u, where, root if root is not None else ROOT)
    if "launch" not in u:
        return
    launch = u["launch"]
    if launch not in LAUNCHES:
        raise InputError(f"{where}: launch {launch!r} is not one of {', '.join(LAUNCHES)}")
    if visibility != "public":
        raise InputError(f"{where}: launch on a sub-eval of a {visibility} eval; only public evals start from the site")
    need = {
        "runner": (u["placement"] == "runner" and u["model"] in ("none", "replay") and u["id"] in RUNNER_JOBS,
                   f"placement runner, model none or replay and a job in site-run.yml ({', '.join(RUNNER_JOBS)})"),
        "subscription": (u["placement"] == "runner" and u["model"] == "live" and "command" in u,
                         "placement runner, model live and a command"),
        "host": (u["placement"] == "bitlaunch", "placement bitlaunch"),
    }[launch]
    if not need[0]:
        raise InputError(f"{where}: launch {launch} needs {need[1]}")


def subevals(regs) -> dict[str, tuple[dict, dict]]:
    """Every sub-eval id to (its eval, the sub-eval)."""
    return {u["id"]: (e, u) for e in regs.evals for u in e.get("subeval", [])}


def parse_input(text: str | None):
    """The input of a request given as JSON text (a workflow's env or option); None for empty, "null" or ""."""
    if text is None or text.strip() in ("", "null", '""'):
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise InputError(f"input is not JSON: {e}") from e


def fresh_part(regs, u: dict) -> dict:
    """The part of a fresh input of sub-eval `u`: the last of its `fresh` sub-evals, whose kept output stage is
    `u`'s input; InputError when `u` takes no fresh input."""
    if not u.get("fresh") or u.get("launch") != "host":
        raise InputError(f"sub-eval {u['id']} takes no fresh input: it names no fresh parts run before it")
    return subevals(regs)[u["fresh"][-1]][1]


def check_input(u: dict, given, root: Path = ROOT) -> dict:
    """{pin_line, stage, snapshot} of a request's input for sub-eval `u`: the given snapshot input, or the
    default pin with no name; all empty for a sub-eval without input_stage. No network. A fresh input is the
    host poller's to resolve into a snapshot input first (`site_host.fresh_input`)."""
    stage = u.get("input_stage")
    if given == FRESH:
        raise InputError(f"input of {u['id']}: a fresh input is resolved by the host's poller into the set its "
                         "parts kept, not routed as it is")
    if given is None:
        if stage is None:
            return {"pin_line": "", "stage": "", "snapshot": ""}
        pin = read_pin(root / u["default_pin"], u["id"]) if "default_pin" in u else ""
        return {"pin_line": pin, "stage": stage, "snapshot": ""}
    if stage is None:
        raise InputError(f"sub-eval {u['id']} takes no input: it has no input_stage")
    if not isinstance(given, dict) or not set(given) <= set(INPUT_KEYS) or \
            not {"kind", "pin_line", "stage"} <= set(given):
        raise InputError(f"input is an object of {', '.join(INPUT_KEYS)} (name optional)")
    if given["kind"] != "snapshot":
        raise InputError(f"input kind {given['kind']!r} is not snapshot")
    if given["stage"] != stage:
        raise InputError(f"input stage {given['stage']!r} is not {u['id']}'s input_stage {stage}")
    fields = given["pin_line"].split(" ") if isinstance(given["pin_line"], str) else []
    if len(fields) != 3 or fields[0] != EVALS_REPO or not PIN_TAG.fullmatch(fields[1]) \
            or not SHA256.fullmatch(fields[2]):
        raise InputError(f"input pin_line {given['pin_line']!r} is not `{EVALS_REPO} snapshots-<set> <sha256>`")
    name = given.get("name", "")
    if name and (not isinstance(name, str) or not SNAPSHOT_NAME.fullmatch(name)):
        raise InputError(f"input name {name!r} is not a snapshot name bench-<kind>-...-s<schema>")
    return {"pin_line": given["pin_line"], "stage": stage, "snapshot": name or ""}


def fetch_index(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as r:
        body = r.read(MAX_INDEX_BYTES + 1)
    if len(body) > MAX_INDEX_BYTES:
        raise InputError(f"{url}: more than {MAX_INDEX_BYTES} bytes")
    return body


def check_published(inp: dict, fetcher=fetch_index, base_url: str = DOWNLOAD) -> dict:
    """The input with its snapshot name, after checking that the pinned set is published: its index.json has the
    pin's sha256 and a snapshot of the input stage (of the given name, when one is given)."""
    if not inp["pin_line"]:
        return inp
    repo, tag, sha = inp["pin_line"].split(" ")
    url = f"{base_url.rstrip('/')}/{repo}/releases/download/{tag}/index.json"
    try:
        body = fetcher(url)
    except OSError as e:
        raise InputError(f"input set {tag}: index.json not published ({url}: {e})") from e
    got = hashlib.sha256(body).hexdigest()
    if got != sha:
        raise InputError(f"input set {tag}: index.json has sha256 {got}, the pin says {sha}")
    try:
        found = [s for s in json.loads(body)["snapshots"] if s["stage"] == inp["stage"]]
    except (ValueError, KeyError, TypeError) as e:
        raise InputError(f"input set {tag}: index.json is no snapshot index: {e}") from e
    if inp["snapshot"]:
        found = [s for s in found if s["name"] == inp["snapshot"]]
    if len(found) != 1:
        what = f"{inp['stage']} snapshot {inp['snapshot']}" if inp["snapshot"] else f"one {inp['stage']} snapshot"
        raise InputError(f"input set {tag}: index.json has no {what}")
    return {**inp, "snapshot": found[0]["name"]}


def route(regs, sub_id: str, request: str, given=None, published: bool = False, fetcher=fetch_index) -> dict:
    """The launch of one site request and its input; InputError for a malformed request id or input, or a
    sub-eval without launch. `published` checks the input set's index.json on the network (`fetcher`)."""
    if not REQUEST.fullmatch(request or ""):
        raise InputError(f"request {request!r} is not 8 to 40 lowercase letters and digits")
    found = subevals(regs).get(sub_id)
    if found is None:
        raise InputError(f"sub-eval {sub_id!r} is not in the eval registry")
    e, u = found
    if "launch" not in u:
        raise InputError(f"sub-eval {sub_id} has no launch: it does not start from the site")
    inp = check_input(u, given, getattr(regs, "root", ROOT))
    if published:
        inp = check_published(inp, fetcher)
    return {"subeval": sub_id, "eval": e["id"], "launch": u["launch"], "request": request,
            "asset": asset_name(request, sub_id), **inp}


def snapshot_route(regs, request: str, source: str, sub_id: str) -> dict:
    """A snapshot build from the stage a site run kept: `request` the build's id, `source` the site run's request
    whose `<source>-<sub-eval>-S3.*` assets of RELEASE it reads, `sub_id` a sub-eval with snapshot_launch."""
    for what, v in (("request", request), ("source", source)):
        if not REQUEST.fullmatch(v or ""):
            raise InputError(f"{what} {v!r} is not 8 to 40 lowercase letters and digits")
    found = subevals(regs).get(sub_id)
    if found is None:
        raise InputError(f"sub-eval {sub_id!r} is not in the eval registry")
    _, u = found
    if "snapshot_launch" not in u:
        raise InputError(f"sub-eval {sub_id} has no snapshot_launch: no snapshot is built from its runs")
    stage = u["output_stages"][-1]
    name = site_set(source, stage)
    return {"request": request, "source": source, "subeval": sub_id, "stage": stage,
            "tag": f"snapshots-{name}", "set": name,
            "stage_assets": " ".join(kept_assets(source, sub_id, u["output_stages"])),
            "meta_asset": f"{source}-{sub_id}-{stage}.json"}


def site_set(source: str, stage: str) -> str:
    """The name of the set a snapshot build publishes from the stages request `source` kept, ending at `stage`
    (tag `snapshots-<name>`): `site-<source>` for S3, the first stage a site run keeps (search-rerun), and
    `site-<source>-<stage>` for a later one, so the S3 set of a fresh chain and the S4/S5 set of the answer run of
    the same request are two sets."""
    return f"site-{source}" if stage == "S3" else f"site-{source}-{stage.lower()}"


def kept_assets(request: str, sub_id: str, stages: list[str]) -> list[str]:
    """The archives of the stages a run of `sub_id` kept in RELEASE, in stage order."""
    return [f"{request}-{sub_id}-{st}.tar.gz" for st in stages]


def asset_name(request: str, sub_id: str) -> str:
    return f"{request}-{sub_id}.jsonl"
