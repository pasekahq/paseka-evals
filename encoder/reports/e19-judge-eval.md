# E19 — Reconcile judge eval on three Claude models (judge-v1)

Aggregate numbers only. Labels: **[measured]** from the runs, **[derived]** my arithmetic on the
measured records, **[inferred]** an estimate. Raw outputs: `../judge-eval/{haiku,sonnet,opus}.json`
(+ `sonnet-run1-failed4.json`, the first Sonnet attempt), stdout/stderr and `times.txt` beside them.
Harness: `ci/judge_eval.py --claude` in `ulei-judge-wt`, 419 synthetic cases, 20-21 calls of up to 25
new facts each (whole entities per call), no code changed. Intervals are 95 % Wilson, single run per model.

## 1. Models, cost, time [measured]

The aliases resolved to these ids (from the report's `modelUsage`): haiku = **claude-haiku-5-5**,
sonnet = **claude-sonnet-5-5**, opus = **claude-opus-5-5**.

| | haiku | sonnet (run 2) | opus |
|---|---|---|---|
| calls (incl. 2nd attempts) | 20 | 27 | 21 |
| failed calls (batches) | 0 | **3 of 17-20 batches, 62 of 419 cases unjudged** | 0 |
| wall time | 382 s | 227 s | 277 s |
| mean wall per call | 19.1 s | 8.4 s | 13.2 s |
| tokens in / out (total) | 141,180 / 89,433 | 190,324 / 28,956 | 147,360 / 28,723 |
| tokens out per call | 4,472 | 1,072 | 1,368 |
| CLI-reported cost | $0.071 | $0.345 | $1.613 |

- Sonnet failed 4 batches in run 1 (84 cases unjudged, wall 257 s, cost $0.869) and 3 batches in run 2
  (rerun once, as instructed). Both are far above the 3 % limit: 15-20 % of the batches. Run 1 is kept
  as `sonnet-run1-failed4.json`; the tables use run 2.
- Same model, similar tokens, cost $0.87 vs $0.34: the CLI cost depends on cache state, so treat the
  cost column as +-2x noisy for Sonnet. `tokens_in` sums input + cache read + cache write, so it is
  not a billing figure either.
- Every call carries about 570 tokens of CLI overhead (stated by the task, not re-measured here);
  with about 7,050 input tokens per call that is about 8 %.
- Haiku writes about 4x the output tokens of the other two (longer notes), which is why it is the
  slowest per call.
- Total wall for the four runs about 20 minutes. Subscription limit was never hit.
- Extra calls beyond the runs (disclosed): 3 smoke probes (`--limit 6`) and 5 diagnostic Sonnet calls.

## 2. Thresholds

The runbook section 6 and ADR-0096 define **no pass thresholds** for the judge eval (the ADR says the
accuracy "is not measured yet"). So there is no pass/fail; numbers are reported as is. End to end,
multiply every recall below by the e5-small hint recall 0.886 [from E15].

## 3. Quality [measured / derived]

**Case accuracy** [derived; the script prints none]: a case is right if the gold pair got the gold
relation and no other pair got any verdict (`none` cases: no verdict at all). 34 of 419 cases have the
gold fact outside the 5 hints; no judge can get those right, so I give both denominators.

| | haiku | sonnet | opus |
|---|---|---|---|
| judged cases | 419 | 357 | 419 |
| accuracy, all judged | 82.8 % [78.9, 86.1] | 84.9 % [80.8, 88.2] | 87.6 % [84.1, 90.4] |
| accuracy, same 357 cases for all | 82.9 % [78.7, 86.5] | 84.9 % [80.8, 88.2] | 88.2 % [84.5, 91.2] |
| accuracy, gold in hints or `none` | 90.1 % [86.7, 92.7] | 91.5 % [88.0, 94.1] | 95.3 % [92.7, 97.0] |
| contradiction precision (script) | 0.857 (56 said) | 0.885 (53 said) | 0.922 (65 said) |
| silent damage (script) | 1/1830 | 1/1556 | 1/1830 |
| none false-alarm rate (script) | 0.033 (4/120) | 0.029 | 0.033 |

Haiku, Sonnet and Opus intervals overlap pairwise on accuracy except Opus vs Haiku on the in-hints
denominator (90.1 vs 95.3, intervals just touch). With one run each, only "Opus is better than
Haiku" is weakly supported.

**Precision per relation**, pair level, over all pairs the model called that relation [derived]:

| | haiku | sonnet | opus |
|---|---|---|---|
| duplicate | 131/131 (100 %, [97.2, 100]) | 113/113 | 134/134 |
| supersedes | 53/55 (96.4 %) | 46/50 (92.0 %) | 58/59 (98.3 %) |
| contradiction | 48/56 (85.7 %) | 46/53 (86.8 %) | 59/65 (90.8 %) |

**Recall per relation**, on cases whose gold fact is in the hints (script):

| | haiku | sonnet | opus |
|---|---|---|---|
| duplicate | 0.956 (131/137) | 0.966 (113/117) | 0.978 (134/137) |
| supersedes | 0.855 (53/62) | 0.852 (46/54) | 0.935 (58/62) |
| contradiction | 0.727 (48/66) | 0.793 (46/58) | 0.894 (59/66) |

**Confusion on gold pairs** (gold -> said; `compatible` = no verdict):

| gold -> said | haiku | sonnet | opus |
|---|---|---|---|
| duplicate -> duplicate | 131 | 113 | 134 |
| duplicate -> compatible | 5 | 4 | 3 |
| duplicate -> contradiction | 1 | 0 | 0 |
| supersedes -> supersedes | 53 | 46 | 58 |
| supersedes -> compatible | 9 | 7 | 3 |
| supersedes -> contradiction | 0 | 1 | 1 |
| contradiction -> contradiction | 48 | 46 | 59 |
| contradiction -> compatible | 17 | 9 | 7 |
| contradiction -> supersedes | 1 | 3 | 0 |

Almost every error is a **miss** (said compatible): the judge errs on the conservative side, as the
prompt asks ("if unsure, it is compatible").

**Silent damage**: the script's definition (a `duplicate` or `supersedes` on any non-gold pair or any
pair of a `none` case). All three models have exactly one, **the same one**: case c288, gold
`supersedes` but with the gold fact outside the hints; the model superseded "he drives to work" with
"since last spring he does not own a car", which is arguably correct. So the damage is a labelling
artifact of the metric (a gold-less pair in a case whose gold fell outside the 5 hints counts as
"non-gold"), and the real count looks like 0/1830 for every model [derived; my judgement of one case].
Upper bound on the rate for 0 events: about 0.2 % (Wilson 0/1830). Duplicate precision is 100 % for all
three (lower bounds 96.7-97.2 %), the figure that matters for silent merging.

## 4. Where each model fails (slices) [derived]

The set has no category field; I sliced on gold relation, gold-in-hints, language (Cyrillic in the new
fact) and pronoun subject. Case accuracy per slice (same definition as above):

| slice | n | haiku | sonnet* | opus |
|---|---|---|---|---|
| gold duplicate | 144 | 90.3 % | 92.6 % | 93.1 % |
| gold supersedes | 80 | 66.2 % | 66.7 % | 72.5 % |
| gold contradiction | 75 | 64.0 % | 70.8 % | 78.7 % |
| gold none | 120 | 96.7 % | 97.1 % | 96.7 % |
| gold in hints | 265 | 87.2 % | 89.1 % | 94.7 % |
| gold not in hints | 34 | 0 % | 0 % | 0 % |
| English | 206 | 81.6 % | 84.3 % | 87.4 % |
| Russian | 213 | 84.0 % | 85.5 % | 87.8 % |
| pronoun subject | 50 | 84.0 % | 87.0 % | 86.0 % |

\* on its judged 357 cases. Language and pronoun subject make no visible difference.

- **Haiku**: misses contradictions (17 of 66 in hints) most; it is the most cautious.
- **Sonnet**: misses 9 contradictions and 7 supersedes; confuses 3 contradictions as supersedes. Its
  main problem is not quality but format (section 6).
- **Opus**: misses 7 contradictions and 3 supersedes; the gain over the other two is mostly on
  supersedes/contradiction cases with indirect wording.
- All: `supersedes` and `contradiction` are the weak relations (65-79 % case accuracy); `duplicate`
  and `none` are 90-97 %.

## 5. Agreement [derived]

On the 357 cases judged by all three (strict case-right per model):

| pattern (h/s/o) | cases |
|---|---|
| all three right (1/1/1) | 290 |
| only opus right (0/0/1) | 9 |
| sonnet + opus right (0/1/1) | 10 |
| haiku + opus right (1/0/1) | 6 |
| only sonnet right (0/1/0) | 3 |
| all three wrong (0/0/0) | 39 |

- **All wrong (39)**: 26 are unreachable by design (gold fact not in the hints). Of the other 13:
  5 contradiction, 4 supersedes, 3 duplicate, 1 none. Typical shape: a contradiction that needs
  inference rather than a stated opposite (e.g. "She always orders an oat-milk latte" vs "sticks to
  decaffeinated coffee"), a duplicate that adds a detail ("read X in April 2025 and liked it" vs "finished
  reading X in April 2025"), and a `none` case where a date differs for the same event
  ("bought an e-bike in July 2024" vs "In October 2024 got an e-bike"; all three say contradiction, which
  looks defensible, so the label may be wrong).
- **Only Opus right (9)**: 3 supersedes, 3 contradiction, 2 duplicate, 1 none. Shape: a change stated
  by habit ("Since last spring she usually goes to bed after two" vs "wakes up at half past five"), an
  implicit contradiction ("is a non-smoker" vs "uses a vape instead of cigarettes"), and a paraphrase
  duplicate ("would eat pad thai every day" vs "favourite dish is pad thai").

## 6. Harness observations

1. **Strict parsing loses whole batches.** One verdict that names a hint not in that fact's own five
   (the prompt shows the union of the entity's hints) rejects the answer for all about 21 cases in the
   call. I reproduced it on a Sonnet batch: 3 of 3 calls failed this way on batch c175; on another
   batch it failed once and succeeded once. Sonnet fails in 15-20 % of batches (reasons recorded:
   "hint not the fact's or twice" 41 cases, "not JSON" 21 cases in run 2; reversed in run 1); Haiku
   and Opus 0 of 20-21. I did not see a "not JSON" answer in the probes and the harness does not store
   the raw failed answer, so that cause is undiagnosed.
2. **Silent damage counts a correct verdict as damage** when the gold fact is outside the hints (c288,
   above). The same single case sets the metric for all three models.
3. No overall accuracy is printed by the script and no per-slice or per-category output; I computed
   them from the JSON records.
4. `calls` counts retries; `failed_calls` counts failed batches, not cases. Scores are over judged
   cases only, so Sonnet's numbers are on a different (357-case) subset than the others; section 3
   shows the common-subset row.
5. `tokens_in` mixes cache read/write; cost varies with cache state (Sonnet $0.87 vs $0.34).
6. Possible label noise: a few `none` cases where two dates for the same event conflict (c027, c460).
7. The "no pass threshold" gap (section 2).

## 7. Haiku run-to-run variance

**Not measured.** The condition was "all three succeeded"; Sonnet did not (two runs with failed
batches). Total time used was about 20 minutes, so a `haiku-2.json` run (about 6 min, $0.07) can be
added on request. Until then, treat differences of a few points between models as within noise.

## 8. Recommendation

**Cost per 1,000 judged facts** [inferred from the CLI-reported cost, which is API-price equivalent,
divided by the cases of a full run; includes the CLI overhead, and failed-call cost for Sonnet]:
Haiku about **$0.17**, Sonnet about **$0.6-1.5** (cache-dependent, plus about 15 % of facts unjudged),
Opus about **$3.85**.

- **Haiku is the cheapest model that looks safe for silent application** on this set: 0 real silent
  damage in 1,830 non-gold pairs (upper bound about 0.2 %), duplicate precision 131/131 (lower bound
  97.2 %), supersedes precision 96 %, 0 failed calls. Its cost is lost recall (contradictions 73 %,
  supersedes 85 %, duplicates 96 % in hints), and misses only leave facts untouched. Its contradictions
  go to the digest, not silently, so 86 % precision there is tolerable.
- **Sonnet is dominated** in this setup: not safer, 4-9x the cost of Haiku, and it fails about 1 batch
  in 6 on format.
- **Opus** gives the best recall (contradiction 89 %, supersedes 94 %) at about 22x Haiku's cost; the
  extra recall is not needed for safety.
- Caveats: synthetic data, 419 cases, one run each, no variance estimate, no threshold defined in the
  ADR; Haiku's "safe" rests on an upper-bound argument, not a threshold.
- **Prompt/harness fix before a bigger model**: (a) the Sonnet failures are a format problem, fixable by
  telling the model to name only that fact's own hints in the prompt, or by making the parser drop (not
  reject) a stray verdict; both are product decisions in `judge.txt` / the engine parser, not made here;
  (b) the weak relations are misses on indirect wording (habit-based changes, implied contradictions),
  where an example or two in the prompt may help more than a bigger model; (c) fix the metric so a
  gold-less supersedes in an out-of-hints case is not damage.

## 9. Rerun after #292 (judge-v2, tolerant parser)

Labels: **[measured]** printed by `ci/judge_eval.py` (main at merge `60958207`, no code changed), **[derived]**
my arithmetic on the saved per-case records, **[inferred]** judgement. Intervals are 95 % Wilson. Files:
`../judge-eval/v2/{haiku,sonnet,haiku-2}.json` (+ `.stdout/.stderr/.time`, `raw-sonnet/`; no `raw-haiku*` directory exists
because no Haiku call had a malformed attempt or a dropped case), `opus-rescored.json`, `haiku-v1-rescored.json`,
`sonnet-v1-rescored.json`. Backend `--claude`, run sequentially, each with `--gate --save-raw`. The subscription limit was
not hit. Calls beyond the three runs: none (the three rescorings use no model).

### 9.1 Results per model [measured unless marked]

| | haiku (run 1) | haiku (run 2) | sonnet | opus (**old prompt judge-v1, rescored**, not rerun) |
|---|---|---|---|---|
| model id | claude-haiku-5-5 | claude-haiku-5-5 | claude-sonnet-5-5 | claude-opus-5-5 |
| cases scored / total | 419 / 419 | 419 / 419 | **414 / 419** | 419 / 419 |
| failed calls (cases failed) | 0 (0) | 0 (0) | **0 (0)** | 0 (0) |
| dropped facts | 0 | 0 | **5** (in 4 calls) | 0 |
| calls (incl. retries) | 20 | 20 | 22 (2 retried after a malformed answer, both succeeded) | 21 |
| case accuracy, overall | 82.3 % [78.4, 85.7] | 82.3 % [78.4, 85.7] | 84.8 % [81.0, 87.9] | 87.6 % [84.1, 90.4] |
| accuracy, gold in hints or `none` | 89.6 % | 89.6 % | 91.2 % | 95.3 % |
| accuracy duplicate / supersedes / contradiction / none | 91.7 / 62.5 / 61.3 / 97.5 | 90.3 / 62.5 / 62.7 / 98.3 | 88.9 / 70.1 / 75.3 / 95.0 | 93.1 / 72.5 / 78.7 / 96.7 |
| precision duplicate | 132/132 [97.2, 100] | 131/131 [97.2, 100] | 129/129 [97.1, 100] | 134/134 [97.2, 100] |
| precision supersedes | 51/52 = 0.981 [89.9, 99.7] | 51/52 = 0.981 | 55/61 = 0.902 [80.2, 95.4] | 59/59 = 1.0 [93.9, 100] |
| precision contradiction | 46/52 = 0.885 [77.0, 94.6] | 47/53 = 0.887 [77.4, 94.7] | 55/68 = 0.809 [70.0, 88.5] | 59/65 = 0.908 [81.3, 95.7] |
| contradiction precision (script, leaves out supersedes called contradiction) | 0.902 | 0.904 | 0.846 | 0.922 |
| recall in hints: duplicate / supersedes / contradiction | 0.964 / 0.806 / 0.697 | 0.956 / 0.806 / 0.712 | 0.942 / 0.871 / 0.833 | 0.978 / 0.936 / 0.894 |
| supersedes recall (n) | 50/62 [69.1, 88.6] | 50/62 | 54/62 [76.6, 93.3] | 58/62 [84.6, 97.5] |
| contradiction recall (n) | 46/66 [57.8, 79.4] | 47/66 [59.4, 80.7] | 55/66 [72.6, 90.4] | 59/66 [79.7, 94.8] |
| silent damage n/N | 0/1829 | 0/1829 | 0/1804 | 0/1829 |
| gate (provisional) | **pass** | **pass** | **pass** | pass (rescored) |
| cost (CLI-reported) | $0.068 | $0.047 | $0.741 | $1.613 (first run) |
| wall time | 357 s | 371 s | 181 s | 277 s (first run) |

- Silent damage is now 0 for all models: the corrected metric no longer counts c288. Upper bound for 0/1829 is
  about 0.21 % [derived, Wilson]; for sonnet 0/1804 about 0.21 %.
- Gate verdict per threshold (all four rows): silent damage <= 0.005 ok; duplicate precision >= 0.98 ok (1.0);
  contradiction precision >= 0.80 ok (0.846 to 0.922); supersedes recall >= 0.75 ok (haiku 0.806, sonnet 0.871, opus
  0.936); contradiction recall >= 0.60 ok (haiku 0.697 / 0.712, sonnet 0.833, opus 0.894); unscored rate <= 0.05 ok
  (haiku 0, sonnet 0.012).
- [inferred] The gate is passed with little room by Haiku: the lower Wilson bounds of its supersedes recall (69 %) and
  contradiction recall (58-59 %) are below the thresholds 0.75 and 0.60, and the duplicate-precision lower bound (97.2 %)
  is below 0.98. "Pass" means the point estimate clears the bar, not that the model is known to clear it.
- Sonnet cost $0.74 for 22 calls; the first run's $0.345 was the same work, so the cost column stays +-2x noisy (cache state).

### 9.2 Before / after (judge-v1 first run vs judge-v2) [measured / derived]

First-run numbers re-scored with the current script (`--rescore`, so the same metric definitions).

| | haiku v1 | haiku v2 (run 1 / run 2) | sonnet v1 (run 2) | sonnet v2 | opus v1 (rescored) |
|---|---|---|---|---|---|
| scored / 419 | 419 | 419 / 419 | 357 | 414 | 419 |
| failed calls | 0 | 0 / 0 | 3 (62 cases) | 0 | 0 |
| dropped | 0 | 0 / 0 | 0 | 5 | 0 |
| accuracy overall | 82.8 % | 82.3 / 82.3 % | 84.9 % (357 cases) | 84.8 % (414 cases) | 87.6 % |
| supersedes recall | 0.855 | 0.806 / 0.806 | 0.852 | 0.871 | 0.936 |
| contradiction recall | 0.727 | 0.697 / 0.712 | 0.793 | 0.833 | 0.894 |
| contradiction precision | 0.857 | 0.902 / 0.904 | 0.885 | 0.846 | 0.922 |
| duplicate precision | 1.0 | 1.0 / 1.0 | 1.0 | 1.0 | 1.0 |
| silent damage | 0/1829 | 0/1829 | 0/1555 | 0/1804 | 0/1829 |
| gate | pass | pass / pass | **fail** (unscored 0.148) | pass | pass |

The silent-damage change from 1/1830 to 0/1829 comes from the metric fix, not the model. Sonnet's gain is
coverage: 357 scored cases became 414. On the 356 cases both Sonnet runs scored, 303 vs 302 are right, 15 cases
flipped [derived], i.e. no change.

### 9.3 Haiku run-to-run variance (v2 run 1 vs run 2, same prompt) [measured / derived]

| metric | run 1 | run 2 | difference |
|---|---|---|---|
| accuracy overall | 0.8234 | 0.8234 | 0 |
| accuracy duplicate / supersedes / contradiction / none | .917 / .625 / .613 / .975 | .903 / .625 / .627 / .983 | -0.014 / 0 / +0.013 / +0.008 |
| precision contradiction | 0.885 | 0.887 | +0.002 |
| recall supersedes / contradiction | 0.806 / 0.697 | 0.806 / 0.712 | 0 / +0.015 |
| recall duplicate | 0.964 | 0.956 | -0.007 |
| none false alarms | 0.025 | 0.017 | -0.008 |
| cost / wall | $0.068 / 357 s | $0.047 / 371 s | cost -31 % (cache) |

- Cases whose verdicts differed between the runs: **18 of 419** (same 18 when counting cases whose right/wrong
  outcome flipped: 9 right-to-wrong, 9 wrong-to-right) [derived]. So run noise at the headline is zero on the aggregate but
  about 4 % of the cases change individually, and per-relation rates move up to 1.5 points (one or two cases).
  [inferred] The noise floor on any rate here is therefore about 1-2 points from sampling alone, in addition to
  the Wilson width (+-3.5 points on accuracy).

### 9.4 Did the new prompt sentence do anything? [inferred, from the numbers above]

The sentence (added in the output-format paragraph): a verdict of a new fact names only a ref from that fact's own
"hints", never another earlier fact of the entity.

- **Haiku**: v1 accuracy 82.8 % vs v2 82.3 % and 82.3 %; 18-20 of 419 cases flip between v1 and v2, the same as
  between two v2 runs (18). Gained 8-9, lost 10-11. Haiku never made the cross-hint error in v1 either (0 failed calls),
  so there was nothing for the sentence to fix. **Within noise; no measurable effect.**
- **Sonnet**: the cross-hint error is still there: 4 of 20 batches (5 facts) in one run, against 2 to 3 failed batches of
  that reason in v1 (41 cases in run 2; run 1 lost 4 batches). That is not a reduction I can show with one run per version;
  **within noise, no evidence the sentence helps**. What fixed the lost batches is the parser (the same error now
  costs 5 cases instead of about 60-80).
- Sonnet's accuracy: 84.9 % vs 84.8 %; contradiction recall 0.793 vs 0.833 (Wilson widths about +-9 points), contradiction
  precision 0.885 vs 0.846. All differences are inside the intervals. The higher Sonnet supersedes/contradiction
  recall than Haiku (0.87/0.83 vs 0.81/0.70) is of the same size as in the first run, not a new effect.

### 9.5 Why Sonnet still loses facts: diagnosis from the saved raw replies [measured]

Raw replies of the 5 calls that had a malformed attempt or a dropped case are in `../judge-eval/v2/raw-sonnet/call-{007,009,013,015,017}.json`.
No call failed (no timeout, no truncation: every answer is a complete JSON object ending in `}`, 1.2 to 2.5 KB). Two
distinct patterns:

1. **Cross-hint verdict (the 5 dropped facts: c177, c344, c392, c442, c448).** The model answers in the right shape, but for
   this fact names a ref that is not among that fact's own five hints. In all 5 cases the ref is exactly the **gold fact**
   (`gold.in_hints = false`), which is in the entity's merged hint list shown in the same prompt via another new fact.
   Example: c344 (gold: supersedes, gold fact outside its hints) got `e49.f40 supersedes`; e49.f40 is a hint of a neighbouring fact
   of the same entity. In other words the model finds the true counterpart that the hint retrieval missed, and
   the parser drops the verdict because the ref is not in the fact's own list. These 5 cases are unreachable by design
   (gold outside the hints), so the drops cost **no** reachable accuracy; they would have been counted wrong anyway. [inferred]
   consequence: any "dropped" of this kind is a sign of a retrieval miss, which is arguably useful signal.
2. **Self-correcting prose around two objects (2 calls, attempt 1 malformed, retry succeeded: calls 7 and 9).**
   Sonnet writes one object, then a line such as "Correction - the object above was malformed; here is the complete answer:" or "Note:
   c252's hint e36.f29 wasn't among its hints, so that verdict is invalid; corrected output follows.", then a second full
   object. The first object contains a junk element (`{"items_placeholder":null}`) in call 7. The reader does not take two objects ("answer is
   not JSON"); the retry gave a clean answer both times. The prose shows the model sees its own cross-hint error, but emits
   the correction in the same reply instead of just emitting the right object.
   Minor: in calls 7 and 13 it also writes `"relation":"compatible"` entries although the prompt asks to list only
   non-compatible hints; those did not cause drops.

No sign of truncation, wrong top-level shape, or timeouts.

### 9.6 Does the recommendation change?

[inferred] **Mostly no, with two changes.**
- Still: Haiku is the cheapest model that clears the gate with 0 silent damage in 1829 non-gold pairs (upper bound about 0.2 %) and
  duplicate precision 131-132/131-132; at $0.05-0.07 per 419 facts (about $0.12-0.17 per 1,000).
  Its weakness is recall (contradiction about 0.70, supersedes 0.81), and its gate pass is narrow (section 9.1).
- Changed 1: Sonnet is no longer "dominated by format failures": with #292 it scores 414/419 with 0 failed calls and passes the
  gate; its recall (supersedes 0.87, contradiction 0.83) is between Haiku and Opus. It stays at 6-11x the cost of Haiku
  ($0.74 vs $0.05-0.07 here) with no safety gain (both have 0 silent damage), and its contradiction precision
  (0.85) is the lowest of the three. A middle option if Haiku's recall is not enough, not a default.
- Changed 2: the first report's item "fix the format problem" is done by the parser, not by the prompt sentence (no
  measurable effect of the sentence). The sentence can stay but should not be counted as a fix. The metric fix removed the
  one false silent-damage event.
- Unchanged caveats: synthetic data, 419 cases, one run per model (two for Haiku), Opus not rerun with judge-v2, gate
  thresholds provisional, differences between models of 2-5 points on accuracy are inside the intervals.
