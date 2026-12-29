# Garden retrieval for long messages, and the catch-up path

Question: a turn of the paseka engine looks up the garden before the model answers, with a
750 ms deadline. Short questions do well (answer recall@3 about 0.6 on the owner's 56 gold
questions). Long messages (several paragraphs, a quote, small talk) are worse: the whole text as
one query drifts. This harness measures cheap ways to turn a long message into queries, their
latency on 1, 2 and 3 cores, and a slow LLM path that catches up after the fast answer.

**No owner data is stored here.** The owner's set (his messages and fact ids of his garden) stays
on his machine and on the eval server, never in git. Here: the code, the set schema
(`SCHEMA.md`), a small synthetic ru+en example (`example/`) and aggregated numbers
(`results/`).

## Layout

| Path | What |
|---|---|
| `run.py` | CLI: `fast`, `slow`, `judge`, `judge-set`, `pool`, `label`, `metrics` |
| `synthetic_set.py` | Builds a synthetic set from `../synth` for the slow path and the judge, no model call: see Synthetic set |
| `lmeval/textrules.py` | Rule chunks: blocks → sentences, content-word floor, first chunk kept, score, top 3, filler words removed |
| `lmeval/fusion.py` | RRF of sub-query lists, then MMR over content stems |
| `lmeval/variants.py` | The six fast variants and the three sending modes |
| `lmeval/garden.py` | Daemon client (Unix socket) and an in-process BM25 fake for tests |
| `lmeval/slow.py`, `lmeval/llm.py` | Slow path, correction judge, labeller; LLM through `claude -p` on a subscription login |
| `lmeval/metrics.py` | The metrics and the Markdown table |
| `bench.sh` | Server run: per core count, a pool of daemons pinned with `taskset`, all variants and modes |
| `garden-batch-experiment.patch` | Eval-only garden routes `search_x` (hits + best dense cosine + timings) and `search_batch` (one embedder call for all sub-queries); not for main |
| `SCHEMA.md` | Set schema and how the owner's set was labelled |
| `example/` | Synthetic set (8 messages, ru+en) and its facts for the fake |
| `results/` | Aggregated numbers of the runs (`results/README.md`: findings of 2026-12-07) |

## Variants (no LLM)

| Variant | Queries |
|---|---|
| `v1_full` | The message as the engine passes it today, quote wrapper included: one query |
| `v2_noquote` | The message without the quote: one query |
| `v3_rules` | Rule chunks (`textrules`), up to 3, merged by RRF + MMR |
| `v4_nearest` | All candidate chunks (up to 12) searched in one batch; the 3 with the best dense cosine to the garden kept, RRF + MMR |
| `v5_combo` | First chunk, then the best others by half rule score, half closeness; RRF + MMR |
| `v6_full_rules` | The whole text (without quote) plus the rule chunks in one batch; RRF with the whole-text list counted twice, then MMR |

The "garden is empty on this topic" threshold τ drops a message's results when the best dense
cosine of its used queries is below τ (`top_cosine` of the patched daemon).

Sending modes: `seq` one daemon, sub-queries one after another; `par` sub-queries spread over a
pool of daemons on the same store (a stand-in for a worker pool inside the daemon; the stock
daemon serves one connection at a time); `batch` one `search_batch` request.

## Slow path (catch-up)

1. The LLM splits the message into 2-5 search queries.
2. One `search_batch`, top 10 each, RRF, at most 30 candidates.
3. The LLM keeps at most 5 facts the answer needs.
4. The judge sees the message, the reply actually sent, the facts the fast path had and the facts
   found only now, and says whether a correction is due.

Models: Sonnet 5.5 and Opus 5.5 through `claude -p` with `CLAUDE_CODE_OAUTH_TOKEN`
(`claude setup-token`, a Max subscription), never an API key. `llm.py` refuses to run with
`ANTHROPIC_API_KEY` set.

## Synthetic set

The owner's labelled set never leaves the owner's host, and `example/` has only 8 messages. `synthetic_set.py`
builds a larger set from the fictional life of `synth/`: 57 messages of up to three answerable questions, 18 messages
whose question the store cannot answer, and 3,144 facts (3,000 of them filler). Search is the in-process BM25 fake,
so its figures compare models with each other and not with the garden daemon.

It also writes 171 judge cases whose reply, later facts and verdict are fixed by construction (`judge.jsonl`), so
that every model judges the same input:

```sh
python3 -I synthetic_set.py --out /tmp/syn
python3 -I run.py slow --set /tmp/syn/set.jsonl --fake /tmp/syn/facts.jsonl --model claude-small --out /tmp/syn/slow.jsonl
python3 -I run.py judge-set --set /tmp/syn/set.jsonl --cases /tmp/syn/judge.jsonl --model claude-small --out /tmp/syn/judged.jsonl
python3 -I run.py metrics --set /tmp/syn/set.jsonl --slow /tmp/syn/slow.jsonl --judge /tmp/syn/judged.jsonl
```

## Metrics

See `lmeval/metrics.py`: `hit@3` (the short-question metric: a needed fact in the top 3),
`crit@5`, `need@5`, `junk` on empty topics, `silenced` (garden messages the threshold emptied),
latency p50/p95 and the share within 750 ms; for the slow path the share of critical facts it
kept, the gain (messages where it kept a critical fact the fast top 5 missed), junk on empty
topics, tokens and seconds per message; for the judge, corrections, false corrections (no new
critical fact) and caught warranted ones. A judge call that failed or gave no verdict is counted as `failed` and left
out of `n` and every judge figure.

## Run

```sh
# smoke run on the synthetic example, no daemon
python3 -I run.py fast --set example/set.jsonl --fake example/facts.jsonl --out /tmp/f.jsonl
python3 -I run.py metrics --set example/set.jsonl --fast /tmp/f.jsonl --tau 0.5

# a server with paseka-garden + paseka-garden-embed built from main with the patch, the store and
# the e5-small model as in its paseka.toml
bench.sh SET.jsonl out 1 2 3
export CLAUDE_CODE_OAUTH_TOKEN=...   # claude setup-token
python3 -I run.py slow --set SET.jsonl --model sonnet --out out/slow-sonnet.jsonl
python3 -I run.py judge --set SET.jsonl --fast out/fast-c3.jsonl --slow out/slow-sonnet.jsonl --model opus --out out/judge.jsonl
python3 -I run.py metrics --set SET.jsonl --fast out/fast-c*.jsonl --slow out/slow-*.jsonl --judge out/judge*.jsonl --tau 0.84,0.86
```
