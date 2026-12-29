#!/usr/bin/env python3
"""Free figures of a MemoryBench snapshot set (paseka ADR-0180 sections 5 and 7): no model call.

  figures.py --set DIR --meta RUN_META.json [--producer-commit SHA] --out RECORDS.jsonl
             [--per-question ATTRIBUTION.jsonl] [--selection IDS.txt]
             [--run-id ID --run-class CLASS --run-at UTC [--run-source S] [--run-url URL]]
             [--input-stage S0..S5]

DIR is a snapshot set unpacked by `snapshots.py extract` (index.json and one directory per
snapshot) or written by `search_rerun.py` or `night_replay.py`. `--selection` restricts every figure and the
attribution to the listed question ids; where that leaves out questions of a subset, its records carry
`slice.selection`, the first 12 hex digits of the sha256 of the sorted ids kept, so they never share a
comparison key with the whole run. A record's `run` is the meta's unless `--run-*` name a run
of its own, such as a CI rerun of S3; a replayed S2 (`"replay": true` in its `snapshot.json`)
needs a run of its own of class `replay`. A record's `output_snapshot` is the set's snapshot its figure is
measured on; its `input_snapshot` the set's snapshot of `--input-stage`, the stage the run read (S2 for an S3
rerun, S1 for a night replay, S3 for an answer rerun), null without it (a run from the sources). A record's `subject` is the one in `snapshot.json` of the
stage whose binaries produced its input: S3 for retrieval, speed, context tokens and the
attribution, S2 for the garden's figures; `setting.k` is S3's, and so is `setting.embedder`: the meta's id when S3 used
the meta's model file, else `sha256:` and the first 12 hex digits of the file's sha256. Figures, each written as
`paseka-metric` v1 records per dataset subset (every run, and the union of a dataset's runs) and
per question category:

- `retrieval.hit@N`, `retrieval.recall@N` (N = 1, 3, 5, 10, 30), `retrieval.mrr`: from S3's top k
  facts against S0's evidence turns. A fact cites one archive item, one turn
  (`source_ref` -> items.jsonl -> external id); a hit is a fact citing a gold turn. A lower
  bound: another turn may say the same.
- `speed.search_p50_ms`, `speed.search_p95_ms`: the C7 search round trip recorded in the run
  (`measured` = `in-run`) and the isolated warm pass (`isolated`, k 5 and 30) when S3 has it.
- `tokens.context_per_question` at k 5 and 30: mean context tokens of the answer prompt, from S3's
  `context-tokens.jsonl` (MemoryBench's tokenizer); without it, chars / 4 of the facts rendered
  as the engine's garden_search tool returns them.
- `gardener.evidence_coverage`: share of the gold evidence turns that at least one current fact
  of S2 cites.
- `gardener.fact_date_wrong_share`: share of current facts whose `valid_from` falls on a later
  UTC day than the time of the turn they cite (S1 archive `at`; `observed_at` without S1).
- `gardener.accepted_facts`, `gardener.stalled_sessions`, `cost.tokens_in` and `cost.tokens_out`
  of the night: from S2's night reports. Their `usd` is left out: it is priced at the stack
  config's placeholder prices, not at the model's list price. The `cost.*` records go only under
  the meta's run, the one that spent them, and never for a replayed S2, which spent nothing.
- A replayed S2's garden figures are `harness-only`, since its night served recorded answers,
  except `gardener.fact_date_wrong_share`: the dates come from the code after the model.
- `e2e_errors.*`: every wrong verdict of S5 attributed to one link: `not_searched` (no S3
  result), `no_evidence` (the question has no evidence annotation), `gardener_lost` (no current
  fact cites a gold turn), `not_found` (a fact cites one, but none is in the top k), else
  `model_ignored` (a fact citing gold was in the top k and the answer is still wrong). When S5's
  answers were given on another S3 than the set's (a search rerun), only `not_searched`, `not_found`
  and `model_ignored` are written: the total and the other links are figures of the old answers and
  their garden, not of the rerun's binaries.
"""
import argparse
import hashlib
import json
import sqlite3
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

NS = (1, 3, 5, 10, 30)
CONTEXT_KS = (5, 30)
PRODUCER = "paseka-evals memorybench/figures.py"
RUN_FIELDS = ("id", "at", "class", "source", "url")
CATEGORY_EXCLUDED = "adversarial"  # LoCoMo's false-premise category, outside its headline
MEASURED_IN_REPLAY = ("gardener.fact_date_wrong_share",)
# the stages of a set and their snapshot kinds (snapshots.py STAGES)
STAGE_KINDS = (("S0", "bench-sources"), ("S1", "bench-archive"), ("S2", "bench-garden"), ("S3", "bench-search"),
               ("S4", "bench-answers"), ("S5", "bench-verdicts"))
# the links of a wrong answer that measure the search, written for a rerun of it
SEARCH_LINKS = ("not_searched", "not_found", "model_ignored")


def pct(xs: list[float], p: float) -> float | None:
    xs = sorted(xs)
    if not xs:
        return None
    k = (len(xs) - 1) * p / 100
    f = int(k)
    c = min(f + 1, len(xs) - 1)
    return xs[f] + (xs[c] - xs[f]) * (k - f)


def rfc3339(unix: float) -> str:
    return datetime.fromtimestamp(unix, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def tool_fact(f: dict) -> dict:
    """One fact as the engine's garden_search tool renders it (memorybench/provider toolFact)."""
    o = {}
    if f.get("fact_id"):
        o["ref"] = f["fact_id"]
    o["fact"] = f["fact"]
    o["entity"] = f["entity"]
    for k in ("kind", "domain"):
        if f.get(k):
            o[k] = f[k]
    o["valid_from"] = rfc3339(f["valid_from"])
    if f.get("valid_to") is not None:
        o["valid_to"] = rfc3339(f["valid_to"])
    o["source_ref"] = f["source_ref"]
    if f.get("source_kind"):
        o["source_kind"] = f["source_kind"]
    if f.get("expires_at") is not None:
        o["expires_at"] = rfc3339(f["expires_at"])
    if f.get("proof_count") is not None:
        o["proof_count"] = f["proof_count"]
    for k in ("pinned", "recheck_before_acting", "unprocessed", "disputed"):
        if f.get(k):
            o[k] = True
    if f.get("conflicts_with"):
        o["conflicts_with"] = f["conflicts_with"]
    o["score"] = f["score"]
    return o


def context_chars_div_4(results: list[dict]) -> int:
    text = json.dumps({"success": True, "facts": [tool_fact(r) for r in results]},
                      ensure_ascii=False, separators=(",", ":"))
    return -(-len(text) // 4)


# --- reading a snapshot set ---

class SnapshotSet:
    def __init__(self, root: Path):
        self.root = root
        self.index = json.loads((root / "index.json").read_text())
        self.by_kind = {s["kind"]: s for s in self.index["snapshots"]}

    def dir(self, kind: str) -> Path | None:
        s = self.by_kind.get(kind)
        if s is None:
            return None
        d = self.root / s["name"]
        return d if d.is_dir() else None

    def name(self, kind: str) -> str | None:
        s = self.by_kind.get(kind)
        return s["name"] if s else None

    def info(self, kind: str) -> dict:
        return json.loads((self.root / self.by_kind[kind]["name"] / "snapshot.json").read_text())

    def answered_on_another_search(self) -> bool:
        """Whether the verdicts are of answers given on another S3 than the set's, as in a search rerun."""
        answers, search = self.by_kind.get("bench-answers"), self.name("bench-search")
        return answers is not None and search is not None and answers.get("parent") not in (None, search)


def embedder_id(snap: SnapshotSet, meta: dict) -> str:
    """The model S3 searched with: the meta's name for the meta's model file, else `sha256:<12 hex digits>` of the
    file S3 names, since a rerun with another file is not a figure of the meta's model."""
    known = meta["embedder"]
    used = snap.info("bench-search")["inputs"].get("embedder") if snap.dir("bench-search") else None
    return known["id"] if used in (None, known.get("sha256")) else f"sha256:{used[:12]}"


def read_selection(path: Path, questions: list[dict]) -> list[dict]:
    """The questions whose id is listed in `path`, one per line; an id no question has is an error."""
    ids = {x.strip() for x in path.read_text().splitlines() if x.strip()}
    unknown = sorted(ids - {q["questionId"] for q in questions})
    if unknown:
        raise SystemExit(f"{path}: {len(unknown)} ids are not questions of the set's S0, e.g. {unknown[:3]}")
    return [q for q in questions if q["questionId"] in ids]


def selection_id(ids: list[str]) -> str:
    """The identity of a selected part of a run: the same questions have the same one, whatever their file."""
    return hashlib.sha256("".join(f"{i}\n" for i in sorted(ids)).encode()).hexdigest()[:12]


def night_totals(reports: list[list[dict]]) -> dict:
    """Tokens, USD, sessions and accepted facts summed over the `total` lines of night run
    reports, and the sessions stalled: given up in any run or still waiting after the last."""
    t = {"tokens_in": 0, "tokens_out": 0, "usd": 0.0, "sessions": 0, "accepted": 0, "stalled": 0}
    last_waiting = 0
    for rep in reports:
        for o in rep:
            if o.get("type") == "total":
                t["tokens_in"] += o.get("tokens_in", 0)
                t["tokens_out"] += o.get("tokens_out", 0)
                t["usd"] += o.get("usd", 0.0)
                t["sessions"] += o.get("sessions", 0)
                t["accepted"] += o.get("accepted", 0)
                t["stalled"] += o.get("given_up", 0)
                last_waiting = o.get("waiting", 0)
    t["stalled"] += last_waiting
    return t


class Container:
    """S1 + S2 of one container: items, archive times, current facts and the night reports."""

    def __init__(self, archive_dir: Path | None, garden_dir: Path):
        items_path = (archive_dir or garden_dir) / "items.jsonl"
        self.item_of = {}  # archive id -> external id
        self.items = {}  # archive id -> its items.jsonl line
        if items_path.exists():
            for line in items_path.read_text().splitlines():
                o = json.loads(line)
                self.item_of[o["id"]] = o["external_id"]
                self.items[o["id"]] = o
        self.at = {}  # archive id -> unix time of the turn
        if archive_dir is not None and (archive_dir / "memory.archive").exists():
            con = sqlite3.connect(f"file:{archive_dir / 'memory.archive'}?mode=ro&immutable=1", uri=True)
            try:
                for aid, ext, at in con.execute("SELECT id, external_id, at FROM entries"):
                    if at is not None:
                        self.at[aid] = at
                    self.item_of.setdefault(aid, ext)
            finally:
                con.close()
        con = sqlite3.connect(f"file:{garden_dir / 'garden.sqlite3'}?mode=ro&immutable=1", uri=True)
        try:
            self.facts = [dict(zip(("seq", "valid_from", "source_ref", "observed_at"), row)) for row in con.execute(
                "SELECT seq, valid_from, source_ref, observed_at FROM facts WHERE superseded_at IS NULL")]
        finally:
            con.close()
        self.cited = {self.item(f["source_ref"]) for f in self.facts} - {None}
        self.night = []
        runs = garden_dir / "night" / "runs"
        if runs.is_dir():
            for rep in sorted(runs.glob("*.jsonl")):
                self.night.append([json.loads(x) for x in rep.read_text().splitlines() if x.strip()])

    @staticmethod
    def archive_id(source_ref: str) -> str | None:
        return source_ref.split(":", 1)[1] if source_ref.startswith("archive:") else None

    def item(self, source_ref: str) -> str | None:
        """The turn (external id) a fact's `source_ref` cites, or None for a non-archive source."""
        aid = self.archive_id(source_ref)
        return None if aid is None else self.item_of.get(aid)

    def date_wrong(self) -> tuple[int, int]:
        """(facts dated after the day of their source turn, facts with a known source time)."""
        wrong = known = 0
        for f in self.facts:
            aid = self.archive_id(f["source_ref"])
            said = self.at.get(aid) if aid else None
            if said is None:
                said = f["observed_at"]
            if said is None:
                continue
            known += 1
            if datetime.fromtimestamp(f["valid_from"], timezone.utc).date() > \
                    datetime.fromtimestamp(said, timezone.utc).date():
                wrong += 1
        return wrong, known


def load(snap: SnapshotSet) -> dict:
    s0 = snap.dir("bench-sources")
    if s0 is None:
        raise SystemExit("the set has no bench-sources snapshot (S0)")
    sources = json.loads((s0 / "sources.json").read_text())
    questions = [json.loads(x) for x in (s0 / "questions.jsonl").read_text().splitlines() if x.strip()]
    s1, s2, s3, s5 = (snap.dir(k) for k in ("bench-archive", "bench-garden", "bench-search", "bench-verdicts"))
    containers = {}
    if s2 is not None:
        for tag in sorted({q["container"] for q in questions}):
            g = s2 / "containers" / tag
            if g.is_dir():
                containers[tag] = Container(s1 / "containers" / tag if s1 else None, g)
    results = {}
    if s3 is not None:
        for q in questions:
            p = s3 / "results" / q["run"] / f"{q['questionId']}.json"
            if p.exists():
                results[(q["run"], q["questionId"])] = json.loads(p.read_text())["results"]
    ctx = defaultdict(dict)
    if s3 is not None and (s3 / "context-tokens.jsonl").exists():
        for line in (s3 / "context-tokens.jsonl").read_text().splitlines():
            o = json.loads(line)
            ctx[(o["run"], o["questionId"])][o["k"]] = o["tokens"]
    isolated = {}
    if s3 is not None and (s3 / "latency").is_dir():
        for p in sorted((s3 / "latency").glob("isolated-*.json")):
            o = json.loads(p.read_text())
            isolated[o["run"]] = o
    verdicts = {}
    if s5 is not None:
        for line in (s5 / "verdicts.jsonl").read_text().splitlines():
            o = json.loads(line)
            verdicts[(o["run"], o["questionId"])] = o
    return {"sources": sources, "questions": questions, "all_questions": questions, "containers": containers, "results": results,
            "context": ctx, "isolated": isolated, "verdicts": verdicts}


# --- figures ---

def result_items(results: list[dict], c: Container | None) -> list[str | None]:
    out = []
    for r in results:
        item = r.get("_item")
        if item is None and c is not None:
            item = c.item(r.get("source_ref", ""))
        out.append(item)
    return out


def attribute(q: dict, data: dict) -> str | None:
    """The link a wrong verdict is attributed to, or None when the verdict is right or missing."""
    key = (q["run"], q["questionId"])
    v = data["verdicts"].get(key)
    if v is None or v.get("status") != "completed" or v.get("score") == 1:
        return None
    results = data["results"].get(key)
    if results is None:
        return "not_searched"
    gold = set(q["evidence"])
    if not gold:
        return "no_evidence"
    c = data["containers"].get(q["container"])
    if c is not None and not (gold & c.cited):
        return "gardener_lost"
    if not (gold & set(result_items(results, c))):
        return "not_found"
    return "model_ignored"


def groups(questions: list[dict]) -> list[tuple[str, str, list[dict]]]:
    """(dataset, subset, questions): every run's subset, and the union of a dataset's subsets."""
    by = defaultdict(lambda: defaultdict(list))
    for q in questions:
        by[q["dataset"]][q["subset"]].append(q)
    out = []
    for ds, subsets in by.items():
        for sub, qs in subsets.items():
            out.append((ds, sub, qs))
        if len(subsets) > 1:
            out.append((ds, "+".join(sorted(subsets)), [q for qs in subsets.values() for q in qs]))
    return out


def slices(qs: list[dict]) -> list[tuple[dict, list[dict]]]:
    out = [({}, qs)]
    cats = sorted({q["type"] for q in qs})
    for c in cats:
        out.append(({"category": c}, [q for q in qs if q["type"] == c]))
    if CATEGORY_EXCLUDED in cats and len(cats) > 1:
        out.append(({"excluding": CATEGORY_EXCLUDED}, [q for q in qs if q["type"] != CATEGORY_EXCLUDED]))
    return out


def figures(data: dict, snap: SnapshotSet, meta: dict, producer_commit: str | None,
            run: dict | None = None, input_stage: str | None = None) -> tuple[list[dict], list[dict]]:
    """(records, per-question attribution rows) of `run`, by default the meta's run; `input_stage` the stage
    snapshot of the set the run read."""
    recs = []
    input_snapshot = None
    if input_stage is not None:
        input_snapshot = snap.name(dict(STAGE_KINDS)[input_stage])
        if input_snapshot is None:
            raise SystemExit(f"the set has no {input_stage} snapshot, the run's input")
    sources = data["sources"]["datasets"]
    meta_run = {k: meta["run"].get(k) for k in RUN_FIELDS}
    run = meta_run if run is None else run
    replayed = snap.dir("bench-garden") is not None and snap.info("bench-garden").get("replay", False)
    grown_by = snap.info("bench-garden").get("model") if snap.dir("bench-garden") else None
    if grown_by not in (None, meta["models"]["night"]):
        raise SystemExit(f"the set's garden was grown by {grown_by}, the run meta says {meta['models']['night']}: "
                         "its records would name the wrong model")
    if replayed and run["class"] != "replay":
        raise SystemExit(f"the set's S2 is replayed: its records need a run of class replay, not {run['class']!r}")
    night_spent_in_run = run["id"] == meta_run["id"] and not replayed

    def subject(kind):
        return snap.info(kind)["subject"] if snap.dir(kind) else None

    searched = snap.dir("bench-search") is not None
    old_answers = snap.answered_on_another_search()
    # the attribution of a wrong answer moves with the search it is checked against
    subject_of = {"bench-search": subject("bench-search"), "bench-garden": subject("bench-garden"),
                  "bench-verdicts": subject("bench-search" if searched else "bench-verdicts")}
    search_k = snap.info("bench-search")["inputs"]["setting"]["k"] if searched else meta["search_setting"]["k"]
    producer = {"name": PRODUCER, "commit": producer_commit}
    embedder = embedder_id(snap, meta)
    search_setting = {"k": search_k, "embedder": embedder}
    # the attribution depends on the search's model too; it names only another one than the meta's
    attribution_setting = {"k": search_k} | ({"embedder": embedder} if embedder != meta["embedder"]["id"] else {})
    models_night = {"night": meta["models"]["night"]}

    whole_run = defaultdict(int)
    for q in data["all_questions"]:
        whole_run[(q["dataset"], q["subset"])] += 1
    selected = {}  # slice key of the group being written: a strict part of its subsets names itself

    def add(metric, value, unit, n, ds, subset, stage, snapshot_kind, slice_=None, setting=None, models=None):
        harness_only = replayed and snapshot_kind == "bench-garden" and metric not in MEASURED_IN_REPLAY
        recs.append({
            "kind": "paseka-metric", "version": 1, "metric": metric,
            "value": round(value, 6) if isinstance(value, float) else value, "unit": unit, "n": n,
            # an S0 dataset without `origin` is a public benchmark's
            "dataset": {"id": ds, "sha256": sources[ds]["sha256"], "subset": subset,
                        "origin": sources[ds].get("origin", "public")},
            "slice": {**(slice_ or {}), **selected}, "setting": setting or {}, "stage": stage,
            "subject": subject_of[snapshot_kind],
            "models": models if models is not None else models_night, "input_snapshot": input_snapshot,
            "output_snapshot": snap.name(snapshot_kind),
            "run": run, "producer": producer, "status": "harness-only" if harness_only else "measured"})

    # a question the set's answer run left out has no row; one with a row and no verdict is a run cut short
    unjudged = [q["questionId"] for q in data["questions"]
                if (v := data["verdicts"].get((q["run"], q["questionId"]))) is not None
                and (v.get("status") != "completed" or v.get("score") is None)]
    if unjudged:
        raise SystemExit(f"{snap.name('bench-verdicts')}: {len(unjudged)} question(s) without a verdict, first "
                         f"{unjudged[0]}: the errors would be counted over fewer questions than the run has")

    per_q = []
    for q in data["questions"]:
        link = attribute(q, data)
        if link is not None:
            per_q.append({"run": q["run"], "questionId": q["questionId"], "type": q["type"], "link": link})
    link_of = {(r["run"], r["questionId"]): r["link"] for r in per_q}

    for ds, subset, qs in groups(data["questions"]):
        runs = sorted({q["run"] for q in qs})
        whole = sum(whole_run[(ds, sub)] for sub in {q["subset"] for q in qs})
        selected = {"selection": selection_id([q["questionId"] for q in qs])} if len(qs) < whole else {}
        # retrieval
        if data["results"]:
            for sl, sq in slices(qs):
                hits, recall, rr = defaultdict(list), defaultdict(list), []
                for q in sq:
                    res = data["results"].get((q["run"], q["questionId"]))
                    gold = set(q["evidence"])
                    if res is None or not gold:
                        continue
                    items = result_items(res, data["containers"].get(q["container"]))
                    for n in NS:
                        top = set(i for i in items[:n] if i)
                        hits[n].append(1 if top & gold else 0)
                        recall[n].append(len(top & gold) / len(gold))
                    first = next((i for i, it in enumerate(items) if it in gold), None)
                    rr.append(0.0 if first is None else 1 / (first + 1))
                if not rr:
                    continue
                for n in NS:
                    add(f"retrieval.hit@{n}", sum(hits[n]) / len(hits[n]), "share", len(rr), ds, subset,
                        "search", "bench-search", sl, search_setting)
                    add(f"retrieval.recall@{n}", sum(recall[n]) / len(recall[n]), "share", len(rr), ds, subset,
                        "search", "bench-search", sl, search_setting)
                add("retrieval.mrr", sum(rr) / len(rr), "share", len(rr), ds, subset, "search", "bench-search",
                    sl, search_setting)
            # in-run latency: one round trip per question
            lat = [res[0]["_latency_ms"] for q in qs
                   if (res := data["results"].get((q["run"], q["questionId"]))) and res[0].get("_latency_ms") is not None]
            if lat:
                st = {**search_setting, "measured": "in-run"}
                add("speed.search_p50_ms", pct(lat, 50), "ms", len(lat), ds, subset, "search", "bench-search", setting=st)
                add("speed.search_p95_ms", pct(lat, 95), "ms", len(lat), ds, subset, "search", "bench-search", setting=st)
            if len(runs) == 1 and runs[0] in data["isolated"]:
                iso = data["isolated"][runs[0]]
                for k in (5, 30):
                    row = iso.get(f"k{k}")
                    if row:
                        st = {"k": k, "embedder": embedder, "measured": "isolated",
                              "repeats": iso.get("repeats")}
                        add("speed.search_p50_ms", row["p50"], "ms", row["n"], ds, subset, "search", "bench-search", setting=st)
                        add("speed.search_p95_ms", row["p95"], "ms", row["n"], ds, subset, "search", "bench-search", setting=st)
            # context tokens at k 5 and 30
            for k in CONTEXT_KS:
                vals, estimator = [], None
                for q in qs:
                    key = (q["run"], q["questionId"])
                    if k in data["context"].get(key, {}):
                        vals.append(data["context"][key][k]); estimator = "memorybench-count-tokens"
                    elif key in data["results"] and not data["context"]:
                        vals.append(context_chars_div_4(data["results"][key][:k])); estimator = "chars-div-4"
                if vals:
                    add("tokens.context_per_question", statistics.mean(vals), "tokens", len(vals), ds, subset,
                        "search", "bench-search", setting={"k": k, "embedder": embedder,
                                                           "estimator": estimator})
        # the garden
        tags = sorted({q["container"] for q in qs})
        cs = [data["containers"][t] for t in tags if t in data["containers"]]
        if cs:
            gold_turns = {(q["container"], e) for q in qs for e in q["evidence"]}
            covered = sum(1 for t, e in gold_turns if t in data["containers"] and e in data["containers"][t].cited)
            if gold_turns:
                add("gardener.evidence_coverage", covered / len(gold_turns), "share", len(gold_turns), ds, subset,
                    "night", "bench-garden")
            wrong = known = 0
            for c in cs:
                w, k = c.date_wrong()
                wrong += w; known += k
            if known:
                add("gardener.fact_date_wrong_share", wrong / known, "share", known, ds, subset, "night",
                    "bench-garden")
            tot = defaultdict(float)
            for c in cs:
                for key, v in night_totals(c.night).items():
                    tot[key] += v
            if any(c.night for c in cs):
                add("gardener.accepted_facts", int(tot["accepted"]), "count", None, ds, subset, "night", "bench-garden")
                add("gardener.stalled_sessions", int(tot["stalled"]), "count", None, ds, subset, "night", "bench-garden")
                if night_spent_in_run:
                    st = {"stage": "night"}
                    add("cost.tokens_in", int(tot["tokens_in"]), "tokens", None, ds, subset, "night", "bench-garden", st)
                    add("cost.tokens_out", int(tot["tokens_out"]), "tokens", None, ds, subset, "night", "bench-garden", st)
        # attribution of the wrong answers
        if data["verdicts"]:
            all_models = {k: meta["models"][k] for k in ("night", "answer", "judge")}
            for sl, sq in slices(qs):
                judged = [q for q in sq if data["verdicts"].get((q["run"], q["questionId"]), {}).get("status") == "completed"]
                if not judged:
                    continue
                counts = defaultdict(int)
                for q in judged:
                    link = link_of.get((q["run"], q["questionId"]))
                    if link:
                        counts[link] += 1
                        counts["total"] += 1
                stages = {"total": "judge", "not_searched": "search", "no_evidence": "judge",
                          "gardener_lost": "night", "not_found": "search", "model_ignored": "answer"}
                for key, stage in stages.items():
                    if old_answers and key not in SEARCH_LINKS:
                        continue
                    add(f"e2e_errors.{key}", counts[key], "count", len(judged), ds, subset, stage, "bench-verdicts",
                        sl, attribution_setting, all_models)
    return recs, per_q


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="figures.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("--set", required=True, type=Path)
    ap.add_argument("--meta", required=True, type=Path)
    ap.add_argument("--producer-commit")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--per-question", type=Path)
    ap.add_argument("--selection", type=Path)
    run = ap.add_argument_group("the records' own run, instead of the meta's (needs id, class and at)")
    for f in RUN_FIELDS:
        run.add_argument(f"--run-{f}", dest=f"run_{f}")
    ap.add_argument("--input-stage", choices=[st for st, _ in STAGE_KINDS],
                    help="the stage of the set the run read: the records' input_snapshot")
    a = ap.parse_args(argv)
    given = {f: getattr(a, f"run_{f}") for f in RUN_FIELDS}
    own_run = None
    if any(v is not None for v in given.values()):
        missing = [f"--run-{f}" for f in ("id", "class", "at") if given[f] is None]
        if missing:
            ap.error(f"a run of its own needs {', '.join(missing)}")
        own_run = given
    snap = SnapshotSet(a.set)
    data = load(snap)
    if a.selection:
        data["questions"] = read_selection(a.selection, data["questions"])
    recs, per_q = figures(data, snap, json.loads(a.meta.read_text()), a.producer_commit, own_run, a.input_stage)
    a.out.write_text("".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in recs))
    if a.per_question:
        a.per_question.write_text("".join(json.dumps(r) + "\n" for r in per_q))
    print(f"{len(recs)} records to {a.out}; {len(per_q)} wrong answers attributed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
