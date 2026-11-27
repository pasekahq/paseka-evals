# E2 follow-up: tokenizer pipeline A against B, product effect (e5-small int8, Rust engine)

Date 2026-11-25. Owner decision (given with the task): pipeline B (`whitespace-split`) is the engine's. This report
measures what the choice costs. Engine code unchanged (HEAD `c475c7b`).

Host: KVM guest, Intel Xeon Skylake (IBRS), 3 vCPU, AVX2 + AVX-512, 1 thread per core; kernel 6.8.0-149-generic.
Load average (1/5/15 min) before the embedding runs 1.23 0.57 0.59, after 0.38 0.20 0.49. Timings not taken.

Weight files (e5-small, int8, `--act-block 32`, same token order and flags): B = `models/e5-small-int8/e5-small-b32-e2.uiw`
(re-converted: sha256 `0d8a51eb...ab813`, identical to the E2 file); A = `models/e5-small-int8/e5-small-b32-e2-A.uiw`
(`--tokenizer-pipeline collapse-spaces`, sha256 `6f7cfd14...83821`, same 127 294 672 B). Vectors: `tokenize_probe --embed`, text in.
B vectors are byte-identical to the E2 run (`e2/vec/synthetic.f32`).
Scripts: `scripts/e2_ab_spm.py`, `scripts/e2_ab_minimal.py`, `scripts/e2_ab_retrieval.py`; outputs `e2/ab/`.
Everything below is measured unless marked [inferred].

## 1a. Original SentencePiece against A and B

Reference: `sentencepiece` 0.2.3 on `sentencepiece.bpe.model`, ids mapped as fairseq does (`<s>`=0, `</s>`=2, spm unk -> 3, other
spm id + 1), cut to 510 pieces + specials. A = `tokenizers` on `tokenizer.json`, B = transformers 5 `AutoTokenizer`; both truncated at 512.
Texts as the model gets them (prefix included).

| set | texts | SP = A | SP = B | A differs from B |
|---|---|---|---|---|
| synthetic (`texts.json`, E2 prefixes) | 664 | 376 | **664** | 288 |
| Wikipedia, random sample (seed 0) of the E2 set | 20 000 | 20 000 | **20 000** | 0 |

The 288 are exactly the texts ending in a newline: A adds a trailing `▁`, SentencePiece does not.

B is not identical to SentencePiece everywhere. From the full E2 sets (`e2/refs/B` against `e2/refs/C`, the sample above has none):

| class | count | minimal example | what happens |
|---|---|---|---|
| near-tie in the unigram segmentation, long Cyrillic text | 5 of 283 844 Wikipedia texts (0 of the 20 000 sample) | `... «тройных асов» ...` in a 63-token sentence: B `▁ас ов`, SP `▁а сов`; the word alone gives `▁ас ов` in both | the two segmentations score -20.784374 and -20.784435 (gap 6e-5); the flip appears only inside a long text. Cause [inferred]: SP sums scores in float32, `tokenizers` in f64. Both A and B differ from SP here. |
| literal special token in text (`<mask>`) | 14 of 26 edge texts; 65 of 2 271 adversarial | `<mask>` | B makes the single id 250001, SP spells it out (`<`, `ma`, `sk`, `>` pieces) |
| Hangul jamo | adversarial only | `ㄱㅏ`, decomposed `가` | B: `▁` + two jamo pieces, SP: one syllable piece |
| stacked or compatibility-mapped chars with combining marks | adversarial only | `é` + second acute, `Ⅳ` + acute | ids differ: B drops the extra acute, other cases map differently |
| C1 control U+0085 | adversarial only | `\x85` | B: nothing (`<s> </s>`), SP: `▁` + a piece |

Adversarial total (E2): 2 271 of 16 177 texts differ B/SP (65 with literal special tokens, 15 with whitespace at an edge, 2 191 other: random
non-NFKC characters, control and mark sequences; not natural text). Minimal examples come from a shrink on the first 400 of them
(`scripts/e2_ab_minimal.py`, printed, not stored; it was cut at 25 distinct minimal texts per set, so the list of classes is not exhaustive). Synthetic and sampled Wikipedia: no difference. The edge set's 26 are the `<mask>` and long-word ones.

## 1c. Product effect on the synthetic set (664 texts)

(iii) Where the asymmetry comes from:

| | count | end in whitespace | ids differ A/B |
|---|---|---|---|
| pool documents | 144 | 144 (all end in `\n`) | 144 |
| queries (340 = 170 questions x ru/en) | 340 | 0 | 0 |
| other texts of the 664 (the other-language side of the documents) | 180 | 144 | 144 |
| all 664 | 664 | 288 (all end in `\n`, none in `\n\n`) | 288 |

Every changed text is a passage ending in a newline. No query changes.

(i) Texts with ids differing, A vector against B vector (cosine): 288 texts, **min 0.996815, p5 0.998273, median 0.999411**, max 0.999940.
The 376 other texts are bit-identical (cosine 1).

(ii) Retrieval, protocol of E2/E3 (144 documents, 340 queries, paired cluster bootstrap by question, 2 000 resamples, seed 0).
Differences against docs B + queries B:

| index + queries | R@1 | R@3 | R@10 | MRR | dR@3 [95 %] | dMRR [95 %] | top-3 lists changed | gold rank changed |
|---|---|---|---|---|---|---|---|---|
| docs A + queries A | 58.53 | 75.59 | 90.29 | 69.50 | -0.59 [-2.06, +0.88] | -0.19 [-1.10, +0.76] | 51 / 340 | 55 |
| docs B + queries B | 59.12 | 76.18 | 90.00 | 69.69 | 0 | 0 | 0 | 0 |
| docs A + queries B (old index, new pipeline) | 58.53 | 75.59 | 90.29 | 69.50 | -0.59 [-2.06, +0.88] | -0.19 [-1.10, +0.76] | 51 / 340 | 55 |

Rows 1 and 3 coincide because no query changes. Both intervals contain 0 and lie within E3's +-2 points on R@3 except the lower end of
dR@3 (-2.06, 0.06 over). B+B equals the E2 run (59.12 / 76.18 / 90.00 / 69.69).

## Reading

- On this synthetic set the pipelines differ only for passages ending in whitespace; the effect on retrieval is not distinguishable from zero
  (one question in 170 moves R@3 by 0.59 points) and 15 % of top-3 lists reorder.
- The synthetic set is not the stored data: the 664 are generated with a trailing newline on every document, 0 of 20 000 sampled Wikipedia
  paragraphs and sentences differ. How common trailing whitespace is in Пасека's real notes is not measured here [not run].
- Not run: real stored texts, bge-m3, the 10k-filler pool, the full adversarial shrink beyond 400 differences.
