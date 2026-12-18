# Results of 2026-12-18: answers on Opus (paseka v0.1.3-nightly.20261218, 12c61eeb)

Hive card h_6b893885 repeats the run of 2026-12-12 (`results-2026-12-12.md`, card h_a7285232) on the same
slice, LoCoMo conv-26 + conv-41 (392 questions) and LongMemEval oracle 30 (32 stacks). One change was
intended: the answering model (S4) is Claude Opus 5.5, as on the production route `main`. The night (S2,
route `small`) and the judge (S5) are Claude Sonnet 5.5, as on 12.12. The night code changed after
v0.1.0, so every night was rerun on fresh stacks. A control run, `memorybench-2026-12-18-sonnetctl`,
reran S4 and S5 on Sonnet 5.5 from the same S3. It separates the garden's effect from the model's.

Records (paseka ADR-0180 section 6), built with `snapshots.py build`, `figures.py` and
`analyze.py --records` from the run's kept artifacts, with no model call:

| Run | Class | Records | Attribution |
|---|---|---|---|
| `memorybench-2026-12-18-opus` | `model-chain` | `results/metrics/memorybench-2026-12-18-opus.jsonl` (491) | `results/attribution/memorybench-2026-12-18-opus.jsonl` |
| `memorybench-2026-12-18-sonnetctl` | `model-stage` (S4 + S5) | `results/metrics/memorybench-2026-12-18-sonnetctl.jsonl` (31: accuracy, false premise, answer tokens) | |

Run metas: `runs/memorybench-2026-12-18-{opus,sonnetctl}.json`. The stage snapshots S0–S5 (named in
the records' `snapshot`) are built and kept on the run host. They are not published as a pre-release
yet, so this change adds no pin.

## Answer accuracy, judge Sonnet 5.5

| LoCoMo conv-26 + conv-41 | 12.12: v0.1.0 garden, Sonnet | 18.12: new garden, Sonnet (control) | 18.12: new garden, **Opus** |
|---|---|---|---|
| single-hop | 128/156 (82.1%) | 128/156 (82.1%) | 132/156 (84.6%) |
| multi-hop | 53/63 (84.1%) | 54/63 (85.7%) | 52/63 (82.5%) |
| temporal | 49/64 (76.6%) | 56/64 (87.5%) | 57/64 (89.1%) |
| open-domain | 19/21 (90.5%) | 19/21 (90.5%) | 20/21 (95.2%) |
| without adversarial | 249/304 (81.9%) | 257/304 (84.5%) | 261/304 (85.9%) |
| adversarial (false premise) | 54/88 (61.4%) | 49/88 (55.7%) | 66/88 (75.0%) |
| all | 303/392 (77.3%) | 306/392 (78.1%) | 327/392 (83.4%) |
| **LongMemEval oracle 30** | 28/30 (93.3%) | 26/30 (86.7%) | 28/30 (93.3%) |

On the same questions, Sonnet to Opus on the new garden: adversarial +22 / −5 (exact McNemar
p = 0.002), all LoCoMo +33 / −12 (p = 0.002). The 12.12 garden to the new garden, both on Sonnet:
temporal +8 / −1 (p = 0.04).

## Garden and search (no model)

| | 12.12 | 18.12 |
|---|---|---|
| `gardener.fact_date_wrong_share`, LoCoMo / LME | 0.664 / 0.830 | **0.013 / 0.040** |
| `gardener.evidence_coverage`, LoCoMo / LME | 0.710 / 0.933 | 0.672 / 0.933 |
| `gardener.accepted_facts`, LoCoMo / LME | 329 / 373 | 323 / 364 |
| `gardener.stalled_sessions` | 0 | 0 |
| `retrieval.hit@5`, LoCoMo (all 390 with evidence) | 0.574 | 0.590 |
| night tokens in / out, all 32 stacks | 659 k / 89 k | 730 k / 107 k |
| `e2e_errors` LoCoMo (Opus): gardener_lost / not_found / model_ignored | | 23 / 6 / 36 of 65 |

The dates fix (paseka 65edcf62, afc00778) removes the night's date from history facts: the share of
current facts whose `valid_from` is after every source they cite falls from two thirds to about 1%.
That is the temporal gain of the control. The false-premise gain comes from the answering model, not
from a fix: no commit of paseka changed it.
