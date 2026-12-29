#!/usr/bin/env python3
"""Stage snapshots S0-S5 of a MemoryBench run (paseka ADR-0180 section 3), built from the
artifacts the run kept, without any model call.

  snapshots.py build   --root RUN_ROOT --meta RUN_META.json --context-tokens DIR --out ASSETS_DIR
  snapshots.py extract --index INDEX.json --assets ASSETS_DIR --dest DIR
  snapshots.py pack    --dir STAGE_DIR --out FILE.tar.gz
  snapshots.py derive  --parent-pin-line LINE --stage-asset FILE.tar.gz [--stage-asset ...] --set NAME --tag TAG
                       --out ASSETS_DIR [--base-url URL] [--builder-commit SHA]
  snapshots.py answers --root RUN_ROOT --meta RUN_META.json --input-set DIR --pin-line LINE --out DIR
                       [--run SET_RUN=MB_RUN ...]

`build` writes one deterministic `<name>.tar.gz` per stage, `index.json` (the set: names, sha256,
sizes, parents) and `NOTICE.md` (licences and attribution of the datasets and the harness) into
ASSETS_DIR. A snapshot's name is `<kind>-<identity>-<inputs sha256 prefix>-s<schema>` (ADR-0125
section 5.1); `snapshot.json` inside each archive lists its inputs, model, cost and every path with
its sha256. `extract` checks each asset's sha256 against the index and unpacks it into
DIR/<name>/, so `figures.py --set DIR` can read it.

`pack` writes one stage directory (a snapshot with its `snapshot.json`, as `search_rerun.py` leaves
it) as a deterministic `.tar.gz`: what a run keeps of the stage it made. `derive` makes a new set of
a published parent set (its pin line) and the kept stages of one run, in stage order (one S3; or S4
and S5): the parent's stages before the first are downloaded and checked against the parent's
index, each kept stage is checked (its kind, the stage after the one before it, its parent the
parent set's stage before the first or the kept stage before it, every path's sha256) and
re-packed as `<name>.tar.gz`, and ASSETS_DIR gets the parent's NOTICE.md and a new index.json whose
`derived_from` names the parent pin and the stages taken from it, and whose `run_meta` names the
parent's run meta. `publish.py publish --assets ASSETS_DIR` publishes it as any set.

`answers` writes S4 and S5 of an answer run on the S3 of a set (MemoryBench's answer and evaluate
phases rerun from S3's search results, `memorybench.answer` of evals.toml): DIR (new) gets each
stage as a directory named by its snapshot (its `snapshot.json`, parent S3 and S4), the archives
`S4.tar.gz` and `S5.tar.gz` for `derive`, `S5.json` (the stage names, the input set's pin line and
set: what `snapshot-build.yml` reads), links to the input set's S0-S3 and an `index.json` of the
six (no release): `figures.py --set DIR` and `analyze.py --index DIR/index.json --input-stage S3`
read it. `--input-set` is the input set unpacked by `extract`, `--pin-line` its pin line. RUN_ROOT
holds `src/memorybench/data/runs/<run>/` (checkpoint.json, prompts/, and the results/ the checkpoint names, which
for a run copied in MemoryBench are the source run's) of every run of RUN_META, whose
runs are the set's (`--run SET_RUN=MB_RUN` when the run's own MemoryBench run has another name);
every question S3 searched must be among the run's, and the search results the run answered from (the files its
checkpoint names) must be S3's. The harness inputs are RUN_ROOT's `adapter/harness.patch`
and `adapter/pstack.py` when present, else this checkout's.

RUN_ROOT is the run's directory as `pipeline.py` left it: `bin/SHA256SUMS`, `adapter/`,
`selection/`, `snapshots/<container>/` (archive and garden after the night, WAL checkpointed, and
the night's `night/cassette.jsonl` when `pstack.py night --record` wrote one),
`src/memorybench/data/{benchmarks,runs}/` and `logs/latency-<run>.json`. Nothing of a
container's `paseka.toml` (host paths) and no log goes into a snapshot. `--context-tokens` holds
`<run>.jsonl` of `scripts/context-at-k.ts`.

`build` and `answers` refuse a run with a question that was not answered and judged, before they write anything:
its accuracy would be over fewer questions than it names. `build` also refuses one that lacks a question of its
selection file.
"""
import argparse
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import sys
import tarfile
import tempfile
from pathlib import Path

SCHEMA = 1
SET_KIND = "paseka-evals-snapshot-set"
STAGES = (
    ("S0", "bench-sources"),
    ("S1", "bench-archive"),
    ("S2", "bench-garden"),
    ("S3", "bench-search"),
    ("S4", "bench-answers"),
    ("S5", "bench-verdicts"),
)


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def snapshot_name(kind: str, identity: str, inputs: dict) -> str:
    return f"{kind}-{identity}-{sha256_bytes(canonical(inputs))[:12]}-s{SCHEMA}"


def write_tar(src: Path, dest: Path) -> None:
    """A reproducible .tar.gz of every file under `src`: sorted paths, mtime 0, owner 0."""
    with open(dest, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0, filename="") as gz, \
            tarfile.open(fileobj=gz, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for path in sorted(p for p in src.rglob("*") if p.is_file()):
            rel = path.relative_to(src).as_posix()
            info = tarfile.TarInfo(rel)
            info.size = path.stat().st_size
            info.mtime = 0
            info.mode = 0o644
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            with open(path, "rb") as f:
                tar.addfile(info, f)


def safe_extract(archive: Path, dest: Path) -> None:
    with tarfile.open(archive, "r:gz") as tar:
        for m in tar.getmembers():
            if not m.isfile() or m.name.startswith("/") or ".." in Path(m.name).parts:
                raise SystemExit(f"{archive}: refusing member {m.name!r}")
        tar.extractall(dest, filter="data")


# --- the run's artifacts ---

class Run:
    """The kept artifacts of one MemoryBench run directory."""

    def __init__(self, root: Path, meta: dict, dirs: dict[str, str] | None = None):
        self.root = root
        self.meta = meta
        self.mb = root / "src" / "memorybench"
        # the MemoryBench run directory of a run of the meta, by default its own name
        self.dirs = dict(dirs or {})
        self.checkpoints = {r: json.loads((self.mb / "data" / "runs" / self.dir_of(r) / "checkpoint.json").read_text())
                            for r in meta["runs"]}

    def dir_of(self, run: str) -> str:
        return self.dirs.get(run, run)

    def containers(self, run: str) -> list[str]:
        return sorted({q["containerTag"] for q in self.checkpoints[run]["questions"].values()})

    def dataset_file(self, ds: str) -> Path:
        return self.mb / "data" / "benchmarks" / self.meta["datasets"][ds]["path"]

    def result_file(self, q: dict) -> Path | None:
        """The search result file the checkpoint names for a question, the one its answer was made from."""
        rf = q["phases"].get("search", {}).get("resultFile")
        if not rf:
            return None
        return Path(rf) if os.path.isabs(rf) else self.mb / rf


def refuse_unfinished(run: str, questions: dict) -> None:
    """Exit when a question of a run's checkpoint has no answer or no verdict."""
    def lacks(q: dict) -> str | None:
        answer, verdict = q["phases"].get("answer", {}), q["phases"].get("evaluate", {})
        if answer.get("status") != "completed":
            return "answer"
        return None if verdict.get("status") == "completed" and verdict.get("score") is not None else "verdict"

    left = [(qid, what) for qid, q in sorted(questions.items()) if (what := lacks(q))]
    if left:
        qid, what = left[0]
        # MemoryBench neither judges an empty answer nor asks a completed one again
        empty = what == "verdict" and not questions[qid]["phases"]["answer"].get("hypothesis")
        raise SystemExit(f"run {run}: {len(left)} of {len(questions)} question(s) unfinished, first {qid} "
                         + ("(an empty answer, which is never judged): answer it again, then judge it" if empty else
                            f"(no {what}): resume the run until every question is answered and judged"))


def locomo_evidence(qa: dict, sample: str) -> list[str]:
    ids = []
    for e in qa.get("evidence", []):
        for d in re.findall(r"D(\d+):(\d+)", e):
            ext = f"{sample}-session_{d[0]}/D{d[0]}:{d[1]}"
            if ext not in ids:
                ids.append(ext)
    return ids


def lme_evidence(item: dict) -> list[str]:
    return [f"{item['question_id']}-session-{si}/m{ti + 1}"
            for si, sess in enumerate(item["haystack_sessions"])
            for ti, turn in enumerate(sess) if turn.get("has_answer")]


def build_sources(run: Run, d: Path) -> dict:
    meta = run.meta
    (d / "selection").mkdir(parents=True)
    (d / "data").mkdir()
    selection = {}
    for r, rm in meta["runs"].items():
        src = run.root / "selection" / rm["selection"]
        shutil.copyfile(src, d / "selection" / rm["selection"])
        selection[rm["selection"]] = sha256_file(src)
    datasets, questions = {}, []
    for ds, dm in meta["datasets"].items():
        path = run.dataset_file(ds)
        full_sha = sha256_file(path)
        if full_sha != dm["sha256"]:
            raise SystemExit(f"{path}: sha256 {full_sha} is not the pinned {dm['sha256']}")
        data = json.loads(path.read_text())
        runs = [r for r, rm in meta["runs"].items() if rm["dataset"] == ds]
        wanted = {q for r in runs for q in run.checkpoints[r]["questions"]}
        evidence = {}
        if dm["format"] == "locomo":
            keep_samples = {q.split("-q")[0] for q in wanted}
            kept = [c for c in data if c["sample_id"] in keep_samples]
            for c in kept:
                for i, qa in enumerate(c["qa"]):
                    evidence[f"{c['sample_id']}-q{i}"] = locomo_evidence(qa, c["sample_id"])
        else:
            kept = [it for it in data if it["question_id"] in wanted]
            for it in kept:
                evidence[it["question_id"]] = lme_evidence(it)
        out_name = f"{dm['file'].rsplit('.', 1)[0]}.selected.json"
        body = json.dumps(kept, ensure_ascii=False, indent=1).encode()
        (d / "data" / out_name).write_bytes(body)
        datasets[ds] = {"id": ds, "file": dm["file"], "sha256": dm["sha256"], "url": dm["url"],
                        "licence": dm["licence"], "selected_file": f"data/{out_name}",
                        "selected_sha256": sha256_bytes(body)}
        for r in runs:
            for qid, q in sorted(run.checkpoints[r]["questions"].items()):
                questions.append({"run": r, "dataset": ds, "subset": meta["runs"][r]["subset"],
                                  "questionId": qid, "type": q["questionType"],
                                  "container": q["containerTag"], "question": q["question"],
                                  "answer": q["groundTruth"], "questionDate": q.get("questionDate"),
                                  "evidence": evidence.get(qid, [])})
    (d / "sources.json").write_text(json.dumps({"datasets": datasets, "runs": meta["runs"]},
                                               indent=1, ensure_ascii=False) + "\n")
    with open(d / "questions.jsonl", "w") as f:
        for q in questions:
            f.write(json.dumps(q, ensure_ascii=False) + "\n")
    return {"datasets": {k: v["sha256"] for k, v in datasets.items()}, "selection": selection}


def build_archive(run: Run, d: Path) -> None:
    for r in run.meta["runs"]:
        for tag in run.containers(r):
            src = run.root / "snapshots" / tag
            dst = d / "containers" / tag
            dst.mkdir(parents=True)
            shutil.copyfile(src / "memory.archive", dst / "memory.archive")
            shutil.copyfile(src / "items.jsonl", dst / "items.jsonl")


def build_garden(run: Run, d: Path) -> tuple[dict, dict]:
    """Copies the gardens into `d`; the night's tokens and the sha256 of each container's cassette."""
    tokens = {"tokens_in": 0, "tokens_out": 0, "usd": 0.0, "calls": 0}
    cassettes = {}
    for r in run.meta["runs"]:
        for tag in run.containers(r):
            src = run.root / "snapshots" / tag
            dst = d / "containers" / tag
            (dst / "night" / "runs").mkdir(parents=True)
            shutil.copyfile(src / "garden.sqlite3", dst / "garden.sqlite3")
            if (src / "night" / "cursor.json").exists():
                shutil.copyfile(src / "night" / "cursor.json", dst / "night" / "cursor.json")
            if (src / "night" / "cassette.jsonl").exists():
                shutil.copyfile(src / "night" / "cassette.jsonl", dst / "night" / "cassette.jsonl")
                cassettes[tag] = sha256_file(dst / "night" / "cassette.jsonl")
            for rep in sorted((src / "night" / "runs").glob("*.jsonl")):
                shutil.copyfile(rep, dst / "night" / "runs" / rep.name)
                for line in rep.read_text().splitlines():
                    o = json.loads(line)
                    if o.get("type") == "total":
                        tokens["tokens_in"] += o.get("tokens_in", 0)
                        tokens["tokens_out"] += o.get("tokens_out", 0)
                        tokens["usd"] += o.get("usd", 0.0)
                        tokens["calls"] += o.get("calls", 0)
    tokens["usd"] = round(tokens["usd"], 6)
    return tokens, cassettes


def build_search(run: Run, d: Path, ctx_dir: Path) -> None:
    for r in run.meta["runs"]:
        (d / "results" / r).mkdir(parents=True)
        for qid, q in sorted(run.checkpoints[r]["questions"].items()):
            p = run.result_file(q)
            if p:
                shutil.copyfile(p, d / "results" / r / f"{qid}.json")
        lat = run.root / "logs" / f"latency-{r}.json"
        if lat.exists():
            o = json.loads(lat.read_text())
            # the run host's name and load lines stay out: only the figures and the CPU count
            kept = {"run": o["run"], "repeats": o["repeats"], "nproc": o.get("env", {}).get("nproc"),
                    "k5": o["k5"], "k30": o["k30"]}
            (d / "latency").mkdir(exist_ok=True)
            (d / "latency" / f"isolated-{r}.json").write_text(json.dumps(kept, indent=1) + "\n")
    with open(d / "context-tokens.jsonl", "w") as out:
        for r in run.meta["runs"]:
            for line in (ctx_dir / f"{r}.jsonl").read_text().splitlines():
                if line.startswith("{"):
                    out.write(line + "\n")


def build_answers(run: Run, d: Path) -> tuple[str, dict]:
    h = hashlib.sha256()
    total = {"prompt_tokens": 0, "answers": 0}
    with open(d / "answers.jsonl", "w") as out:
        for r in run.meta["runs"]:
            (d / "prompts" / r).mkdir(parents=True)
            ck = run.checkpoints[r]
            for qid, q in sorted(ck["questions"].items()):
                a = q["phases"].get("answer", {})
                src = run.mb / "data" / "runs" / run.dir_of(r) / "prompts" / f"{qid}.answer.txt"
                if src.exists():
                    shutil.copyfile(src, d / "prompts" / r / src.name)
                    h.update(src.read_bytes())
                out.write(json.dumps({"run": r, "questionId": qid, "status": a.get("status"),
                                      "answer": a.get("hypothesis"), "promptTokens": a.get("promptTokens"),
                                      "basePromptTokens": a.get("basePromptTokens"),
                                      "contextTokens": a.get("contextTokens"), "durationMs": a.get("durationMs"),
                                      "model": run.meta["models"]["answer"]}, ensure_ascii=False) + "\n")
                if a.get("status") == "completed":
                    total["answers"] += 1
                    total["prompt_tokens"] += a.get("promptTokens", 0)
    return h.hexdigest(), total


def build_verdicts(run: Run, d: Path) -> str:
    h = hashlib.sha256()
    with open(d / "verdicts.jsonl", "w") as out:
        for r in run.meta["runs"]:
            (d / "prompts" / r).mkdir(parents=True)
            for qid, q in sorted(run.checkpoints[r]["questions"].items()):
                e = q["phases"].get("evaluate", {})
                src = run.mb / "data" / "runs" / run.dir_of(r) / "prompts" / f"{qid}.judge.txt"
                if src.exists():
                    shutil.copyfile(src, d / "prompts" / r / src.name)
                    h.update(src.read_bytes())
                out.write(json.dumps({"run": r, "questionId": qid, "status": e.get("status"),
                                      "score": e.get("score"), "label": e.get("label"),
                                      "explanation": e.get("explanation"), "durationMs": e.get("durationMs"),
                                      "tokens": None, "model": run.meta["models"]["judge"]},
                                     ensure_ascii=False) + "\n")
    return h.hexdigest()


def write_snapshot_json(stage_dir: Path, kind: str, name: str, info: dict) -> None:
    """`snapshot.json` of a stage directory: `info` and the sha256 of every file already in it."""
    paths = [{"path": p.relative_to(stage_dir).as_posix(), "bytes": p.stat().st_size, "sha256": sha256_file(p)}
             for p in sorted(x for x in stage_dir.rglob("*") if x.is_file())]
    snap = {"kind": kind, "name": name, "schema": SCHEMA, **info, "paths": paths}
    (stage_dir / "snapshot.json").write_text(json.dumps(snap, indent=1, ensure_ascii=False) + "\n")


def finish(stage_dir: Path, kind: str, name: str, info: dict, out: Path) -> dict:
    write_snapshot_json(stage_dir, kind, name, info)
    asset = out / f"{name}.tar.gz"
    write_tar(stage_dir, asset)
    return {"kind": kind, "name": name, "asset": asset.name, "sha256": sha256_file(asset),
            "bytes": asset.stat().st_size, "parent": info.get("parent"), "inputs_sha256": sha256_bytes(canonical(info["inputs"]))}


def build(root: Path, meta: dict, ctx_dir: Path, out: Path, builder_commit: str | None) -> dict:
    run = Run(root, meta)
    for r, rm in meta["runs"].items():
        questions = run.checkpoints[r]["questions"]
        lacking = sorted(set((root / "selection" / rm["selection"]).read_text().split()) - set(questions))
        if lacking:
            raise SystemExit(f"run {r}: {len(lacking)} question(s) of {rm['selection']} not in the run, "
                             f"first {lacking[0]}")
        refuse_unfinished(r, questions)
    identity = meta["subject"]["identity"]
    models = meta["models"]
    bins = sha256_file(root / "bin" / "SHA256SUMS")
    harness = {"memorybench": meta["memorybench"]["commit"],
               "harness_patch": sha256_file(root / "adapter" / "harness.patch"),
               "provider": sha256_file(run.mb / "src" / "providers" / "paseka" / "index.ts"),
               "pstack": sha256_file(root / "adapter" / "pstack.py")}
    common = {"identity": identity, "subject": {k: meta["subject"][k] for k in ("release", "commit")},
              "run": meta["run"]["id"], "date": meta["run"]["at"][:10], "cassette": None}
    out.mkdir(parents=True, exist_ok=True)
    entries = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)

        def stage(i: int, inputs: dict, model=None, cost=None, note=None, parent=None, ident=identity, cassette=None):
            label, kind = STAGES[i]
            name = snapshot_name(kind, ident, inputs)
            info = {**common, "identity": ident, "stage": label, "parent": parent, "inputs": inputs,
                    "model": model, "cost": cost, "note": note}
            if cassette:
                info["cassette"] = cassette
            return name, info

        d0 = tmp / "S0"; d0.mkdir()
        inputs0 = build_sources(run, d0)
        n0, i0 = stage(0, inputs0, ident="data", note="the selected records of each dataset, its evidence turns as archive external ids")
        entries.append({"stage": "S0", **finish(d0, "bench-sources", n0, i0, out)})

        d1 = tmp / "S1"; d1.mkdir()
        build_archive(run, d1)
        n1, i1 = stage(1, {"parent": n0, "binaries": bins, **harness}, parent=n0,
                       note="memory.archive per container (C10 items, one per turn) and items.jsonl: archive id -> turn")
        entries.append({"stage": "S1", **finish(d1, "bench-archive", n1, i1, out)})

        d2 = tmp / "S2"; d2.mkdir()
        night, cassettes = build_garden(run, d2)
        inputs2 = {"parent": n1, "binaries": bins, "embedder": meta["embedder"]["sha256"],
                   "night_model": models["night"], "night_route": meta["night_route"], "pstack": harness["pstack"]}
        if cassettes:
            inputs2["cassette"] = cassettes
        n2, i2 = stage(2, inputs2, model=models["night"], cost={**night, "stage": "night"}, parent=n1,
                       cassette=cassettes,
                       note="garden.sqlite3 per container after the night, WAL checkpointed; the night's per-session "
                            + ("reports and the night's C4G cassette (evals/c4g_proxy.py), sha256 per container in "
                               "`cassette`" if cassettes else
                               "reports. No night cassette: the run did not record the gardener's raw answers"))
        entries.append({"stage": "S2", **finish(d2, "bench-garden", n2, i2, out)})

        d3 = tmp / "S3"; d3.mkdir()
        build_search(run, d3, ctx_dir)
        n3, i3 = stage(3, {"parent": n2, "binaries": bins, "embedder": meta["embedder"]["sha256"],
                           "setting": meta["search_setting"]}, parent=n2,
                       note="per question the top k facts with source_ref, _item (the cited turn), score and "
                            "_latency_ms; isolated latency apart from the run; context tokens at k 5 and 30 "
                            "(scripts/context-at-k.ts, MemoryBench's tokenizer, no model)")
        entries.append({"stage": "S3", **finish(d3, "bench-search", n3, i3, out)})

        d4 = tmp / "S4"; d4.mkdir()
        prompts4, answers = build_answers(run, d4)
        n4, i4 = stage(4, {"parent": n3, "answer_model": models["answer"], "prompts_sha256": prompts4, **harness},
                       model=models["answer"], cost={"tokens_in": answers["prompt_tokens"], "tokens_out": None,
                                                     "stage": "answer"}, parent=n3,
                       note="per question the exact answer prompt, the answer and its prompt tokens; output "
                            "tokens were not kept")
        entries.append({"stage": "S4", **finish(d4, "bench-answers", n4, i4, out)})

        d5 = tmp / "S5"; d5.mkdir()
        prompts5 = build_verdicts(run, d5)
        n5, i5 = stage(5, {"parent": n4, "judge_model": models["judge"], "prompts_sha256": prompts5, **harness},
                       model=models["judge"], cost=None, parent=n4,
                       note="per question the verdict, the label, the explanation and the exact judge prompt; "
                            "the judge's tokens were not kept")
        entries.append({"stage": "S5", **finish(d5, "bench-verdicts", n5, i5, out)})

    notice = out / "NOTICE.md"
    release, commit = common["subject"]["release"], common["subject"]["commit"]
    notice.write_text(NOTICE.format(binaries=f"release\n{release}" if release else f"build of commit\n{commit}"))
    index = {"kind": SET_KIND, "version": 1, "set": meta["run"]["id"],
             "release": meta["release"], "builder": {"name": "paseka-evals memorybench/snapshots.py",
                                                     "commit": builder_commit},
             "subject": common["subject"], "identity": identity, "licences": "NOTICE.md",
             "notice_sha256": sha256_file(notice), "snapshots": entries}
    (out / "index.json").write_text(json.dumps(index, indent=1) + "\n")
    return index


NOTICE = """# Licences and attribution of these snapshots

These snapshots hold data of public benchmarks, run through the Paseka garden with MemoryBench.
Each piece keeps its source's licence; take it from here when you share them.

## LoCoMo (CC BY-NC 4.0)

The LoCoMo dialogues conv-26 and conv-41, their questions and evidence annotations
(`bench-sources`), and everything derived from them: the archive items (`bench-archive`), the
facts the night extracted (`bench-garden`), the search results (`bench-search`), the answer and
judge prompts with the answers and verdicts (`bench-answers`, `bench-verdicts`).

Source: Adyasha Maharana, Dong-Ho Lee, Sergey Tulyakov, Mohit Bansal, Francesco Barbieri, Yuwei
Fang. "Evaluating Very Long-Term Conversational Memory of LLM Agents", ACL 2024.
https://github.com/snap-research/locomo (file `data/locomo10.json`).
Licence: Creative Commons Attribution-NonCommercial 4.0 International,
https://creativecommons.org/licenses/by-nc/4.0/ . Non-commercial use only. Changes: the two
dialogues were selected, split into one archive item per turn and processed as described above.

## LongMemEval (MIT)

30 questions of `longmemeval_oracle.json` and everything derived from them.
Source: Di Wu, Hongwei Wang, Wenhao Yu, Yuwei Zhang, Kai-Wei Chang, Dong Yu. "LongMemEval:
Benchmarking Chat Assistants on Long-Term Interactive Memory", ICLR 2025.
https://github.com/xiaowu0162/LongMemEval , data https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned

    MIT License
    Copyright (c) 2024 Di Wu
    Permission is hereby granted, free of charge, to any person obtaining a copy of this software
    and associated documentation files (the "Software"), to deal in the Software without
    restriction, including without limitation the rights to use, copy, modify, merge, publish,
    distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the
    Software is furnished to do so, subject to the following conditions:
    The above copyright notice and this permission notice shall be included in all copies or
    substantial portions of the Software.
    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING
    BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
    NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM,
    DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

## MemoryBench (MIT)

The harness that ran the benchmarks and whose answer and judge prompts are in `bench-answers`
and `bench-verdicts`: https://github.com/supermemoryai/memorybench at 5d50af45.

    MIT License
    Copyright (c) 2025 supermemory
    (the same permission notice as above)

## Paseka

The Paseka binaries that built the archive, the garden and the search results are the {binaries} of https://github.com/pasekahq/paseka . No data of a Paseka user is in these snapshots.
"""


def extract(index_path: Path, assets: Path, dest: Path) -> None:
    index = json.loads(index_path.read_text())
    dest.mkdir(parents=True, exist_ok=True)
    for s in index["snapshots"]:
        asset = assets / s["asset"]
        got = sha256_file(asset)
        if got != s["sha256"]:
            raise SystemExit(f"{asset}: sha256 {got} is not the index's {s['sha256']}")
        target = dest / s["name"]
        if target.exists():
            shutil.rmtree(target)
        target.mkdir()
        safe_extract(asset, target)
        snap = json.loads((target / "snapshot.json").read_text())
        for p in snap["paths"]:
            if sha256_file(target / p["path"]) != p["sha256"]:
                raise SystemExit(f"{target / p['path']}: sha256 differs from snapshot.json")
    shutil.copyfile(index_path, dest / "index.json")


def pack(stage_dir: Path, out: Path) -> dict:
    """`stage_dir` (a snapshot with its snapshot.json) as the deterministic archive `out`; its snapshot.json."""
    snap_path = stage_dir / "snapshot.json"
    if not snap_path.is_file():
        raise SystemExit(f"{stage_dir}: no snapshot.json, not a stage snapshot")
    out.parent.mkdir(parents=True, exist_ok=True)
    write_tar(stage_dir, out)
    return json.loads(snap_path.read_text())


def check_stage(d: Path) -> dict:
    """snapshot.json of an unpacked stage whose files are exactly its listed paths, each of its sha256."""
    snap = json.loads((d / "snapshot.json").read_text())
    listed = {p["path"]: p["sha256"] for p in snap["paths"]}
    found = {p.relative_to(d).as_posix() for p in d.rglob("*") if p.is_file()} - {"snapshot.json"}
    if found != set(listed):
        raise SystemExit(f"{d}: files {sorted(found ^ set(listed))[:5]} differ from snapshot.json's paths")
    for rel, sha in listed.items():
        if sha256_file(d / rel) != sha:
            raise SystemExit(f"{d / rel}: sha256 differs from snapshot.json")
    return snap


def derive(parent_line: str, stage_assets: list[Path], set_name: str, tag: str, out: Path, base_url: str,
           builder_commit: str | None) -> dict:
    """A new set in `out`: the parent set's stages before the first kept stage of `stage_assets` (the kept stages
    of one run, in stage order), and those stages."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import publish  # noqa: E402 - publish imports this module; imported here, not at the top

    if isinstance(stage_assets, (str, Path)):
        stage_assets = [Path(stage_assets)]
    if not stage_assets:
        raise SystemExit("derive needs at least one kept stage")
    pin = publish.parse_pin(parent_line, "parent-pin-line")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", set_name) or not publish.TAG_RE.fullmatch(tag):
        raise SystemExit(f"set {set_name!r} or tag {tag!r} is malformed")
    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"{out} is not empty")
    out.mkdir(parents=True, exist_ok=True)
    url = f"{base_url.rstrip('/')}/{pin.repo}/releases/download/{pin.tag}"
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        got, _ = publish.download(f"{url}/index.json", tmp / "index.json", publish.MAX_INDEX_BYTES, "index.json")
        if got != pin.index_sha256:
            raise SystemExit(f"parent index.json: sha256 {got} is not the pin's {pin.index_sha256}")
        parent = json.loads((tmp / "index.json").read_text())
        if parent.get("kind") != SET_KIND or parent.get("release") != {"repo": pin.repo, "tag": pin.tag}:
            raise SystemExit(f"parent index.json is not the set {pin.repo} {pin.tag}")
        got, _ = publish.download(f"{url}/NOTICE.md", out / "NOTICE.md", publish.MAX_INDEX_BYTES, "NOTICE.md")
        if got != parent["notice_sha256"]:
            raise SystemExit(f"parent NOTICE.md: sha256 {got} is not the index's {parent['notice_sha256']}")

        labels = [label for label, _ in STAGES]
        kinds = dict((kind, label) for label, kind in STAGES)
        kept = []
        for i, stage_asset in enumerate(stage_assets):
            stage_dir = tmp / f"stage{i}"
            stage_dir.mkdir()
            safe_extract(stage_asset, stage_dir)
            snap = check_stage(stage_dir)
            label = kinds.get(snap.get("kind"))
            if label is None or snap.get("stage") != label or label == "S0":
                raise SystemExit(f"{stage_asset}: snapshot kind {snap.get('kind')!r} stage {snap.get('stage')!r} "
                                 f"is no stage S1-S5")
            if kept and labels.index(label) != labels.index(kept[-1][1]) + 1:
                raise SystemExit(f"{stage_asset}: stage {label} does not follow the kept {kept[-1][1]}")
            kept.append((stage_dir, label, snap))
        before = labels[:labels.index(kept[0][1])]
        by_stage = {s["stage"]: s for s in parent["snapshots"]}
        missing = [st for st in before if st not in by_stage]
        if missing:
            raise SystemExit(f"parent set {parent['set']} has no {', '.join(missing)}")
        prev = by_stage[before[-1]]["name"]
        entries = []
        for st in before:
            e = by_stage[st]
            name = publish.plain_name(e["asset"], "asset")
            publish.check_download(f"{url}/{name}", out / name, e["sha256"], e["bytes"], name)
            entries.append(e)
        for (stage_dir, label, snap), stage_asset in zip(kept, stage_assets):
            if snap.get("parent") != prev:
                raise SystemExit(f"{stage_asset}: parent {snap.get('parent')!r} is not {prev}, the stage before it")
            asset = out / f"{snap['name']}.tar.gz"
            write_tar(stage_dir, asset)
            entries.append({"stage": label, "kind": snap["kind"], "name": snap["name"], "asset": asset.name,
                            "sha256": sha256_file(asset), "bytes": asset.stat().st_size, "parent": prev,
                            "inputs_sha256": sha256_bytes(canonical(snap["inputs"]))})
            prev = snap["name"]
    snap = kept[-1][2]
    index = {"kind": SET_KIND, "version": 1, "set": set_name, "release": {"repo": pin.repo, "tag": tag},
             "builder": {"name": "paseka-evals memorybench/snapshots.py derive", "commit": builder_commit},
             "subject": snap.get("subject"), "identity": snap.get("identity"), "licences": "NOTICE.md",
             "notice_sha256": parent["notice_sha256"], "snapshots": entries,
             "derived_from": {"pin": pin.line(), "set": parent["set"], "stages": before},
             "run_meta": parent.get("run_meta") or parent["set"]}
    (out / "index.json").write_text(json.dumps(index, indent=1) + "\n")
    return index


def harness_inputs(root: Path, run: Run, meta: dict) -> dict:
    """The harness of an answer run: MemoryBench's commit, the harness patch, the provider and pstack.py, from
    RUN_ROOT's adapter/ when it has them, else this checkout's; the provider null when the run has none."""
    here = Path(__file__).resolve().parent
    provider = run.mb / "src" / "providers" / "paseka" / "index.ts"
    pick = lambda name: root / "adapter" / name if (root / "adapter" / name).is_file() else here / name  # noqa: E731
    return {"memorybench": meta["memorybench"]["commit"], "harness_patch": sha256_file(pick("harness.patch")),
            "provider": sha256_file(provider) if provider.is_file() else None, "pstack": sha256_file(pick("pstack.py"))}


def search_results(path: Path | None) -> list | None:
    """The results in a search result file, None without one."""
    return json.loads(path.read_text())["results"] if path is not None and path.is_file() else None


def answers(root: Path, meta: dict, input_set: Path, pin_line: str, out: Path, dirs: dict[str, str] | None = None,
            builder_commit: str | None = None) -> dict:
    """S4 and S5 of an answer run on the S3 of the unpacked set `input_set` (pin line `pin_line`) into the new
    directory `out` (see the module's doc); the local index."""
    index = json.loads((input_set / "index.json").read_text())
    by_stage = {s["stage"]: s for s in index["snapshots"]}
    if [st for st in ("S0", "S1", "S2", "S3") if st not in by_stage]:
        raise SystemExit(f"{input_set}: the input set needs S0 to S3, it has {', '.join(sorted(by_stage))}")
    n3 = by_stage["S3"]["name"]
    info3 = json.loads((input_set / n3 / "snapshot.json").read_text())
    for r in meta["runs"]:
        ck = root / "src" / "memorybench" / "data" / "runs" / (dirs or {}).get(r, r) / "checkpoint.json"
        if not ck.is_file():
            raise SystemExit(f"run {r}: no {ck}: name the set's run with --run {r}=<MemoryBench run>")
    run = Run(root, meta, dirs)
    for r, ck in run.checkpoints.items():
        searched = {p.stem for p in (input_set / n3 / "results" / r).glob("*.json")}
        if not searched:
            raise SystemExit(f"run {r}: {n3} has no S3 result of it (results/{r}/): name the set's run with --run")
        lacking = sorted(searched - set(ck["questions"]))
        if lacking:
            raise SystemExit(f"run {r}: {len(lacking)} question(s) of S3 {n3} not in the answer run, "
                             f"first {lacking[0]}: not an answer run on this S3")
        gone = [str(f) for _, q in sorted(ck["questions"].items()) if (f := run.result_file(q)) and not f.is_file()]
        if gone:
            raise SystemExit(f"run {r}: {len(gone)} search result file(s) its checkpoint names are missing, first "
                             f"{gone[0]}: they show that the run answered on S3 {n3}")
        other = [qid for qid, q in sorted(ck["questions"].items())
                 if search_results(run.result_file(q)) != search_results(input_set / n3 / "results" / r / f"{qid}.json")]
        if other:
            raise SystemExit(f"run {r}: the search results of {len(other)} question(s) are not those of S3 {n3}, "
                             f"first {other[0]}: not an answer run on this S3")
        refuse_unfinished(r, ck["questions"])
    if out.exists():
        raise SystemExit(f"{out} exists")
    out.mkdir(parents=True)
    models = meta["models"]
    harness = harness_inputs(root, run, meta)
    identity = info3.get("identity") or index.get("identity")
    common = {"identity": identity, "subject": info3.get("subject"), "run": meta["run"]["id"],
              "date": meta["run"]["at"][:10], "cassette": None}
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        d4, d5 = tmp / "S4", tmp / "S5"
        d4.mkdir()
        d5.mkdir()
        prompts4, totals = build_answers(run, d4)
        inputs4 = {"parent": n3, "answer_model": models["answer"], "prompts_sha256": prompts4, **harness}
        n4 = snapshot_name("bench-answers", identity, inputs4)
        write_snapshot_json(d4, "bench-answers", n4, {
            **common, "stage": "S4", "parent": n3, "inputs": inputs4, "model": models["answer"],
            "cost": {"tokens_in": totals["prompt_tokens"], "tokens_out": None, "stage": "answer"},
            "note": "per question the exact answer prompt, the answer and its prompt tokens; output tokens were not "
                    "kept; answered on the S3 of " + n3})
        prompts5 = build_verdicts(run, d5)
        inputs5 = {"parent": n4, "judge_model": models["judge"], "prompts_sha256": prompts5, **harness}
        n5 = snapshot_name("bench-verdicts", identity, inputs5)
        write_snapshot_json(d5, "bench-verdicts", n5, {
            **common, "stage": "S5", "parent": n4, "inputs": inputs5, "model": models["judge"], "cost": None,
            "note": "per question the verdict, the label, the explanation and the exact judge prompt; the judge's "
                    "tokens were not kept"})
        entries = [by_stage[st] for st in ("S0", "S1", "S2", "S3")]
        for label, d, name, parent in (("S4", d4, n4, n3), ("S5", d5, n5, n4)):
            asset = out / f"{label}.tar.gz"
            write_tar(d, asset)
            shutil.copytree(d, out / name)
            entries.append({"stage": label, "kind": dict(STAGES)[label], "name": name, "asset": asset.name,
                            "sha256": sha256_file(asset), "bytes": asset.stat().st_size, "parent": parent,
                            "inputs_sha256": sha256_bytes(canonical(json.loads((d / "snapshot.json").read_text())["inputs"]))})
    for e in entries[:4]:
        (out / e["name"]).symlink_to((input_set / e["name"]).resolve())
    local = {**index, "release": None, "snapshots": entries,
             "builder": {"name": "paseka-evals memorybench/snapshots.py answers", "commit": builder_commit},
             "derived_from": {"pin": pin_line, "set": index.get("set"), "stages": ["S0", "S1", "S2", "S3"]},
             "run_meta": index.get("run_meta") or index.get("set")}
    (out / "index.json").write_text(json.dumps(local, indent=1) + "\n")
    kept = {"stage": "S5", "name": n5, "parent": n4, "stages": {"S4": n4, "S5": n5}, "input": n3,
            "pin_line": pin_line, "set": index.get("set"), "run": meta["run"]["id"]}
    (out / "S5.json").write_text(json.dumps(kept, indent=1) + "\n")
    return local


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="snapshots.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--root", required=True, type=Path)
    b.add_argument("--meta", required=True, type=Path)
    b.add_argument("--context-tokens", required=True, type=Path)
    b.add_argument("--out", required=True, type=Path)
    b.add_argument("--builder-commit")
    x = sub.add_parser("extract")
    x.add_argument("--index", required=True, type=Path)
    x.add_argument("--assets", required=True, type=Path)
    x.add_argument("--dest", required=True, type=Path)
    k = sub.add_parser("pack")
    k.add_argument("--dir", required=True, type=Path)
    k.add_argument("--out", required=True, type=Path)
    d = sub.add_parser("derive")
    d.add_argument("--parent-pin-line", required=True)
    d.add_argument("--stage-asset", required=True, type=Path, action="append",
                   help="a kept stage archive; again for the next stage of the same run")
    d.add_argument("--set", required=True)
    d.add_argument("--tag", required=True)
    d.add_argument("--out", required=True, type=Path)
    d.add_argument("--base-url", default="https://github.com")
    d.add_argument("--builder-commit")
    w = sub.add_parser("answers")
    w.add_argument("--root", required=True, type=Path)
    w.add_argument("--meta", required=True, type=Path)
    w.add_argument("--input-set", required=True, type=Path)
    w.add_argument("--pin-line", required=True)
    w.add_argument("--out", required=True, type=Path)
    w.add_argument("--run", action="append", default=[], metavar="SET_RUN=MB_RUN")
    w.add_argument("--builder-commit")
    a = ap.parse_args(argv)
    if a.cmd == "build":
        index = build(a.root, json.loads(a.meta.read_text()), a.context_tokens, a.out, a.builder_commit)
        for s in index["snapshots"]:
            print(f"{s['stage']} {s['name']} {s['bytes']} {s['sha256']}")
    elif a.cmd == "pack":
        snap = pack(a.dir, a.out)
        print(f"{snap['stage']} {snap['name']} -> {a.out} {sha256_file(a.out)}")
    elif a.cmd == "derive":
        index = derive(a.parent_pin_line, a.stage_asset, a.set, a.tag, a.out, a.base_url, a.builder_commit)
        for s in index["snapshots"]:
            print(f"{s['stage']} {s['name']} {s['bytes']} {s['sha256']}")
        print(f"derived from {index['derived_from']['pin']}: {', '.join(index['derived_from']['stages'])}")
    elif a.cmd == "answers":
        dirs = {}
        for x in a.run:
            name, sep, mb = x.partition("=")
            if not sep or not name or not mb:
                ap.error(f"--run {x!r} is not SET_RUN=MB_RUN")
            dirs[name] = mb
        index = answers(a.root, json.loads(a.meta.read_text()), a.input_set, a.pin_line, a.out, dirs, a.builder_commit)
        for s in index["snapshots"]:
            print(f"{s['stage']} {s['name']} {s['bytes']} {s['sha256']}")
    else:
        extract(a.index, a.assets, a.dest)
        print(f"extracted into {a.dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
