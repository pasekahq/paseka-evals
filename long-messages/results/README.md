# Results of 2026-12-07 (owner's set, aggregates only)

**Set.** 150 long messages of the owner with garden facts (129 ru, 21 en; 19 reply to a quote;
on average 7.7 needed and 1.8 critical facts per message). 14 empty-topic messages: 7 real and 7
synthetic. Only 7 of 295 labelled real long messages had nothing in the garden, and 17 of 24
synthetic off-topic messages were also found to need garden facts. That is fewer empty messages
than the planned 20-30, so the `junk` numbers rest on 14 messages.
Labeller: Opus 5.5 on pooled candidates (`SCHEMA.md`).

**Store.** A frozen snapshot of the live garden (26 378 facts, e5-small native) on a 3 vCPU / 8 GB
Skylake server. Daemon built from paseka main 251895c8 plus `garden-batch-experiment.patch`.
Same search config as production (RRF k 5, dense weight 2, history weight 0.1).

**Reference.** On the same snapshot, the 56 short gold questions give answer recall@3 **0.571**
(MRR 0.443, p50 135 ms, p95 220 ms on the quiet server). That is the metric behind the earlier
0.61, which was measured on the garden of 26.11. Our `hit@3` is the same metric with fact ids
instead of source files, which is stricter.

## Fast variants: quality (150 garden + 14 empty)

See `quality.md` (τ: the empty-topic threshold on the best dense cosine).

| variant | hit@3 | crit@5 | need@5 | junk on empty topics |
|---|---|---|---|---|
| v1_full (today) | 0.40 | 0.11 | 0.11 | 1.00 |
| v2_noquote | 0.39 | 0.12 | 0.10 | 1.00 |
| v3_rules | 0.29 | 0.07 | 0.06 | 1.00 |
| v4_nearest | 0.29 | 0.07 | 0.07 | 1.00 |
| v5_combo | 0.28 | 0.07 | 0.07 | 1.00 |
| v6_full_rules | 0.41 | 0.11 | 0.10 | 1.00 |

- Rule chunks lose to the whole text by about 10 points. Each chunk alone retrieves worse than
  the whole message. An oracle over the top 3 of every chunk would reach 0.50.
- Adding the chunks to the whole text (v6) gains 1 point: noise.
- The threshold separates poorly. e5-small cosines of long messages sit in 0.84-0.90.
  - τ 0.87 cuts junk from 1.00 to 0.36, but silences 24 % of the garden messages.
  - τ 0.86 cuts junk to 0.50 and silences 3-5 %.

## Fast variants: latency (80 messages, pool of 3 daemons, everything pinned with taskset)

Full table in `latency.md`. p50 / p95 ms, share within 750 ms:

| variant | 1 core seq | 1 core par | 1 core batch | 3 cores seq | 3 cores par | 3 cores batch |
|---|---|---|---|---|---|---|
| v1_full | 308 / 602, 0.99 | | | 263 / 514, 0.99 | | |
| v3_rules (2.8 queries) | 208 / 371, 1.00 | 226 / 367, 1.00 | 212 / 358, 1.00 | 186 / 338, 1.00 | 104 / 177, 1.00 | 199 / 367, 1.00 |
| v4_nearest (4.9 queries) | 271 / 712, 0.95 | 279 / 800, 0.94 | 276 / 778, 0.93 | 256 / 758, 0.94 | 145 / 343, 1.00 | 262 / 745, 0.95 |
| v6_full_rules (3.8 queries) | 426 / 814, 0.86 | 499 / 1075, 0.82 | 439 / 852, 0.89 | 428 / 795, 0.90 | 313 / 647, 0.96 | 426 / 845, 0.88 |

- One batch is no faster than sequential calls. The native encoder runs the batch one query at a
  time: 3 queries take 64 ms against 66 ms.
- A worker pool pays off from 2 cores on: it halves the time on 3 cores, and gives nothing on 1.
- A short chunk is cheaper to embed than the whole message, so 3 chunks in parallel cost less
  than one whole-text query.

## Slow path (catch-up), 164 messages

| model | critical facts kept | critical in its candidates | gain over v2 (τ 0.86) | kept something on empty topics | tokens in / out per message | seconds p50 / p95 |
|---|---|---|---|---|---|---|
| Sonnet 5.5 | 0.66 | 0.73 | 0.79 | 0.43 | 3 377 / 205 | 5.9 / 7.9 |
| Opus 5.5 | 0.62 | 0.65 | 0.74 | 0.43 | 3 408 / 188 | 6.0 / 7.7 |

Gain: the share of garden messages where the slow path kept a critical fact that the fast top 5
missed.

Caveat: the labeller (Opus) and the slow path's selector are both LLMs. The gold comes from a
pool that includes the slow path's candidates. Facts any fast variant returned are labelled too,
so the comparison at top 5 is fair in coverage, not in taste.

## Correction judge (the reply actually sent + facts found later)

| judge = slow model | messages | judge calls | corrections | false (no new critical fact) | warranted | caught |
|---|---|---|---|---|---|---|
| Sonnet 5.5 | 164 | 156 | 35 | 7 (4.3 %) | 119 | 28 |
| Opus 5.5 | 164 | 156 | 49 | 9 (5.5 %) | 111 | 40 |

The judge is conservative. "Warranted" counts every message where the slow path found a new
critical fact, whether or not the sent reply already covered it, so "caught" understates. These figures were made when
a failed judge call still counted as "no correction", so the shares may be too low; how many calls failed was not kept.
