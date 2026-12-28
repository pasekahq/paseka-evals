"""What the `publish.py` of turn-speed/ and of memory-provenance/ share: the sub-eval and the model of a run, the v1.1
records of its figures, the tokens of a case row, and the command."""

import argparse
import hashlib
import re
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import NamedTuple

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]

from evals import InputError, records, registries  # noqa: E402
from token_prices import cost  # noqa: E402

STAGE, MAIN = "turn", "main"
# A release tag of paseka, and git describe --long, as a build names itself
TAG = re.compile(r"v\d+\.\d+\.\d+(-[0-9A-Za-z.]+)?")
DESCRIBED = re.compile(r"(.+)-(\d+)-g([0-9a-f]{7,40})")


class Source(NamedTuple):
    """Where the answers of a run are from. `model` is that of the route MAIN, None for a script."""
    subeval: dict
    run_class: str
    model: str | None
    registry: records.Registry


class Figure(NamedTuple):
    """A value of a metric, None when nothing is known behind it. `n_total` is None when it cannot be told."""
    metric: str
    value: float | None
    n: int
    n_total: int | None
    slice: dict


def source_of(path: Path, plan: dict, subevals: dict[str, tuple[str, str]]) -> Source:
    """The source of the run whose run.json at `path` holds `plan`. `subevals` has the sub-eval and the class of a run
    by `answers_from`."""
    answers_from = plan.get("answers_from")
    if answers_from not in subevals:
        raise InputError(f"{path}: answers_from {answers_from!r} is none of {', '.join(subevals)}")
    live = answers_from == "gateway"
    if live and MAIN not in plan.get("models", {}):
        raise InputError(f"{path}: no model of route {MAIN}")
    subeval_id, run_class = subevals[answers_from]
    registry = records.load_registry()
    [subeval] = [u for e in registries.load(metrics=registry).evals for u in e.get("subeval", [])
                 if u["id"] == subeval_id]
    return Source(subeval, run_class, plan["models"][MAIN] if live else None, registry)


def subject_of(version: str) -> dict:
    """The release and commit of a build. Only a build of exactly a release tag is of a release."""
    m = DESCRIBED.fullmatch(version)
    tag, ahead, commit = m.groups() if m else (version, "0", None)
    return {"release": tag if ahead == "0" and TAG.fullmatch(tag) else None, "commit": commit}


def dataset_of(name: str, file: Path, subset: str | None) -> dict:
    """The synthetic dataset that `file` defines."""
    return {"id": name, "sha256": hashlib.sha256(file.read_bytes()).hexdigest(), "subset": subset,
            "origin": "synthetic"}


def fields_of(args: argparse.Namespace, source: Source, *, run_id: str, version: str, dataset: dict, producer: str,
              setting: dict) -> dict:
    """The fields of `records.record` that all records of one build share."""
    model = source.model
    return {"dataset": dataset, "setting": {**setting, **({"model": model} if model else {"answers": "script"})},
            "models": {STAGE: model} if model else {}, "subject": subject_of(version),
            "producer": {"name": f"paseka-evals {producer}", "commit": None},
            "run": {"id": run_id, "at": args.run_at, "class": source.run_class, "source": args.run_source,
                    "url": args.run_url}}


def build_records(figures: Iterable[Figure], source: Source, *, epochs: int, fields: dict,
                  where: str = "") -> list[dict]:
    """The v1.1 records of `figures`, without those that have no value. `where` opens the message about an invalid
    one."""
    subeval, out = source.subeval, []
    for figure in figures:
        if figure.value is None:
            continue
        rec = records.record(figure.metric, figure.value, unit=source.registry.get(figure.metric)["unit"], n=figure.n,
                             stage=figure.slice.get("stage", STAGE), slice_=figure.slice,
                             status="measured" if figure.n == figure.n_total else "partial", **fields)
        rec.update(version=records.V11, eval=source.registry.owners[subeval["id"]], subeval=subeval["id"],
                   n_total=figure.n_total, epochs=epochs, scorer=dict(subeval["scorer"]))
        if errors := records.validate(rec, source.registry):
            raise InputError(f"{where}{figure.metric}: {errors[0]}")
        out.append(rec)
    return out


def usage_of(requests: list[dict]) -> dict | None:
    """The tokens of a turn as a case row has them, None when no request counted any."""
    c = cost([(q["model"], q) for q in requests])
    if c["calls"] == c["calls_without_tokens"]:
        return None
    return {"in": c["input_tokens"], "out": c["output_tokens"], "cache_r": c["cache_read_tokens"],
            "cache_w": c["cache_write_tokens"]}


def write(out: Path, files: dict[str, list[dict]]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for name, lines in files.items():
        (out / name).write_text(records.dumps(lines), "utf-8")
        print(f"{out / name}: {len(lines)} lines")


def command(argv: list[str], description: str, publish: Callable[[argparse.Namespace], None],
            run_id: str = "the id of the run") -> int:
    """The exit status of `publish` with the arguments `argv`."""
    parser = argparse.ArgumentParser(prog="publish.py", description=description,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("run", type=Path, metavar="DIR", help="the directory of the run")
    parser.add_argument("--run-id", required=True, help=run_id)
    parser.add_argument("--run-at", required=True, metavar="UTC", help="YYYY-MM-DDTHH:MM:SSZ")
    parser.add_argument("--run-source", metavar="TEXT")
    parser.add_argument("--run-url", metavar="URL")
    parser.add_argument("--out", type=Path, required=True, metavar="OUT")
    try:
        publish(parser.parse_args(argv))
    except InputError as e:
        print(f"publish.py: {e}", file=sys.stderr)
        return 2
    return 0
