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
| `indexing` | `paseka-engine night` on the container's config, rerun while it reports `waiting` (a failed session is retried by the next night, up to the engine's `GIVE_UP_AFTER` = 3): stage c extracts the facts of each session through the model of route `small`, stage d judges new facts against earlier ones, stage e the entity merges |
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
| `harness.patch` | Changes to MemoryBench 5d50af45 (`git apply`): registers the provider, adds `sonnet-5.5`, `LONGMEMEVAL_FILE` (e.g. `longmemeval_oracle.json`), `MEMORYBENCH_QUESTION_IDS_FILE` (explicit selection), `MEMORYBENCH_SKIP_LLM_RETRIEVAL=1` (skips the LLM relevance pass, which doubles judge calls; retrieval is scored against evidence by `analyze.py` instead) |
| `scripts/dump-prompts.ts` | Rebuilds the exact answer and judge prompts of a run (MemoryBench does not store them) |
| `pstack.py` | The isolated stack: `up`, `down`, `put`, `night`, `search` |
| `run.sh` | One MemoryBench run on the provider with the gateway's credentials |
| `pipeline.py` | The card's sequence: quota watchdog, projection after the first dialogue, the remaining runs, prompts, metrics, latency, snapshots |
| `analyze.py` | No-LLM metrics: accuracy by type, hit@N / recall@N against LoCoMo `evidence` and LongMemEval `has_answer` turns, search latency, context tokens, night tokens |
| `results-2026-12-12.md` | The first run: LoCoMo conv-26 + conv-41, LongMemEval oracle 30, paseka v0.1.0; findings |
| `latency.py` | Search latency apart from the run (k=5 and k=30, repeated, with host load) |

## Reproduce

```sh
git clone https://github.com/supermemoryai/memorybench && cd memorybench && git checkout 5d50af45
git apply /path/to/paseka-evals/memorybench/harness.patch
mkdir -p src/providers/paseka scripts
cp /path/to/paseka-evals/memorybench/provider/paseka/index.ts src/providers/paseka/
cp /path/to/paseka-evals/memorybench/scripts/dump-prompts.ts scripts/
bun install --frozen-lockfile
# paseka binaries (paseka-garden, paseka-garden-embed, paseka-memory, paseka-engine) of the release
# under test in $PASEKA_EVAL_ROOT/bin; the embedder model dir in PSTACK_EMBED_MODEL
run.sh <run-id> locomo selection.txt          # selection: one question id per line
python3 -I analyze.py <run-id> > metrics.json
```

Caveats of any comparison with published numbers: MemoryBench's published runs judge with GPT-4o;
a Claude judge makes the comparison conditional. LoCoMo's headline excludes `adversarial`.
