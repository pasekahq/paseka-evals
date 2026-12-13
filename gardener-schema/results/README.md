# Results of 2026-12-13

418 synthetic sessions (`data/sessions.jsonl`), each run twice per configuration (836 session
runs), route `small` = `claude-sonnet-5-5` through the qb gateway on a subscription login, the
stage c prompt and reader of paseka main `d8aa01e3`. One night is modelled: the first call and at
most one second call (main tries a left session again on the next nights, up to 3, which is not
replayed here). Full tables: `tables.md`; machine-readable: `results.json`.

## The failure reproduces

With the engine as it is (`main/default/main`) 14 of 836 session runs (1.7%, 95% CI 1.0–2.8%)
end the night with no facts and no summary: one candidate out of the schema rejects the whole
answer, and the second call with the same prompt fails again. 4 of the 10 distinct sessions failed
in both reps; one (a pasted chat excerpt with its own `[31]`…`[41]` line numbers) failed on all 6
calls of both reps, as in the issue's first case.

What breaks the schema in the first answers (default effort, 2 reps, 19,299 candidates):

| Cause | Candidates | Example |
|---|---|---|
| `message` outside the transcript | 106 | `message=33 of 2`: the number of a pasted chat line or a list item, not of a transcript message; concentrated in the `pasted` shape (7 of the 14 lost runs) |
| `kind` unknown | 25 | `kind=world`: the `about` value written into `kind` |
| date rejected | 8 | `valid_from=1954-08-14`: a real birth date before 1970; the reader rejects any date before 1970-01-01 (`.filter(\|&at\| at >= 0)` in `candidate()`), and `valid_to=06-30` without a year |
| `ttl_kind` unknown | 2 | `ttl_kind=rules`, from a note whose front matter has its own metadata; the second call took it |

## Variants (default effort unless named)

| Variant | Sessions without facts | Lost valid candidates | Dropped out-of-schema | Delivered | Tokens in / out | USD at night prices |
|---|---|---|---|---|---|---|
| main (today) | 14 / 836 (1.7%) | 1.05% | — | 18,990 | 2.92 M / 3.34 M | 19.59 |
| ttl_none | 14 (1.7%) | 1.05% | — | 18,996 | 2.91 M / 3.33 M | 19.55 |
| retry_err | 10 (1.2%) | 0.65% | — | 19,095 | 2.92 M / 3.34 M | 19.63 |
| drop | **0** (0–0.5%) | 0 | 0.73% | 19,158 | 2.81 M / 3.22 M | 18.90 |
| all (drop + ttl_none + retry_err) | **0** | 0 | 0.72% | 19,160 | 2.81 M / 3.22 M | 18.90 |
| all + remap | **0** | 0 | 0.18% | 19,265 | 2.81 M / 3.22 M | 18.90 |
| effort medium, main | 22 (2.6%) | 1.62% | — | 13,274 | 2.98 M / 1.69 M | 11.43 |
| effort medium, all | 0 | 0 | 1.75% | 13,397 | 2.81 M / 1.60 M | 10.81 |
| prompt `fixed`, main | 4 (0.5%) | 0.43% | — | 18,393 | 2.91 M / 3.12 M | 18.53 |
| prompt `fixed`, all | 0 | 0 | 0.18% | 18,471 | 2.86 M / 3.06 M | 18.16 |

Fisher's exact test: main vs drop, sessions without facts p = 0.0001; main vs retry_err p = 0.54;
default vs medium p = 0.24 for lost sessions, but medium writes 2.4 times as many out-of-schema
candidates (1.75% vs 0.73%, p = 4e-17); prompt `main` vs `fixed`: lost sessions p = 0.03,
out-of-schema candidates 0.73% vs 0.19% (p = 2e-15).

## Effort

The engine sends no effort (`night::extract::Gateway::call`, `effort: None`), the qb route `small`
is a ladder step without an effort, and qb turns adaptive thinking on for Anthropic. So today the
vendor's default applies, and it measured the same as an explicit `high` (80 sessions: 3.9 k output
tokens per session both ways, a thinking block in every answer). `medium` makes Sonnet answer
without thinking (2 of 836 answers had a thinking block), halves the output tokens (cost per 100
sessions 1.37 vs 2.34 USD at the night's prices), writes 29% fewer candidates and more of them out
of the schema. It does not fix the failure and is not a quality-neutral saving.

## What fixes it

1. Drop a bad candidate alone (the issue's item 2): the only change that alone brings lost
   sessions to zero; it costs nothing and saves the second call.
2. A rejected optional field should not drop the fact: an unknown `ttl_kind` as none (item 1) and,
   by the same rule, an unparsable or pre-1970 `valid_from`/`valid_to` as absent; the pre-1970
   rejection is a separate bug (birthdays of older relatives).
3. Make the prompt say what `message` is and that `ttl_kind` is left out when nothing fits
   (`prompt.py`, `fixed`): out-of-schema candidates fall 4 times, bad message numbers from 106 to 11.
4. Optional: move an out-of-range `message` to the first message that quotes the line `[n]`
   (`all+remap`): it keeps three quarters of the candidates `drop` loses, with the right evidence.
5. A retry with the error text alone helps little (14 → 10, not significant).
