# E2 of ADR-0071: text → token ids in the Rust engine (e5-small; bge-m3 tokenizer only)

Date 2026-11-25. Commits on `spike/encoder-e5-small`: **74cffff** (code), **c475c7b** (ADR). Not pushed.

Host: pilot host, KVM, Intel Xeon (Skylake, IBRS), 3 vCPU, kernel 6.8.0-149-generic, rustc 1.100.0.
Reference: `venv` with tokenizers 0.23.3, transformers 5.24.1, sentencepiece 0.2.3.
Weight file: `models/e5-small-int8/e5-small-b32-e2.uiw`, 127 294 672 B,
sha256 `0d8a51eb6c520bebc9cceef125ea2f1fcabce20023dc433432d11c95a27ab813` (deterministic: second conversion identical).
Scripts and raw outputs: `e2/` (`make_sets.py`, `make_edge.py`, `ref_ids.py`, `compare.py`, `retrieval.py`,
`d/run.sh`, `gen_grapheme_table.py` = `scripts/e2_gen_grapheme_table.py`, `tok_old.rs` = temporary harness, not committed).

## Finding: how the current helper tokenizes

- `crates/garden/src/embed/tokenizer.rs` (feature `onnx`, ADR-0045 §2): reads `tokenizer.json` at run time;
  normaliser = `spm_precompiled 0.1.4` (`Precompiled::normalize_string`), then its own collapse of runs of
  spaces, Metaspace (`▁` prepended, split before each `▁`), own Unigram Viterbi (unk = min − 10, fused),
  `<s> … </s>` around ≤ 510 pieces. Work bound: reads only the first `4 × 511 × 48` bytes and segments words
  in 1024-byte windows; literal special tokens are not split out.
- Prefixes: none — the ONNX helper is bge-m3 with raw text. `query`/`passage` arrives in the pipe request
  (ADR-0047 §2), the `Embedder` impl decides; nobody adds `query: `/`passage: ` today.
- It reproduces the **`tokenizer.json` pipeline (A)** = `tokenizers.Tokenizer.from_file`, *not* what
  `transformers` 5 `AutoTokenizer` (B) runs. transformers 5.24's `XLMRobertaTokenizer` rebuilds the pipeline in
  code: charsmap only, `WhitespaceSplit` + `Metaspace(always)` — trailing / repeated whitespace produces no
  `▁` piece. The golden dumps, `quant_sim.py`, E4 inputs all used B. `freq_order.py`/`table_paging.py` used A.
- Measured (old helper's tokenizer, via a temporary example, vs A): 0 mismatches on golden, synthetic, wiki,
  edge; 42 of 16 177 adversarial (36 literal special tokens, 6 words > 1024 bytes → window cut); 9 566 of
  20 000 random strings (all contain literal `<mask>`/`<s>`).

## Pipelines differ (measured, texts with differing ids)

| set | A ≠ B | B ≠ SentencePiece C++ |
|---|---|---|
| golden 16 | 1 | 0 |
| synthetic 664 | 288 (passages ending in `\n` → extra `▁`) | 0 |
| wiki 283 844 | 0 | 5 |
| adversarial 16 177 | 225 | 2 271 |
| edge 178 | 43 | 26 |
| fuzz 20 000 | 4 409 | not run |

Implemented both: `Pipeline::WhitespaceSplit` (B, converter default) and `Pipeline::CollapseSpaces` (A).

## (a) Ids vs reference — measured

Reference B = `AutoTokenizer(model_dir)(text, truncation=True, max_length=512)`; Rust = `tokenize_probe` on the
weight file. Texts are as the model gets them (prefix included where the source has it).

| set | texts | ids (ref) | mismatching |
|---|---|---|---|
| golden (prefixed_text) | 16 | 1 772 | **0** |
| synthetic `texts.json` | 664 | 45 113 | **0** |
| wiki: MIRACL ru/en docs-0+docs-3 paragraphs (`passage: `) 64 286 + their sentences (`query: `) 219 558 | 283 844 | 14 045 569 | **0** |
| adversarial (control/NUL/C1, zero-width, bidi, all White_Space chars, combining/NFD/Hangul jamo/Indic, 3 000 random non-NFKC chars, emoji ZWJ/skin/flags/keycaps, CJK/Arabic/Hebrew/Thai/Devanagari/…, U+FFFD/nonchars/PUA, literal special tokens, `▁`, words up to 100 000 B, empty) | 16 177 | 111 569 | **0** |
| truncation edge (untruncated 495–525 ids, 6 shapes incl. whitespace, `<mask>`, emoji, long tail word) | 178 | 78 646 | **0** |
| fuzz: random strings over 16 code-point pools + specials | 20 000 | 532 401 | **0** |
| **total** | **320 879** | **14 815 070** | **0** |

Also 0 mismatches on every set for: `CollapseSpaces` vs A (14 820 507 ids); bge-m3's `tokenizer.json`
(`<mask>` lstrip) built in memory vs bge-m3 `AutoTokenizer`. No residual mismatch class; no special casing.
In-repo ignored test `tokenizer_parity` re-ran all 300 879 (non-fuzz) cases: 0 mismatches.

## (e) Fuzz — measured

Unit tests: 12 000 random strings on a hand-made tokenizer (both pipelines, max 512/6/3), 20 000 random
corruptions of a section, every truncation of a file — no panic. Ignored test on the real file: 200 000 random
texts (24.3 M ids), all ids < vocab, 2 ≤ len ≤ 512.

## (b) End to end — measured

- Golden int8 test: tokenizer gives each case's dumped `input_ids` (16/16); `embed_text` bit-identical to
  `forward(ids)` (16/16); min pooled cosine vs PyTorch fp32 0.999562 (unchanged).
- 116 probe inputs (E4 set): vectors text-in (`mem_probe` with strings, `tokenize_probe --embed`) byte-identical
  to ids-in (Python ids), 3 runs each.

## (c) Retrieval, Rust engine text-in vs PyTorch fp32 — measured

Protocol of `quant_analyze.py`: 144 docs pool, 340 queries, paired cluster bootstrap 2000 (seed 0).

| | R@1 | R@3 | R@10 | MRR |
|---|---|---|---|---|
| PyTorch fp32 | 59.71 | 76.18 | 89.71 | 70.06 |
| Rust int8 (text in) | 59.12 | 76.18 | 90.00 | 69.69 |

ΔR@3 **+0.00 [+0.00, +0.00]** (no query's hit@3 changed; interval degenerate), ΔMRR −0.38 [−0.88, 0.00],
top-3 lists changed 32/340, gold rank changed 33. Within ±2 → recall half of E3 passes. For comparison
(same script): simulated full-Ag32 ΔR@3 +0.29 [+0.00, +0.88]; ORT int8 −0.29 [−3.24, +2.65]. Pooled cosine
664 texts vs fp32: min 0.999600, median 0.999779. Not run: 10k-filler pool. (Vectors computed while clippy ran;
does not affect values.)

## (d) Costs — measured unless marked

Release build (`ulei-infer` opt-level 3, gnu, AVX2, one thread). Load during the campaign: loadavg 0.7–1.2,
total busy 1.31 vCPU of which ~1 is the probe → other ~0.3 vCPU; steal 0.91 s over 93 s.

- Tokenisation, 116 E4 texts, median of 21 rounds per text: median **114 µs/text**, **4.4 µs/id**, max 2.5 ms
  (512-id text); all 116: 39.3 ms vs embed 11.72 s → **0.34 %**. 664 synthetic: median 88 µs/text, 3.8 µs/id.
- File: +6 820 176 B (120 474 496 → 127 294 672). Section: trie 177 152, strings 60 383, piece bytes 2 581 345,
  offsets 1 000 012, ids 1 000 008, scores (f64) 2 000 016, + alignment/header.
- Start-up warm, 10 spawns each: bound 2.3–3.4 ms (ids) / 2.3–3.1 ms (text); first vector of an 8-token query
  18.7–26.1 ms / 18.7–23.8 ms from spawn (E5: bound 2.2–2.4, first vector 34–35 ms — the E5c build is faster).
- After 116 inputs (3 runs, identical): RSS 51.6 MiB ids-in / 56.7 MiB text-in; anonymous 3.7 / 3.4 MiB; clean
  file pages 45.3 / 50.6 MiB; peak anonymous 8.5 / 8.3 MiB. Tokenizer section resident 5.5 of 6.5 MiB
  (binary search + 64 KiB fault-around). E4: RSS 51.2, anon 3.5, clean 45.0 MiB.
- `ulei-garden-embed` (release, gnu, `--features onnx`): 658 400 → 694 312 B (+35 912, converter only).
  Encode path in a forward-pass garden example: +27 104 B (465 056 → 492 160) = expected E6 growth [inferred].

## Format change

Container `ULEIINFW` version 1 → 2 (adds `u8`, `f64`); v1 refused: "format version 1, expected 2: the file
predates the tokenizer section (ADR-0071 E2); convert the model again". BERT meta format
`ulei-infer/bert-int8/2`. Section: tensors `tokenizer.{charsmap.trie, charsmap.strings, pieces.bytes,
pieces.offsets, pieces.ids, pieces.scores}`, `meta.tokenizer`, `meta.source.tokenizer_sha256`.
CLI: `--tokenizer FILE` (default checkpoint/tokenizer.json), `--tokenizer-pipeline`, `--max-tokens` (512).

## Deviations / not settled

- ADR §1 put the tokenizer inside `bert`; followed the architect: module `text` (feature `text`, `bert` enables it).
- Reference ambiguity (A vs B) → both implemented, default B; E6 choice = ADR open question 10.
- Prefix: engine takes prefixed text; proposal to store prefixes in the header = open question 11.
- File now over "≤ 120 MB" in both units (OQ9 updated).
- Not implemented: added tokens with `single_word` / `normalized=true` (refused at conversion; not used by
  these checkpoints).
- Third-party notices added (`hf-tokenizers` Apache-2.0, `unicode-segmentation` MIT + Unicode licence) — owner
  to confirm that's the wanted treatment.
- Exact Viterbi on a whitespace-free run allocates 24 B per byte of it (bounded by input length) [inferred].
- Not run: bge-m3 E1 (no safetensors); aarch64 runtime; 10k-filler retrieval; `ci.broad_check` as a whole.
