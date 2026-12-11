"""The release table: the release metrics file of one release and its Markdown comparison with the previous one."""

import re
from datetime import datetime

from evals import REPORT_KIND, REPORT_VERSION, InputError
from evals.collect import LABEL, NUMBER, get_field, read_json
from evals.profiles import FIGURES, GROUPS, PROFILES, figure_allowed

RELEASE_KIND = "paseka-evals-release-metrics"
RELEASE_VERSION = 1
TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")
RUN_AT = "%Y-%m-%dT%H:%M:%SZ"
ENTRY_KEYS = {"release", "run_at", "report"}
DASH = "-"


def check_tag(tag, where: str) -> str:
    if not isinstance(tag, str) or not TAG.fullmatch(tag):
        raise InputError(f"{where}: release tag {tag!r} is not of [A-Za-z0-9._+-]")
    return tag


def _check_value(group: str, key: str, value, where: str, labelled: bool) -> None:
    if value is not None and figure_allowed(group, key, labelled):
        if isinstance(value, bool) or not isinstance(value, NUMBER) or value < 0:
            raise InputError(f"{where}.{key}: expected a non-negative number or null, got {value!r}")


def figures(report: dict, where: str) -> dict:
    """The non-null threshold figures of a profile report, `(group, figure, label or None) -> number`."""
    kind, version = report.get("kind"), report.get("version")
    if (kind, version) != (REPORT_KIND, REPORT_VERSION):
        raise InputError(f"{where}: expected kind {REPORT_KIND} version {REPORT_VERSION}, got {kind} {version}")
    if report.get("profile") not in PROFILES:
        raise InputError(f"{where}: unknown profile {report.get('profile')!r}")
    run_at = get_field(report, "run_at", (str,), where)
    try:
        datetime.strptime(run_at, RUN_AT)
    except ValueError as e:
        raise InputError(f"{where}.run_at: {run_at!r} is not YYYY-MM-DDTHH:MM:SSZ") from e
    metrics = get_field(report, "metrics", (dict,), where)
    if list(metrics) != list(GROUPS):
        raise InputError(f"{where}.metrics: expected the groups {list(GROUPS)}, got {list(metrics)}")
    found = {}
    for group in GROUPS:
        gw = f"{where}.metrics.{group}"
        if not isinstance(metrics[group], dict) or "value" not in metrics[group]:
            raise InputError(f"{gw}: missing 'value'")
        value = metrics[group]["value"]
        if value is None:
            continue
        if not isinstance(value, dict):
            raise InputError(f"{gw}.value: expected an object or null")
        if FIGURES[group][0]:
            for label, dataset in get_field(value, "datasets", (dict,), f"{gw}.value").items():
                dw = f"{gw}.value.datasets.{label}"
                if not LABEL.fullmatch(label) or not isinstance(dataset, dict):
                    raise InputError(f"{dw}: expected a dataset label and an object")
                for key, v in dataset.items():
                    _check_value(group, key, v, dw, True)
                    if v is not None and figure_allowed(group, key, True):
                        found[(group, key, label)] = v
        for key, v in value.items():
            _check_value(group, key, v, f"{gw}.value", False)
            if v is not None and figure_allowed(group, key, False):
                found[(group, key, None)] = v
    return found


def read_report(path: str) -> dict:
    """A profile report file, validated as far as the table reads it."""
    where = f"report {path}"
    _, report = read_json(path, where)
    if not isinstance(report, dict):
        raise InputError(f"{where}: expected a JSON object")
    figures(report, where)
    return report


def read_previous(path: str) -> dict:
    """The previous release metrics file, every entry and its report validated."""
    where = f"previous {path}"
    _, data = read_json(path, where)
    if not isinstance(data, dict):
        raise InputError(f"{where}: expected a JSON object")
    kind, version = data.get("kind"), data.get("version")
    if (kind, version) != (RELEASE_KIND, RELEASE_VERSION):
        raise InputError(f"{where}: expected kind {RELEASE_KIND} version {RELEASE_VERSION}, got {kind} {version}")
    check_tag(data.get("release"), where)
    for name, entry in get_field(data, "profiles", (dict,), where).items():
        ew = f"{where}.profiles.{name}"
        if name not in PROFILES:
            raise InputError(f"{ew}: unknown profile")
        if not isinstance(entry, dict) or set(entry) != ENTRY_KEYS:
            raise InputError(f"{ew}: expected exactly the keys {sorted(ENTRY_KEYS)}")
        check_tag(entry["release"], ew)
        if not isinstance(entry["report"], dict):
            raise InputError(f"{ew}.report: expected an object")
        figures(entry["report"], f"{ew}.report")
        if entry["report"]["profile"] != name or entry["report"]["run_at"] != entry["run_at"]:
            raise InputError(f"{ew}: profile or run_at differs from its report")
    return data


def build(release: str, reports: list[dict], previous: dict | None) -> dict:
    """The release metrics file: this release's reports, the other profiles carried from `previous`."""
    fresh = {}
    for report in reports:
        name = report["profile"]
        if name in fresh:
            raise InputError(f"two reports of profile {name}; give at most one per profile")
        fresh[name] = report
    if previous is not None and previous["release"] == release:
        raise InputError(f"the previous release metrics are of {release} itself")
    profiles = {}
    for name in PROFILES:
        if name in fresh:
            profiles[name] = {"release": release, "run_at": fresh[name]["run_at"], "report": fresh[name]}
        elif previous is not None and name in previous["profiles"]:
            profiles[name] = previous["profiles"][name]
    return {"kind": RELEASE_KIND, "version": RELEASE_VERSION, "release": release, "profiles": profiles}


def _places(figure: str) -> int:
    """Decimals shown: 3 for shares and retrieval ratios, 4 for dollars, none for ms and counts."""
    if figure.endswith("_share") or figure.startswith("recall@") or figure == "mrr":
        return 3
    if figure.endswith("_usd"):
        return 4
    return 0


def _rows_of(release_metrics: dict) -> dict:
    """`(group, figure, label, profile) -> (value, carried entry or None)` of one release metrics file."""
    rows = {}
    for name, entry in release_metrics["profiles"].items():
        carried = entry if entry["release"] != release_metrics["release"] else None
        for (group, figure, label), value in figures(entry["report"], f"profile {name}").items():
            rows[(group, figure, label, name)] = (value, carried)
    return rows


def _order(key: tuple) -> tuple:
    group, figure, label, profile = key
    scope = FIGURES[group][0 if label is not None else 1]
    pattern = next(i for i, p in enumerate(scope) if re.fullmatch(p, figure))
    k = re.search(r"[0-9]+$", figure)
    return (GROUPS.index(group), label is None, label or "", pattern, int(k.group()) if k else 0,
            list(PROFILES).index(profile))


def markdown(current: dict, previous: dict | None) -> str:
    """A heading line naming both releases and one table row per figure of either file."""
    release = current["release"]
    if previous is None:
        lines = [f"Eval metrics of {release}; there is no earlier release to compare with."]
        before = {}
        before_name = "previous"
    else:
        lines = [f"Eval metrics of {release} compared with {previous['release']}."]
        before = _rows_of(previous)
        before_name = previous["release"]
    after = _rows_of(current)
    keys = sorted(set(before) | set(after), key=_order)
    if not keys:
        return "\n".join(lines + ["", "No metric has a value in either release.", ""])
    lines += [
        "",
        f"| Group | Figure | Dataset | Profile | {before_name} | {release} | Change |",
        "|---|---|---|---|---|---|---|",
    ]
    for key in keys:
        group, figure, label, profile = key
        places = _places(figure)
        old = round(before[key][0], places) if key in before else None
        new, carried = (round(after[key][0], places), after[key][1]) if key in after else (None, None)
        if carried is not None:
            change = f"last run {carried['run_at'][:10]} ({carried['release']})"
        elif old is None or new is None:
            change = DASH
        else:
            change = f"{new - old:+.{places}f}"
        cells = [
            group, figure, label or "", profile,
            DASH if old is None else f"{old:.{places}f}",
            DASH if new is None else f"{new:.{places}f}",
            change,
        ]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"
