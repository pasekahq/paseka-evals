# Results (aggregated, 2026-12-09)

Garden snapshot frozen 2026-12-09 (27.7k facts, 20.4k current; 57% of current facts come from the
history archive). Bench: BitLaunch nibble-8192 (4 vCPU Xeon Gold 6150, 8 GB, the prod tariff); the
daemon and the scorers pinned to 3 cores (`taskset -c 0-2`). **Latencies are ONNX Runtime / bench
numbers, not our engine**: the prod trace shows the engine about 2x slower than this bench on the
same kind of messages. Judge by p95.

Sets (owner data, kept off git; only sizes here): `full` = 205 long own messages (>= 250 chars;
188 ru, 17 en) + 50 messages naming a person + 30 synthetic empty-topic candidates
(`../fixtures/empty_synthetic.jsonl`) = 258 garden + 27 empty after labelling. Labels by Sonnet,
40 re-checked by Opus. Time-honest: facts observed at or after a message are dropped from the
pools and from every ranking.

Metrics (`lmeval.metrics`): hit@3 any needed fact in the top 3; crit@5 mean share of critical facts
in the top 5; need@5 the same for needed; junk share of empty messages with anything in the top 5;
silenced share of garden messages a threshold empties. W/L/p: paired sign test of hit@3 vs main.

## Step 0: labels and the pool ceiling

| check | value |
|---|---|
| labels on facts observed after the message (40 re-checked, before the time filter) | 37/197 needed, 21/68 critical |
| main hit@3, old protocol vs time-honest (40) | 0.30 vs 0.34 |
| Opus vs Sonnet (40): kind agreement / needed Jaccard / critical Jaccard / any-critical overlap | 0.925 / 0.55 / 0.48 / 0.79 |
| main hit@3, crit@5 with Opus labels vs Sonnet labels (40) | 0.38 / 0.13 vs 0.34 / 0.14 |

Ceiling: share of garden messages with a critical fact in main's top d (`full.variants.json` `ceiling`):

| d | 3 | 5 | 10 | 20 | 30 | 50 | dense top 50 |
|---|---|---|---|---|---|---|---|
| any critical | 0.14 | 0.21 | 0.36 | 0.55 | 0.71 | 0.91 | 0.74 |
| share of critical | 0.08 | 0.13 | 0.23 | 0.37 | 0.54 | 0.77 | - |

The top-50 figure is an upper bound by construction (the label pool is mostly that top 50).

## Step 1: components alone

Full set (`full.variants.json`):

| variant | hit@3 | crit@5 | need@5 | W/L/p vs main |
|---|---|---|---|---|
| main (daemon today: RRF k=5, dense 2 / FTS 1, history weight 0.1) | 0.26 | 0.13 | 0.10 | - |
| dense only | 0.42 | 0.21 | 0.18 | 66/24, <0.001 |
| FTS only | 0.34 | 0.15 | 0.14 | 51/30, 0.026 |
| offline fusion as the daemon but history weight 0.1 (sanity) | 0.28 | 0.15 | 0.12 | 8/1 |
| history weight 0.5 | 0.34 | 0.22 | 0.17 | 24/2, <0.001 |
| **history weight 1** (k=5) | 0.43 | 0.22 | 0.19 | 66/20, <0.001 |
| **history weight 1, RRF k=60** | **0.50** | **0.25** | 0.22 | 75/12, <0.001 |
| + person cards (RRF with main) | 0.28 | 0.14 | 0.11 | 16/9, 0.23 |
| mini@10 over main | 0.34 | 0.15 | 0.13 | 45/22, 0.007 |
| mini@30 over main | 0.36 | 0.18 | 0.17 | 57/30, 0.005 |
| mini@50 over main | 0.41 | 0.17 | 0.18 | 68/29, <0.001 |
| mini@10 over history weight 1 (k=5) | 0.47 | 0.25 | 0.22 | 76/21 |
| mini@10 over history weight 1, k=60 | 0.48 | 0.25 | 0.21 | 78/21 |

mini = `cross-encoder/mmarco-mMiniLMv2-L12-H384-v1`, dynamic int8, ORT 3 threads.

### bge-reranker-v2-m3 as the quality ceiling (outside the budget)

fp32 ONNX (the int8 quantisation ran out of 8 GB), ORT 3 threads, over main's top 20, on a
100-message subset (73 garden + 27 empty, `bge100.variants.json`); same subset for the rows below:

| variant | hit@3 | crit@5 | need@5 | reranker p50 / p95 ms | W/L/p vs main |
|---|---|---|---|---|---|
| main | 0.27 | 0.13 | 0.09 | - | - |
| history weight 1, k=60 (no reranker) | 0.51 | 0.29 | 0.23 | - | 22/5, 0.002 |
| mini@10 over main | 0.32 | 0.13 | 0.11 | 364 / 1975 (full set) | 10/7, 0.63 |
| bge@10 over main | 0.40 | 0.21 | 0.17 | 4031 / 10888 | 12/3, 0.035 |
| bge@20 over main | 0.47 | 0.23 | 0.20 | 8542 / 24167 | 19/5, 0.007 |
| mini@10 over history weight 1, k=60 | 0.49 | 0.29 | 0.21 | | 21/5 |

As an empty-topic gate bge is the best signal seen (best logit in the top 20: silenced 0.10,
junk 0.37; cosine on the same subset: silenced 0.06, junk 0.63), at 10-25 s per message.

### Person cards (#650) and the forgotten person (#648)

- Alias dictionary: 934 alias keys from the snapshot's person entities (`entity_aliases` is empty in
  the garden). Index build 405 ms; match + card per message p50 3 ms, p95 13 ms, max 89 ms
  (`alias_latency.json`).
- People subset (47 garden): main 0.23 / 0.15 -> cards 0.26 / 0.20 (6/5 on hit@3); with history
  weight 1, k=60: 0.40 / 0.20 -> +cards 0.38 / 0.26. Cards add critical facts about the person, not
  the hit@3 fact. 31 of 98 matched groups are namesakes or one person split over several entities.
- Long set: 37/192 messages match a person; the card holds a critical fact in 8.
- Forgotten person (synthetic names absent from the snapshot, clean store copy, `forgotten.json`,
  6 queries): expected record in the top 3 for main 0/6, dense side over the seedbed records 4/6,
  alias card first 6/6 (5/6 before a fix: the analyser parses an oblique diminutive as a common
  noun, so a listed diminutive's lemma now counts on capitalised words); no wrong-person top 1;
  3/6 flagged ambiguous (given name or diminutive only, two namesakes). Alias step 0.3-1.1 ms.

### Empty-topic threshold

Daemon top cosine (`gates.cos`) vs the best cross-encoder logit in the top 10 (`gates.ce:*`), 27
empty messages:

| gate | silenced | junk | hit@3 | crit@5 |
|---|---|---|---|---|
| none | 0 | 1.00 | | |
| cosine 0.88 | 0.65 | 0.15 | 0.10 | 0.04 |
| cosine 0.86 | 0.10 | 0.63 | 0.25 | 0.12 |
| cosine 0.85 | 0.05 | 0.81 | 0.25 | 0.12 |
| mini@10 logit, silenced <= 0.10 | 0.08 | 0.89 | 0.33 | 0.14 |
| mini@10 over hw1, silenced <= 0.10 | 0.09 | 0.85 | 0.43 | 0.23 |

(hit@3 and crit@5 of the cosine rows are over main.) The labeller found garden facts for 19 of
the 30 synthetic "empty" messages; empty topics are rare in this garden and 27 is a small sample.

### Seedbed, journal, English, tools

- Seedbed on a par with the garden: 0 critical facts were in the seedbed at message time (long:
  0/359, people: 0/81); "not yet written anywhere" (observed before the message, recorded after):
  5.3% and 12.3% (`seedbed.json`).
- Day journal v0 (proxy): critical facts observed < 24 h before the message and not yet in the
  garden: long 18/359 (16/192 messages), people 2/81 (8/47 messages have a not-yet-written one).
- English queries against Russian facts (40 messages machine-translated, same labels,
  `en40.variants.json`): main 0.10 / 0.05, dense 0.20 / 0.10, cards 0.20 / 0.09. The same 40 in
  Russian (`ru40-originals.variants.json`): main 0.25 / 0.11, dense 0.55 / 0.25, history weight 1
  k=60 0.53 / 0.34.
- Tool retrieval (#670, 952 turns that called a non-core tool, 84-tool catalogue, 106.5k chars,
  core 11.3k; `tools.json`): retrieval any@5 hybrid 0.11, dense 0.10, FTS 0.06 (all@5 0.05);
  a fixed core of the 5 most used non-core tools covers any 0.75 / all 0.55, of 10: 0.86 / 0.75;
  core 5 + hybrid hints 0.60. Retrieval finds only domain-specific tools; generic ones ~0.

### Latency (`latency.json`)

Daemon search on 3 cores, 285 messages: p50 260 ms, p95 849 ms, 94% <= 750 ms. Stages (p50 /
p95): FTS 152 / 364, embed 96 / 478, dense scan 11 / 12, fusion 2 / 2 - FTS and embed run one
after the other (`crates/garden/src/search.rs` `candidates`). By length: < 300 chars p50 175 /
p95 309; 300-999 349 / 597; >= 1000 868 / 1126.

e5 query embed (helper, one core shared with an idle daemon) by query cap: 200 chars 115 / 155,
400 196 / 288, 800 198 / 538, full (<= 4000) 198 / 925. Quality with the dense query capped (history
weight 1): 400 chars 0.43 / 0.21, 800 0.44 / 0.22, full 0.43 / 0.22.

Reranker alone (ORT, 3 threads): mini@10 p50 364 / p95 1975 ms; mini@30 1128 / 5665; mini@10 with
the query cut to 128 tokens 355 / 579 (quality 0.33 / 0.16 over main, same as full query).

## Step 2: the ladder (`ladder.json`)

Latency columns: measured = daemon wall + alias p95 (cards) + mini@10 with the 128-token query
(reranker); cap = the dense query cut to 800 chars (estimate); par+cap = and FTS || embed
(estimate, they would share the 3 cores).

| rung | hit@3 | crit@5 | need@5 | junk | silenced | p50 | p95 | <=750 | cap p95 | par+cap p95 | par+cap <=750 | W/L/p |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| main (today) | 0.26 | 0.13 | 0.10 | 1.00 | 0 | 260 | 849 | 0.94 | 620 | 373 | 1.00 | - |
| + cards | 0.28 | 0.14 | 0.11 | 1.00 | 0 | 273 | 862 | 0.94 | 633 | 386 | 1.00 | 16/9, 0.23 |
| history weight 1 (k=5) | 0.43 | 0.22 | 0.19 | 1.00 | 0 | 260 | 849 | 0.94 | 620 | 373 | 1.00 | 66/20 |
| history weight 1, k=60 | 0.50 | 0.25 | 0.22 | 1.00 | 0 | 260 | 849 | 0.94 | 620 | 373 | 1.00 | 75/12 |
| k=60 + cards | 0.47 | 0.25 | 0.21 | 1.00 | 0 | 273 | 862 | 0.94 | 633 | 386 | 1.00 | 74/18 |
| k=60 + mini@10 | 0.48 | 0.25 | 0.21 | 1.00 | 0 | 610 | 1323 | 0.62 | 1177 | 929 | 0.79 | 78/21 |
| k=60 + cosine 0.86 | 0.47 | 0.23 | 0.19 | 0.63 | 0.10 | 260 | 849 | 0.94 | 620 | 373 | 1.00 | 75/12 |

People subset (47 + 3): main 0.23 / 0.15; + cards 0.26 / 0.20; hw1 k=60 0.40 / 0.20; k=60 + cards
0.38 / 0.26; hw1 k=5 + mini@10 0.43 / 0.24 (p95 519 ms on these short messages).

## Errata (review of 2026-12-20)

The figures above are those of the 2026-12-09 run and stay as they were; the per-message data
behind them is on the owner's host, so the two defects below are noted, not recomputed.

- W/L/p of a rung with a threshold (`ladder.py`, the "k=60 + cosine 0.86" row and its people
  subset) is counted without the threshold: `per_msg_hit` is called without the gate, so a
  silenced message keeps its hit. Its 75/12 is the unthresholded k=60 rung's, not its own.
- `full.variants.json` `rr:mini128@50`: no reranker timing was recorded for depth 50 and
  `score.py` takes a missing timing as 0 ms; scores existed to depth 30 only, which the coverage
  check (half of the top) let through. Its latency equals main's and its quality equals @30; the
  row is not a measurement of depth 50. No table above quotes it.
- "cosine 0.85" in the gate table is the sweep point 0.851 of `gates.cos`.
- The Step 0 label checks, the person-name count, the day-journal proxy and the fixed-core tool
  coverage come from one-off checks of the run; no JSON file here holds them.
