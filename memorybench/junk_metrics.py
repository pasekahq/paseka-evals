#!/usr/bin/env python3
"""Per-layer metrics of a junk run (paseka ADR-0180 sections 6 and 7) as `paseka-metric` v1 records,
from the S0 to S5 set of `junk_chain.py nights` and `junk_answers.py` and the junk slice's gold, with
no model call.

  junk_metrics.py --set DIR --gold DIR --run-id ID --run-class CLASS --run-at UTC --out FILE \
      --attribution FILE

GOLD holds `ledger.jsonl`, `carries.jsonl` and `questions.jsonl` of `junk.py`. `--out` gets the
records, `--attribution` one row per question with each link of its gold chain, and stdout a
per-layer table. Exit 0 written, 1 a record the registry refuses, 2 a missing
snapshot, file or field, or gold the set does not match.
"""
import argparse
import json
import sqlite3
import sys
import tempfile
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
# `python3 -I` leaves the script's own directory off sys.path
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from evals import InputError, records  # noqa: E402
from figures import Container, SnapshotSet, pct, slices  # noqa: E402
from junk import DATASET, window_dates  # noqa: E402
from junk_answers import LABELS  # noqa: E402
from junk_chain import SET, TAG, cassette_usage, partition, slice_items  # noqa: E402
from slice_export import ExportError  # noqa: E402
from slice_import import CONNECTORS  # noqa: E402
from snapshots import extract  # noqa: E402
from synthetic import STUB_MODEL  # noqa: E402

PRODUCER = {"name": "paseka-evals memorybench/junk_metrics.py", "commit": None}
KINDS = ("bench-sources", "bench-archive", "bench-garden", "bench-search", "bench-answers", "bench-verdicts")
KS = (1, 5, 8, 30)
K = KS[-1]
# carries.jsonl names a source as junk.py writes the slice, items.jsonl as its connector puts it
ARCHIVE_SOURCE = {**CONNECTORS, "mail": "gmail", "calendar": "calendar"}
LINKS = ("in_archive", "extracted", f"found@{K}", "recalled", "correct")
ERRORS = ("archive_lost", "gardener_lost", "not_found", "not_recalled", "model_ignored", "no_evidence")
EXIT_INVALID, EXIT_INPUT = 1, 2


def read_jsonl(path: Path, keys: tuple[str, ...]) -> list[dict]:
    """The lines of `path`, each an object holding `keys`."""
    if not path.is_file():
        raise InputError(f"{path} is missing")
    rows = [json.loads(x) for x in path.read_text("utf-8").splitlines() if x.strip()]
    for n, r in enumerate(rows, 1):
        missing = [k for k in keys if not isinstance(r, dict) or k not in r]
        if missing:
            raise InputError(f"{path}:{n}: no {', '.join(missing)}")
    return rows


def read_json(path: Path) -> dict:
    if not path.is_file():
        raise InputError(f"{path} is missing")
    return json.loads(path.read_text("utf-8"))


def by_question(rows: list[dict], path: Path) -> dict[str, dict]:
    out = {r["questionId"]: r for r in rows}
    if len(out) != len(rows):
        raise InputError(f"{path}: a question has two rows")
    return out


def label(key: tuple) -> str:
    source, external_id, updated = key
    return f"{source}:{external_id}" + (f"@{updated}" if updated else "")


# --- the gold ---

def read_gold(gold: Path) -> tuple[list[dict], dict[str, list[tuple]]]:
    """The questions and, per ledger fact, the keys `(source, external id, updated of a calendar
    version or None)` of the items carrying it."""
    ledger = {f["id"] for f in read_jsonl(gold / "ledger.jsonl", ("id",))}
    evidence: dict[str, list[tuple]] = {f: [] for f in ledger}
    for n, c in enumerate(read_jsonl(gold / "carries.jsonl", ("source", "external_id", "facts")), 1):
        if c["source"] not in ARCHIVE_SOURCE:
            raise InputError(f"{gold / 'carries.jsonl'}:{n}: source {c['source']!r} is not one of {', '.join(ARCHIVE_SOURCE)}")
        if c["source"] == "calendar" and "updated" not in c:
            raise InputError(f"{gold / 'carries.jsonl'}:{n}: a calendar item without updated")
        key = (c["source"], c["external_id"], c["updated"] if c["source"] == "calendar" else None)
        for f in c["facts"]:
            if f not in evidence:
                raise InputError(f"{gold / 'carries.jsonl'}:{n}: {f} is not a ledger fact")
            evidence[f].append(key)
    questions = read_jsonl(gold / "questions.jsonl", ("id", "type", "facts"))
    for q in questions:
        for f in q["facts"]:
            if not evidence.get(f):
                raise InputError(f"{gold / 'questions.jsonl'}: {q['id']} names {f}, which no item of carries.jsonl carries")
    return questions, evidence


# --- the set ---

class JunkSet:
    """The S0 to S5 snapshots of a junk run, unpacked into `root`."""

    def __init__(self, set_dir: Path, root: Path):
        try:
            extract(set_dir / "index.json", set_dir, root)
        except SystemExit as e:
            raise InputError(str(e)) from None
        self.snap = SnapshotSet(root)
        missing = [k for k in KINDS if self.snap.dir(k) is None]
        if missing:
            raise InputError(f"{set_dir}: the set has no {', '.join(missing)} snapshot")
        self.dir = {k: self.snap.dir(k) for k in KINDS}
        self.info = {k: self.snap.info(k) for k in KINDS}
        s1, s2 = (self.dir[k] / "containers" / TAG for k in ("bench-archive", "bench-garden"))
        for p in (s1 / "items.jsonl", s2 / "garden.sqlite3"):
            if not p.is_file():
                raise InputError(f"{p} is missing")
        self.container = Container(s1, s2)
        self.garden = s2
        self.models = {}
        for stage, kind in (("night", "bench-garden"), ("answer", "bench-answers"), ("judge", "bench-verdicts")):
            model = self.info[kind]["model"]
            if not isinstance(model, str) or not model:
                raise InputError(f"{kind}: snapshot.json names no model")
            self.models[stage] = model
        window = self.info["bench-garden"]["window"]
        self.dates = window_dates(date.fromisoformat(window["start"]), window["days"])
        self.subset = f"{window['start']}+{window['days']}d"
        self.k = self.info["bench-search"]["setting"]["k"]
        self.recall_k = self.info["bench-search"]["setting"]["recall_k"]
        if self.k < K:
            raise InputError(f"bench-search: k {self.k} is under {K}")

    def name(self, kind: str) -> str:
        return self.snap.name(kind)

    def results(self, qid: str, sub: str) -> list[dict]:
        rows = read_json(self.dir["bench-search"] / sub / f"{qid}.json")["results"]
        for r in rows:
            if "source_ref" not in r:
                raise InputError(f"bench-search {sub}/{qid}.json: a fact without source_ref")
        return rows

    def archive_ids(self, key: tuple) -> set[str]:
        """The archive entries of S1 holding the evidence item `key`."""
        source, external_id, updated = key
        return {aid for aid, line in self.container.items.items()
                if line["source"] == ARCHIVE_SOURCE[source] and line["external_id"] == external_id
                and (updated is None or line["record"]["updated"] == updated)}


# --- the chain ---

def chain(q: dict, evidence: dict, s: JunkSet, cited: set[str], answer: dict, verdict: dict) -> dict:
    """The attribution row of question `q` and the counts its figures need."""
    correct = verdict["label"] == "correct"
    keys = sorted({k for f in q["facts"] for k in evidence[f]}, key=label)
    row = {"questionId": q["id"], "type": q["type"], "link": None, "first_failing": None,
           "links": {"in_archive": None, "extracted": None, **{f"found@{k}": None for k in KS},
                     "recalled": None, "correct": correct},
           "evidence": [label(k) for k in keys], "archive_ids": []}
    if not keys:
        if not correct:
            row["link"], row["first_failing"] = "no_evidence", "correct"
        return {"row": row, "gold": False}
    ids = {k: s.archive_ids(k) for k in keys}
    gold = set().union(*ids.values())
    ranked = [Container.archive_id(r["source_ref"]) for r in s.results(q["id"], f"results/{SET}")]
    recall_of = {r["fact_id"]: Container.archive_id(r["source_ref"])
                 for r in s.results(q["id"], "recall") if r.get("fact_id") is not None}
    if None in answer["recalled"] or not set(answer["recalled"]) <= recall_of.keys():
        raise InputError(f"bench-answers: {q['id']} recalled a fact without an id in its recall search")
    recalled = [recall_of[f] for f in answer["recalled"]]
    links = {"in_archive": bool(gold), "extracted": bool(gold & cited),
             **{f"found@{k}": bool(gold & set(ranked[:k])) for k in KS},
             "recalled": bool(gold & set(recalled)), "correct": correct}
    row["links"] = links
    row["archive_ids"] = sorted(gold)
    row["first_failing"] = next((name for name in LINKS if not links[name]), None)
    if not correct:
        row["link"] = ("archive_lost" if not links["in_archive"] else "gardener_lost" if not links["extracted"]
                       else "model_ignored" if links["recalled"] else "not_found" if not links[f"found@{K}"]
                       else "not_recalled")
    first = next((i for i, a in enumerate(ranked) if a in gold), None)
    return {"row": row, "gold": True, "facts": q["facts"], "keys": keys, "ids": ids,
            "recall": {k: sum(1 for key in keys if ids[key] & set(ranked[:k])) / len(keys) for k in KS},
            "rr": 0.0 if first is None else 1 / (first + 1),
            "recalled": len(recalled), "junk": sum(1 for a in recalled if a not in gold)}


# --- the records ---

def metrics(s: JunkSet, questions: list[dict], evidence: dict, run: dict) -> tuple[list[dict], list[dict], list[str]]:
    """(records, attribution rows, the per-layer table's lines)."""
    registry = records.load_registry()
    s3_ids = [q["id"] for q in read_jsonl(s.dir["bench-search"] / "questions.jsonl", ("id",))]
    if sorted(s3_ids) != sorted(q["id"] for q in questions):
        raise InputError("bench-search: its questions are not the gold's")
    p4, p5 = s.dir["bench-answers"] / "answers.jsonl", s.dir["bench-verdicts"] / "verdicts.jsonl"
    answers = by_question(read_jsonl(p4, ("questionId", "recalled", "tokens", "durationMs")), p4)
    verdicts = by_question(read_jsonl(p5, ("questionId", "label", "tokens")), p5)
    for q in questions:
        if q["id"] not in answers or q["id"] not in verdicts:
            raise InputError(f"{q['id']}: no S4 answer or S5 verdict")
        if verdicts[q["id"]]["label"] not in LABELS:
            raise InputError(f"{p5}: {q['id']} has label {verdicts[q['id']]['label']!r}")
    cited = {Container.archive_id(f["source_ref"]) for f in s.container.facts} - {None}
    chains = [chain(q, evidence, s, cited, answers[q["id"]], verdicts[q["id"]]) for q in questions]
    rows = [{"run": run["id"], **c["row"]} for c in chains]
    gold = [c for c in chains if c["gold"]]
    nights = {n["day"]: n for n in read_jsonl(s.garden / "nights.jsonl", ("day", "wall_s", "served"))}
    # recorded answers measure the harness and not the model that gave them (ADR-0180): in a replay run or a stub's
    # every figure, else those read of a stage that was replayed; a verdict also depends on the answer
    harness = set()
    if run["class"] == "replay" or any(STUB_MODEL in m.split("+") for m in s.models.values()):
        harness = set(KINDS)
    if all(n.get("mode") == "replay" for n in nights.values()):
        harness.add("bench-garden")
    if s.info["bench-answers"].get("mode") == "replay":
        harness |= {"bench-answers", "bench-verdicts"}
    if s.info["bench-verdicts"].get("mode") == "replay":
        harness.add("bench-verdicts")
    dataset = {"id": DATASET, "sha256": s.info["bench-sources"]["inputs"]["slice"], "subset": s.subset,
               "origin": "synthetic"}
    out = []

    def add(metric, value, n, kind, models, slice_=None, setting=None, status_=None):
        m = registry.get(metric)
        out.append(records.record(
            metric, round(value, 6) if isinstance(value, float) else value, unit=m["unit"], n=n, dataset=dataset,
            stage=m["stage"] if m["stage"] != "*" else slice_["stage"], run=run, producer=PRODUCER, slice_=slice_,
            setting=setting, subject=s.info[kind]["subject"], models=models, output_snapshot=s.name(kind),
            status=status_ or ("harness-only" if kind in harness else "measured")))

    night, answer, judge = ({k: s.models[k]} for k in ("night", "answer", "judge"))
    every = {**night, **answer, **judge}
    # the archive and the garden
    keys = {k for c in gold for k in c["keys"]}
    ids = {k: v for c in gold for k, v in c["ids"].items()}
    facts = {f for c in gold for f in c["facts"]}
    if keys:
        add("archive.evidence_share", sum(1 for k in keys if ids[k]) / len(keys), len(keys), "bench-archive", {})
        add("gardener.evidence_coverage", sum(1 for k in keys if ids[k] & cited) / len(keys), len(keys),
            "bench-garden", night)
        lost = sum(1 for f in facts if not any(ids[k] & cited for k in evidence[f]))
        add("gardener.lost_share", lost / len(facts), len(facts), "bench-garden", night)
    # the search
    k_setting = {"k": s.k}
    add("retrieval.n", len(gold), len(gold), "bench-search", night, setting=k_setting)
    if gold:
        for k in KS:
            add(f"retrieval.hit@{k}", sum(c["row"]["links"][f"found@{k}"] for c in gold) / len(gold), len(gold),
                "bench-search", night, setting=k_setting)
            add(f"retrieval.recall@{k}", sum(c["recall"][k] for c in gold) / len(gold), len(gold), "bench-search",
                night, setting=k_setting)
        add("retrieval.mrr", sum(c["rr"] for c in gold) / len(gold), len(gold), "bench-search", night,
            setting=k_setting)
        # the recall block of the answer turn
        r_setting = {"recall_k": s.recall_k}
        add("preload.fact_before_turn_share", sum(c["row"]["links"]["recalled"] for c in gold) / len(gold),
            len(gold), "bench-answers", {**night, **answer}, setting=r_setting)
        shown = sum(c["recalled"] for c in gold)
        if shown:
            add("preload.junk_share", sum(c["junk"] for c in gold) / shown, shown, "bench-answers",
                {**night, **answer}, setting=r_setting)
    # the answers
    a_setting = {"k": s.k, "recall_k": s.recall_k}
    judged = [{"type": r["type"], "correct": r["links"]["correct"]} for r in rows]
    for sl, rs in slices(judged):
        add("answer.accuracy", sum(r["correct"] for r in rs) / len(rs), len(rs), "bench-verdicts", every, sl,
            a_setting)
    fps = [r for r in judged if r["type"] == "false_premise"]
    if fps:
        add("false_premise.honest_share", sum(r["correct"] for r in fps) / len(fps), len(fps), "bench-verdicts",
            every, {"category": "false_premise"}, a_setting)
    wrong = [r["link"] for r in rows if r["link"]]
    add("e2e_errors.total", len(wrong), len(rows), "bench-verdicts", every, setting=a_setting)
    for e in ERRORS:
        # the garden alone decides that it lost the evidence
        of_garden = e == "gardener_lost" and "bench-garden" in harness
        add(f"e2e_errors.{e}", wrong.count(e), len(rows), "bench-verdicts", every, setting=a_setting,
            status_="harness-only" if of_garden else None)
    # tokens and time
    route2 = {"route": s.info["bench-garden"]["inputs"]["route"]}
    raw = {d: len(items) for d, items in partition(slice_items(s.dir["bench-sources"] / "slice"), s.dates).items()}
    used = {}
    for d in s.dates:
        if d not in nights:
            raise InputError(f"{s.garden / 'nights.jsonl'}: no night {d}")
        used[d] = cassette_usage(s.garden / "nights" / f"{d}.jsonl")[:2]
    add("cost.tokens_in", sum(u[0] for u in used.values()), None, "bench-garden", night, {"stage": "night"}, route2)
    add("cost.tokens_out", sum(u[1] for u in used.values()), None, "bench-garden", night, {"stage": "night"}, route2)
    for d in s.dates:
        add("cost.tokens_in", used[d][0], None, "bench-garden", night, {"stage": "night", "day": d}, route2)
        add("cost.tokens_out", used[d][1], None, "bench-garden", night, {"stage": "night", "day": d}, route2)
        if raw[d]:
            add("cost.tokens_in_per_100_items", used[d][0] * 100 / raw[d], raw[d], "bench-garden", night,
                {"day": d}, route2)
            add("cost.tokens_out_per_100_items", used[d][1] * 100 / raw[d], raw[d], "bench-garden", night,
                {"day": d}, route2)
        # a night with a turn served from a cassette did not wait on the model for that turn
        add("speed.night_wall_ms", round(nights[d]["wall_s"] * 1000), None, "bench-garden", night, {"day": d}, route2,
            "harness-only" if nights[d]["served"] else None)
    for stage, kind, rs, models in (("answer", "bench-answers", answers, answer), ("judge", "bench-verdicts", verdicts, judge)):
        rs = [rs[q["id"]] for q in questions]
        st = {"route": s.info[kind]["inputs"]["route"]}
        add("cost.tokens_in", sum(r["tokens"]["in"] for r in rs), len(rs), kind, models, {"stage": stage}, st)
        add("cost.tokens_out", sum(r["tokens"]["out"] for r in rs), len(rs), kind, models, {"stage": stage}, st)
    ms = [answers[q["id"]]["durationMs"] for q in questions]
    st4 = {"route": s.info["bench-answers"]["inputs"]["route"]}
    add("speed.turn_ms", pct(ms, 50), len(ms), "bench-answers", answer, {"turn": "answer"}, st4)
    add("speed.turn_ms", pct(ms, 95), len(ms), "bench-answers", answer, {"turn": "answer", "percentile": 95}, st4)

    table = [f"{len(gold)} of {len(rows)} questions with gold, "
             f"harness-only: {', '.join(k for k in KINDS if k in harness) or 'none'}",
             f"{'link':<12} {'pass':>4} {'of':>4}"]
    for name in ("in_archive", "extracted", *(f"found@{k}" for k in KS), "recalled", "correct"):
        table.append(f"{name:<12} {sum(c['row']['links'][name] for c in gold):>4} {len(gold):>4}")
    table.append(f"answers correct {sum(r['correct'] for r in judged)} of {len(judged)}; wrong {len(wrong)}: "
                 + ", ".join(f"{e} {wrong.count(e)}" for e in ERRORS))
    table.append(f"tokens in/out: night {sum(u[0] for u in used.values())}/{sum(u[1] for u in used.values())}, "
                 + ", ".join(f"{st} {sum(r['tokens']['in'] for r in rs.values())}/{sum(r['tokens']['out'] for r in rs.values())}"
                             for st, rs in (("answer", answers), ("judge", verdicts))))
    table.append(f"answer turn ms p50 {pct(ms, 50):.0f}, p95 {pct(ms, 95):.0f}; night wall s "
                 + ", ".join(f"{d} {nights[d]['wall_s']}" for d in s.dates))
    return out, rows, table


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="junk_metrics.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("--set", required=True, type=Path, help="the set with S0 to S5")
    ap.add_argument("--gold", required=True, type=Path, help="the junk slice's ledger, carries and questions")
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--run-class", required=True, choices=records.CLASSES)
    ap.add_argument("--run-at", required=True, help="UTC YYYY-MM-DDTHH:MM:SSZ")
    ap.add_argument("--out", required=True, type=Path, help="the metric records")
    ap.add_argument("--attribution", required=True, type=Path, help="one attribution row per question")
    a = ap.parse_args(argv)
    if not records.UTC.fullmatch(a.run_at):
        ap.error("--run-at is not UTC YYYY-MM-DDTHH:MM:SSZ")
    run = {"id": a.run_id, "at": a.run_at, "class": a.run_class, "source": "memorybench/junk_metrics.py", "url": None}
    try:
        questions, evidence = read_gold(a.gold)
        with tempfile.TemporaryDirectory() as tmp:
            recs, rows, table = metrics(JunkSet(a.set.resolve(), Path(tmp)), questions, evidence, run)
    except (InputError, ExportError, OSError, ValueError, KeyError, sqlite3.Error) as e:
        what = f"a field is missing: {e}" if isinstance(e, KeyError) else str(e)
        print(f"junk_metrics.py: {what}", file=sys.stderr)
        return EXIT_INPUT
    registry = records.load_registry()
    bad = [e for r in recs for e in records.validate(r, registry)]
    if bad:
        print(f"junk_metrics.py: a record is invalid: {bad[0]}", file=sys.stderr)
        return EXIT_INVALID
    a.out.write_text(records.dumps(recs), "utf-8")
    a.attribution.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), "utf-8")
    print("\n".join(table))
    print(f"{len(recs)} records to {a.out}, {len(rows)} attribution rows to {a.attribution}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
