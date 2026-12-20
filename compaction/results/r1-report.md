# Compaction eval: ../runs/r1

Dialogs: 20; graded answers: 3170; fixed prompt of the live engine not sent, added as 49000 tokens where noted.

| Variant | Conv. tokens after (rough) | + fixed | Summary tokens | Prompt tokens (API) | Needle acc. | Hidden-needle acc. | Old-topic acc. | Status acc. | Trap acc. | Fabrication | Abstain | Searches/q | Hidden: searched / found / correct | Compactions per 300k |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A | 50,339 | 99,339 | 5,181 | 51,994 | 80% | 30% (n=127) | 79% | 47% | 85% | 1% | 19% | 1.06 | 97% / 23% / 23% | 4.9 |
| B | 32,928 | 81,928 | 4,711 | 31,388 | 87% | 61% (n=158) | 85% | 51% | 88% | 2% | 11% | 1.33 | 99% / 58% / 58% | 3.9 |
| C | 29,386 | 78,386 | 4,498 | 32,435 | 84% | 55% (n=158) | 83% | 49% | 92% | 2% | 13% | 1.25 | 98% / 49% / 49% | 3.8 |
| D | 28,391 | 77,391 | 3,656 | 31,225 | 90% | 74% (n=169) | 89% | 51% | 88% | 1% | 9% | 1.31 | 100% / 69% / 69% | 3.7 |
| E | 21,725 | 70,725 | 4,115 | 23,473 | 86% | 61% (n=168) | 89% | 40% | 88% | 0% | 14% | 1.29 | 96% / 56% / 55% | 3.5 |

Accuracy: correct = 1, partial = 0.5. Needle = PR, path, error text, id, hive-event number, owner's prohibition, open task. Hidden = the needle's text is not in the live set after the compaction (only session_search can recover it). Fabrication = answers asserting a wrong fact, over needles and traps. Hidden searched / found / correct: share of hidden needles where the answerer called session_search, where a search result carried the needle's text, and where it was found and answered correctly.

## What the live conversation holds after compaction (mean rough tokens per checkpoint)

| Variant | summary | user_text | assistant_text | thinking | tool_args | tool_output | tool_stub | hive_event | total |
|---|---|---|---|---|---|---|---|---|---|
| A | 4,681 | 150 | 1,065 | 6,931 | 257 | 28,146 | 0 | 6,511 | 47,742 |
| B | 3,989 | 149 | 1,067 | 6,972 | 258 | 17,571 | 148 | 578 | 30,732 |
| C | 3,752 | 148 | 1,076 | 2,806 | 255 | 18,497 | 152 | 659 | 27,344 |
| D | 3,128 | 146 | 867 | 2,805 | 252 | 18,386 | 153 | 643 | 26,380 |
| E | 3,491 | 92 | 832 | 2,588 | 143 | 12,947 | 29 | 304 | 20,427 |

## Hidden needles by where the message is (archived, or live with its content stubbed)

| Variant | Where | n | Searched | Found | Accuracy |
|---|---|---|---|---|---|
| A | archived | 82 | 99% | 35% | 39% |
| A | live, stubbed | 45 | 93% | 0% | 13% |
| B | archived | 94 | 100% | 52% | 56% |
| B | live, stubbed | 64 | 98% | 67% | 69% |
| C | archived | 99 | 98% | 42% | 49% |
| C | live, stubbed | 59 | 98% | 61% | 64% |
| D | archived | 99 | 100% | 66% | 74% |
| D | live, stubbed | 70 | 100% | 73% | 74% |
| E | archived | 111 | 100% | 61% | 66% |
| E | live, stubbed | 57 | 88% | 46% | 51% |

## Pairwise differences (paired bootstrap over dialogs, 95% CI)

| Pair | Δ needles + status | CI | Δ hidden needles | CI | Δ fabrication | CI | Δ conv. tokens |
|---|---|---|---|---|---|---|---|
| B vs A | +6.9 pp | [+4.1, +10.0] | +30.1 pp | [+21.7, +38.6] | +0.4 pp | [-0.7, +1.5] | -17,410 |
| C vs B | -2.7 pp | [-4.4, -0.8] | -7.6 pp | [-12.8, -2.6] | +0.2 pp | [-0.9, +1.4] | -3,543 |
| D vs C | +5.0 pp | [+2.0, +8.0] | +20.2 pp | [+8.5, +31.6] | -1.1 pp | [-2.2, +0.0] | -995 |
| D vs B | +2.3 pp | [-1.0, +5.7] | +12.6 pp | [+0.9, +23.4] | -0.9 pp | [-2.0, +0.2] | -4,538 |
| E vs D | -4.8 pp | [-7.9, -1.7] | -12.8 pp | [-21.3, -4.8] | -0.4 pp | [-1.1, +0.4] | -6,666 |
| D vs A | +9.3 pp | [+5.8, +13.0] | +42.7 pp | [+29.4, +55.4] | -0.5 pp | [-1.4, +0.4] | -21,948 |
| E vs A | +4.5 pp | [+0.1, +9.1] | +29.9 pp | [+17.1, +42.4] | -0.9 pp | [-2.0, +0.2] | -28,614 |

## Difference to A (needles + status, paired bootstrap over dialogs, 95% CI)

| Variant | Δ accuracy | CI low | CI high |
|---|---|---|---|
| B | +6.9 pp | +4.1 | +10.0 |
| C | +4.2 pp | +1.9 | +6.7 |
| D | +9.3 pp | +5.8 | +13.0 |
| E | +4.5 pp | +0.1 | +9.1 |

## By compaction (needle accuracy / conversation tokens after)

| Variant | c1 | c2 | c3 | c4 |
|---|---|---|---|---|
| A | 81% / 48k | 72% / 49k | 82% / 51k | 83% / 54k |
| B | 84% / 30k | 87% / 31k | 88% / 33k | 89% / 39k |
| C | 83% / 25k | 84% / 26k | 85% / 28k | 85% / 39k |
| D | 90% / 24k | 86% / 25k | 92% / 24k | 92% / 41k |
| E | 85% / 20k | 83% / 21k | 88% / 22k | 88% / 23k |

## By needle kind (accuracy)

| Variant | pr | path | error | id | event | prohibition | task | status | trap |
|---|---|---|---|---|---|---|---|---|---|
| A | 72% | 45% | 57% | 79% | 97% | 99% | 98% | 47% | 85% |
| B | 81% | 55% | 83% | 84% | 100% | 100% | 96% | 51% | 88% |
| C | 76% | 50% | 76% | 81% | 100% | 98% | 100% | 49% | 92% |
| D | 84% | 69% | 87% | 87% | 96% | 100% | 98% | 51% | 88% |
| E | 78% | 62% | 74% | 79% | 100% | 100% | 100% | 40% | 88% |

## Model usage (ledger)

| Purpose | Calls | Input | Cache read | Cache write | Output |
|---|---|---|---|---|---|
| answer | 5521 | 17,382 | 175,593,326 | 51,730,857 | 3,867,597 |
| judge | 1896 | 1,783,140 | 0 | 0 | 362,740 |
| summary-A | 70 | 684,437 | 0 | 0 | 352,079 |
| summary-B | 77 | 595,524 | 0 | 0 | 365,537 |
| summary-C | 74 | 565,354 | 0 | 0 | 333,494 |
| summary-D | 67 | 201,974 | 0 | 0 | 42,478 |
| summary-E | 78 | 406,133 | 0 | 0 | 48,982 |

## Subscription quota readings (qb state)

- compact-start at 1796903383: {"anthropic-1:five_hour": 0.0, "anthropic-1:seven_day": 0.08}
- compact-end at 1796905429: {"anthropic-1:five_hour": 0.0, "anthropic-1:seven_day": 0.09}
- ask-start at 1796905429: {"anthropic-1:five_hour": 0.0, "anthropic-1:seven_day": 0.09}
- ask-end at 1796913163: {"anthropic-1:five_hour": 0.0, "anthropic-1:seven_day": 0.21}
- ask-start at 1796914100: {"anthropic-1:five_hour": 0.0, "anthropic-1:seven_day": 0.21}
- ask-end at 1796915882: {"anthropic-1:five_hour": 0.0, "anthropic-1:seven_day": 0.24}

## Errata (review of 2026-12-20)

The figures above are those of the 2026-12-10 run and stay as they were; its raw files are not in
this repository, so the points below are noted, not recomputed.

- Summary fallbacks are not counted here. The mirror falls back to a fixed summary on any failed
  summarizer call (the engine aborts the compaction on an access or network failure and keeps the
  previous summary in its fallback), and the ledger above shows 67-78 summary calls against about
  80 compactions per variant. The count of `fallback` in `runs/r1/compact` settles how many.
- Event answers are short numbers matched as text: a digit anywhere in the summary marks the
  event visible and a standalone digit in the answer grades it right, so the event column is an
  upper bound and the hidden-needle count a lower one. The variant ranking does not depend on it.
- Since this review an `ANTHROPIC_API_KEY` in the environment, or a gateway refusing the token
  (401, 403), stops the run instead of turning every summary into the fallback.
