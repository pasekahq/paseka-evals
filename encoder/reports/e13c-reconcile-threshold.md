# E13c — F8: `reconcile_min_cosine` 0.85 with e5-small

Branch read: `spike/assurance` at `e63952f` (worktree `ulei-assure-wt`, not modified). No code change, no
branch, no PR: question 1 found no outright bug (see "Bug?"). Everything below is reproducible from
`e13c/` (scripts in `e13c/scripts/`, vectors and inputs in `e13c/out/`, downloads in `e13c/dl-tatoeba/`
and `e13c/dl-wiki/`, untrusted, parsed as data only).

Labels: **[measured]** = computed here from vectors; **[E12a]** = the 1 GB run's own number;
**[inferred]** = reasoning from code or from measured numbers; **[unverified]** = not checked.

## Verdict

**Pre-existing threshold problem amplified by the passage format; not an encoder regression, and not
mainly a synthetic artefact.** (Combination of: an uncalibrated absolute cutoff that sits inside e5's
bulk of *unrelated* same-entity pairs, plus the `"<entity name>: "` text that every same-entity vector
shares. The synthetic corpus is in fact *less* affected than ordinary short sentences.)

- Encoder: the int8 engine flags 2 046 of 2 800 in simulation, PyTorch fp32 2 026, the old backend's
  quantised ONNX graph 2 142 [measured]. The daemon's own count was 2 036 of 2 991 [E12a].
- Corpus: unrelated short public sentences (Tatoeba ru+en) under the same rule are flagged at **98 %**,
  the synthetic corpus at 73 % [measured]. The templating doesn't explain F8. Short, ordinary sentences
  make it worse.
- Model: with **bge-m3** (the model planned when 0.85 was written) the same Tatoeba set is flagged at
  **0.4 %** (12 / 2 800) [measured]. 0.85 is an absolute bge-scale number applied to e5, whose
  nearest same-entity rival has a median cosine of 0.83–0.91 even when the sentences are unrelated (Tatoeba bare → named).

## 1. Mechanism (code path) [inferred from code, confirmed by simulation]

1. `Edge::propose`/`process_seed` (`crates/garden/src/edge.rs` ~555–572): an **accepted** candidate
   **without `attribute`** and without `secret_ref` is inserted into `reconcile_queue`. Candidates with an
   attribute are reconciled at intake by attribute, not by cosine. E12a's `fill` proposes entity + text
   only, so every one of the 2 991 accepted facts was queued [E12a code: `e2e/scenarios.py::fill`].
2. The worker embeds missing facts (`Store::missing`, `store.rs:1754`): the embedded text is
   **`e.name || ': ' || f.text`**, and the helper adds the model's passage prefix
   (`passage: ` for e5, from the weight-file header; `embed/native.rs:156`). So the vector is of
   `passage: Vedmira Olhastov: <fact>`.
3. `Edge::unreconciled` takes the oldest queued fact that has a vector of the current model;
   `Edge::reconcile_similar` (`edge.rs:613`) calls `search::similar` (`search.rs:603`):
   - candidates are **only current facts of the same entity** (`lexical_of`, `vectors_of`), the fact
     itself excluded (`retain(id != fact.id)`, `filter(id != fact.id)`) — no self-comparison;
   - cosine = `dot(own, v)` of L2-normalised vectors (raw e5 cosine, no rescaling);
   - ranking = RRF (k from `SearchParams`, dense weight + lexical weight) of the dense ranking (top 100
     by cosine) and the FTS5/BM25 ranking of the fact's text; **lexical only orders candidates**, a
     lexical-only hit has `cosine = None` and is skipped;
   - facts still waiting in the queue are skipped; the first `RECONCILE_K = 5` remaining are kept.
4. For those 5, in fused order: the **first with `cosine >= reconcile_min_cosine` (0.85) and a different
   `normalise`d text** becomes a `contradiction` digest item (`edge_proposal` status `queued`,
   `conflicts_with` = rival). **No LLM, no NLI, no attribute or polarity check**: "contradiction" here
   means "another fact of the same entity whose vector is ≥ 0.85 similar". Exact duplicates are caught
   at intake by normalised text; paraphrases are not, and they are the pairs with the *highest* cosine.
5. Because E12a queued all 2 991 facts at once, fact *j* is weighed against the earlier facts of its
   entity (≈ 15 facts per entity, 200 entities round robin → up to 14 rivals).

Yes: 0.85 is compared against the raw e5 cosine of name-prefixed passages.

**Simulation** (`scripts/analyse.py`): contradiction iff max cosine to an earlier same-entity fact
≥ threshold. This is an upper bound of the daemon's rule (RRF could push the dense rank-1 rival out of
the top 5 only if 5 others beat it on the fused rank). On the helper's own vectors it gives
**2 046 flagged of 2 800 facts that have a rival** of 3 000 at 0.85 versus **2 036 of 2 991 [E12a]** — the simulation reproduces F8 within
0.5 % (the 9 secret-screened texts and RRF order explain the rest [inferred]).

### Bug?

Checked and **not** found: wrong comparison direction (`c < min` → skip, correct), missing prefix
(prefix comes from the header; E12a checked every stored vector byte-equal to an independent helper
that adds it; here the helper's vectors match PyTorch fp32 on `passage: Name: text` at median cosine
0.9998 [measured]; a missing prefix would show as a larger gap [inferred, not tested]), self-comparison (excluded twice), cross-model vectors (`v.model = ?`), seedbed records
in the candidate list (`lexical_of` errors on them; the entity filter excludes them).
The one questionable design point — the shared `"<name>: "` in every vector that reconciliation
compares within one entity — is deliberate in code since `cbe35e9` (for retrieval), not a coding
mistake; I report it as a contributing cause, not as a bug. Hence no branch/PR.

## 2. New engine or pre-existing?

What the old backend actually runs: `onnx.rs` loads **`onnx/model_quantized.onnx`** (the Xenova
dynamic-int8 export), not an fp32 graph. So I compared, on the same 3 000 E12a texts (same corpus.py,
seed 20261126, `passages[:3000]`, name-prefixed exactly as the daemon does):

- **helper** = `ulei-garden-embed` (static musl build from E12a, `e12a/bin-musl/`) on
  `e5-small-b32-v4.uiw` (model id `ulei-infer-bert-int8-mean-512/a06d503f…`, the one in E12a's store);
- **ort-q** = Python onnxruntime 1.32 (CI pins 1.28 for the Rust job) on
  `models-onnx/e5-small/onnx/model_quantized.onnx`, HF `tokenizers` truncation 512, mean pooling, L2 —
  the same recipe as `onnx.rs` with e5 pooling and prefixes; not the Rust binary itself;
- **torch-fp32** = transformers, `models/e5-small-fp32` (the public checkpoint), same pooling.

Reconcile simulation and nearest-neighbour (NN) cosine to the earlier same-entity facts, 3 000 E12a
texts, 2 800 of which have at least one rival [measured]:

| backend | NN p5 | NN p25 | NN p50 | NN p75 | NN p95 | flagged ≥ 0.80 | **≥ 0.85** | ≥ 0.88 | ≥ 0.90 | ≥ 0.92 | ≥ 0.95 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| helper (int8 engine, new) | 0.8163 | 0.8483 | 0.8683 | 0.8893 | 0.9229 | 2 744 | **2 046** | 1 010 | 449 | 162 | 24 |
| torch-fp32 (reference) | 0.8154 | 0.8473 | 0.8673 | 0.8888 | 0.9225 | 2 739 | **2 026** | 992 | 434 | 156 | 25 |
| ort-q (old backend's graph) | 0.8207 | 0.8518 | 0.8710 | 0.8914 | 0.9226 | 2 765 | **2 142** | 1 073 | 489 | 170 | 22 |
| E12a daemon, helper [E12a] | | | | | | | **2 036 / 2 991** | | | | |

Agreement between backends, same 3 000 texts [measured]:

| pair | same-text cosine min / p50 | |ΔNN cosine| p50 / max | 0.85 decisions that differ |
|---|---|---|---|
| helper vs torch-fp32 | 0.99964 / 0.99980 | 0.0009 / 0.0049 | 24 of 2 800 |
| helper vs ort-q | 0.98735 / 0.99579 | 0.0040 / 0.0309 | 134 |
| ort-q vs torch-fp32 | 0.98806 / 0.99605 | 0.0043 / 0.0325 | 148 |

**Not caused by the new engine** [measured]: the int8 engine is within 20 flags (1 %) of fp32
PyTorch, and the old backend's quantised ONNX graph would have flagged **more** (2 142, +5 %), because
its dynamic int8 export is ~8× further from fp32 than the new engine (median 0.9958 vs 0.9998). Your
expectation "same" holds; ±0.0005 moves only the ~1 % of facts whose NN sits right at 0.85.

What 0.85 was calibrated for: **nothing I can find**. It first appears in ADR-0047 (`bfa63c6`,
2026-11-20) as the config default "least cosine at which a new fact and a current fact of the same
entity are reconciled", and in code in `3f5ca7d` (2026-11-21) with tests on the fake embedder only
("Ada is vegetarian" vs "Ada eats meat" with a fake embedder that puts them close). At that time the
planned model was **bge-m3 int8 via ONNX** (ADR-0047 `garden.embedder.enabled`: "Run bge-m3 through
ONNX Runtime"). No commit, ADR or runbook records a measurement behind 0.85, and the prototype clone
(`paseka-evals-clone`) has no reconcile threshold. (Note: the E12a report's "ADR-0047 says an enabled
model needs its own value" is ADR-0047's line for `garden.api.pointer_min_cosine`, not for
`reconcile_min_cosine`, whose row says nothing about the model.)

For scale, the bge-m3 int8 helper (kit `bge-m3-b32-v4.uiw`) on the Tatoeba set and the probe pairs
[measured]:

| model, Tatoeba `Name: text` | random pairs p50 / p95 / p99 | NN earlier same-entity p50 / p95 | flagged at 0.85 | threshold for 5 % / 1 % flagged |
|---|---|---|---|---|
| e5-small (ort-q) | 0.843 / 0.890 / 0.907 | 0.910 / 0.941 | 2 735 / 2 800 | 0.941 / 0.954 |
| bge-m3 (helper) | 0.476 / 0.601 / 0.663 | 0.671 / 0.778 | 12 / 2 800 | 0.778 / 0.821 |

So 0.85 lies in bge-m3's tail and in e5's bulk. Whoever chose it probably had a bge-like scale in mind
[inferred; nothing records it].

## 3. Synthetic artefact?

The E12a corpus *is* templated: one fictional persona, 664 texts (ru and en translations of each
other), expanded by 2–4-line sliding windows and random line pairs, so many passages share lines.
But the entity assignment is round robin, so same-entity facts are mostly *different* windows.
Measured nearest-neighbour cosine distributions (e5-small, helper vectors for the synthetic set,
ort-q for the public sets — helper and ort-q agree to ≈0.004 on NN cosine, see §2):

| corpus (embedded as) | n | NN to earlier same-entity fact p5 / p25 / p50 / p75 / p95 | global NN p50 | random pairs p5 / p50 / p95 | random pairs ≥ 0.85 | facts flagged at 0.85 |
|---|---|---|---|---|---|---|
| E12a synthetic, `Name: text` (helper) | 3 000 | 0.816 / 0.848 / 0.868 / 0.889 / 0.923 | 0.958 | 0.767 / 0.816 / 0.875 | 15.3 % | 2 046 / 2 800 (73 %) |
| E12a synthetic, bare text (helper) | 3 000 | 0.790 / 0.824 / 0.847 / 0.869 / 0.900 | 0.968 | 0.756 / 0.809 / 0.872 | 12.6 % | 1 276 / 2 800 (46 %) |
| Tatoeba ru+en, `Name: text` (ort-q) | 3 000 | 0.865 / 0.893 / 0.910 / 0.923 / 0.941 | 0.929 | 0.793 / 0.843 / 0.890 | 40.2 % | 2 735 / 2 800 (98 %) |
| Tatoeba ru+en, bare (ort-q) | 3 000 | 0.771 / 0.807 / 0.831 / 0.853 / 0.884 | — | 0.704 / 0.766 / 0.840 | 3.0 % | 788 / 2 800 (28 %) |
| Wikipedia ru+en first sentences, `Name: text` (ort-q) | 666 | 0.770 / 0.797 / 0.817 / 0.837 / 0.869 | 0.849 | 0.698 / 0.753 / 0.812 | 0.44 % | 63 / 466 (14 %) |
| Wikipedia, bare (ort-q) | 666 | 0.700 / 0.726 / 0.743 / 0.761 / 0.791 | — | 0.648 / 0.709 / 0.773 | 0.19 % | 2 / 466 (0.4 %) |

"Random pairs" = 20 000 random pairs over the whole corpus (different entities, so different names
in the named rows). In the synthetic corpus random pairs are *not* unrelated (one persona, shared
lines); in Tatoeba and Wikipedia they are. Global NN of the synthetic corpus is high (median 0.96) —
that is the templating: near-duplicate windows exist, but under other entities, so reconciliation
mostly does not see them. Wikipedia per-entity groups have ~2.3 facts each (666/200), so its flag
rate is not comparable with the 15-per-entity sets; use its pair rates.

Public corpora (both CC BY): **Tatoeba** 3 000 sentences (1 500 en + 1 500 ru, random declarative
sentences 25–200 chars, seeded sample; `scripts/tatoeba_build.py`) — ordinary short everyday sentences,
the shape of a garden fact; **Wikipedia** 666 first sentences of random articles (333 en + 333 ru;
the API rate-limited me after ~180 requests, so the set is smaller). Each set is given the same 200
fictitious names round robin, embedded once as `Name: sentence` (as the daemon does) and once bare.
Random pairs are unrelated by construction (independent random sentences).

Readings [measured]:
- **Unrelated pairs above 0.85**: Tatoeba 40 % named / 3.0 % bare; Wikipedia 0.44 % named / 0.19 % bare. e5-small puts unrelated short sentences at a median of 0.77 (bare) to 0.84 (named): 0.85 sits inside the bulk, not in the tail.
- **The same reconcile simulation on unrelated short sentences flags 98 % (2 735 / 2 800) of facts** — more
  than the synthetic corpus (73 %). The synthetic corpus is therefore not what makes 0.85 fail;
  short texts make it worse, because the shared `Name: ` prefix is a larger share of a short text.
- **Name prefix effect**: removing `Name: ` moves the per-fact NN median by +0.02 (synthetic, long passages: 0.847 → 0.868) to +0.08 (Tatoeba, short: 0.831 → 0.910) and the
  0.85 flag count synthetic 1 276 → 2 046, Tatoeba 788 → 2 735 flagged at 0.85 (bare → named).
- **Hand-written probe pairs** (`scripts/pairs.py`, fictional people, ru+en; 20 real contradictions
  e.g. "Ada is vegetarian"/"Ada eats meat every day", 20 compatible same-entity facts e.g. "Ada is
  vegetarian"/"Ada lives in Lisbon", 8 paraphrases):

| probe kind (ort-q) | n | cosine min / p50 / max, `Name: text` | ≥ 0.85 | cosine min / p50 / max, bare text | ≥ 0.85 |
|---|---|---|---|---|---|
| contradiction | 20 | 0.882 / 0.934 / 0.982 | 20 | 0.830 / 0.911 / 0.961 | 19 |
| compatible (same person, other topic) | 20 | 0.863 / 0.892 / 0.932 | **20** | 0.795 / 0.846 / 0.892 | 9 |
| paraphrase (not a contradiction) | 8 | 0.917 / 0.970 / 0.981 | 8 | 0.899 / 0.959 / 0.972 | 8 |

  Every compatible pair is ≥ 0.85, and the ranges of contradictions and compatible pairs overlap;
  paraphrases sit highest. With e5, **no absolute cosine separates contradiction from "same person,
  another topic"**, and cosine ranks paraphrase above contradiction. (20+20+8 pairs written by me: an
  illustration, not a calibration set.)

## 4. Threshold policy options

Constraint common to all: cosine measures topical similarity, not contradiction. Any cosine rule only
selects *candidates* for the owner's digest; precision depends on how many same-entity facts are
on-topic. The policy choice is about digest volume vs. recall of real conflicts.

**A. Per-model absolute value, stored with the model.** Put `reconcile_min_cosine` (and
`pointer_min_cosine`) into the weight file header `meta` at conversion (format 4 already carries
pooling and prefixes) or into a table keyed by the model id; `ulei.toml` keeps an override. Value
chosen offline on a public calibration set so that unrelated same-entity pairs exceed it with a
target rate (e.g. ≤ 1 %). For e5-small with name prefix that is ≈ 0.94 (5 % of facts flagged on Tatoeba named, 0.923 on the synthetic set) or ≈ 0.95 (1 %); on bare vectors ≈ 0.88 / 0.91 [measured, `scripts/sweep.py`].
+ Simple, explainable, one number per model, survives model swaps (E12a `replace_model`).
− Still an absolute cutoff: per-entity density, text length and the name prefix shift the scale;
  at a cutoff that keeps unrelated pairs out, many real contradictions (probe median e5 named: 0.934, so roughly half of them fall below 0.94) are
  also lost.

**B. Calibrated relative score (null-distribution quantile), stored with the model.** At conversion
(or at first start) embed a fixed public null set and store its cosine quantiles; the rule becomes
"cosine above the q-quantile of unrelated pairs" (e.g. q = 0.999) or a z-score. Equivalent to A for a
single model but derived automatically and portable to the next model without a human picking a
number; can be made length-aware (separate quantiles by token count).
+ No hand tuning per model; auditable.
− Needs a shipped null set (public text, a few KB of numbers); still blind to the entity's own
  density.

**C. Rank/margin within the entity.** Flag only when the best rival stands out from the entity's own
background: `cos(best) − median(cos to the entity's other facts) ≥ δ`, or best − second-best ≥ δ, with
an absolute floor; or cap the digest to the top-N most similar pairs per night.
+ Adapts to the name prefix, the corpus and the model; volume is bounded by construction.
− Small entities (< 3 facts) have no background; δ still needs calibration; harder to explain in the
  digest; a fact that restates a frequent topic is never flagged.

Orthogonal fix that helps all three: reconcile on vectors **without** the entity-name prefix (the
entity filter already guarantees "same person"), or subtract the name's contribution. Measured above:
synthetic 1 276 → 2 046, Tatoeba 788 → 2 735 flagged at 0.85 (bare → named). It costs a second vector per fact (or changes retrieval if applied globally).

**Recommendation** [inferred]: Treat the threshold as **data that belongs to the model** and stop treating it as a product constant.
Combine A and B: store the value with the model (header `meta` or a table keyed by model id; the toml
key stays as an override). Derive it at conversion by B's procedure, a fixed quantile of a shipped
public null set (e.g. the 1 % per-fact flag rate on named short sentences). Add a per-night cap on
`contradiction` items as a safety net, the cheap part of C.
For the current e5 default this means ≈ 0.95 on the present name-prefixed vectors. Expect it to miss
many real contradictions (probe AUC contradiction-vs-compatible 0.93 for e5 vs 0.99 for bge-m3). If
reconciliation should stay useful with e5, the owner should also weigh reconciling on name-less vectors
(the entity filter already guarantees "same person"). Longer term, a contradiction check that does not
rest on cosine alone (an NLI or LLM step in the night process on the few top candidates) is the only
way to tell a paraphrase from a contradiction. Cosine ranks paraphrases highest with both models.
Until the owner decides, the cheapest safe interim change is a model-aware default: 0.85 for bge-m3,
≈ 0.95 for e5-small. That is a policy change, so I have not implemented it.

## Not verified

- The Rust `onnx.rs` binary itself on e5 (I used Python onnxruntime 1.32 with the same graph and recipe;
  CI pins ORT 1.28). Differences between ORT versions on the same graph are expected to be far below
  the helper/ort-q gap but were not measured.
- RRF order in the simulation (upper bound; matches E12a to 0.5 %).
- bge-m3 on the synthetic corpus and on Wikipedia (only Tatoeba and the probe pairs, for time); bge-m3 bare-text runs.
- Real owner data (by rule): the density of on-topic facts per entity in a real garden is unknown,
  and it decides how many digest items any threshold produces.
- No timing figures were taken (shared host).
