# Gardener stage c: answers out of the schema

**Current state (2026-12-24, paseka main).** The eval runs the real night: `night.py` starts
`paseka-engine night --stage c` over the 418 sessions on a throwaway stack, so packing, splitting,
the retry and the reader are the engine's own. `run.py` + `score.py` remain for a prompt or a reader
the engine does not have yet; their prompt, header and reader are ported to paseka `be81760b`.

```sh
python3 -I gardener-schema/prompt.py --check <paseka checkout>   # exit 1: the prompt copy is stale
export PSTACK_RUN=/run/user/$(id -u)/gs                          # a short path for the sockets
python3 -I gardener-schema/night.py run --bin <dir of the paseka binaries> --work W/rep0 --route small
python3 -I gardener-schema/night.py score W/rep0 W/rep1 W/rep2 --json nights.json
python3 -I gardener-schema/records.py --nights nights.json --out records.jsonl --run-id ID --run-at UTC \
  --run-source S --subject-commit <paseka sha> --producer-commit <paseka-evals sha>
```

A night ended by the gateway (overloaded, unavailable) goes on from its queue; what the model's own
answers lose stays lost. To compare two models, give each a route of the gateway and run them at the
same time: the model is read from the vendor's answers, and a run answered by two models is refused.
On a busy gateway lower `--concurrency` (default 4, the engine's).

The rest of this file is the question of 2026-12-13, on paseka `d8aa01e3`.

## The question of 2026-12-13

Question (ummanu issue `d96e37a0200050bbe270`): stage c of the night gardener (paseka-engine
`night`, route `small` = Sonnet 5.5) reads the model's JSON answer about one session strictly. One
candidate out of the schema (an unknown `ttl_kind`, a `message` outside the transcript) makes the
whole answer `Malformed`; after the second call of the night the session is left with no facts.
How often does that happen, and which change helps: a lower effort, the code changes the issue
proposes, a clearer prompt?

**No owner data here.** The sessions are synthetic: invented people, places, numbers, e-mail
addresses at `.example` domains, written by a model from the briefs in `gen.py`.

## Layout

| Path | What |
|---|---|
| `gen.py` | Writes the synthetic sessions through the qb gateway (route `claude-large`): 2 sessions a call, short notes and dialogues of 2 or 3 messages, ru and en, numbering inside the text and facts that go stale. A second set (`library`, call ids from 500) holds notes exported from a notes app with a front matter of their own metadata |
| `build.py` | Turns the generator's output into the eval set: ids, archive source and session key, message times |
| `data/sessions.jsonl` | The set: 418 sessions (338 of 5 shapes plus 80 `library`; 218 ru, 200 en) |
| `night.py` | The real engine's stage c over the set on a throwaway stack, resumed after a gateway failure, and its scores |
| `records.py` | The `paseka-metric` records of a run of `night.py` or `score.py` |
| `prompt_main.txt` | `QUEUE_SYSTEM` of paseka main `cbc69cdd`, copied verbatim; `prompt_be81760b.txt`, `prompt_7cd8fffc.txt` and `prompt_d8aa01e3.txt` are the earlier ones |
| `prompt.py` | The prompts by name, `fixed` (eval-only: two sentences of `d8aa01e3` made explicit, see below), and `--check` against a paseka checkout |
| `parse.py` | A port of the stage c reader of `crates/engine/src/night/extract.rs` (a bad candidate is dropped alone), with switches that bring back the rules of `d8aa01e3`; `tests/test_gardener_schema.py` holds it to the Rust tests |
| `gw.py` | Stdlib client of the qb gateway (C4G over its unix socket) |
| `run.py` | Stage c's calls rendered in Python (route `small`, `max_tokens` 8192, one unit per call or `--pack`): the first call, and, when the strict reader rejects it, both second calls: the same prompt again (`A2same`, what main did on 2026-12-13) and the prompt with the error (`A2err`, what main does now). Every raw answer is kept |
| `runall.sh` | Several runs in parallel |
| `score.py` | Scores the recorded calls under every variant; one table |
| `engine-experiment.patch` | The issue's code changes on paseka main, as tried (local branch, not for merge: code reaches main through a sprint) |
| `results/` | The tables of the 2026-12-13 run |

## Variants

The names of 2026-12-13; `score.py` documents the ones it computes now, where `main` is what `drop+ttl_none` with
`retry_err` was.

All variants of one run read the same recorded calls, so they differ only in the reader and the
retry, never in the model's luck.

| Variant | Reader | Second call when the first answer is rejected |
|---|---|---|
| `main` | strict (main on 2026-12-13) | same prompt |
| `drop` | a bad candidate is dropped alone | same prompt (only for an unreadable answer) |
| `ttl_none` | an unknown `ttl_kind` reads as none, otherwise strict | same prompt |
| `retry_err` | strict | the prompt with the error text |
| `drop+ttl_none`, `all` | both switches | same prompt / the error text |
| `all+remap` | `all`, and a `message` outside the transcript moved to the first message whose text holds `[n]` (a pasted chat line) | the error text |

Efforts: `default` (no effort sent, as the engine does today; qb turns adaptive thinking on and
the vendor's default effort applies, which measured the same as `high`), `medium`, and an
80-session check with `high`. Prompts: `main`, and `fixed`, where `message` reads "the number in
brackets [n] of the transcript message that states the fact, from 1 to the number of the last
message; numbers inside a message's text are never message numbers" and `ttl_kind` ends "leave
ttl_kind out when none of these fits, never write another value".

## Reproduce

```sh
python3 -I gardener-schema/gen.py gen.jsonl 170 claude-large 4
python3 -I gardener-schema/gen.py gen-library.jsonl 40 claude-large 2 library
python3 -I gardener-schema/build.py gen.jsonl gen-library.jsonl sessions.jsonl
mkdir -p gardener-schema/raw
gardener-schema/runall.sh main:default:0 main:default:1 main:medium:0 main:medium:1
python3 -I gardener-schema/run.py sessions.jsonl gardener-schema/raw/unit-main-0.jsonl --system main --effort default --rep 0
python3 -I gardener-schema/score.py gardener-schema/raw/main-*.jsonl --sessions sessions.jsonl
```

`runall.sh` reads `data/sessions.jsonl` next to it and writes `raw/` there. The model calls need a qb gateway with routes `small` and `claude-large`
(`QB_GATEWAY_SOCKET`, default `/run/user/<uid>/qb-gateway/gateway.sock`).

## Results (2026-12-13)

See `results/README.md`.
