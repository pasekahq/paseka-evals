# Gardener stage c: answers out of the schema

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
| `prompt_main.txt` | `HISTORY_SYSTEM` of paseka main `d8aa01e3`, copied verbatim |
| `prompt.py` | `main` (the prompt as is) and `fixed` (eval-only: two sentences made explicit, see below) |
| `parse.py` | A port of the stage c reader of `crates/engine/src/night/extract.rs` (strict, as main), with the switches `drop_bad` and `ttl_none`; `tests/test_gardener_schema.py` holds it to the Rust tests |
| `gw.py` | Stdlib client of the qb gateway (C4G over its unix socket) |
| `run.py` | Stage c as the engine sends it (route `small`, `max_tokens` 8192, the transcript as `render.rs` writes it): the first call, and, when the strict reader rejects it, both second calls: the same prompt again (`A2same`, what main does) and the prompt with the error (`A2err`). Every raw answer is kept |
| `runall.sh` | Several runs in parallel |
| `score.py` | Scores the recorded calls under every variant; one table |
| `engine-experiment.patch` | The issue's code changes on paseka main, as tried (local branch, not for merge: code reaches main through a sprint) |
| `results/` | The tables of the 2026-12-13 run |

## Variants

All variants of one run read the same recorded calls, so they differ only in the reader and the
retry, never in the model's luck.

| Variant | Reader | Second call when the first answer is rejected |
|---|---|---|
| `main` | strict (main today) | same prompt |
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
gardener-schema/runall.sh main:default:0 main:default:1 main:medium:0 main:medium:1
python3 -I gardener-schema/run.py sessions.jsonl raw/fixed-default-0.jsonl --system fixed --effort default --rep 0
python3 -I gardener-schema/score.py raw/main-*.jsonl --sessions sessions.jsonl
```

`runall.sh` reads `data/sessions.jsonl` next to it and writes `raw/` there. The model calls need a qb gateway with routes `small` and `claude-large`
(`QB_GATEWAY_SOCKET`, default `/run/user/<uid>/qb-gateway/gateway.sock`).

## Results (2026-12-13)

See `results/README.md`.
