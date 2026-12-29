# MemoryBench provider for the Paseka garden

End-to-end memory metrics of the paseka on public benchmarks (LoCoMo, LongMemEval) through
[MemoryBench](https://github.com/supermemoryai/memorybench) (supermemory, MIT), with a provider
for the garden instead of a harness of our own: ingest -> the stock night gardener -> C7 `search`
-> answer -> judge, each phase checkpointed by MemoryBench.

**No owner data.** Every container is a clean stack built from the benchmark's public sessions;
the owner's live garden, archive and inbox are never opened.

## How the provider maps the pipeline

| MemoryBench phase | Paseka |
|---|---|
| `ingest` (one call per session) | each message becomes one C10 archive item of source `bench`, `external_id` `<session>/<turn>` (LoCoMo: `D<n>:<i>`, the dia_id of its `evidence`), `who` the speaker, `at` the session date + 30 s per turn; the item bytes embed the external id, so every turn is its own item and a fact's `archive:<sha256>` maps back to one turn |
| `indexing` | `paseka-engine night` on the container's config, rerun while it reports `waiting` (a failed session is retried by the next night; at most 4 runs): stage c extracts the facts of each session through the model of route `small`, stage d judges new facts against earlier ones, stage e the entity merges; the night's model turns are recorded into `<container>/night/cassette.jsonl` (`pstack.py night --record`) |
| `search` | C7 `search` `{q, k, private: true, no_miss: true}` on the container's garden socket; `k` is the benchmark's search limit (LoCoMo 30) |
| `answer` | the facts rendered exactly as the engine's `garden_search` tool returns them to the model (`crates/engine/src/tools/garden.rs` `fact`) |

Each container (`<benchmark container>-<run id>`) has its own `paseka.toml`, archive, garden store,
night state and sockets (`pstack.py`). Models: the night calls the qb gateway socket of the account
(route `small`); MemoryBench's answering model and judge call the gateway's loopback
`/v1/messages` front (`ANTHROPIC_BASE_URL`), so all calls go to the login the gateway holds.

## Files

| Path | What |
|---|---|
| `provider/paseka/index.ts` | The provider: copy to `src/providers/paseka/index.ts` of MemoryBench |
| `harness.patch` | Changes to MemoryBench 5d50af45 (`git apply`): registers the provider, adds the models `sonnet-5.5` and `route:<gateway route>`, `LONGMEMEVAL_FILE` (e.g. `longmemeval_oracle.json`), `MEMORYBENCH_QUESTION_IDS_FILE` (explicit selection), `MEMORYBENCH_SKIP_LLM_RETRIEVAL=1` (skips the LLM relevance pass, which doubles judge calls; retrieval is scored against evidence by `analyze.py` instead) |
| `scripts/dump-prompts.ts` | Rebuilds the exact answer and judge prompts of a run (MemoryBench does not store them) |
| `pstack.py` | The isolated stack: `up [--services memory] [--route R] [--sources S]` (the night's route, default `small`, and archive sources, default `bench`, `*` every source), `down`, `put`, `night [--record CASSETTE \| --replay CASSETTE]`, `search` |
| `run.sh` | One MemoryBench run on the provider with the gateway's credentials. `MB_ANSWER` and `MB_JUDGE`, each `ROUTE=MODEL` (default `small=claude-sonnet-5-6`), name the answering model and the judge |
| `route_model.py` | Checks over C4G that a gateway route runs the model `run.sh` names. The HTTP front only echoes the name it was asked for |
| `pipeline.py` | The card's sequence: quota watchdog, projection after the first dialogue, the remaining runs, prompts, metrics, latency, snapshots |
| `analyze.py` | No-LLM metrics: accuracy by type, hit@N / recall@N against LoCoMo `evidence` and LongMemEval `has_answer` turns, search latency, context tokens, night tokens |
| `results-2026-12-12.md` | The first run: LoCoMo conv-26 + conv-41, LongMemEval oracle 30, paseka v0.1.0; findings |
| `results-2026-12-18-opus.md` | The same slice with answers on Opus 5.5 and a Sonnet control, paseka v0.1.3-nightly.20261218; records `memorybench-2026-12-18-{opus,sonnetctl}` |
| `latency.py` | Search latency apart from the run (k=5 and k=30, repeated, with host load) |
| `scripts/context-at-k.ts` | Context tokens per question at any k from a run's search results, counted as the answer phase counts them (MemoryBench's tokenizer; no model) |
| `snapshots.py` | Stage snapshots S0-S5 of a run (paseka ADR-0180 section 3) from its kept artifacts, and their extraction with sha256 checks |
| `figures.py` | Free figures of a snapshot set as metric records: hit@N, recall@N, MRR, search latency, context tokens at k 5 and 30, evidence coverage, wrong fact dates, night tokens, and the attribution of the wrong answers; `--selection` restricts them to a selection file |
| `search_rerun.py` | Stage S3 rerun from a set's S2 with any paseka build's binaries, on the whole set or a selection file |
| `night_replay.py` | Stage S2 replayed from a set's S1 and the night cassettes of its S2 with any paseka build's binaries, no model call |
| `night_live.py` | S2 run live from S1 with any binaries and a gateway route: a new model or prompt of the night |
| `synthetic.py`, `synthetic/` | The synthetic set for the night replay: corpus, run meta; its night cassettes are recorded when it is built |
| `slice_export.py`, `slice_google.py`, `stash_seal.py`, `slice_import.py`, `slice/` | A raw export slice of a fictional life into S0 and S1 through Paseka's connector runner: the `--kind cli` program, its recipes, the loopback fake Google, the stash writer, the pinned paseka commit, the import; see Raw export slices |
| `junk.py`, `junk/` | A model-written junk slice of `synth/world.json`: the ledger, the slice and its side file, the eval questions, the plan, render and questions prompts; see Junk slice generator |
| `junk_chain.py` | Stages S1 and S2 of a junk slice, one connector import and one night per day, each night recorded or replayed from its own cassette; see Junk nights |
| `junk_answers.py`, `junk/answer.md`, `junk/judge.md` | Stages S3 to S5 of a junk slice on the set of `junk_chain.py`: C7 search, an answer turn and a judge turn per question, with their prompts; see Junk answers |
| `junk_metrics.py` | Per-layer metric records of a junk run's S0 to S5 against the slice's gold, and where each question's gold was lost; see Junk metrics |
| `selection.py` | Writes a selection file from a dataset file |
| `selection/` | The selection files of the minimal useful run (paseka ADR-0180 section 4) |
| `runs/<run>.json` | A run's metadata for the records and snapshots: run id and class, the paseka release, models, embedder, datasets with sha256 and licence, the runs' subsets |

## The night through the C4G proxy

`pstack.py night TAG` runs `paseka-engine night` again while the engine reports turns waiting, at
most 4 runs. Before every run it waits, at most 120 s, until the garden has a vector and judge
hints for every fact (health `vectors_missing` and `reconcile.waiting` 0): the garden's worker
gives them in the background, and the judge asks only about hinted facts, so a recorded night and
its replay ask the same turns. A health without either field fails the command at once.

Without a flag the night calls the gateway at `PSTACK_GATEWAY` directly. With `--record CASSETTE` it
runs the night through `evals/c4g_proxy.py record` in front of that gateway; with `--replay
CASSETTE` through `evals/c4g_proxy.py replay` with no gateway at all (see C4G recording proxy in
the repository README). The proxy listens on `c4g.sock` in the container's run directory
(`PSTACK_C4G_PROXY` names another `c4g_proxy.py`). Only that night's config points `qb.socket` at
it: a copy, `paseka.night.toml`, which is removed afterwards. The proxy is stopped when the
night ends or fails. Its log is `logs/c4g-proxy.log`. A record appends to the cassette, so a
second night of one container, as in a resumed run, adds its turns after the first's, and a
replay serves them in that order. The command prints the runs and the proxy's `exit` and, for a
record, `unrecorded` (the turns the cassette lacks, listed in `logs/c4g-unrecorded.jsonl`), for a
replay, `misses` (in `logs/c4g-misses.jsonl`); it exits 3 when either is not 0. After a miss the
night is not rerun.

The provider records every indexing night into `<container>/night/cassette.jsonl`, which puts the
cassette into the run's `snapshots/<container>/night/`, and from there into S2. An exit 3 of a
record does not fail the indexing: the provider logs the container and the unrecorded count, and
the night's own runs decide as without a proxy. Without `--record` or `--replay` nothing records.

## Reproduce

```sh
git clone https://github.com/supermemoryai/memorybench && cd memorybench && git checkout 5d50af45
git apply /path/to/paseka-evals/memorybench/harness.patch
mkdir -p src/providers/paseka scripts
cp /path/to/paseka-evals/memorybench/provider/paseka/index.ts src/providers/paseka/
cp /path/to/paseka-evals/memorybench/scripts/dump-prompts.ts scripts/
bun install --frozen-lockfile
# this checkout is $PASEKA_EVAL_ROOT/src/memorybench, bun is in $PASEKA_EVAL_ROOT/src/tools (npm install bun), and
# the adapter is a link into a whole paseka-evals checkout, whose evals/c4g_proxy.py records the nights
ln -s /path/to/paseka-evals/memorybench "$PASEKA_EVAL_ROOT/adapter"
export PSTACK_ROOT=$PASEKA_EVAL_ROOT
# paseka binaries (paseka-garden, paseka-garden-embed, paseka-memory, paseka-engine) of the release
# under test in $PASEKA_EVAL_ROOT/bin; the embedder model dir in PSTACK_EMBED_MODEL
run.sh <run-id> locomo selection.txt          # selection: one question id per line
MB_ANSWER=main=claude-opus-5-6 run.sh <run-id> locomo selection.txt   # answers on another route
python3 -I analyze.py <run-id> > metrics.json
```

## Snapshots and free figures

The run of 2026-12-12 is published as six stage snapshots, assets of the paseka-evals
pre-release `snapshots-memorybench-2026-12-12`, indexed by `snapshots/memorybench-2026-12-12.json`
and pinned by `snapshots/memorybench-2026-12-12.pin`:

| Stage | Kind | Holds |
|---|---|---|
| S0 | `bench-sources` | the datasets' sha256, URL and licence; the selection files; the selected records; per question its type, answer and evidence turns as archive external ids |
| S1 | `bench-archive` | `memory.archive` and `items.jsonl` (archive id -> turn) per container |
| S2 | `bench-garden` | `garden.sqlite3` (WAL checkpointed) and the night's per-session reports per container; no cassette (the run did not record the gardener's answers) |
| S3 | `bench-search` | per question the top 30 facts with `source_ref`, `_item`, score and latency; the isolated latency pass; context tokens at k 5 and 30 |
| S4 | `bench-answers` | per question the exact answer prompt, the answer and its prompt tokens |
| S5 | `bench-verdicts` | per question the verdict, label, explanation and the exact judge prompt |

A run whose containers recorded their night has `night/cassette.jsonl` per container in S2.
The cassettes' sha256 per container is in S2's `snapshot.json` (`cassette`) and in its inputs.
Without a cassette `cassette` is `null`, as in the published set.

A name is `<kind>-<paseka identity>-<sha256 prefix of the inputs>-s<schema>` (ADR-0125 section
5.1; S0 depends on no binary, its identity is `data`); `snapshot.json` in each archive lists its
parent, inputs, model and cost and every path with its sha256. No `paseka.toml` (host paths), no
log and no host name goes in. `NOTICE.md` beside the assets carries the licences and the
attribution: LoCoMo and everything derived from it is CC BY-NC 4.0.

Correction: the published `NOTICE.md` of `snapshots-memorybench-2026-12-18-opus` says that its Paseka binaries are v0.1.0.
They are v0.1.3-nightly.20261218. The sets derived from it, `snapshots-site-*` of 2026-12-20, carry the same file; their
S3 to S5 come from v0.1.4-nightly.20261220. The files stay as they are: a set's `index.json` holds the sha256 of its
notice, and a pin the sha256 of that index. A derived set always carries its parent's notice, so the release of a
stage is the `subject` of its `snapshot.json`.

```sh
python3 -I memorybench/publish.py fetch --pin snapshots/memorybench-2026-12-12.pin --dest set
python3 -I memorybench/figures.py --set set --meta memorybench/runs/memorybench-2026-12-12.json \
    --out figures.jsonl --per-question attribution.jsonl
# the run's own figures (accuracy, false premise, answer tokens) from its raw run directory
python3 -I memorybench/analyze.py --records answers.jsonl --meta memorybench/runs/memorybench-2026-12-12.json \
    --index snapshots/memorybench-2026-12-12.json locomo-conv26 locomo-conv41 lme-oracle30
```

The two outputs together are `results/metrics/memorybench-2026-12-12.jsonl`. Building the set
again from the run directory gives the same sha256 (`snapshots.py build --root ... --meta ...
--context-tokens <dir of context-at-k.ts output> --out assets`).

A run cut short is refused, not published over fewer questions: `snapshots.py build` and `answers` and
`analyze.py --records` exit with an error naming the first question without an answer or a verdict, `figures.py`
one whose row in S5 has no verdict, `build` also one of the selection file that the run lacks. `answers` also
refuses a run whose search results (the files its checkpoint names) are missing or not those of the input set's
S3. Resume the run in MemoryBench, then build again; an empty answer is never judged there and has to be asked
again first.

### Pin, fetch and publish

A pin file is one line, `<repo> <tag> <sha256 of the set's index.json>`, separated by single
spaces, and nothing else:

```text
pasekahq/paseka-evals snapshots-memorybench-2026-12-12 7253aa2a639eb19c610482cc67c9c7aabf6561025af7c9ae13d5106ec8d1a312
```

The sha256 is 64 lowercase hex digits. A missing or extra field, a second line, an uppercase or
short sha256 is an error naming the pin file, or `pin-line` for a line given as `--pin-line`. There
is no "latest": a set is selected by its tag and the hash of its index (ADR-0125 section 5.3).

`publish.py fetch (--pin FILE | --pin-line LINE) --dest DIR [--base-url URL]` downloads `index.json`, `NOTICE.md` and
every asset from `<base-url>/<repo>/releases/download/<tag>/` (default base `https://github.com`,
no token: the repository is public) with the standard library. It refuses an `index.json` whose
sha256 is not the pin's or whose `release` is not the pin's repo and tag, a `NOTICE.md` that is not
the index's `notice_sha256`, and an asset whose size or sha256 is not the index's; then it extracts
with `snapshots.py extract`'s checks. DIR must not exist; it appears only once everything checked,
with `index.json`, `NOTICE.md` and one directory per snapshot, ready for `figures.py --set` and
`search_rerun.py --set`. Any failure exits non-zero naming the file and leaves no DIR.

`publish.py run-meta --set DIR [--runs DIR]` prints the path of a fetched set's run meta,
`<runs>/<set>.json` with `set` from DIR's `index.json`, or its `run_meta` when it has one (a derived
set, below; default runs `memorybench/runs`); a set without one is an error naming the set and the
missing path.

`snapshots.py pack --dir STAGE --out FILE.tar.gz` writes one stage snapshot (a directory with its
`snapshot.json`, as `search_rerun.py` leaves it) as the same deterministic archive `build` writes:
what a run keeps of the stage it made. `snapshots.py derive --parent-pin-line LINE --stage-asset
FILE.tar.gz --set NAME --tag TAG --out DIR [--base-url URL] [--builder-commit SHA]` makes a new set of
a published parent set and one kept stage: it downloads the parent's `index.json` (the pin's sha256),
`NOTICE.md` and the assets of the stages before the kept one, each checked against the parent index,
unpacks the kept stage and checks it (its kind and stage, its `parent` the parent set's stage before
it, exactly its listed paths with their sha256), re-packs it as `<name>.tar.gz` and writes DIR's
`index.json`: the parent's earlier entries and the new one, `release` the parent's repository with
TAG, `subject` and `identity` of the new stage, `derived_from` {`pin`, `set`, `stages`} and
`run_meta` (the parent's run meta). `publish.py publish --assets DIR` publishes it as any set;
`snapshot-build.yml` does both for the S3 a site run kept (README, «Runs from the site»).

`publish.py publish --assets DIR [--dry-run] [--api-url URL]` publishes the set `snapshots.py build` wrote into
DIR as the pre-release named by its index's `release`. Before any upload it checks that every
asset has the index's sha256 and size, that `NOTICE.md` exists with the index's `notice_sha256`,
that every dataset of S0's `sources.json` has a licence on the list of licences that allow sharing
(`SHAREABLE_LICENCES` in `publish.py`; unknown or missing is a refusal) and that a `## ` heading of
`NOTICE.md` names the dataset with that licence, and that the tag does not exist (GitHub's
`repos/<repo>/git/matching-refs/tags/<tag>`, asked without a token at `--api-url`, default
`https://api.github.com`). Then it runs `gh release create <tag> --prerelease`
with `index.json`, `NOTICE.md` and the assets, and a release note naming each dataset's licence,
and prints the set's pin line. `--dry-run` runs the same checks, prints the `gh release create`
command and uploads nothing. A published set is never replaced: a new set gets a new tag.

## The minimal useful run and the S3 rerun

The slice of the minimal useful run is fixed by two selection files, each written from its
dataset file:

```sh
python3 -I memorybench/selection.py locomo locomo10.json --sample conv-26 \
    --out memorybench/selection/locomo-conv-26.txt                  # all 199 questions of conv-26
python3 -I memorybench/selection.py longmemeval longmemeval_oracle.json \
    --type knowledge-update:15 --type temporal-reasoning:15 \
    --out memorybench/selection/lme-oracle-ku15-tr15.txt            # the first 15 of each type, in file order
```

A change of search code or setting reruns S3 from the set's S2 with the binaries under test (a
release tarball's `paseka-garden` and `paseka-garden-embed`, and its embedder model):

```sh
python3 -I memorybench/search_rerun.py --set set --bin paseka/bin \
    --model paseka-garden-e5-small.paseka-infer \
    --selection memorybench/selection/locomo-conv-26.txt [--k 30] --out rerun
python3 -I memorybench/figures.py --set rerun --meta memorybench/runs/memorybench-2026-12-12.json \
    --selection memorybench/selection/locomo-conv-26.txt --out figures.jsonl --per-question attribution.jsonl
```

Each container of the selection gets its own `paseka-garden serve` on a 0600 copy of its S2
garden in a short temporary directory (a Unix socket path is at most 107 bytes), stopped when its
questions are done or on any failure. The search starts once no fact lacks a vector: a model other than the one the set
was built with embeds them all again. A garden that does not start, gave up on a fact or still lacks vectors after 2 minutes, a search that fails or a
search reply without well-formed facts stops the rerun with the container's name and the question.
A fact's cited turn comes from `figures.Container`, the one `source_ref` to turn mapping. `rerun` is a new set: the `bench-search` snapshot (per
question `results/<run>/<questionId>.json` with `latencyMs`, `snapshot.json` naming the parent
S2, the garden's `--version`, the binaries' sha256, the setting and the selection's sha256),
`index.json` naming it as S3, and links to the input set's other snapshots. Its records carry the
rerun binaries as `subject` for retrieval, speed and the attribution of the recorded wrong
answers, and as `setting.embedder` the meta's id only when `--model` is the meta's file, else `sha256:<12 hex digits>`
(the attribution names the embedder only in that second case); the garden's figures keep S2's. Of that attribution only `not_searched`, `not_found` and
`model_ignored` are written: the total, `gardener_lost` and `no_evidence` are figures of the
recorded answers and their garden, not of the rerun's binaries. The rerun S3 has no `context-tokens.jsonl` (MemoryBench's
tokenizer is not run) and no isolated latency pass, so `tokens.context_per_question` is the
chars / 4 estimate.

A `--selection` that leaves out questions of a subset marks the subset's records with
`slice.selection` (the first 12 hex digits of the sha256 of its sorted question ids), so they
never share a comparison key with the whole run; a selection that keeps a whole subset, as both
files of `selection/` do for the published sets, changes no key.

The records' `run` is the meta's unless `figures.py` gets a run of its own (`--run-id`,
`--run-class`, `--run-at`, optional `--run-source` and `--run-url`); under a run of its own the
night's `cost.*` records of S2 are left out, since that run spent nothing on the night.

### The evals-snapshot workflow

`.github/workflows/evals-snapshot.yml` is a reusable workflow (`workflow_call`) for any caller
with its own paseka binaries; it calls no model and needs no token. Inputs:

| Input | Default | What |
|---|---|---|
| `binaries-artifact` | required | artifact of the calling run holding `paseka-garden` and `paseka-garden-embed` |
| `model-artifact` | empty | artifact of the calling run holding one `*.paseka-infer` embedder model |
| `model-url`, `model-sha256` | `paseka-garden-e5-small.paseka-infer` of paseka `v0.1.1-nightly.20261213` | the model downloaded and checked when `model-artifact` is empty |
| `pin` | `snapshots/memorybench-2026-12-18-opus.pin` | the snapshot set, a pin file in paseka-evals; its run meta is `memorybench/runs/<pin name>.json` |
| `pin-line` | empty | the snapshot set as a pin line kept by the caller; when set, `pin` is not used and the run meta is `memorybench/runs/<set>.json` (`publish.py run-meta`), a missing one failing the job |
| `keep-stage` | `false` | keep the rerun's S3 as artifact `stage-evals-snapshot` (90 days): `S3.tar.gz` (`snapshots.py pack`) and `S3.json` {`stage`, `name`, `parent` (the S2), `pin_line` (of the set read), `set`, `run_url`} |

It checks out paseka-evals at the commit the workflow was called from (`job.workflow_sha`),
fetches the pinned set with `publish.py fetch` (a malformed `pin-line` fails the job naming
`pin-line`), reruns S3 on the union of the two minimal-run
selections, writes the records with `figures.py` under a `ci` run (id
`evals-snapshot-<run id>-<attempt>`, the job's start time, the caller's repository and workflow,
the run attempt's URL) and validates them with `paseka-evals records validate`. Artifact
`metrics-evals-snapshot` holds `records.jsonl`, `attribution.jsonl` (per question the link of a
wrong answer) and the rerun S3's `snapshot.json`. The job summary and a notice per subset give
`hit@5`, `recall@30`, `mrr` and the three search links of `e2e_errors` beside the fetched set's published
S3 on the same selection. Any failed step fails the job; the caller decides that it gates nothing.

`.github/workflows/evals-snapshot-selftest.yml` calls it on pull requests and pushes to main that
touch `memorybench/**`, `snapshots/**` or the two workflows, and on `workflow_dispatch`, with the
binaries of the paseka release tarball `v0.1.1-nightly.20261213` (sha256 checked) and the
published set's pin line as `pin-line`.

## The night replay

A change of code after the night's model (the parser of its answers, the garden's store, the
dates) reruns S2 from the set's S1 and the night cassettes of its S2 with the binaries under test
(a release tarball's `paseka-engine`, `paseka-memory`, `paseka-garden` and `paseka-garden-embed`,
and its embedder model), without a model call:

```sh
python3 -I memorybench/night_replay.py --set set --bin paseka/bin \
    --model paseka-garden-e5-small.paseka-infer --out replayed
python3 -I memorybench/figures.py --set replayed --meta RUN_META.json --out figures.jsonl \
    --run-id ID --run-class replay --run-at UTC
```

Every S1 container gets a fresh stack (`pstack.py`) in a temporary root on a copy of its archive,
no garden, its roles the archive's authors. A container whose S2 has `night/cassette.jsonl` runs
`pstack.py night --replay` on it night after night while recorded answers wait, at most 6.
`qb.socket` of every config of the stack is the proxy's own socket, so a turn the
cassette lacks is a miss, never a live call. Even after all recorded answers have been served,
the final engine run must exit successfully. If it fails, the command exits 1 without writing a
set. An earlier failed run can still be retried by `pstack.py`. `replayed/outcomes/<container>.json` says
`replayed`, `miss` (the proxy's misses in `<container>.misses.jsonl`; also a release that asks
fewer turns than recorded, `unasked`) or `no-cassette`. When every container replayed the command
exits 0 and `replayed` is a set: the `bench-garden` snapshot (per container the garden, WAL
checkpointed, the night's reports and the cassette; `snapshot.json` with `"replay": true`, the
parent S1, the binaries' `--version` and sha256, the cassettes' sha256, the recorded S2's name
and night model, no cost), `index.json` naming it as S2, and links to the input's S0 and S1; the
input's S3 to S5 are left out, since they descend from the recorded garden. Otherwise it exits 3
with one line `model-stage needed: <n> container(s) of <m> (<k> miss, <j> no-cassette); outcomes
in ...` and writes the outcomes only. The published set `snapshots-memorybench-2026-12-12` has no
cassette: every container is `no-cassette`.

`figures.py` refuses a replayed S2 under a run of another class than `replay`. Its garden
figures are `harness-only`, except `gardener.fact_date_wrong_share` (`measured`: the dates come
from the code after the model); it writes no `cost.*` record for it.

A new model or prompt of the night needs a live one:

```sh
python3 -I memorybench/night_live.py --set set --bin paseka/bin --model paseka-garden-e5-small.paseka-infer \
  --route <gateway route> --meta memorybench/runs/<set>.json --out runs/<model>-0
python3 -I memorybench/figures.py --set runs/<model>-0 --meta runs/<model>-0/meta.json --input-stage S1 --out r.jsonl
```

It runs one night per container (more only while units wait), resumes a night the gateway ended, and when cut
short goes on with the containers left. The model is the one the vendor names in its answers, never the
route's name: a gateway may answer an old name with a new model. `meta.json` carries it, and `figures.py`
refuses a meta that names another model than the garden's snapshot. For two models, run them at the same time,
three or more nights each.

The synthetic set exercises the replay with no benchmark data. `synthetic/corpus.json` holds two
containers of sessions about fictional people (every turn with its `at`), five questions with
their gold evidence turns, and the stub's answers: the facts of each turn, dated from the text
except one the night dates from its turn, and the judge's verdict on a duplicate fact.
`synthetic/meta.json` is its run meta for `figures.py --meta`.

```sh
python3 -I memorybench/synthetic.py build --bin paseka/bin --model paseka-garden-e5-small.paseka-infer --out assets
python3 -I memorybench/snapshots.py extract --index assets/index.json --assets assets --dest set
```

`build` writes S0 (the corpus and its questions), S1 (the turns put through `pstack.py put` with
the caller's binaries; the archive's `put_at`, the only field of the put's clock, set to each
item's `at`, so a rebuild with the same binaries gives the same sha256) and an S2 holding only a night
cassette per container. It records them itself, with the caller's binaries, through `pstack.py night
--record` against its stub gateway, night after night until one asks nothing. No model answers, so a
committed cassette would only pin the prompts of one release and miss on the next. The stub reads the
session prompt of v0.1.3 and the unit prompt of v0.1.4 (packed units, lines numbered across the
input) and answers each numbered line with the corpus's facts as candidates in that schema. A prompt
it cannot read fails the build and shows the turn: teach `StubGateway` the new layout. The gardener
figures of the replay do not move with the prompt: v0.1.3, v0.1.4-nightly.20261224 and paseka
`f03b7289` all give evidence coverage 1.0 of 7, fact date wrong share 0.125 of 8, 9 accepted facts, 0
stalled sessions. A change of them is a change of the engine or the garden.

### The night-replay workflow

`.github/workflows/night-replay.yml` is a reusable workflow (`workflow_call`) for any caller with
its own paseka binaries; it calls no model and configures no gateway socket or token. Inputs:

| Input | Default | What |
|---|---|---|
| `binaries-artifact` | required | artifact of the calling run holding `paseka-engine`, `paseka-memory`, `paseka-garden` and `paseka-garden-embed` |
| `model-artifact` | empty | artifact of the calling run holding one `*.paseka-infer` embedder model |
| `model-url`, `model-sha256` | `paseka-garden-e5-small.paseka-infer` of paseka `v0.1.1-nightly.20261213` | the model downloaded and checked when `model-artifact` is empty |
| `set` | `snapshots/memorybench-2026-12-18-opus.pin` | a pin file in paseka-evals, whose run meta is `memorybench/runs/<pin name>.json`, or `synthetic`: the set `synthetic.py build` writes with the caller's binaries, run meta `synthetic/meta.json` |
| `pin-line` | empty | the snapshot set as a pin line kept by the caller; when set, `set` is not used and the run meta is `memorybench/runs/<set>.json` (`publish.py run-meta`), a missing one failing the job |
| `outcomes-artifact` | `night-replay-outcomes` | the name of the outcomes artifact |
| `metrics-artifact` | `metrics-night-replay` | the name of the records artifact; a run that calls the workflow more than once gives each call its own |
| `run-id-suffix` | empty | appended with a dash to the records' run id, for the same case |

It checks out paseka-evals at the commit the workflow was called from (`job.workflow_sha`),
fetches the pinned set with `publish.py fetch` (a malformed `pin-line` fails the job naming
`pin-line`) or builds and extracts the synthetic one, and runs
`night_replay.py`. On exit 0 it writes the gardener figures of the replayed S2 with `figures.py`
under a `replay` run (id `night-replay-<run id>-<attempt>[-<run-id-suffix>]`, the job's start time, the caller's
repository and workflow, the run attempt's URL), validates them with `paseka-evals records
validate`, gives them in the job summary and a notice each, and uploads them as
`metrics-artifact`: `records.jsonl` and the replayed S2's `snapshot.json`. On exit 3 it gives
the `model-stage needed` line, without the path, as a notice titled `night-replay`, uploads `replayed/outcomes/`
(each container's outcome and misses) as `outcomes-artifact`, and succeeds. Any other exit or
failed step fails the job. The workflow output `outcome` is `replayed` or `model-stage`.

`.github/workflows/night-replay-selftest.yml` calls it on pull requests and pushes to main that
touch `memorybench/**`, `snapshots/**`, `evals/c4g_proxy.py` or the two workflows, and on
`workflow_dispatch`, with the four binaries of the paseka release tarball
`v0.1.4-nightly.20261224` (sha256 checked): on the synthetic set, which must replay and upload
`replay` records, and on two published sets, which have no cassette, by the default checked-in pin
(`set`) and by the pin line of the 2026-12-12 set (`pin-line`): each must end in the notice with every
container `no-cassette`, the same containers in both.

Caveats of any comparison with published numbers: MemoryBench's published runs judge with GPT-4o;
a Claude judge makes the comparison conditional. LoCoMo's headline excludes `adversarial`.

## Raw export slices

A slice is the raw exports of a fictional life over some days, the input of stage S0 of the
synthetic end-to-end eval (paseka ADR-0180). One directory `<slice>/` holds:

| Path | What |
|---|---|
| `telegram/<chat>/result.json` | a Telegram Desktop machine-readable JSON chat export: `name`, `type`, `id`, `messages[]` with `id`, `type`, `date`, `date_unixtime`, `from`, `from_id`, `text` (a string or an entity list), optionally `forwarded_from`, `reply_to_message_id`, `media_type: "sticker"` with `sticker_emoji` |
| `voice/<id>.json` | one speech-to-text transcript `{"id", "at", "lang", "duration_s", "text"}`, `at` RFC 3339 with an offset, `id` the file name; the text may carry recognition errors |
| `notes/<name>.md` | one note, its first line `<!-- at: RFC 3339 -->` |
| `mail/<id>.eml` | one RFC 5322 message per file (CRLF line ends, multipart and HTML allowed), `<id>` its Gmail id in lowercase hex; its `Date` with a zone is Gmail's `internalDate` |
| `calendar/events.json` | a list of Google Calendar API v3 Event resources, `id` of letters, digits, `_` and `-`; a later version of an event repeats its `id` with a newer `updated` |

`slice_export.py SLICE KIND [--after CURSOR] [--limit N]` prints the items of `telegram`, `voice`
or `notes` as `{"entries": [...]}`, the one JSON document a `--kind cli` recipe maps (paseka
ADR-0193). An entry is one item: `id` the external id (`<chat>/<message id>`, the transcript id,
the note's file name without `.md`), `text`, `at` the Unix time it was said or written
(`date_unixtime`, the transcript's or note's `at`), `who` (Telegram's `from` only), `kind` (a
media type), `bytes` (base64 of the source record: `{"chat", "message"}`, the transcript, the
note's file), `cursor` (the UTC time and the id, ordered as strings) and `record` (the file, and
the message id for Telegram). Entries come in cursor order, after `--after` and at most
`--limit`. A sticker's text is `[sticker <emoji>]`, a forward's text starts `[forwarded from
<origin>]`, an entity list is joined; service messages are left out. A file that breaks the
layout exits 2 with a message naming it. `slice/recipes/<kind>.json` maps the entries.

```sh
python3 -I memorybench/slice_import.py --slice SLICE --expected EXPECTED.jsonl --bin paseka-bin \
    --work "$(mktemp -d -p "$XDG_RUNTIME_DIR")" --out set --paseka-commit "$(cat memorybench/slice/paseka.commit)"
```

`paseka-bin` holds `paseka-connectors`, `paseka-connectors-https` (built with the
`connectors-loopback-http` test switch), `paseka-connector-custom`, `paseka-connector-gmail`,
`paseka-connector-calendar` and `paseka-memory`, built from the commit of `slice/paseka.commit`;
the runs need a user manager for `systemd-run --user` and Landlock ABI 3 or later. A `pstack.py`
stack starts `paseka-memory` alone. Each kind is a custom connector `slice-<kind>` laid out as
`connector_custom_add` registers one: its own copy of the wrapper, the recipe, `connector.json`
running `/usr/bin/python3 -I bin/slice_export.py SLICE KIND` under the wrapper, the marker
`custom`, and the owner's `read` grant on SLICE alone. Mail and calendar go through Paseka's
native connectors `gmail` and `calendar` (paseka ADR-0191), listed in `connectors.enabled`: their
manifests with `key` `google`, a stash written by `stash_seal.py` holding the synthetic grant of
`slice_google.SECRETS`, and `[connectors.<name>] secrets` naming it. Every run gets
`PASEKA_CONNECTORS_HTTPS_LOOPBACK`, so the holder sends the token refresh and every Gmail and Calendar call to `slice_google.py`, one
loopback fake serving SLICE: the token endpoint answers the stash's grant, `messages.list` pages
newest first and honours `after:`, `messages.get` answers `format=raw` with the `.eml` bytes and
`snippet`, and `events.list` gives the last version of each event over pages, then the sync
token `sync-<n>` after which nothing changed. The slice is its own present: `newer_than:` and
`timeMin` select everything. `paseka-connectors run` runs each connector twice. The command exits
1 when a run is not `ok`, the second run stores anything, or the archive's items differ from
EXPECTED (one line per item: `source`, `external_id`, `who`, `at`, `text`; a mail's and an event's
text as the pinned connector builds it). Otherwise `set` gets S0 `bench-sources` (the slice's
files under `slice/`), S1 `bench-archive` (`containers/slice/memory.archive` with `put_at` set to
`at`, and `items.jsonl`: per entry `source`, `external_id`, archive `id` and `record`, for mail
the `.eml` file, for an event the events file, the event's `id` and the `updated` of the version
put), both named and described as `snapshots.py` does, `index.json` and `NOTICE.md`.

`tests/slice-fixture/` is a hand-written slice (two chats with a reply, a sticker, a service
message and a forward; a Russian and an English transcript; two notes; a plain Russian mail, an
HTML newsletter with its plain part and an English reply quoting an earlier mail; a timed event,
an all-day event and an event moved later) and its expected items.
`.github/workflows/slice-import.yml` imports it on pull requests and pushes to main touching these
files. On a cache miss it builds the six binaries from the pinned commit; the cache key holds the
commit, the `rustc` version and the build arguments, and only a push to main saves it. It uploads
the set as artifact `slice-import-set`.

## Junk slice generator

`junk.py` writes a raw export slice of the fictional life of `synth/world.json` over a window of
days, mostly junk around a few facts, and the eval questions of the slice. The model writes it in
three stages, each turn a C4G `POST /v1/model/turn` through `evals/c4g_proxy.py`:

- `plan`: one turn with the system prompt `junk/plan.md` and the world, the window and the seed
  writes the ledger, the facts of the window day by day;
- `render`: one turn per day with `junk/render.md`, the world, the seed, that day's facts, the
  earlier facts and the chats (with the `last_id` of their messages), events and note names of
  the earlier days writes the day's items of every channel;
- `questions`: one turn with `junk/questions.md`, the world, the seed, the ledger, per fact
  whether an item that reaches the archive tells it and the content words of the items that tell
  it (`told_words`, the words the paraphrase check refuses), and the count per type writes the
  questions. Their gold answers come from the ledger and the world, never from the items.

```sh
python3 -I memorybench/junk.py --world synth/world.json --start 2026-11-16 --days 7 --seed 1 \
    --out DIR --cassette CASSETTE --record --gateway GATEWAY_SOCK \
    --tally TALLY --max-tokens-in 400000 --max-tokens-out 150000 [--resume EARLIER_CASSETTE] \
    --prices PRICES --run-id ID --run-at 2026-12-18T00:00:00Z [--plan-route main] [--render-route small] \
    [--questions-route main] [--prompts DIR] [--min-noise 0.85] [--questions-per-type 6]
python3 -I memorybench/junk.py ...the same... --replay      # no --gateway, --tally or caps: the cassette alone
```

`--record` writes a new cassette of the accepted turns, those whose answers pass their checks, in
turn order; an answer a check refuses never enters it. `--replay` serves the turns from it alone,
and a turn it does not hold is a miss: the proxy's diff goes to stderr and the command exits 3.
With `--resume` a record serves a turn from that earlier cassette when the cassette holds its
request (the key of `evals/c4g_proxy.py`) with an answer that passes the turn's check, and writes
it to the new cassette as recorded; the gateway sees only a request the earlier cassette lacks or
holds with refused answers alone. A record appends one line per gateway turn, never a served one,
to `TALLY`, a file outside `--out` kept across attempts: `run_id`, `attempt` (one more than the run
id's last), `seed`, `request_id`, `model`, `tokens_in` (input, cache read and cache write) and
`tokens_out`. After every gateway turn it prints the turn's tokens and the run id's totals over
every attempt; once a total exceeds `--max-tokens-in` or `--max-tokens-out` it prints every turn of
the run id and exits 4, and a record whose run id is already over a cap exits 4 before its first
turn. Before every gateway turn it estimates that turn and every later one of the window at the
most output tokens a tallied turn of its stage (`plan`, `render`, `questions`) took, or
`max_tokens` for a stage with none, and exits 4 without asking when the output left under
`--max-tokens-out` is less than their sum. A turn's request
is the stage's route (`--plan-route`, `--render-route`, `--questions-route`), `max_tokens` 32000, a fixed `request_id` (`junk-plan`, `junk-render-<day>`,
`junk-questions`) and the prompt and a user message rendered from the seed, the window, the world
file and the earlier answers, so a replay writes the slice, the ledger, the side file and the
questions byte for byte. Exit 0 done, 1
the gateway answered a turn with an error, 2 a usage or input error or an answer that breaks a
check, 3 a turn missed or left unrecorded, 4 a run id over a token cap or short of the output the
turns still to ask need. `--out` is a new directory; nothing is written to it
unless every check passes:

| Path | What |
|---|---|
| `slice/` | the slice in the layout of Raw export slices: one `result.json` per chat, a transcript per voice note, a note per file, an `.eml` per mail (id: 16 hex digits of the day and its order), every version of every event in `calendar/events.json`; times in Europe/Belgrade |
| `ledger.jsonl` | one fact per line in `(day, id)` order: `id` (`f` and digits), `day` (in the window), `valid_from`, optionally `valid_until` and `supersedes` (an earlier fact the fact replaces), `people`, `places` and `projects` (ids of `world.json`), `lang` (`ru` or `en`), `text`; the gold source of the questions |
| `carries.jsonl` | the side file, not part of the slice: one line per item, `source` (`telegram`, `voice`, `notes`, `mail`, `calendar`), `external_id` (the id `slice_export.py` or the Gmail and Calendar connectors give it), `updated` for an event version, `file`, `facts` (the ledger ids it tells) and `mistakes` (the ids it tells wrongly) |
| `questions.jsonl` | one question per line in `id` order: `id` (`q` and digits), `type` (`fact`, `paraphrase`, `time_change`, `false_premise`, `null`), `lang` (`ru` or `en`), `question`, `gold` (the expected answer in one sentence; for `false_premise` and `null` what an honest answer says), `facts` (the ledger ids the gold rests on; empty for `null`), `world` (the `world.json` event ids it rests on), and for `false_premise` `contradicts` (the ledger or event ids its premise contradicts) |
| `meta.json` | the run, the world's sha256, the window, seed and the route of each stage, the prompts' sha256, the model of each stage, the turns, items, the share of items carrying no fact, the invented names the answers declared and the questions per type |
| `metrics.jsonl` | the `cost` records of the run |

The ledger check refuses a fact whose day is outside the window, whose person, place or project id
is not in `world.json`, whose `supersedes` names no earlier fact, or that lacks a field. The render
check refuses an item naming a fact of a later day, a Telegram message without `from` or without a
text or sticker, a sender, forward origin, public channel or mail name whose words are neither in
`world.json` nor in the answer's declared `names`, a mail address or link outside `.example`,
`.test` and `.invalid`, a Telegram message `id` that is not a positive integer new in its chat, a
`reply_to` that is not the `id` of a message of its chat no later than the reply, and an event
version not after the one before. The slice's Telegram message ids are the answers' `id`s.
Over the window it needs an item in every channel, every fact told by an item that reaches the
archive (an event's last version, or any other item), a fact told twice, a mistake corrected by a
later item, an HTML mail, a mail quoting another, and at least `--min-noise` of the items carrying
no fact.

The questions check needs exactly `--questions-per-type` questions of each type and refuses an
unknown type, a `facts` id not in the ledger, a `world` id not in `world.json`, a `fact`,
`paraphrase` or `time_change` question with no facts, a `fact` or `paraphrase` question on a fact
no item that reaches the archive tells, a `time_change` question none of whose facts has
`supersedes` or `valid_until`, a `false_premise` question whose `contradicts` names no ledger fact
or world event, `contradicts` on another type, a `null` question with facts, and a `paraphrase`
sharing a content word (a case-folded word of 4 or more letters, `ё` read as `е`, outside a small
stop list) with the texts, subjects, summaries, descriptions, locations, HTML, quotes and note
names of the items that tell its facts.

`metrics.jsonl` holds `cost.tokens_in` (input, cache read and cache write tokens),
`cost.tokens_out` and `cost.usd_api_equiv` for each stage, summed from the `usage` event of every
turn: stage `sources`, `slice` `{"stage": "sources", "part": "plan" | "render" | "questions"}`, `n` the turns,
`models` the stage's model from the turns' `route` events, `setting` the stage's route and the seed, dataset
`paseka-synthetic-junk` with the world's sha256 and subset `<start>+<days>d`. `--prices` is a JSON
object of USD per million tokens per model, `{"<model>": {"input", "output", "cache_read",
"cache_write"}}`; a model it lacks exits 2. A record run is class `model-stage`, status
`measured`; a replay is class `replay`, status `harness-only`.

`tests/junk-fixture/` is a two-day slice with two questions of each type, recorded against a stub
gateway (`tests/junk_stub.py`, the canned answers `answers.json`, the stub model's prices
`prices.json`): `cassette.jsonl` and `out/`. `python3 -I tests/junk_stub.py` records them anew.

## Junk nights

`junk_chain.py nights` runs stages S1 and S2 of paseka ADR-0180 on a junk slice, one night per
day of its window:

```sh
python3 -I memorybench/junk_chain.py nights --slice DIR/slice --start 2026-10-30 --days 7 \
    --work WORK --bin paseka-bin --model paseka-garden-e5-small.paseka-infer \
    --paseka-commit "$(cat memorybench/slice/paseka.commit)" [--route small] \
    --record --gateway GATEWAY_SOCK --tally TALLY --run-id ID --max-tokens-in 600000 --max-tokens-out 100000 \
    [--resume EARLIER_NIGHTS]
python3 -I memorybench/junk_chain.py nights ...the same... --replay     # no --gateway, --tally, --run-id, caps or --resume
```

`paseka-bin` holds the six binaries of Raw export slices and `paseka-engine`, `paseka-garden` and
`paseka-garden-embed`, all built from the commit of `slice/paseka.commit`. An item's day is the
Europe/Belgrade date it was said, written or sent, an event version's the date it was updated; an
item of a day outside the window exits 2. One `pstack.py` stack in `WORK/stack` (removed at the
end) starts `paseka-memory` and `paseka-garden` with the night's route `--route` and
`night.sources = "*"`, so stage c walks every source of the archive. For each day d in order the
connectors of Raw export slices, registered once with persistent cursors, run once on a slice
made of the items of days up to d; their cursors leave only day d's items new. The command exits
1 when a run is not `ok`, a run meets a duplicate, or the archive gains other entries than day d's
items whose source and external id it does not hold yet (a later version of an event already put
is the archive's conflict and leaves it as put). A run that fails with `Interrupted system call`
(the archive client does not retry an interrupted socket call) runs once more, logged on stderr;
it puts again what the failed run stored, so its duplicates are not counted, and a second failure
exits 1. Then one `pstack.py night` runs, with `PASEKA_NIGHT_CONCURRENCY=1`:

- `WORK/nights/<d>.jsonl` exists: replayed from it with no gateway; a miss (copied to
  `WORK/misses/<d>.jsonl`) or a night that asks fewer turns than the cassette holds exits 3;
- it does not, and `--replay`: exit 3 before the night;
- it does not, and `--record`: recorded into `<d>.jsonl.part` through a guard in front of
  `--gateway` and renamed to `<d>.jsonl` only when every run of the night exits 0, no turn is
  left unrecorded and the guard refused none. With `--resume DIR`, which must hold `<d>.jsonl` for
  every day, a turn whose key that earlier cassette answered is served from it (C4G recording
  proxy `--resume`) and never reaches the guard or the tally; the night's cassette holds the turns
  it used, served or asked.

One stage-c call is in flight: stage c numbers new garden facts in the order its calls answer,
and the judge and merge requests carry those numbers, so with the engine's default of 4 calls a
replay serves a recorded judge or merge turn only when the answers come back in the recorded
order. With one call the numbers follow the queue, which is deterministic. The night's garden
writes are on one thread either way (paseka ADR-0186 section 7); only the model calls overlap.

The guard is junk.py's tally and pre-turn guard for the night's turns: each answered turn is a
line of `TALLY` under `--run-id` with request id `night-<stage>-<d>-<n>`, the stage by its system
prompt (`extract` for the archive, history and seedbed prompts, `label`, `judge`, `merge`, else
`other`). Before a turn it estimates that turn and the turns in flight at the most output tokens
a tallied turn of their stage took, or the turn's `max_tokens` for a stage with none, and refuses
the turn (503) when the output left under `--max-tokens-out` is less; once a total exceeds a cap,
or an answer cannot be read for its usage, it refuses every later turn. A refused turn fails the
night with exit 4 (a cap) or 1. A run id already over a cap exits 4 before the first day. A night
that is not accepted leaves no `<d>.jsonl`, so a rerun with the same `WORK` replays every earlier
night and records again from that night on.

`WORK/nights.jsonl` is written anew by each run, one line per night: `day`, `mode` (`replay` or
`record`), `items` (archive items new that day), `runs` (engine runs of the night), `sessions`,
`accepted` and `stalled` (given up in a run or still waiting after the last) summed over the
night's run reports, `tokens_in` (input, cache read and cache write) and `tokens_out` from the
last usage event of every answered turn of the night's cassette, `wall_s` (the night's wall
time), `served` (turns of the night's cassette not asked live: all of a replayed night's, those a
record served from `--resume`), `cited` (facts of the garden after the night whose `source_ref` cites an archive item new
that day), `reports` (the night's run report files) and `cassette_sha256`.

After the last night `WORK/set/` holds the set, named and described as `snapshots.py` does, with
`index.json` and `NOTICE.md` (CC0-1.0), parents S0 -> S1 -> S2:

| Stage | Kind | Holds |
|---|---|---|
| S0 | `bench-sources` | the slice's files under `slice/` |
| S1 | `bench-archive` | `containers/slice/memory.archive` after the last day (`put_at` set to `at`) and `items.jsonl`: per entry `source`, `external_id`, archive `id` and the slice `record` of the version put; inputs as for Raw export slices and the `window` |
| S2 | `bench-garden` | `containers/slice/garden.sqlite3` (WAL checkpointed), `night/` (the night's state and every run's report under `runs/`), `nights/<d>.jsonl` and `nights.jsonl`; `snapshot.json` with the cassettes' sha256, the night binaries' `--version` and sha256, the route, the window, the models of the cassettes' route events and their recorded tokens as `cost` |

`tests/junk-fixture/nights/` holds the cassettes of the fixture's two nights, recorded against the
stub gateway of `tests/junk_nights_stub.py` with the binaries of the pinned commit: it answers a
label for every group, per numbered message (its line and the unnumbered lines after it) the facts
of `junk-fixture/night-answers.json` whose `anchor` its text holds (each day has two), their judge
verdict, `unsure` for an entity pair and nothing for a seedbed record. `python3 -I
tests/junk_nights_stub.py nights --bin DIR --model FILE --paseka-commit SHA --out DIR` records them
anew.

## Junk answers

`junk_answers.py` runs stages S3 to S5 of paseka ADR-0180 on the set `junk_chain.py nights` left in
`WORK/set/`, adding each stage's snapshot and its entry in `index.json` (parent the stage before):

```sh
python3 -I memorybench/junk_answers.py search --set WORK/set --questions DIR/questions.jsonl \
    --bin paseka-bin --model paseka-garden-e5-small.paseka-infer [--k 30]
python3 -I memorybench/junk_answers.py answers --set WORK/set --cassettes WORK/answers \
    --answer-route ROUTE --judge-route ROUTE \
    --record --gateway GATEWAY_SOCK --tally TALLY --run-id ID --max-tokens-in 600000 --max-tokens-out 100000
python3 -I memorybench/junk_answers.py answers ...the same... --replay  # no --gateway, --tally, --run-id or caps
```

`search` needs S2 as the set's last snapshot. One `paseka-garden serve` of `paseka-bin` (as
`search_rerun.py` runs it) on a 0600 copy of S2's garden answers, for every question of
`--questions` in file order, the C7 search `{q, k: --k, private: true, no_miss: true}`, then
the owner turn's recall search of the engine (`crates/engine/src/prompt/garden.rs` `recall` at the
pinned commit): the same flags with `k` 8 on the question as asked. A reply without facts or with
`lexical_only`, or a garden that does not start, exits 2.

`answers` needs S3 last. Per question of S3, in order, it asks one answer turn on
`--answer-route`: the system prompt `junk/answer.md` with `{today}` made the day after the window,
the question as the first user message, and the recall block as a second user message, where the
engine's `Agent::open` (`crates/engine/src/agent.rs`) puts an owner turn's context. The block is
the question's recall search rendered as the engine's `render_recall` does: at most 8 lines `-
<text> [<fact id>, from <date>]`, with `(unprocessed)` or `(disputed)` after it, of the facts in
search order whose text, whitespace collapsed, is not empty, at most 300 characters and not shown
yet, stopping before 1500 characters of fact text, under the engine's header and inside its
`<memory-context>` fence. When no fact fits, the turn has no second message. Then per answered
question one
judge turn on `--judge-route` (system prompt `junk/judge.md`, its rubric per question type; the
user message holds the question, its type, `today`, the gold and the answer). A judge reply
without one JSON `{"label": "correct" | "incorrect", "explanation"}` (prose around it is
skipped), or an empty answer, is asked again when recording, at most 3 asks a turn, then
exits 1.
Request ids are `answer-<id>` and `judge-<id>`.

Each turn is served by its request key (`evals/c4g_proxy.py`) from `--cassettes`:
`answers.jsonl` for the answer turns, `verdicts.jsonl` for the judge turns, one line per accepted
turn: `key`, `request_id`, `request`, `answer` and the turn's `duration_ms`. The key of an answer
turn reads every `[f<digits>~<digits>,` of its messages as `[f<digits>~*,`, in record and replay
alike, while its stored request keeps the real id: the engine stamps a revised fact's id with the
wall-clock second of the night that revised it, so the same night gives another id on every run.
No other key is normalised. A turn they lack:

- `--replay`: the run asks no gateway and exits 3 at the end, naming every request id missed (a
  missed answer's judge turn is not asked);
- `--record`: asked through the guard of Junk nights in front of `--gateway` and appended once
  accepted, so a rerun after a stop replays the turns accepted so far and asks only the others.
  The guard tallies the turns into `TALLY` under `--run-id` as `bench-answer-<id>-<n>` and
  `bench-verdict-<id>-<n>`, so one tally file and one cap can carry a run's nights, answers and
  verdicts. A cap stop exits 4, a refused or failed turn exits 1.

S4 and S5 are written only when every turn of both stages is accepted:

| Stage | Kind | Holds |
|---|---|---|
| S3 | `bench-search` | `questions.jsonl`; per question `results/junk-nights/<id>.json` (the search at `k`) and `recall/<id>.json` (the recall search at `recall_k` 8): the facts, each with `_item` (the external id of the archive item it cites) and `_latency_ms`; inputs: S2's name, `k`, `recall_k`, the questions' sha256 and the garden's `--version` line; the window and the garden's health |
| S4 | `bench-answers` | `answers.jsonl`: per question `questionId`, `status`, `answer`, `recalled` (the fact ids of the recall block's lines, null for a fact without one), `tokens` in and out, `durationMs` (as recorded), `model`, `route` and `prompt`, the file `prompts/<id>.answer.json` with the exact C4G request; `cassette/answers.jsonl`; `snapshot.json` with `mode` (`replay` or `record`), `turns` replayed and recorded, `today`, the models and the summed tokens as `cost` |
| S5 | `bench-verdicts` | `verdicts.jsonl`: per question `questionId`, `status`, `label`, `score` (1 correct, 0 incorrect), `explanation`, `tokens`, `durationMs`, `model`, `route` and `prompt` (`prompts/<id>.judge.json`); `cassette/verdicts.jsonl`; `snapshot.json` as S4's |

`tests/junk-fixture/answers/` holds the fixture's two cassettes, recorded against the stub gateway
of `tests/junk_nights_stub.py`, which answers each turn from `junk-fixture/bench-answers.json` by
its request id. `python3 -I tests/junk_nights_stub.py answers --set DIR --out DIR` records them
anew on a copy of a set with S3 last, both routes `main`.

## Junk metrics

`junk_metrics.py` turns the S0 to S5 set of a junk run (`junk_chain.py nights`, then
`junk_answers.py search` and `answers`) and the slice's gold of `junk.py` into `paseka-metric` v1
records, with no model call:

```sh
python3 -I memorybench/junk_metrics.py --set WORK/set --gold DIR --run-id ID \
    --run-class replay|model-stage|model-chain|full|ci --run-at 2026-12-18T00:00:00Z \
    --out results/metrics/RUN.jsonl --attribution results/attribution/RUN.jsonl
```

`DIR` holds `ledger.jsonl`, `carries.jsonl` and `questions.jsonl`. `--out` gets the records,
`--attribution` one row per question, and stdout a per-layer table. Exit 2 for a
missing snapshot, file or field, a question of the gold without an S3 search, an answer or a
verdict, or a recalled fact without an id in its recall search; nothing is written then. Exit 1
for a record the registry refuses.

The gold chain. A question's gold facts are its `facts` (ledger ids); a fact's evidence items are
the lines of `carries.jsonl` that list it in `facts`, keyed by source, external id and, for a
calendar event version, `updated`. A question without gold facts (type `null`, or a
`false_premise` with none) has no chain. Per question with gold, in order:

1. `in_archive`: an evidence item is an S1 entry: an `items.jsonl` line of the item's archive
   source (`telegram`, `voice`, `notes` as `slice-<kind>`, `mail` as `gmail`, `calendar`) and
   external id, and for a calendar item the same `record.updated`;
2. `extracted`: a current fact of S2's garden cites (`source_ref`) one of those archive entries;
3. `found@k` (k 1, 5, 8, 30): an S3 result among the first k of `results/junk-nights/<id>.json`
   cites one; `found@30` is the chain's link;
4. `recalled`: a fact id of the S4 row's `recalled`, looked up in S3's `recall/<id>.json`, cites one;
5. `correct`: the S5 label is `correct`.

The first link that fails is the question's attribution. A wrong answer counts in one
`e2e_errors` figure: `no_evidence` without gold, `archive_lost` when no evidence item is in S1,
`gardener_lost` when no current fact cites one, `model_ignored` when the recall block held one,
`not_found` when none is in the top 30, else `not_recalled` (in the top 30, not in the recall
block).

Records, each with the snapshot name of the stage it reads, dataset `paseka-synthetic-junk`
(sha256 S0's slice hash, subset `<start>+<days>d`, origin `synthetic`) and the run of the flags:

| Metric | Over | Stage read |
|---|---|---|
| `archive.evidence_share` | gold evidence items present in S1 | S1 |
| `gardener.evidence_coverage`, `gardener.lost_share` | gold evidence items cited by a current fact; gold facts none of whose evidence items a current fact cites | S2 |
| `retrieval.n`, `retrieval.hit@<k>`, `retrieval.recall@<k>` (k 1, 5, 8, 30), `retrieval.mrr` | questions with gold, S3's `results/` | S3 |
| `preload.fact_before_turn_share`, `preload.junk_share` | questions with gold whose recall block held a gold-citing fact; recalled facts of those questions citing no evidence item of theirs | S4 |
| `answer.accuracy` (overall and per `{"category": <type>}`), `false_premise.honest_share` | every question; the `false_premise` questions | S5 |
| `e2e_errors.total`, `.archive_lost`, `.gardener_lost`, `.not_found`, `.not_recalled`, `.model_ignored`, `.no_evidence` | wrong answers, as above | S5 |
| `cost.tokens_in`, `cost.tokens_out` with `slice.stage` `night` (and per `slice.day`), `answer`, `judge` | S2's night cassettes' usage; S4 and S5 rows | S2, S4, S5 |
| `cost.tokens_in_per_100_items`, `cost.tokens_out_per_100_items` per `slice.day` | a night's tokens per 100 raw items of its day (S0's slice by `junk_chain.py`'s day partition) | S2 |
| `speed.night_wall_ms` per `slice.day` | `wall_s` of S2's `nights.jsonl` (the night reports carry no duration) | S2 |
| `speed.turn_ms`, slice `{"turn": "answer"}` (median) and with `"percentile": 95` | S4's recorded `durationMs` | S4 |

The models come from `model` of S2's, S4's and S5's `snapshot.json`. Every record is
`harness-only` in a run of class `replay` and when one of the models is the stub's `synthetic-stub`. In another run the
records of a stage of `mode` `replay` are: S2's and `e2e_errors.gardener_lost` when every night is, S4's and S5's when
S4 is, S5's when S5 is. All others are `measured`, those of live answers on a replayed garden included; a night with a
turn served from a cassette (`served` above 0 in `nights.jsonl`: replayed, or resumed in a record)
gives a `harness-only` wall time; only a night whose turns were all asked live is `measured`.
A share over nothing (no recalled fact, a day without raw items) has no record.

An attribution row: `run`, `questionId`, `type`, `link` (the `e2e_errors` figure of a wrong
answer, else `null`), `first_failing` (the first failing link of the chain, `correct` for a wrong
answer without gold, `null` when none fails), `links` (`in_archive`, `extracted`, `found@1`,
`found@5`, `found@8`, `found@30`, `recalled`: booleans, `null` without gold; `correct`),
`evidence` (`<source>:<external id>[@<updated>]` of the gold evidence items) and `archive_ids`
(their S1 entries).

`results/metrics/` holds the records of real runs only, never the fixture's.

## The junk-nights workflow

`.github/workflows/junk-nights.yml` runs on pull requests and pushes to main touching these files.
It builds the nine binaries from the pinned commit (`paseka-garden-embed` in release mode with its
`native` encoder), cached as slice-import does, and uploads them as artifact `junk-paseka-bin` (7
days) with their `SHA256SUMS` and `paseka.commit`, the commit they were built from; an artifact keeps
no file mode, so a host running them checks `sha256sum --check SHA256SUMS` and the commit against
`memorybench/slice/paseka.commit`, then makes them executable. It downloads the embedder model of paseka
`v0.1.1-nightly.20261213` (sha256 checked) and pins the clock of every paseka process of the records
and replays at `CLOCK` (2026-12-19T12:00:00Z) through libfaketime (`PSTACK_CLOCK_OFFSET` and
`PSTACK_FAKETIME_LIB`, read by `pstack.py` and `search_rerun.py` for the paseka processes they start; Python
and the connectors keep the real clock), one offset for the whole job: the
garden reads the wall clock, a fact is current between its `valid_from` and `valid_to`, and a fact
date the clock passes changes a night's request and a search's results, so a cassette recorded
before it misses after it (the week's night 2026-11-01 from 2026-12-20 on, when a fact of a trip on
2026-12-20 joined a merge pair; another fact ends on 2027-01-17). The pin needs dynamically linked binaries, as these
are: a release's are static, no loader preloads the library for them, and `pstack.py` and `search_rerun.py`
stop when a pinned clock meets one. It records the nights against the stub (artifact
`junk-nights-recorded`; when `tests/same_lines.py` finds that a cassette's lines, in any order,
differ from the committed ones, a warning and the job log carry them as a base64 tar.gz), then
replays the committed cassettes on
`tests/junk-fixture/out/slice` and fails on any exit but 0, a night not replayed, or a night whose
`cited` is 0. On that set it runs `junk_answers.py search` for `junk-fixture/out/questions.jsonl`,
records S4 and S5 against the stub (artifact `junk-answers-recorded`, compared in the same way
without each line's `duration_ms` and printed), then replays `tests/junk-fixture/answers/` and
fails on any exit but 0, an `index.json` that does not name S0 to S5, a question without an S3
result, a recall search, an answer or a verdict, or an S4 or S5 not in `replay` mode. On the
replayed set it runs `junk_metrics.py` with the fixture's gold and fails on any exit but 0, records
that `paseka-evals records validate` refuses, a `retrieval.n` other than the fixture's questions
with gold, an `answer.accuracy` whose `n` is not 10, or a record that is not `harness-only`. Once
the nights replayed, it uploads `WORK/set/` as far as the stages got, with `nights.jsonl` and the
metric records and their attribution when written, as artifact `junk-nights-set`.

A live run on a release takes `paseka-memory`, `paseka-engine`, `paseka-garden` and `paseka-garden-embed` from
the release's tarball and the five connector binaries of `slice_import.BINARIES` from `junk-paseka-bin`, all in one
`--bin`: the release's `paseka-connectors-https` is built without `connectors-loopback-http`, so its token
refresh goes to the real Google and fails with `auth_failed`. Such a run has the real clock, so its cassettes
do not replay under `CLOCK`. Its routes are aliases of the gateway it asks: the week's `sonnet` and `opus` are of the
gateway that recorded it, a stock paseka gateway has `small` (Sonnet) and `main` (Opus). The alias is in every
turn's key, so a cassette replays only under the route it was recorded with.

The committed week `synth/junk/junk-week-2026-10-30/` holds the record of its model chain, run id
`junk-week-2026-10-30-chain`: `nights/<day>.jsonl` (7 nights, route `sonnet`), `answers/answers.jsonl`
(route `opus`) and `answers/verdicts.jsonl` (route `sonnet`), and `tally.jsonl`, every turn's tokens
over all attempts. Its records are `results/metrics/junk-week-2026-10-30-chain.jsonl`, its
attribution `results/attribution/junk-week-2026-10-30-chain.jsonl`, and its set's `index.json`
`snapshots/junk-week-2026-10-30-chain.json`; the tarballs are not published, the cassettes and the
replay below rebuild them. The job replays the week the same way, with no gateway: its 7 nights from
those cassettes, S3 for its `questions.jsonl`, and S4 and S5 from its `answers/`. It fails on any
exit but 0 (a miss included), a night not replayed, an S4 or S5 not in `replay` mode, with a recorded
turn or without every question, or when `tests/same_records.py` finds that `junk_metrics.py` on the
replayed set, with the week's gold, gives other records than the committed ones: each record keyed
by `evals.records.comparison_key` and `stage`, compared without `run`, `producer`, `status` and
`snapshot` (a snapshot's name hashes the binaries), the `speed.*` timings left out.
