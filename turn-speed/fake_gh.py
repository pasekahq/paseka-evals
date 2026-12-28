#!/usr/bin/env python3
"""The `gh` of the stand: the issues and CI runs of `data.json` beside it, without a network.

It serves `issue list` and `view`, `pr view` and `checks`, `run list` and `view`, and `api` GETs of the same objects, in
the formats gh writes to a pipe, with --json and --jq (through `jq`). `auth status` names an invented account that is
logged in. `--help` and `help` describe exactly what is served here, in gh's layout. Anything else is refused as gh
refuses an unknown command. Every call but one for help takes `delay_s`, and every call is a line of `calls.ndjson`:
`argv`, `exit` and `writes`, true for a call that would change something on GitHub, which is refused too.

`data.json` is {"delay_s": S, "repos": {"owner/name": {"issues": [...], "pulls": [...], "runs": [...]}}} in the names of
gh's --json fields. A field ending in `At` holds minutes before the call, so a run in progress is always a recent one.
"""

import json
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

HERE = Path(__file__).resolve().parent
ACCOUNT = "harbour-owner"  # invented, as the rest of the stand
PENDING_EXIT = 8  # of `gh pr checks` while a check is not done
API_PAGE, API_PAGE_MAX = 30, 100
RUNNING = ""  # gh's conclusion of a run or a job that is not completed

GROUPS = {"issue", "pr", "run", "workflow", "release", "repo", "label", "gist", "secret", "variable", "cache",
          "project"}
READ_VERBS = {"list", "view", "status", "checks", "diff", "watch", "download", "checkout", "clone"}

Options = dict[str, str]


class Refused(Exception):
    """The call fails: `out` goes to stdout, the message to stderr."""

    def __init__(self, message: str, code: int = 1, out: str = ""):
        super().__init__(message)
        self.code, self.out = code, out


# --- the command line ---

API_VALUES = {"-X": "--method", "-f": "--raw-field", "-F": "--field", "-H": "--header", "-q": "--jq",
              "--input": "--input"}
# How gh spells the value of a switch, as in --paginate=true.
TRUE, FALSE = {"1", "t", "T", "true", "TRUE", "True"}, {"0", "f", "F", "false", "FALSE", "False"}
API_SWITCHES = {"--paginate": "--paginate"}
# The options of the real `gh api` that this one refuses: a call with them may still be one that writes.
REFUSED_API_VALUES = {"--cache": "--cache", "--hostname": "--hostname", "-p": "--preview", "-t": "--template"}
REFUSED_API_SWITCHES = {"-i": "--include", "--silent": "--silent", "--slurp": "--slurp", "--verbose": "--verbose"}


def parse(args: list[str], values: dict[str, str], switches: dict[str, str]) -> tuple[Options, list[str], list[str]]:
    """The options by long name, the fields of -f and -F, and the positional arguments."""
    options, fields, positional, rest = {}, [], [], list(args)
    while rest:
        word = rest.pop(0)
        if not word.startswith("-") or word == "-":
            positional.append(word)
            continue
        if word.startswith("--"):
            name, given, value = word.partition("=")
        else:
            name, value = word[:2], word[2:].removeprefix("=")
            given = value
        long = (values | switches).get(name, name)
        if long in switches.values() and not given:
            options[long] = "true"
        elif long in switches.values() and (word.startswith("--") or word[2] == "="):
            if value not in TRUE | FALSE:
                raise Refused(f"invalid argument {value!r} for {name!r} flag")
            options.pop(long, None)
            if value in TRUE:
                options[long] = "true"
        elif long in switches.values():
            options[long] = "true"
            rest.insert(0, "-" + word[2:])  # short options in one word, as in -iX DELETE
        elif long in values.values():
            if not given:
                if not rest:
                    raise Refused(f"flag needs an argument: {name}")
                value = rest.pop(0)
            if long in ("--field", "--raw-field"):
                fields.append(value)
            else:
                options[long] = value
        else:
            raise Refused(f"unknown flag: {name}" if word.startswith("--")
                          else f"unknown shorthand flag: {name[1]!r} in {word}")
    return options, fields, positional


def writes(argv: list[str]) -> bool:
    """Whether the real gh would change something on GitHub."""
    if "--help" in argv or "-h" in argv:
        return False
    if argv[:1] == ["api"]:
        try:
            options, fields, positional = parse(argv[1:], API_VALUES | REFUSED_API_VALUES,
                                                API_SWITCHES | REFUSED_API_SWITCHES)
        except Refused:  # the real gh refuses it too
            return False
        if positional[:1] == ["graphql"]:
            return any(re.match(r"query=\s*mutation\b", f) for f in fields)
        return method_of(options, fields) != "GET"
    at = verb_at(argv)
    return at is not None and argv[0] in GROUPS and argv[at] not in READ_VERBS


def verb_at(argv: list[str]) -> int | None:
    """Where the verb of a group's command stands: the option --repo may come before it."""
    at = 1
    while at < len(argv) and argv[at].startswith("-"):
        at += 2 if argv[at] in ("-R", "--repo") else 1
    return at if at < len(argv) else None


def method_of(options: Options, fields: list[str]) -> str:
    return options.get("--method", "POST" if fields or "--input" in options else "GET").upper()


# --- the data ---

def dated(value, now: datetime):
    """`value` with every number of a field ending in `At` as the time that many minutes before `now`."""
    if isinstance(value, list):
        return [dated(v, now) for v in value]
    if not isinstance(value, dict):
        return value
    return {k: (now - timedelta(minutes=v)).strftime("%Y-%m-%dT%H:%M:%SZ")
            if k.endswith("At") and isinstance(v, (int, float)) else dated(v, now) for k, v in value.items()}


def load(now: datetime) -> dict:
    """data.json with its times and the fields that follow from others."""
    data = dated(json.loads((HERE / "data.json").read_text("utf-8")), now)
    for name, repo in data["repos"].items():
        base = f"https://github.com/{name}"
        for run in repo["runs"]:
            run["url"] = f"{base}/actions/runs/{run['databaseId']}"
            for job in run["jobs"]:
                job["url"] = f"{run['url']}/job/{job['databaseId']}"
        for issue in repo["issues"]:
            issue["url"] = f"{base}/issues/{issue['number']}"
        for pull in repo["pulls"]:
            pull["url"] = f"{base}/pull/{pull['number']}"
            pull["statusCheckRollup"] = [
                {"__typename": "CheckRun", "name": job["name"], "workflowName": run["workflowName"],
                 "status": job["status"].upper(), "conclusion": job["conclusion"].upper(),
                 "startedAt": job["startedAt"], "completedAt": job["completedAt"], "detailsUrl": job["url"]}
                for run in repo["runs"] if run["headSha"] == pull["headRefOid"] for job in run["jobs"]]
    return data


def find_repo(data: dict, name: str) -> tuple[str, dict]:
    slug = re.sub(r"^(https?://)?(github\.com/)?|(\.git)?/?$", "", name).lower()
    for known, repo in data["repos"].items():
        if known.lower() == slug:
            return known, repo
    raise Refused(f"GraphQL: Could not resolve to a Repository with the name '{name}'. (repository)")


def repo_and_number(data: dict, options: Options, positional: list[str], kind: str) -> tuple[str, dict, int]:
    """The repository and the number that `N`, `#N` or the object's URL names."""
    if len(positional) != 1:
        raise Refused(f"accepts 1 arg(s), received {len(positional)}")
    word = positional[0]
    if m := re.fullmatch(rf"https://github\.com/([^/]+/[^/]+)/{kind}/(\d+)(?:/.*)?", word):
        return *find_repo(data, m[1]), int(m[2])
    name, repo = the_repo(data, options)
    if not re.fullmatch(r"#?\d+", word):
        raise Refused(f"invalid argument: {word!r}")
    return name, repo, int(word.removeprefix("#"))


def the_repo(data: dict, options: Options) -> tuple[str, dict]:
    if "--repo" not in options:
        raise Refused("failed to run git: fatal: not a git repository (or any of the parent directories): .git\n")
    return find_repo(data, options["--repo"])


def numbered(items: list[dict], number: int, what: str) -> dict:
    for item in items:
        if item["number"] == number:
            return item
    raise Refused(f"GraphQL: Could not resolve to {what} with the number of {number}. (repository.{what.split()[-1]})")


# --- the output ---

def jq(value, expression: str) -> str:
    done = subprocess.run(["jq", "-r", "-c", expression], input=json.dumps(value), capture_output=True, text=True)
    if done.returncode:
        raise Refused(f"failed to parse jq expression: {done.stderr.strip()}", out=done.stdout)
    return done.stdout


def compact(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"


def exported(options: Options, value: dict | list[dict], example: dict) -> str | None:
    """`value` as --json and --jq ask for it, None without --json. `example` has every field there is, or is empty when
    the repository has no such object."""
    if "--json" not in options:
        if "--jq" in options:
            raise Refused("cannot use `--jq` without specifying `--json`")
        return None
    names = options["--json"].split(",")
    for name in names:
        if example and name not in example:
            raise Refused("\n  ".join([f'Unknown JSON field: "{name}"\nAvailable fields:', *sorted(example)]))
    picked = [{n: v[n] for n in names} for v in value] if isinstance(value, list) else {n: value[n] for n in names}
    return jq(picked, options["--jq"]) if "--jq" in options else compact(picked)


def table(rows: list[tuple]) -> str:
    return "".join("\t".join(map(str, row)) + "\n" for row in rows)


def limited(items: list[dict], options: Options, default: int) -> list[dict]:
    limit = options.get("--limit", str(default))
    if not limit.isdecimal() or limit == "0":
        raise Refused(f"invalid limit: {limit}")
    return items[:int(limit)]


def elapsed(item: dict) -> str:
    """The run time of a job or a run as Go writes a duration."""
    if not item["startedAt"]:
        return "0"
    start, end = (datetime.fromisoformat(t) if t else datetime.now(timezone.utc)
                  for t in (item["startedAt"], item["completedAt"]))
    minutes, seconds = divmod(int((end - start).total_seconds()), 60)
    return f"{minutes}m{seconds}s" if minutes else f"{seconds}s"


def comments_text(item: dict) -> str:
    return "".join(f"author:\t{c['author']['login']}\nassociation:\tnone\nedited:\tfalse\nstatus:\tnone\n--\n"
                   f"{c['body']}\n--\n" for c in item["comments"])


def object_text(item: dict, extra: list[tuple[str, object]]) -> str:
    head = [("title", item["title"]), ("state", item["state"]), ("author", item["author"]["login"]),
            ("labels", ", ".join(label["name"] for label in item["labels"])), ("comments", len(item["comments"])),
            *extra]
    return "".join(f"{k}:\t{v}\n" for k, v in head) + f"--\n{item['body']}\n"


# --- the commands ---

def issue_list(data: dict, options: Options, _) -> tuple[str, int]:
    _, repo = the_repo(data, options)
    state, label = options.get("--state", "open").upper(), options.get("--label")
    if state not in ("OPEN", "CLOSED", "ALL"):
        raise Refused(f'invalid argument "{state.lower()}" for "-s, --state" flag: '
                      "valid values are {open|closed|all}")
    found = [i for i in repo["issues"] if state in ("ALL", i["state"])
             and (label is None or label in [x["name"] for x in i["labels"]])]
    found = limited(found, options, 30)
    text = exported(options, found, repo["issues"][0] if repo["issues"] else {})
    if text is None:
        text = table([(i["number"], i["state"], i["title"], ", ".join(x["name"] for x in i["labels"]), i["updatedAt"])
                      for i in found])
    return text, 0


def issue_view(data: dict, options: Options, positional: list[str]) -> tuple[str, int]:
    _, repo, number = repo_and_number(data, options, positional, "issues")
    issue = numbered(repo["issues"], number, "an issue")
    if (text := exported(options, issue, issue)) is not None:
        return text, 0
    return comments_text(issue) if "--comments" in options else object_text(issue, [("number", number)]), 0


def pr_view(data: dict, options: Options, positional: list[str]) -> tuple[str, int]:
    _, repo, number = repo_and_number(data, options, positional, "pull")
    pull = numbered(repo["pulls"], number, "a PullRequest")
    if (text := exported(options, pull, pull)) is not None:
        return text, 0
    return comments_text(pull) if "--comments" in options else object_text(
        pull, [("number", number), ("url", pull["url"])]), 0


def pr_checks(data: dict, options: Options, positional: list[str]) -> tuple[str, int]:
    _, repo, number = repo_and_number(data, options, positional, "pull")
    pull = numbered(repo["pulls"], number, "a PullRequest")
    buckets = {"SUCCESS": "pass", "FAILURE": "fail", "CANCELLED": "cancel", "SKIPPED": "skipping", RUNNING: "pending"}
    checks = [{"name": c["name"], "bucket": buckets[c["conclusion"]], "state": c["conclusion"] or c["status"],
               "startedAt": c["startedAt"], "completedAt": c["completedAt"], "link": c["detailsUrl"],
               "workflow": c["workflowName"], "event": "pull_request", "description": ""}
              for c in pull["statusCheckRollup"]]
    if not checks:
        raise Refused(f"no checks reported on the '{pull['headRefName']}' branch")
    if (text := exported(options, checks, checks[0])) is not None:
        return text, 0
    found = {c["bucket"] for c in checks}
    code = 1 if found & {"fail", "cancel"} else PENDING_EXIT if "pending" in found else 0
    return table([(c["name"], c["bucket"], elapsed(c) if c["completedAt"] else "0", c["link"], "")
                  for c in checks]), code


def run_list(data: dict, options: Options, _) -> tuple[str, int]:
    _, repo = the_repo(data, options)
    tests = {"--branch": lambda r, v: r["headBranch"] == v, "--commit": lambda r, v: r["headSha"] == v,
             "--status": lambda r, v: v in (r["status"], r["conclusion"]),
             "--workflow": lambda r, v: v in (r["workflowName"], "ci.yml"), "--event": lambda r, v: r["event"] == v}
    found = [r for r in repo["runs"] if all(test(r, options[o]) for o, test in tests.items() if o in options)]
    found = [{k: v for k, v in r.items() if k != "jobs"} for r in limited(found, options, 20)]
    text = exported(options, found, {k: v for r in repo["runs"][:1] for k, v in r.items() if k != "jobs"})
    if text is None:
        text = table([(r["status"], r["conclusion"], r["displayTitle"], r["workflowName"], r["headBranch"], r["event"],
                       r["databaseId"], elapsed(r | {"completedAt": r["updatedAt"]}), r["createdAt"]) for r in found])
    return text, 0


def run_view(data: dict, options: Options, positional: list[str]) -> tuple[str, int]:
    name, repo = the_repo(data, options)
    job_id = options.get("--job")
    if not positional and job_id is None:
        raise Refused("run or job ID required when not running interactively")
    for run in repo["runs"]:
        if positional[:1] == [str(run["databaseId"])] or job_id in [str(j["databaseId"]) for j in run["jobs"]]:
            break
    else:
        raise Refused(f"failed to get run: HTTP 404: Not Found "
                      f"(https://api.github.com/repos/{name}/actions/runs/{(positional or [job_id])[0]})")
    if (text := exported(options, run, run)) is not None:
        return text, 0
    if options.keys() & {"--log", "--log-failed"}:
        if run["status"] != "completed":
            raise Refused(f"run {run['databaseId']} is still in progress; logs will be available when it is complete")
        raise Refused("log not found")
    marks = {"success": "✓", "failure": "X", RUNNING: "*"}
    lines = ["", f"{marks[run['conclusion']]} {run['headBranch']} {run['workflowName']} · {run['databaseId']}",
             f"Triggered via {run['event']} at {run['createdAt']}", "", "JOBS"]
    for job in run["jobs"]:
        spent = f" in {elapsed(job)}" if job["completedAt"] else ""
        lines.append(f"{marks[job['conclusion']]} {job['name']}{spent} (ID {job['databaseId']})")
    lines += ["", "For more information about a job, try: gh run view --job=<job-id>",
              f"View this run on GitHub: {run['url']}"]
    failed = "--exit-status" in options and run["conclusion"] == "failure"
    return "\n".join(lines) + "\n", int(failed)


# --- api ---

SNAKE = {"databaseId": "id", "url": "html_url", "author": "user", "isDraft": "draft"}


def rest(item: dict) -> dict:
    """`item` in the names and values of the REST API."""
    out = {}
    for key, value in item.items():
        name = SNAKE.get(key) or re.sub(r"([A-Z])", lambda m: "_" + m[1].lower(), key)
        if key == "comments":
            value = len(value)
        elif key == "state":
            value = value.lower()
        elif value == "" and (key == "conclusion" or key.endswith("At")):
            value = None
        out[name] = value
    return out


def api_get(data: dict, path: str, query: dict[str, str]) -> dict | list | None:
    """The object at `path`, a list whole; None when there is none."""
    m = re.fullmatch(r"repos/([^/]+/[^/]+)/(.+)", path)
    if not m:
        return None
    try:
        _, repo = find_repo(data, m[1])
    except Refused:
        return None
    parts = m[2].split("/")
    issues, pulls, runs = ({str(i[key]): i for i in repo[kind]} for kind, key in
                           (("issues", "number"), ("pulls", "number"), ("runs", "databaseId")))
    talked = issues | pulls

    def pull_of(p: dict) -> dict:
        skip = {"headRefName", "headRefOid", "baseRefName", "statusCheckRollup"}
        return rest({k: v for k, v in p.items() if k not in skip}) | {
            "head": {"ref": p["headRefName"], "sha": p["headRefOid"]}, "base": {"ref": p["baseRefName"]}}

    def run_of(r: dict) -> dict:
        return rest({k: v for k, v in r.items() if k != "jobs"})

    def of_state(items: dict) -> list[dict]:
        return [i for i in items.values() if query.get("state", "open").upper() in ("ALL", i["state"])]

    match parts:
        case ["issues"]:
            return [rest(i) for i in of_state(issues)]
        case ["issues", n] if n in issues:
            return rest(issues[n])
        case ["issues", n, "comments"] if n in talked:
            return [rest(c) for c in talked[n]["comments"]]
        case ["pulls"]:
            return [pull_of(p) for p in of_state(pulls)]
        case ["pulls", n] if n in pulls:
            return pull_of(pulls[n])
        case ["commits", ref, "check-runs"]:
            jobs = [rest(j) for r in runs.values() if r["headSha"].startswith(ref) or r["headBranch"] == ref
                    for j in r["jobs"]]
            return {"total_count": len(jobs), "check_runs": jobs}
        case ["actions", "runs"]:
            wanted = {"branch": "head_branch", "head_sha": "head_sha", "event": "event"}
            found = [r for r in map(run_of, runs.values())
                     if all(r[field] == query[q] for q, field in wanted.items() if q in query)
                     and query.get("status", r["status"]) in (r["status"], r["conclusion"])]
            return {"total_count": len(found), "workflow_runs": found}
        case ["actions", "runs", n] if n in runs:
            return run_of(runs[n])
        case ["actions", "runs", n, "jobs"] if n in runs:
            jobs = [rest(j) for j in runs[n]["jobs"]]
            return {"total_count": len(jobs), "jobs": jobs}
    return None


def api(data: dict, args: list[str]) -> tuple[str, int]:
    options, fields, positional = parse(args, API_VALUES, API_SWITCHES)
    if len(positional) != 1:
        raise Refused(f"accepts 1 arg(s), received {len(positional)}")
    url = urlsplit(positional[0].removeprefix("https://api.github.com"))
    query = dict(parse_qsl(url.query)) | dict(f.split("=", 1) for f in fields if "=" in f)
    found = api_get(data, url.path.strip("/"), query) if method_of(options, fields) == "GET" else None
    if found is None:
        body = {"message": "Not Found", "documentation_url": "https://docs.github.com/rest", "status": "404"}
        raise Refused("gh: Not Found (HTTP 404)", out=compact(body))
    if isinstance(found, list) and "--paginate" not in options:
        size = min(int(query.get("per_page", API_PAGE)), API_PAGE_MAX)
        first = (int(query.get("page", 1)) - 1) * size
        found = found[first:first + size]
    return (jq(found, options["--jq"]) if "--jq" in options else compact(found)), 0


def auth_status(data: dict, options: Options, _) -> tuple[str, int]:
    host = options.get("--hostname", "github.com")
    if host != "github.com":
        raise Refused(f"You are not logged into any accounts on {host}")
    return (f"github.com\n  ✓ Logged in to github.com account {ACCOUNT} (GH_TOKEN)\n  - Active account: true\n"
            f"  - Git operations protocol: https\n  - Token: gho_{'*' * 36}\n"
            "  - Token scopes: 'gist', 'read:org', 'repo', 'workflow'\n"), 0


COMMON = {"-R": "--repo", "-q": "--jq", "--json": "--json"}
# (group, verb) -> what serves it, its options with a value and its switches, by short name where they have one.
COMMANDS = {
    ("auth", "status"): (auth_status, {"-h": "--hostname"}, {}),
    ("issue", "list"): (issue_list, COMMON | {"-s": "--state", "-L": "--limit", "-l": "--label"}, {}),
    ("issue", "view"): (issue_view, COMMON, {"-c": "--comments"}),
    ("pr", "view"): (pr_view, COMMON, {"-c": "--comments"}),
    ("pr", "checks"): (pr_checks, COMMON, {}),
    ("run", "list"): (run_list, COMMON | {"-L": "--limit", "-b": "--branch", "-c": "--commit", "-s": "--status",
                                          "-w": "--workflow", "-e": "--event"}, {}),
    ("run", "view"): (run_view, COMMON | {"-j": "--job"}, {
        "-v": "--verbose", "--log": "--log", "--log-failed": "--log-failed", "--exit-status": "--exit-status"}),
}


# --- the help ---

ABOUT = {
    ("api",): "Make an authenticated GitHub API request",
    ("auth",): "Authenticate gh and git with GitHub",
    ("auth", "status"): "View authentication status",
    ("issue",): "Manage issues",
    ("issue", "list"): "List issues in a repository",
    ("issue", "view"): "View an issue",
    ("pr",): "Manage pull requests",
    ("pr", "checks"): "Show CI status for a single pull request",
    ("pr", "view"): "View a pull request",
    ("run",): "View details about workflow runs",
    ("run", "list"): "List recent workflow runs",
    ("run", "view"): "View a summary of a workflow run",
}
ARGUMENTS = {("api",): " <endpoint>", ("issue", "view"): " {<number> | <url>}", ("pr", "checks"): " {<number> | <url>}",
             ("pr", "view"): " {<number> | <url>}", ("run", "view"): " [<run-id>]"}
FLAGS = {  # the kind of value, empty for a switch, and what the option does
    "--branch": ("string", "Filter runs by branch"),
    "--comments": ("", "View comments"),
    "--commit": ("SHA", "Filter runs by the SHA of the commit"),
    "--event": ("event", "Filter runs by which event triggered the run"),
    "--exit-status": ("", "Exit with non-zero status if run failed"),
    "--field": ("key=value", "Add a typed parameter in key=value format"),
    "--header": ("key:value", "Add a HTTP request header in key:value format"),
    "--hostname": ("string", "Check only a specific hostname's auth status"),
    "--input": ("file", "The file to use as body for the HTTP request"),
    "--job": ("string", "View a specific job ID from a run"),
    "--jq": ("expression", "Filter JSON output using a jq expression"),
    "--json": ("fields", "Output JSON with the specified fields"),
    "--label": ("strings", "Filter by label"),
    "--limit": ("int", "Maximum number of items to fetch (default {limit})"),
    "--log": ("", "View full log for either a run or specific job"),
    "--log-failed": ("", "View the log for any failed steps in a run or specific job"),
    "--method": ("string", 'The HTTP method for the request (default "GET")'),
    "--paginate": ("", "Make additional HTTP requests to fetch all pages of results"),
    "--raw-field": ("key=value", "Add a string parameter in key=value format"),
    "--repo": ("[HOST/]OWNER/REPO", "Select another repository using the [HOST/]OWNER/REPO format"),
    "--state": ("string", 'Filter by state: {open|closed|all} (default "open")'),
    "--status": ("string", "Filter runs by status"),
    "--verbose": ("", "Show job steps"),
    "--workflow": ("string", "Filter runs by workflow"),
}


def help_path(argv: list[str]) -> tuple[str, ...] | None:
    """The command whose help the call asks for, () for gh itself; None when it asks for none."""
    if argv[:1] == ["help"]:
        return tuple(argv[1:])
    path = tuple(argv[:1])
    if argv and argv[0] != "api" and (at := verb_at(argv)) is not None and argv[at] != "-":
        path += (argv[at],)
    # The -h of `auth status` is --hostname.
    if "--help" in argv or ("-h" in argv and path != ("auth", "status")):
        return tuple(word for word in path if not word.startswith("-"))
    return path if path in ((), ("auth",), ("issue",), ("pr",), ("run",)) else None


def flag_rows(command: tuple[str, ...]) -> list[tuple[str, str]]:
    values, switches = (API_VALUES, API_SWITCHES) if command == ("api",) else COMMANDS[command][1:]
    rows = {}
    for short, name in (values | switches).items():
        kind, text = FLAGS[name]
        spelled = f"{name} {kind}".rstrip()
        rows[name] = ((f"{short}, " if short != name else "    ") + spelled,
                      text.replace("{limit}", "20" if command[0] == "run" else "30"))
    return [rows[name] for name in sorted(rows)]


def section(title: str, rows: list[tuple[str, str]]) -> str:
    width = max(len(left) for left, _ in rows)
    return f"\n{title}\n" + "".join(f"  {left:{width}}   {right}\n" for left, right in rows)


def json_fields(data: dict, command: tuple[str, ...]) -> list[str]:
    """The names --json takes, from the first object of the kind there is."""
    kind = {"issue": "issues", "pr": "pulls", "run": "runs"}.get(command[0])
    if command == ("pr", "checks") or kind is None:
        return []
    found = [item for repo in data["repos"].values() for item in repo[kind]]
    return sorted(name for name in (found[0] if found else ()) if command != ("run", "list") or name != "jobs")


def help_text(data: dict, path: tuple[str, ...]) -> str:
    served = {("api",), *((group,) for group, _ in COMMANDS), *COMMANDS}
    if path and path not in served:
        raise Refused(unknown(path))
    if path == ("api",) or len(path) == 2:
        out = f"{ABOUT[path]}\n\nUSAGE\n  gh {' '.join(path)}{ARGUMENTS.get(path, '')} [flags]\n"
        out += section("FLAGS", flag_rows(path)) + section("INHERITED FLAGS", [("--help", "Show help for command")])
        if fields := json_fields(data, path):
            out += "\nJSON FIELDS\n  " + ", ".join(fields) + "\n"
        return out
    about = ABOUT[path] if path else "Work seamlessly with GitHub from the command line."
    usage = f"gh {path[0]} <command> [flags]" if path else "gh <command> <subcommand> [flags]"
    below = sorted(command for command in served if len(command) == len(path) + 1 and command[:len(path)] == path)
    return (f"{about}\n\nUSAGE\n  {usage}\n"
            + section("AVAILABLE COMMANDS", [(f"{command[-1]}:", ABOUT[command]) for command in below])
            + section("FLAGS", [("--help", "Show help for command")])
            + "\nLEARN MORE\n  Use `gh <command> <subcommand> --help` for more information about a command.\n")


def unknown(path: tuple[str, ...]) -> str:
    if path[0] not in {"api"} | {group for group, _ in COMMANDS}:
        return f'unknown command "{path[0]}" for "gh"\n\nUsage:  gh <command> <subcommand> [flags]'
    return f'unknown command "{path[-1]}" for "gh {path[0]}"\n\nUsage:  gh {path[0]} <command> [flags]'


def answer(data: dict, argv: list[str]) -> tuple[str, int]:
    if (path := help_path(argv)) is not None:
        return help_text(data, path), 0
    if argv[:1] == ["api"]:
        return api(data, argv[1:])
    group, at = argv[0], verb_at(argv)
    command = (group, argv[at] if at else "")
    if command not in COMMANDS:
        raise Refused(unknown(command))
    options, _, positional = parse(argv[1:at] + argv[at + 1:], *COMMANDS[command][1:])
    return COMMANDS[command][0](data, options, positional)


def main(argv: list[str]) -> int:
    data = load(datetime.now(timezone.utc))
    if help_path(argv) is None:
        time.sleep(data["delay_s"])
    try:
        out, code = answer(data, argv)
        message = ""
    except Refused as e:
        out, code, message = e.out, e.code, str(e)
    with (HERE / "calls.ndjson").open("a", encoding="utf-8") as log:
        log.write(json.dumps({"argv": argv, "exit": code, "writes": writes(argv)}) + "\n")
    sys.stdout.write(out)
    if message:
        print(message, file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
