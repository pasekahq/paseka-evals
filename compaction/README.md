# Context compaction eval

This eval measures how the paseka engine's context compactor (`crates/engine/src/compress.rs`,
`compress/text.rs`) holds up over 3-5 compactions in a row on long synthetic dialogs. It also
tests the variants of it that the engine could adopt. Everything runs on synthetic data from the
paseka-evals world (`synth/world.json`). No owner data is used.

## One command

```sh
python3 -I compaction/run.py all --out runs/r1
```

The command is resumable: every step skips work that is already on disk. A refused login (401 or 403) or a missing token file stops it with a
non-zero exit; run it again once the login works. It writes
`runs/r1/report.md`. A cheap smoke run takes about 1-2 % of the weekly quota:
`all --variants A,D --dialogs 4 --out runs/quick`.

Models are called through an Anthropic-compatible endpoint on the subscription, never an API key.
By default this is the local qb gateway front `http://127.0.0.1:18790` with the hive token file.
Set `CEVAL_BASE_URL` and `CEVAL_TOKEN_FILE` to use another endpoint. The run refuses to start if
`ANTHROPIC_API_KEY` is set. The quota is read through `qb state` before and after `compact`
and `ask` and recorded in `quota.jsonl`. Every call's usage is appended to `ledger.jsonl`.

## Steps

| Step | What it does | Model calls |
|---|---|---|
| `gen` | Builds 20 dialogs of 290-390k rough tokens each, from templates and a seeded RNG (byte-identical per seed). Each dialog has 4-6 topics, owner turns, thinking, tool output of 1-40k characters (grep, CI and service logs, web pages) and hive events of 10-15k characters. It plants needles with known answers: PR number, path, error text, id, number from a hive event, owner's prohibition, open task. It also writes trap questions and a status line per turn. | none |
| `compact` | Feeds each dialog to each variant. Compaction runs at the first turn end past 101k, 156k, 211k and 266k tokens of the original, so there are up to 4 compactions in a row. The live set is saved after each one. | summarizer (Sonnet) |
| `ask` | Asks 8 questions per compaction, stratified: one status ("ну как там"), one trap, and needles, including at least one from an earlier topic. The answering model gets the live set and `session_search`. The search mirrors the engine's tool and searches what the compaction archived. | answerer (Sonnet) |
| `judge` | Grades by exact match where the needle allows it, and by an LLM judge otherwise (correct / partial / abstain / wrong). An answer whose judge call failed, or whose three replies carry no label, is an `error`: in no figure, counted in the report, asked again by the next `judge`. | judge (Sonnet) |
| `report` | Writes the tables: per variant the questions asked, answered and not answered, fallback summaries and judge errors, tokens after compaction and what they consist of, accuracy by question kind, hidden-needle accuracy and search success, fabrication, degradation by compaction, paired bootstrap differences between variants, model usage and quota. | none |

## Variants (`ceval/engine.py`)

The Python mirror follows paseka main `c9c9b0a` line by line. `compress.rs` is unchanged on main
up to `1411d2a`. `tests/test_compaction.py` checks the mirror against the expectations of the
engine's own `crates/engine/tests/compress.rs`.

| Variant | Change on top of the previous one |
|---|---|
| A | main as it is |
| B | Tool results and hive events in the tail, older than the last 3 tool steps, become a one-line stub with `full output: session_search(around_message_id=N)`. The search can open those live-but-stubbed messages; main refuses a scroll onto a live message. |
| C | B, plus no thinking blocks of turns before the newest owner message |
| D | C, plus a summary without retelling: the deterministic task snapshot; a short LLM narrative per compaction (≤ 250 words, no PREVIOUS SUMMARY in the prompt); every owner message verbatim (1,200 characters each, 12,000 total); `anchors()` (paths, errors, tool actions) with message ids; a line pointing to `session_search` for everything else |
| E | D with `target_ratio` 0.10 instead of 0.20 (tail half as long) |
| P | The summary and the stubs paseka ships since ADR-0179 (main `f03b728`), at this harness's sizes: B plus the engine's structured summary, with its own narrative prompt, headings, caps and lookup line. Pointers also in the stubs of the pre-pass; thinking blocks of the tail kept. Not in the default `--variants` |

P is not the engine at its default settings. The harness compacts at a threshold of 150k tokens, so the tail budget is
30k; the engine's default is 300k (about 295k after the output reserve), a tail of about 59k. The engine's prune
between compactions (`Compressor::prune`, from 120k tokens) is not mirrored. The setting here is the tighter one: use
it to compare models or variants with each other, not as a forecast of the live engine.

To compare models rather than variants, run P alone and name the gateway's routes. The judge stays the same for both:

```sh
python3 -I compaction/run.py all --variants P --summary-model ROUTE --answer-model ROUTE --judge-model claude-small --out runs/x
```

The front answers with the name it was asked for, so check which model a route serves by the `route` event of
`/v1/model/turn` (`gardener-schema/gw.py` returns it as `model`).

## Known limits

- The answering model does not see thinking blocks. Replayed synthetic thinking makes the model
  refuse. So C's accuracy effect is measured only through the summaries.
- The status question scores 40-51 % in every variant. The templated tool output does not
  always match the assistant's narration, so the answerer doubts its own earlier reports. This
  question does not separate the variants. Read the needle and hidden-needle columns.
- Token counts use the engine's rough estimate (ADR-0168). The 49k fixed prompt of the live engine
  (system prompt plus 84 tool descriptions) is not sent; the report adds it as a constant.

## Results of 2026-12-10 (`results/r1-report.md`)

20 dialogs, 4 compactions each, 8 questions per compaction, 634 graded answers per variant
(3,170 total). Model: Sonnet 5.5 for the summary, the answers and the judge.

| Variant | Conversation after compaction | Accuracy, needles + status | Δ vs A, 95% CI | Hidden needles | Fabrication |
|---|---|---|---|---|---|
| A main | 50.3k | 75.0% | | 30% | 1% |
| B tail stubs | 32.9k | 81.9% | +6.9 pp [+4.1, +10.0] | 61% | 2% |
| C B − past thinking | 29.4k | 79.2% | +4.2 pp [+1.9, +6.7] | 55% | 2% |
| D C + summary without retelling | 28.4k | 84.3% | +9.3 pp [+5.8, +13.0] | 74% | 1% |
| E D + target_ratio 0.10 | 21.7k | 79.4% | +4.5 pp [+0.1, +9.1] | 61% | 0% |

On main, a needle whose tool output was stubbed while its message stayed live is never returned by
`session_search` (0 of 45). The engine's search skips live messages of the current session.

The run cost about 16 % of the weekly Max quota: 1 % for compaction, 12 % for the A-D answers,
3 % for E. These are `qb state` readings of a shared login, so they are an upper bound.
