#!/usr/bin/env python3
"""People identity end to end: does one person of raw chats end up as exactly one card, and if not, which stage of the
night lost them?

  people_identity.py --bin DIR --out OUT --run-id ID [--run-at UTC] [--embedder FILE] [--route R]
                     [--gateway SOCK] [--run-source TEXT] [--run-url URL]
  people_identity.py --bin DIR --out OUT --check [--embedder FILE]      render and load every case, no model

DIR holds the release binaries and its embedder file. Every case of `cases.jsonl` gets a fresh `pstack.py` stack: the
first delivery goes into the archive, nights run until no unit waits, the second delivery follows with its own nights,
and one more night ends the case. The garden is read through C7, and its store read-only for what C7 does not answer:
the sources of a fact and the verdicts of the merge judge. OUT/outcomes/<case>.json ends a case; the same command
started again skips the finished ones and scores all of them. OUT/started_at keeps the UTC clock of the first start,
the run's time unless --run-at gives one. OUT/gardens/<case> keeps the store, the night reports and the cassette of the
model turns. The answers of all cases come from one model, or the run is refused.

OUT gets `summary.md` (one table), `records.jsonl` (`paseka-metric` v1.1) and `cases.jsonl` (a `paseka-case` row per
gold person). Exit 0 whatever the figures are. Standard library only.
"""

import argparse
import base64
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent), str(HERE.parent / "memorybench")]

import identity_score  # noqa: E402
import identity_set  # noqa: E402
import pstack  # noqa: E402
from evals import InputError, cases as case_rows, records  # noqa: E402
from evals.c4g_proxy import turns_of  # noqa: E402
from night_live import one_model, run_nights, turns  # noqa: E402
from night_replay import BINARIES, Stack, garden_dir  # noqa: E402
from search_rerun import garden_version  # noqa: E402
from snapshots import sha256_file  # noqa: E402

EVAL, SUBEVAL, STAGE = "people-identity", "people-identity.cards", "night"
SCORER = {"id": "people-identity-gold", "version": "1"}
PRODUCER = {"name": "paseka-evals people-identity/people_identity.py", "commit": None}
EMBEDDER = "paseka-garden-e5-small.paseka-infer"
SOURCES = "SELECT source_ref, observed_at FROM fact_sources WHERE fact = ? ORDER BY rowid"
FACT_PARTS = ("current", "past", "upcoming")
PAGE = 200
MERGE_PAGE = 50
DENSE_TIMEOUT_S = 120
LOG_TAIL = 1500


# --- the garden's answers ---

def pages(ask, method: str, key: str, **body) -> list[dict]:
    out = []
    while True:
        page = ask(method, {**body, "limit": PAGE, "offset": len(out)})
        out += page[key]
        if not page["more"]:
            return out


def merged_into(ask, entity: str) -> list[str]:
    """The names of the entities whose merge into `entity` stands."""
    out, before = [], {}
    while True:
        page = ask("merge_review", {"limit": MERGE_PAGE, **before})
        out += [m["from"]["name"] for m in page["merges"] if m["state"] == "applied" and m["into"]["entity"] == entity]
        if "next" not in page:
            return out
        before = {"before": page["next"]}


def people_now(ask, entities: list[str]) -> dict[str, str]:
    """Per id, the live person it stands for; an id that stands for none is left out."""
    out = {}
    for i in range(0, len(entities), PAGE):
        asked = entities[i:i + PAGE]
        answers = ask("people_now", {"entities": asked})["answers"]
        out.update({e: a["entity"] for e, a in zip(asked, answers, strict=True) if a["status"] == "person"})
    return out


def has_table(store: sqlite3.Connection, name: str) -> bool:
    return store.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone() is not None


def identity_questions(ask, store: sqlite3.Connection) -> int:
    """Questions to the owner about who somebody is: candidates whose name fits several entities, the questions of a card
    check but `contradiction`, which is about two facts, and the open ones of `who_question`. A garden that does not ask
    one of the last two kinds has no table of it."""
    count = sum(i["reason"] == "ambiguous_entity" for i in ask("digest", {"limit": PAGE})["items"])
    if has_table(store, "card_question"):
        count += store.execute("SELECT count(*) FROM card_question WHERE relation <> 'contradiction'").fetchone()[0]
    if has_table(store, "who_answers"):
        count += ask("who_question", {})["open"]
    return count


def read_garden(ask, store_path: Path) -> dict:
    """What identity_score.score reads, from `ask(method, body)` of C7 and the garden's store."""
    store = sqlite3.connect(f"file:{store_path}?mode=ro", uri=True)
    try:
        cards = []
        for p in pages(ask, "people", "people"):
            facts = {}
            for part in FACT_PARTS:
                for f in pages(ask, "person_facts", "facts", entity=p["entity"], part=part):
                    facts[f["fact_id"]] = [list(r) for r in store.execute(SOURCES, (f["fact_id"],))]
            cards.append({**{k: p[k] for k in ("entity", "name", "aliases", "owner")}, "facts": facts})
        judged = store.execute("SELECT id, a, b, verdict FROM merge_verdicts ORDER BY id").fetchall()
        now = people_now(ask, sorted({e for _, a, b, _ in judged for e in (a, b)}))
        verdicts = [{"id": i, "a": now[a], "b": now[b], "verdict": v} for i, a, b, v in judged
                    if a in now and b in now and now[a] != now[b]]
        return {"cards": cards, "verdicts": verdicts,
                "merged_into_owner": [n for p in cards if p["owner"] for n in merged_into(ask, p["entity"])],
                "questions": identity_questions(ask, store)}
    finally:
        store.close()


# --- one case ---

def write_whole(path: Path, text: str) -> None:
    """Writes `path` in one step, so that an interrupted run leaves no half of it."""
    part = path.with_name(path.name + ".part")
    part.write_text(text, "utf-8")
    os.replace(part, path)


def open_stack(stack: Stack, case: dict, route: str, gateway: str) -> None:
    """A fresh archive and garden of the case, the garden knowing its owner and with its embedder ready."""
    tag, owner = case["id"], case["owner"]
    shutil.rmtree(stack.cdir(tag), ignore_errors=True)
    stack.pstack(["up", tag, "--services", "memory", "--sources", "*", "--route", route], gateway=gateway)
    with open(stack.cdir(tag) / "paseka.toml", "a", encoding="utf-8") as f:
        f.write(f"\n[garden.owner]\nname = {json.dumps(owner['name'], ensure_ascii=False)}\n"
                f"aliases = {json.dumps(owner['aliases'], ensure_ascii=False)}\n")
    stack.pstack(["up", tag], gateway=gateway)
    wait_dense(asker(stack, tag, "garden"), tag)


def asker(stack: Stack, tag: str, service: str):
    sock = str(Path(pstack.rdir(tag, str(stack.run))) / f"{service}.sock")
    return lambda method, body: pstack.post(sock, method, body)


def wait_dense(ask, tag: str) -> None:
    """Waits until the garden's embedder is ready: it is down while the model file is verified, and a night without it
    would offer the judge fewer pairs."""
    deadline = time.monotonic() + DENSE_TIMEOUT_S
    while (health := ask("health", {}))["dense"] != "ready":
        if health["dense"] == "off" or time.monotonic() > deadline:
            raise InputError(f"{tag}: the garden's embedder is {health['dense']}: {health.get('dense_error')}")
        time.sleep(0.5)


def put_items(ask, items: list[dict]) -> None:
    for i in items:
        body = {k: i[k] for k in ("source", "external_id", "who", "at", "kind", "text") if k in i}
        done = ask("put", {**body, "bytes_b64": base64.b64encode(i["raw"]).decode()})
        if done != {"id": identity_set.item_id(i), "status": "stored"}:
            raise InputError(f"{i['source']} {i['external_id']}: the archive answered {done}")


def nights(stack: Stack, tag: str, cassette: Path, gateway: str) -> dict:
    reports = stack.cdir(tag) / "night" / "runs"
    before = len(list(reports.glob("*.jsonl")))
    count, failures, total = run_nights(stack, tag, cassette, gateway)
    if len(list(reports.glob("*.jsonl"))) == before or "waiting" not in total:
        log = (stack.cdir(tag) / "logs" / "night.log").read_text("utf-8", "replace")
        raise InputError(f"{tag}: the night left no whole report: {log[-LOG_TAIL:]}")
    return {"nights": count, "gateway_failures": failures, "waiting": total["waiting"]}


def live_case(stack: Stack, case: dict, route: str, gateway: str, garden: Path) -> dict:
    """Runs the case through its nights and copies its garden to `garden`; the outcome of the case."""
    tag, started = case["id"], time.monotonic()
    cassette = stack.cdir(tag) / "cassette.jsonl"
    open_stack(stack, case, route, gateway)
    try:
        ran = []
        for items in identity_set.render(case):
            put_items(asker(stack, tag, "memory"), items)
            ran.append(nights(stack, tag, cassette, gateway))
        # a fact that waits for the judge is in no person's list, and a merge can offer a new pair
        ran.append(nights(stack, tag, cassette, gateway))
        answers = read_garden(asker(stack, tag, "garden"), stack.cdir(tag) / "garden.sqlite3")
    finally:
        stack.down(tag)
    shutil.rmtree(garden, ignore_errors=True)
    garden_dir(stack, tag, garden)
    shutil.copyfile(cassette, garden / "cassette.jsonl")
    shutil.rmtree(stack.cdir(tag))
    spent = turns_of(str(garden / "cassette.jsonl"))
    return {"case": tag, "model": one_model(turns(garden / "cassette.jsonl"), tag), "turns": len(spent),
            "tokens_in": sum(t["in"] for t in spent), "tokens_out": sum(t["out"] for t in spent),
            "nights": sum(r["nights"] for r in ran), "gateway_failures": sum(r["gateway_failures"] for r in ran),
            "waiting": ran[-1]["waiting"], "wall_s": round(time.monotonic() - started, 1), "answers": answers}


def check_case(stack: Stack, case: dict, route: str, gateway: str) -> None:
    """Loads every delivery of the case and reads the garden, which holds the owner alone; no night runs."""
    tag = case["id"]
    open_stack(stack, case, route, gateway)
    try:
        for items in identity_set.render(case):
            put_items(asker(stack, tag, "memory"), items)
        cards = read_garden(asker(stack, tag, "garden"), stack.cdir(tag) / "garden.sqlite3")["cards"]
    finally:
        stack.down(tag)
    if [c["owner"] for c in cards] != [True]:
        raise InputError(f"{tag}: a garden before its first night holds {[c['name'] for c in cards]}")
    shutil.rmtree(stack.cdir(tag))


# --- the figures ---

def person_rows(run_id: str, case: dict, outcome: dict, result: dict) -> list[dict]:
    names = {c["entity"]: c["name"] for c in outcome["answers"]["cards"]}
    out = []
    for p, r in result["people"].items():
        cards = ", ".join(f"{names[c]} [{c}]" for c in r["cards"]) or "none"
        out.append(case_rows.row(run_id, SUBEVAL, f"{case['id']}/{p}", "fail" if r["stage"] else "pass",
                                 answer=f"cards: {cards}", explanation=case["why"], attribution=r["stage"],
                                 model=outcome["model"]))
    return out


def figures(results: list[dict]) -> dict:
    """The figures of the results of `identity_score.score`, summed."""
    people = [r for res in results for r in res["people"].values()]
    return {"people": len(people), "one_card": sum(r["stage"] is None for r in people),
            "lost_at": Counter(r["stage"] for r in people if r["stage"]),
            **{k: sum(len(res[k]) for res in results) for k in ("split", "mixed", "unnamed")},
            **{k: sum(res[k] for res in results) for k in ("questions", "untraced")}}


def build_records(cases: list[dict], results: dict[str, dict], outcomes: list[dict], *, dataset: dict, run: dict,
                  subject: dict, model: str) -> list[dict]:
    out = []
    status = "partial" if any(o["waiting"] for o in outcomes) else "measured"

    def add(metric, value, unit, n, slice_):
        rec = records.record(metric, value, unit=unit, n=n, dataset=dataset, stage=STAGE, run=run,
                             producer=dict(PRODUCER), slice_=slice_, subject=subject, models={"night": model},
                             status=status)
        rec.update(version=records.V11, eval=EVAL, subeval=SUBEVAL, n_total=n, epochs=1, scorer=dict(SCORER))
        out.append(rec)

    slices = [{}] + [{"class": k} for k in identity_set.CLASSES] + [{"lang": x} for x in identity_set.LANGS]
    for slice_ in slices:
        f = figures([results[c["id"]] for c in cases if all(c[k] == v for k, v in slice_.items())])
        add("gardener.one_card_share", round(f["one_card"] / f["people"], 6), "share", f["people"], slice_)
        for metric, key in (("gardener.split_people", "split"), ("gardener.mixed_cards", "mixed"),
                            ("gardener.unnamed_cards", "unnamed"), ("gardener.identity_questions", "questions")):
            add(metric, f[key], "count", f["people"], slice_)
        if not slice_:
            for stage in identity_score.STAGES:
                add("gardener.people_lost", f["lost_at"][stage], "count", f["people"], {"lost_at": stage})
    for metric, key in (("cost.tokens_in", "tokens_in"), ("cost.tokens_out", "tokens_out")):
        add(metric, sum(o[key] for o in outcomes), "tokens", len(cases), {"stage": STAGE})
    return out


def table(cases: list[dict], results: dict[str, dict], outcomes: list[dict], model: str, dataset: str) -> str:
    def line(name, f, lost):
        return (f"| {name} | {f['one_card']}/{f['people']} | {f['split']} | {f['mixed']} | {f['unnamed']} | "
                f"{f['questions']} | {lost or '–'} |")

    out = [f"Set `{dataset}`, model `{model}`, {sum(o['turns'] for o in outcomes)} calls, tokens "
           f"{sum(o['tokens_in'] for o in outcomes)} in / {sum(o['tokens_out'] for o in outcomes)} out, "
           f"{sum(o['wall_s'] for o in outcomes) / 60:.0f} min.", "",
           "| case | people on one card of their own | split people | mixed cards | unnamed cards | "
           "identity questions | lost at |",
           "|---|---|---|---|---|---|---|"]
    for c in cases:
        r = results[c["id"]]
        lost = ", ".join(f"{p}: {x['stage']}" for p, x in r["people"].items() if x["stage"])
        out.append(line(c["id"], figures([r]), lost))
    total = figures(list(results.values()))
    out.append(line("total", total, ", ".join(f"{s} {total['lost_at'][s]}" for s in identity_score.STAGES
                                              if total["lost_at"][s])))
    if total["untraced"]:
        out += ["", f"{total['untraced']} fact source(s) name no message of their case and count for nobody."]
    waiting = [o["case"] for o in outcomes if o["waiting"]]
    if waiting:
        out += ["", f"Units still waited after the last night of {', '.join(waiting)}: a loss there may be of an "
                    "unread chat."]
    return "\n".join(out) + "\n"


# --- the run ---

def finish(args, at: str, out: Path, cases: list[dict], pin: dict, outcomes: list[dict], subject: dict) -> None:
    """Scores the outcomes and writes the run's table, records and rows."""
    models = sorted({o["model"] for o in outcomes})
    if len(models) != 1:
        raise InputError(f"{out}: the cases were answered by {', '.join(models)}, not by one model")
    results = {c["id"]: identity_score.score(c, identity_set.origins(c), o["answers"]) for c, o in zip(cases, outcomes)}
    rows = case_rows.checked([r for c, o in zip(cases, outcomes)
                              for r in person_rows(args.run_id, c, o, results[c["id"]])])
    recs = build_records(cases, results, outcomes, model=models[0], subject=subject,
                         dataset={"id": pin["dataset"], "sha256": pin["sha256"], "subset": None, "origin": "synthetic"},
                         run={"id": args.run_id, "at": at, "class": "model-chain", "source": args.run_source,
                              "url": args.run_url})
    registry = records.load_registry()
    errors = [e for r in recs for e in records.validate(r, registry)]
    if errors:
        raise InputError(f"records: {errors[0]}")
    text = table(cases, results, outcomes, models[0], pin["dataset"])
    (out / "cases.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), "utf-8")
    (out / "records.jsonl").write_text(records.dumps(recs), "utf-8")
    (out / "summary.md").write_text(text, "utf-8")
    print(text)


def start_time(out: Path, asked_before: bool) -> str | None:
    """The UTC time of the run's first start, kept in OUT; None for an OUT whose first start kept none."""
    kept = out / "started_at"
    if not kept.exists():
        if asked_before:
            return None
        write_whole(kept, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) + "\n")
    return kept.read_text("utf-8").strip()


def run(args) -> int:
    cases, pin = identity_set.load_set()
    bin_dir, out = args.bin.resolve(), args.out.resolve()
    embedder = (args.embedder or bin_dir / EMBEDDER).resolve()
    _, subject, _ = garden_version(bin_dir)
    if args.check:
        out.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=out) as tmp, Stack(Path(tmp) / "stack", bin_dir, embedder) as stack:
            for case in cases:
                check_case(stack, case, args.route, args.gateway)
                print(f"{case['id']}: loaded", flush=True)
        return 0
    asked = {**pin, "route": args.route, "embedder": sha256_file(embedder),
             "binaries": {n: sha256_file(bin_dir / n) for n in BINARIES}}
    (out / "outcomes").mkdir(parents=True, exist_ok=True)
    plan = out / "asked.json"
    if plan.exists() and json.loads(plan.read_text("utf-8")) != asked:
        raise InputError(f"{out} holds a run of another set, build or route")
    # before the plan, so that an OUT with a plan and no time is one that never kept it
    started = start_time(out, plan.exists())
    at = args.run_at or started
    if at is None:
        raise InputError(f"{out} keeps no time of its first start: give --run-at")
    write_whole(plan, json.dumps(asked, indent=1) + "\n")
    done = {c["id"]: out / "outcomes" / f"{c['id']}.json" for c in cases}
    todo = [c for c in cases if not done[c["id"]].exists()]
    if todo:
        shutil.rmtree(out / "stack", ignore_errors=True)
        with Stack(out / "stack", bin_dir, embedder) as stack:
            for case in todo:
                outcome = live_case(stack, case, args.route, args.gateway, out / "gardens" / case["id"])
                write_whole(done[case["id"]], json.dumps(outcome, ensure_ascii=False, indent=1) + "\n")
                print(f"{case['id']}: {outcome['turns']} calls, {outcome['nights']} nights, {outcome['wall_s']} s",
                      flush=True)
    finish(args, at, out, cases, pin, [json.loads(done[c["id"]].read_text("utf-8")) for c in cases], subject)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="people_identity.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("--bin", required=True, type=Path, help="directory holding " + ", ".join(BINARIES))
    ap.add_argument("--embedder", type=Path, help=f"default {EMBEDDER} of --bin")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--check", action="store_true", help="render and load every case, no model")
    ap.add_argument("--route", default=pstack.ROUTE, help="the gateway's route of the night's model")
    ap.add_argument("--gateway", default=pstack.GATEWAY, help="the qb gateway's socket")
    ap.add_argument("--run-id")
    ap.add_argument("--run-at", help="UTC, YYYY-MM-DDTHH:MM:SSZ; default the first start of the run in OUT")
    ap.add_argument("--run-source")
    ap.add_argument("--run-url")
    args = ap.parse_args(argv)
    if not args.check and not args.run_id:
        ap.error("a run needs --run-id")
    try:
        return run(args)
    except InputError as e:
        print(f"people_identity.py: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
