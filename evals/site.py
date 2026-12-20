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
"""

import re

from evals import InputError

LAUNCHES = ("runner", "subscription", "host")
RUNNER_JOBS = ("memorybench.search-rerun", "memorybench.night-replay")
REQUEST = re.compile(r"[a-z0-9]{8,40}")
RELEASE = "site-runs"
LABEL = "site-run"


def check(u: dict, where: str, visibility: str) -> None:
    """Refuse a `launch` that does not fit the sub-eval's placement, model, command or eval visibility."""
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


def route(regs, sub_id: str, request: str) -> dict:
    """The launch of one site request; InputError for a malformed request id or a sub-eval without launch."""
    if not REQUEST.fullmatch(request or ""):
        raise InputError(f"request {request!r} is not 8 to 40 lowercase letters and digits")
    found = subevals(regs).get(sub_id)
    if found is None:
        raise InputError(f"sub-eval {sub_id!r} is not in the eval registry")
    e, u = found
    if "launch" not in u:
        raise InputError(f"sub-eval {sub_id} has no launch: it does not start from the site")
    return {"subeval": sub_id, "eval": e["id"], "launch": u["launch"], "request": request,
            "asset": asset_name(request, sub_id)}


def asset_name(request: str, sub_id: str) -> str:
    return f"{request}-{sub_id}.jsonl"
