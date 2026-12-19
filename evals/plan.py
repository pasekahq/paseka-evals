"""`plan`: the sub-evals of one manual expensive-evals run, their estimated tokens and runner commands.

`select` refuses an unknown or repeated sub-eval, one placed on bitlaunch and one without a runner
command; `markdown` is the cost table of the run summary.
"""

from evals import InputError, registries

NO_ESTIMATE = "нет оценки"


def select(regs: registries.Registries, ids: list[str]) -> list[dict]:
    """The sub-evals named by `ids`, in that order; every refusal is listed in one `InputError`."""
    known = {u["id"]: u for e in regs.evals for u in e.get("subeval", [])}
    errors, chosen = [], []
    for sid in ids:
        u = known.get(sid)
        if u is None:
            errors.append(f"sub-eval {sid!r} is not in the eval registry")
        elif u in chosen:
            errors.append(f"sub-eval {sid} is named twice")
        elif u["placement"] != "runner":
            errors.append(f"sub-eval {sid} has placement {u['placement']}, not runner")
        elif "command" not in u:
            errors.append(f"sub-eval {sid} has no runner command")
        else:
            chosen.append(u)
    if not ids:
        errors.append("no --subeval given")
    if errors:
        raise InputError("; ".join(errors))
    return chosen


def tokens(u: dict) -> int | None:
    """Estimated model tokens of one run of the sub-eval: `cost_estimate` × `epochs`, None when not estimated."""
    return u["cost_estimate"] * u["epochs"] if "cost_estimate" in u else None


def markdown(subevals: list[dict]) -> str:
    lines = ["| sub-eval | model | placement | epochs | estimated tokens |", "|---|---|---|---:|---:|"]
    for u in subevals:
        t = tokens(u)
        lines.append(f"| {u['id']} | {u['model']} | {u['placement']} | {u['epochs']} | "
                     f"{NO_ESTIMATE if t is None else f'{t:,}'} |")
    known = [t for t in map(tokens, subevals) if t is not None]
    missing = len(subevals) - len(known)
    total = f"{sum(known):,}" + (f" + {NO_ESTIMATE} ({missing})" if missing else "")
    lines.append(f"| total | | | | {total} |")
    return "\n".join(lines) + "\n"


def commands(subevals: list[dict]) -> str:
    """One `<sub-eval id><TAB><command>` line per sub-eval, for the run job's loop."""
    return "".join(f"{u['id']}\t{u['command']}\n" for u in subevals)
