# E3/E4 pre-study: int8 scheme simulation and token-table paging (ADR-0071)

Model multilingual-e5-small (BertModel, 12 × 384, 12 heads × 32, FFN 1536, mean pooling, `query: ` / `passage: `;
embedding table 250 037 rows, tokenizer vocabulary 250 002 pieces, the last 35 rows are never addressed).
Synthetic corpus only. Timings are not results (shared 3 vCPU host, load 4–6 during the runs).

## Host and versions
- CPU: Intel Xeon Processor (Skylake, IBRS), 3 vCPU, flags include avx2 avx512f/bw/dq/vl (no VNNI); RAM 7.8 GiB, shared.
- python 3.12.3, torch 2.15.0+cpu (1 thread), transformers 5.24.1, numpy 2.5.5, safetensors 0.8.0, tokenizers 0.23.3, onnxruntime 1.32.0.
- Scripts: `scripts/quant_sim.py` (forward pass + schemes + runs), `scripts/quant_analyze.py` (tables, retrieval, bootstrap),
  `scripts/act_outliers.py`, `scripts/ort_embed.py` (published `model_quantized.onnx` on the same texts, for reference),
  `scripts/table_paging.py` (Experiment B). Raw results: `reports/quant-sim/` (`pooled-<cfg>.npy` [664,384] in the row order
  of `texts.json`, `cos-<cfg>.npy`, `layerr-<cfg>.npy` [664,13], `ranks-<pool>-<cfg>.npy`, `filler10k-<cfg>.npy`,
  `analysis.json`, `paging.json`, `act_outliers.json`, `verify.json`, `vocab_check.json`).

## Setup
- Texts (664): the 144 docs in ru and en as `passage: ` + the garden-eval file body of build.py
  (`# title`, `date · type`, text; 34–203 tokens), and the 188 questions in ru and en as `query: ` (8–29 tokens).
  Truncation 512 (never reached: max 203). Note: the sibling E0 baseline embedded the doc text without title/date line,
  so its absolute recall numbers differ slightly; the ORT-int8 row here is recomputed on these exact texts.
- Own forward pass verified against `transformers.AutoModel` fp32 on all 664 texts: pooled cosine min 0.99999976
  (≥ 0.999999 required), every layer max |Δ| ≤ 6.8e-6.
- One text per forward, no padding; mean over all tokens, L2 norm.

## Scheme definitions (all simulate integer arithmetic exactly)
- Rounding: round half away from zero (Rust `f32::round`) of x / s, clamp to [−127, 127], s = absmax / 127 (s = 1 if absmax = 0).
- Integer GEMM: integer-valued operands multiplied in fp32 with partial sums < 2^24 (exact), K = 1536 split into
  1040-wide chunks summed in fp64; |acc| < 2^31 asserted → identical to int32 accumulation. Output = acc · s_x[row] · s_w[col] + bias (fp32).
- **W** (ADR §2): the 72 Linear weights (Q, K, V, attention output O, FFN in, FFN out), symmetric int8, one fp32 scale per
  output channel. Variant **Wtensor**: one scale per weight matrix. With W but without A, the GEMM uses the dequantised weights in fp32.
- **A** (ADR §3): every Linear input quantised at run time, one scale per row (token vector) = max |x| of the row.
  Variants: **Aseq** one scale per sequence (whole [T,K] input); **Aclip999 / Aclip99** per row, scale = 99.9th / 99th
  percentile of |x| in the row (values above clamp); **Ag64 / Ag32** (added after the first run) per row AND per block of
  64 / 32 consecutive input channels: int32 partial sum per block, scaled by that block's s_x in fp32, then by s_w.
  Q, K and V share one quantised input.
- **T**: token embedding table int8, one fp32 scale per row (max |row|). Position and token-type embeddings, LayerNorm,
  biases, softmax, GELU (erf), Q·Kᵀ and P·V in fp32 always.
- **full** = W + A + T = the ADR scheme. Probes: `full-fp32<group>` keeps both W and A of a group fp32
  (qk = Q and K; vo = V and O; v; o; ffn_in; ffn_out); `full-fp32L0/L11` keeps a whole layer fp32;
  `full-A32<group>` keeps int8 weights but fp32 activations (W8A32) for that group.
- ORTint8: published `onnx/model_quantized.onnx` (dynamic per-tensor uint8 activations, per-channel int8 weights,
  uint8 per-tensor embedding tables), ORT 1 thread — today's engine, for reference.
- Per-layer error: ‖h_q − h_fp32‖_F / ‖h_fp32‖_F of the [T,384] hidden state after embeddings (E) and after each layer, mean over the 664 texts.

## Retrieval protocol
Dense only, dot product of normalised vectors. Docs indexed in their original language (the `mix` corpus of build.py);
each of the 170 answerable questions asked in ru and en = 340 queries (18 `none` questions excluded); same-lang = every
gold doc in the query language. Hit@k if any gold doc in top k ("recall@k"), MRR from the best-ranked gold doc, in points.
Pools: 144 docs; 144 docs + 10 000 filler records (`filler.py world.json 10000 … 7`, each in its original language).
Fillers embedded only with fp32, full and ORTint8 (fp32 pass 18 min, full pass 18 min on this host), so the 10k pool has only those rows.
Bootstrap: 2000 resamples of the 170 question ids (ru and en versions of a question stay together), 95 % percentile
interval of ΔR@3 vs fp32. One question unit = 0.29 points, one question id = 0.59 points.

## Answers

> **Updated after the addendum (end of this file).** The recommendation below changes: activation scales per row **and per
> block of 32 input channels** for both e5-small and bge-m3; acceptance "min pooled cosine vs PyTorch fp32 ≥ **0.997** on every
> text incl. 512-token inputs" for both (e5-small additionally ≥ 0.999; bge-m3 median ≥ 0.998). e5-small is fine on long inputs
> (B = 64 min 0.99968 at 256–512 tokens); bge-m3 is far more sensitive (per row min 0.976 ≈ ORT; B = 64 0.99707; B = 32 0.99799;
> weights alone 0.99865), so 0.999 is not reachable for bge-m3 with int8. In the 10k pool B = 64 keeps recall within resolution
> (ΔR@3 −1.47 [−3.24, +0.29]). Answers (1)–(3) below are the first-session state for e5-small on texts ≤ 203 tokens.

**(1) Is "pooled cosine ≥ 0.999 vs fp32 on every text" attainable by the ADR scheme?** No, not as written.
The full ADR scheme (per-channel W8, per-row A8, per-row T8) gives min 0.99830, p1 0.99841, median 0.99904, mean 0.99903;
**301 of 664 texts are below 0.999** (on the 10k filler: min 0.99853, 199 of 10 000 below). It is five times closer to fp32
than today's ORT int8 (min 0.99128, median 0.99600). The error is from activations: W alone gives min 0.99978, T alone 0.99999,
W+T 0.99976; W+A 0.99823 ≈ full. The other variants are worse, not better: per-tensor W min 0.979, per-sequence A min 0.972,
clipped A (99.9 %) 0.932 and (99 %) 0.753 — clipping destroys the few large channels that carry the signal; never clip.
Cheapest variants that pass 0.999 on every text:
- **full-A32vo** (V and O weights int8, their inputs fp32): min 0.99903 — passes by a hair; **full-fp32v** min 0.99911.
- **full-Ag64** (per-row, per-64-channel activation scales, everything int8): min 0.99950, p1 0.99953, mean 0.99970;
  **full-Ag32**: min 0.99960. These keep every GEMM integer; the kernel cost is one fp32 FMA per (row, block, output)
  — K/64 = 6 (24 for FFN out) extra scale steps per output instead of 1.
Recommended acceptance: keep the 0.999 bound on every text but specify the scheme as per-row **per-64-channel-block**
activation scales (margin 0.0005 over the bound on this set); alternatively, with the ADR's per-row scales,
lower the bound to **min ≥ 0.998 and median ≥ 0.999** (observed min 0.9983 / median 0.9990, still far above ORT's 0.991).
A per-text min bound with 0.0003 of margin (A32vo) would be fragile on unseen text.

**(2) Which layers/operands must stay fp32 or need a better scheme?** No layer by itself: keeping layer 0 or layer 11 fp32
changes min cosine by ≤ 0.0003 (0.99833 / 0.99857) and per-layer error grows steadily (full: 0.015 after embeddings,
0.021 after L0 → 0.05–0.06 at L8–L11), i.e. it accumulates across all layers rather than coming from one. By operand group
(min cosine with the group fp32): Q/K 0.99819 (no gain), FFN out 0.99830, FFN in 0.99869, **V/O 0.99915** — of which
**V's input** (the LayerNorm output, shared with Q and K) is the one: fp32 V → 0.99911, fp32 O → 0.99825. Q/K tolerate int8
because softmax is robust to small score noise; V's errors pass straight into the residual stream. The LN outputs feeding
Q/K/V and FFN in have stable outlier channels (channel 146 in layers 1–4, channel 15 in layers 5–10 is the row max in
20–89 % of rows; max/rms 5–10), the GELU outputs feeding FFN out have max/rms 11–17 (SNR of per-row int8 only 29–33 dB vs
37–41 dB elsewhere). Block-wise scales isolate those channels and fix the whole network uniformly (per-layer error at L11
0.025–0.029 instead of 0.051); that is the better scheme. Weights need per-channel scales (per-tensor is 10× worse);
the int8 table is harmless (T alone ≥ 0.99999).

**(3) Is recall preserved; is "±0.5 points" resolvable?** On the 144-doc pool every int8 config with sane scales is within
the noise: full ΔR@3 −0.29 [−1.47, +0.88], ΔMRR +0.15; Ag64 +0.59 [0, +1.47]; Ag32 +0.29 [0, +0.88]; ORT int8 −0.29
[−3.24, +2.65], ΔMRR −1.97. 63 of 340 queries change their top-3 set under full (29 with Ag32, 136 with ORT int8).
With 10 000 fillers competing: fp32 R@3 63.53 / MRR 59.13; full 62.06 / 57.91 (ΔR@3 −1.47 [−2.94, 0.00], 147 queries
change top-3, losses mostly cross-language: R@3 55.1 → 52.8); ORT int8 64.12 / 57.63 (ΔR@3 +0.59 [−2.35, +3.53], 227 change).
So recall is preserved within the resolution, but **±0.5 points is not resolvable on this set**: one question = 0.59 points,
and the paired 95 % intervals are 1–3 points wide for the ADR scheme and ~6 points wide vs ORT. The E3 criterion should be
"ΔR@3 and ΔMRR 95 % CI vs fp32 includes 0 and lies within ±2 points" on this set, or the set must grow by ~10× (≥ 1700
question ids) for ±0.5 to be testable. Comparing to ORT int8 (as the ADR says) adds ORT's own larger noise; compare to fp32.

**(4) Table paging.** e5-small and bge-m3 tokenizers are identical (all 250 002 piece → id pairs coincide), so one
frequency order serves both. Whole table = 91.6 MiB (R = 384) / 244.2 MiB (R = 1024).
- Template text saturates: the synthetic corpus touches 6 575 ids, +100k fillers only 6 659 → 5 228 pages = 20.4 MiB (22 %) /
  23.2 MiB (9.5 %). This is NOT representative (fillers are templates).
- Real text: 15.9 MB of ru+en Wikipedia passages (MIRACL) touch 41 549 ids → **69.9 MiB of 91.6 (76 %)** for e5-small,
  115.3 of 244.2 MiB (47 %) for bge-m3, in checkpoint order. So "the table is mostly never paged in" is **false for e5-small**
  after indexing a few MB of real bilingual text (rows of seen tokens are scattered over most pages); it holds only for bge-m3's wider rows roughly by half.
- Frequency order (measured on a held-out half, order from a different sample): on Wikipedia half B 66.6 → 30.7 MiB
  (order from half A) / 32.7 MiB (order from a generic MIRACL sample) for R = 384; 105.5 → 53.5 / 56.4 MiB for R = 1024
  (packed floor 13.5 / 35.9 MiB). The hot set shrinks more: 99 % of token occurrences live in 46.2 MiB of pages in
  checkpoint order vs 13.0 MiB with the generic order (R = 384); 74.1 vs 32.1 MiB (R = 1024).
- Recommendation: the converter should re-order table rows by descending frequency from a fixed public ru+en sample
  (shipped as a permutation; ids remapped at tokenisation, deterministic so the SHA-256 identity holds). It halves touched
  table memory (≈ −35 MiB e5-small, ≈ −50 MiB bge-m3 on Wikipedia-like text) and makes the steady-state hot set 3–4× smaller,
  which matters for the bge-m3 clean-RSS budget of ≤ 350 MB with ~300 MB of int8 layer weights. Keep the per-row scale
  inline with the row (or in a parallel array ordered the same way) so the scales do not add a scattered 1 MiB array.

## Not done
- ~~Inputs near 512 tokens~~ — done in the addendum (e5-small 3 × 48 texts at 256/384/512; bge-m3 12 at 512).
- Filler embeddings for variants other than fp32 / full / full-Ag64 / ORT int8 (Ag64 added in the addendum; Ag32 not measured).
- Monolingual ru-only / en-only pools (only the mixed pool). bge-m3: simulated in the addendum (fidelity only; no retrieval, no outlier analysis).
- Real personal mail/chat text for paging (only template filler and Wikipedia were available without personal data).

## Experiment A tables

### Pooled cosine vs fp32 (all 664 texts)

| config | min | p1 | p5 | median | mean | #<0.999 | #<0.9999 | min q | min p | min 1-16 tok | min 17-32 tok | min 33-128 tok | min 129-512 tok |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| fp32 | 1.00000 | 1.00000 | 1.00000 | 1.00000 | 1.00000 | 0 | 0 | 1.00000 | 1.00000 | 1.00000 | 1.00000 | 1.00000 | 1.00000 |
| T | 0.99999 | 0.99999 | 1.00000 | 1.00000 | 1.00000 | 0 | 0 | 0.99999 | 0.99999 | 0.99999 | 0.99999 | 1.00000 | 0.99999 |
| W | 0.99978 | 0.99983 | 0.99984 | 0.99987 | 0.99987 | 0 | 647 | 0.99978 | 0.99983 | 0.99979 | 0.99978 | 0.99983 | 0.99983 |
| W+T | 0.99976 | 0.99982 | 0.99984 | 0.99987 | 0.99987 | 0 | 648 | 0.99976 | 0.99980 | 0.99979 | 0.99976 | 0.99983 | 0.99980 |
| W+A | 0.99823 | 0.99845 | 0.99863 | 0.99905 | 0.99903 | 296 | 664 | 0.99823 | 0.99892 | 0.99823 | 0.99855 | 0.99901 | 0.99892 |
| full | 0.99830 | 0.99841 | 0.99861 | 0.99904 | 0.99903 | 301 | 664 | 0.99830 | 0.99890 | 0.99830 | 0.99840 | 0.99890 | 0.99893 |
| full-Wtensor | 0.97931 | 0.98447 | 0.98629 | 0.98974 | 0.98971 | 664 | 664 | 0.97931 | 0.98385 | 0.97931 | 0.98308 | 0.98479 | 0.98385 |
| full-Aseq | 0.97172 | 0.97779 | 0.98143 | 0.98823 | 0.98778 | 664 | 664 | 0.97542 | 0.97172 | 0.97894 | 0.97542 | 0.97357 | 0.97172 |
| full-Aclip999 | 0.93220 | 0.94287 | 0.95306 | 0.96826 | 0.96682 | 664 | 664 | 0.93220 | 0.95094 | 0.93959 | 0.93220 | 0.95558 | 0.95094 |
| full-Aclip99 | 0.75285 | 0.77854 | 0.79606 | 0.84923 | 0.84631 | 664 | 664 | 0.75285 | 0.82331 | 0.75615 | 0.75285 | 0.82331 | 0.83447 |
| full-fp32qk | 0.99819 | 0.99847 | 0.99861 | 0.99905 | 0.99904 | 283 | 664 | 0.99819 | 0.99898 | 0.99819 | 0.99851 | 0.99899 | 0.99898 |
| full-fp32vo | 0.99915 | 0.99927 | 0.99937 | 0.99957 | 0.99956 | 0 | 664 | 0.99915 | 0.99949 | 0.99915 | 0.99917 | 0.99951 | 0.99949 |
| full-fp32ffn_in | 0.99869 | 0.99877 | 0.99888 | 0.99920 | 0.99918 | 147 | 664 | 0.99869 | 0.99908 | 0.99869 | 0.99874 | 0.99908 | 0.99911 |
| full-fp32ffn_out | 0.99830 | 0.99853 | 0.99869 | 0.99916 | 0.99912 | 239 | 664 | 0.99830 | 0.99911 | 0.99830 | 0.99838 | 0.99911 | 0.99914 |
| full-fp32L0 | 0.99833 | 0.99846 | 0.99859 | 0.99906 | 0.99903 | 300 | 664 | 0.99833 | 0.99892 | 0.99833 | 0.99841 | 0.99905 | 0.99892 |
| full-fp32L11 | 0.99857 | 0.99863 | 0.99879 | 0.99915 | 0.99913 | 163 | 664 | 0.99857 | 0.99894 | 0.99857 | 0.99857 | 0.99894 | 0.99894 |
| full-A32ffn_out | 0.99842 | 0.99855 | 0.99868 | 0.99911 | 0.99907 | 253 | 664 | 0.99842 | 0.99900 | 0.99842 | 0.99842 | 0.99900 | 0.99906 |
| full-fp32v | 0.99911 | 0.99927 | 0.99934 | 0.99955 | 0.99955 | 0 | 664 | 0.99911 | 0.99949 | 0.99911 | 0.99918 | 0.99953 | 0.99949 |
| full-fp32o | 0.99825 | 0.99844 | 0.99859 | 0.99904 | 0.99903 | 301 | 664 | 0.99825 | 0.99894 | 0.99825 | 0.99829 | 0.99902 | 0.99894 |
| full-A32vo | 0.99903 | 0.99919 | 0.99930 | 0.99952 | 0.99951 | 0 | 664 | 0.99903 | 0.99944 | 0.99903 | 0.99916 | 0.99949 | 0.99944 |
| full-Ag64 | 0.99950 | 0.99953 | 0.99958 | 0.99970 | 0.99970 | 0 | 664 | 0.99950 | 0.99965 | 0.99950 | 0.99953 | 0.99965 | 0.99965 |
| full-Ag32 | 0.99960 | 0.99967 | 0.99971 | 0.99978 | 0.99978 | 0 | 664 | 0.99960 | 0.99973 | 0.99960 | 0.99966 | 0.99975 | 0.99973 |
| ORTint8 | 0.99128 | 0.99312 | 0.99416 | 0.99600 | 0.99590 | 664 | 664 | 0.99128 | 0.99350 | 0.99232 | 0.99128 | 0.99350 | 0.99401 |

length buckets n: 1-16: 135, 17-32: 241, 33-128: 120, 129-512: 168

### Relative error ‖h_q − h_fp32‖/‖h_fp32‖ after embeddings (E) and each layer, mean over texts

| config | E | L0 | L1 | L2 | L3 | L4 | L5 | L6 | L7 | L8 | L9 | L10 | L11 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| T | 0.0150 | 0.0100 | 0.0084 | 0.0070 | 0.0057 | 0.0048 | 0.0043 | 0.0040 | 0.0037 | 0.0034 | 0.0030 | 0.0033 | 0.0026 |
| W | 0.0000 | 0.0077 | 0.0117 | 0.0144 | 0.0159 | 0.0165 | 0.0180 | 0.0206 | 0.0218 | 0.0215 | 0.0194 | 0.0231 | 0.0190 |
| W+T | 0.0150 | 0.0127 | 0.0146 | 0.0161 | 0.0170 | 0.0172 | 0.0185 | 0.0210 | 0.0221 | 0.0218 | 0.0197 | 0.0234 | 0.0193 |
| W+A | 0.0000 | 0.0187 | 0.0264 | 0.0329 | 0.0396 | 0.0423 | 0.0437 | 0.0470 | 0.0496 | 0.0507 | 0.0496 | 0.0604 | 0.0514 |
| full | 0.0150 | 0.0212 | 0.0279 | 0.0337 | 0.0401 | 0.0427 | 0.0439 | 0.0473 | 0.0498 | 0.0508 | 0.0497 | 0.0605 | 0.0514 |
| full-Wtensor | 0.0150 | 0.1319 | 0.1809 | 0.1687 | 0.1648 | 0.1828 | 0.2150 | 0.2813 | 0.2843 | 0.2654 | 0.2148 | 0.2294 | 0.1805 |
| full-Aseq | 0.0150 | 0.1666 | 0.1825 | 0.1874 | 0.1885 | 0.3073 | 0.3761 | 0.3562 | 0.3300 | 0.3018 | 0.2552 | 0.2705 | 0.2093 |
| full-Aclip999 | 0.0150 | 0.1268 | 0.1438 | 0.1838 | 0.2379 | 0.3327 | 0.3564 | 0.3664 | 0.3832 | 0.3832 | 0.3595 | 0.3916 | 0.3080 |
| full-Aclip99 | 0.0150 | 0.2264 | 0.3184 | 0.4247 | 0.5279 | 0.6351 | 0.6880 | 0.7636 | 0.8383 | 0.9160 | 1.0013 | 1.0782 | 0.6635 |
| full-fp32qk | 0.0150 | 0.0212 | 0.0274 | 0.0330 | 0.0393 | 0.0419 | 0.0432 | 0.0466 | 0.0491 | 0.0501 | 0.0491 | 0.0598 | 0.0508 |
| full-fp32vo | 0.0150 | 0.0211 | 0.0261 | 0.0299 | 0.0340 | 0.0359 | 0.0377 | 0.0404 | 0.0414 | 0.0423 | 0.0422 | 0.0485 | 0.0390 |
| full-fp32ffn_in | 0.0150 | 0.0196 | 0.0251 | 0.0305 | 0.0364 | 0.0377 | 0.0386 | 0.0410 | 0.0434 | 0.0434 | 0.0417 | 0.0521 | 0.0453 |
| full-fp32ffn_out | 0.0150 | 0.0133 | 0.0187 | 0.0236 | 0.0300 | 0.0323 | 0.0322 | 0.0356 | 0.0390 | 0.0413 | 0.0414 | 0.0526 | 0.0464 |
| full-fp32L0 | 0.0150 | 0.0100 | 0.0224 | 0.0308 | 0.0384 | 0.0415 | 0.0430 | 0.0464 | 0.0491 | 0.0502 | 0.0492 | 0.0602 | 0.0513 |
| full-fp32L11 | 0.0150 | 0.0212 | 0.0279 | 0.0337 | 0.0401 | 0.0427 | 0.0439 | 0.0473 | 0.0498 | 0.0508 | 0.0497 | 0.0605 | 0.0493 |
| full-A32ffn_out | 0.0150 | 0.0149 | 0.0211 | 0.0265 | 0.0324 | 0.0345 | 0.0349 | 0.0389 | 0.0423 | 0.0444 | 0.0438 | 0.0553 | 0.0482 |
| full-fp32v | 0.0150 | 0.0212 | 0.0264 | 0.0302 | 0.0343 | 0.0362 | 0.0380 | 0.0408 | 0.0417 | 0.0427 | 0.0425 | 0.0490 | 0.0396 |
| full-fp32o | 0.0150 | 0.0212 | 0.0276 | 0.0333 | 0.0398 | 0.0424 | 0.0437 | 0.0470 | 0.0495 | 0.0505 | 0.0494 | 0.0602 | 0.0511 |
| full-A32vo | 0.0150 | 0.0211 | 0.0263 | 0.0302 | 0.0345 | 0.0364 | 0.0382 | 0.0410 | 0.0420 | 0.0429 | 0.0425 | 0.0495 | 0.0402 |
| full-Ag64 | 0.0150 | 0.0144 | 0.0177 | 0.0207 | 0.0230 | 0.0240 | 0.0252 | 0.0279 | 0.0295 | 0.0298 | 0.0280 | 0.0345 | 0.0291 |
| full-Ag32 | 0.0150 | 0.0137 | 0.0164 | 0.0190 | 0.0207 | 0.0215 | 0.0227 | 0.0252 | 0.0266 | 0.0268 | 0.0249 | 0.0301 | 0.0252 |

### Retrieval (dense, dot product); 340 queries = 170 answerable questions × ru/en (18 'none' questions excluded); docs indexed in their original language


#### Pool: 144 docs

| config | R@1 | R@3 | R@10 | MRR | ΔR@3 vs fp32 [95% CI, cluster bootstrap] | ΔMRR | #queries top-3 set ≠ fp32 | #queries rank of gold changed |
|---|---|---|---|---|---|---|---|---|
| fp32 | 59.71 | 76.18 | 89.71 | 70.06 | +0.00 [+0.00, +0.00] | +0.00 | 0 | 0 |
| T | 59.71 | 76.18 | 89.71 | 69.94 | +0.00 [+0.00, +0.00] | -0.12 | 6 | 12 |
| W | 59.41 | 75.88 | 89.71 | 69.78 | -0.29 [-0.88, +0.00] | -0.28 | 18 | 28 |
| W+T | 59.41 | 76.18 | 89.71 | 69.81 | +0.00 [+0.00, +0.00] | -0.26 | 19 | 25 |
| W+A | 60.00 | 76.18 | 89.71 | 70.36 | +0.00 [-1.18, +1.18] | +0.29 | 57 | 62 |
| full | 59.71 | 75.88 | 90.59 | 70.22 | -0.29 [-1.47, +0.88] | +0.15 | 63 | 65 |
| full-Wtensor | 57.35 | 76.18 | 89.12 | 68.60 | +0.00 [-2.35, +2.35] | -1.46 | 162 | 107 |
| full-Aseq | 55.00 | 75.00 | 89.41 | 66.90 | -1.18 [-5.00, +2.35] | -3.17 | 233 | 133 |
| full-Aclip999 | 49.12 | 64.71 | 82.65 | 60.28 | -11.47 [-15.59, -7.35] | -9.79 | 273 | 166 |
| full-Aclip99 | 6.76 | 13.82 | 26.47 | 14.20 | -62.35 [-67.94, -56.76] | -55.86 | 340 | 319 |
| full-fp32qk | 59.41 | 77.06 | 89.41 | 70.04 | +0.88 [-0.88, +2.65] | -0.03 | 57 | 69 |
| full-fp32vo | 59.41 | 76.18 | 90.59 | 69.91 | +0.00 [-0.88, +0.88] | -0.15 | 48 | 50 |
| full-fp32ffn_in | 59.71 | 76.18 | 90.59 | 70.14 | +0.00 [-1.18, +1.18] | +0.07 | 51 | 67 |
| full-fp32ffn_out | 59.41 | 77.06 | 90.00 | 69.83 | +0.88 [-0.59, +2.35] | -0.24 | 57 | 64 |
| full-fp32L0 | 58.24 | 76.76 | 90.00 | 69.38 | +0.59 [-0.29, +1.76] | -0.68 | 64 | 70 |
| full-fp32L11 | 59.41 | 75.59 | 90.59 | 69.80 | -0.59 [-2.06, +0.88] | -0.26 | 66 | 63 |
| full-A32ffn_out | 59.41 | 76.47 | 90.88 | 70.04 | +0.29 [-0.88, +1.47] | -0.03 | 60 | 59 |
| full-fp32v | 59.41 | 76.47 | 90.59 | 69.97 | +0.29 [-0.59, +1.47] | -0.09 | 41 | 49 |
| full-fp32o | 58.82 | 77.06 | 90.59 | 69.89 | +0.88 [-0.59, +2.35] | -0.18 | 59 | 67 |
| full-A32vo | 60.00 | 76.47 | 90.29 | 70.27 | +0.29 [+0.00, +0.88] | +0.21 | 37 | 52 |
| full-Ag64 | 59.41 | 76.76 | 90.29 | 69.99 | +0.59 [+0.00, +1.47] | -0.07 | 38 | 39 |
| full-Ag32 | 60.29 | 76.47 | 90.00 | 70.34 | +0.29 [+0.00, +0.88] | +0.28 | 29 | 35 |
| ORTint8 | 56.47 | 75.88 | 88.82 | 68.09 | -0.29 [-3.24, +2.65] | -1.97 | 136 | 106 |

Breakdown (R@3 / MRR) for fp32, ORTint8, W+T, full, full-fp32vo, full-A32vo, full-Ag32:

| subset | n | fp32 | ORTint8 | W+T | full | full-fp32vo | full-A32vo | full-Ag32 |
|---|---|---|---|---|---|---|---|---|
| same-lang | 126 | 86.5 / 81.4 | 84.9 / 79.2 | 86.5 / 81.0 | 85.7 / 81.9 | 86.5 / 81.4 | 86.5 / 81.6 | 86.5 / 82.0 |
| cross-lang | 214 | 70.1 / 63.4 | 70.6 / 61.6 | 70.1 / 63.2 | 70.1 / 63.4 | 70.1 / 63.1 | 70.6 / 63.6 | 70.6 / 63.5 |
| exact | 86 | 89.5 / 87.3 | 90.7 / 85.6 | 89.5 / 87.3 | 89.5 / 87.5 | 89.5 / 87.4 | 89.5 / 87.3 | 89.5 / 87.3 |
| morph | 76 | 80.3 / 73.3 | 80.3 / 70.4 | 80.3 / 73.3 | 80.3 / 72.9 | 81.6 / 74.1 | 81.6 / 74.0 | 80.3 / 74.0 |
| paraphrase | 104 | 61.5 / 54.6 | 61.5 / 52.2 | 61.5 / 53.9 | 59.6 / 54.1 | 60.6 / 53.2 | 61.5 / 54.3 | 61.5 / 54.7 |
| temporal | 74 | 77.0 / 68.4 | 74.3 / 67.7 | 77.0 / 68.2 | 78.4 / 70.1 | 77.0 / 68.8 | 77.0 / 69.0 | 78.4 / 68.9 |
| q-ru | 170 | 80.6 / 77.2 | 80.6 / 75.1 | 80.6 / 76.7 | 79.4 / 77.3 | 80.6 / 77.0 | 81.2 / 77.2 | 80.6 / 77.5 |
| q-en | 170 | 71.8 / 63.0 | 71.2 / 61.1 | 71.8 / 62.9 | 72.4 / 63.1 | 71.8 / 62.9 | 71.8 / 63.4 | 72.4 / 63.2 |

#### Pool: 144 docs + 10k filler

| config | R@1 | R@3 | R@10 | MRR | ΔR@3 vs fp32 [95% CI, cluster bootstrap] | ΔMRR | #queries top-3 set ≠ fp32 | #queries rank of gold changed |
|---|---|---|---|---|---|---|---|---|
| fp32 | 52.65 | 63.53 | 69.12 | 59.13 | +0.00 [+0.00, +0.00] | +0.00 | 0 | 0 |
| full | 51.18 | 62.06 | 68.53 | 57.91 | -1.47 [-2.94, +0.00] | -1.22 | 147 | 128 |
| ORTint8 | 49.71 | 64.12 | 69.12 | 57.63 | +0.59 [-2.35, +3.53] | -1.50 | 227 | 152 |

Breakdown (R@3 / MRR) for fp32, ORTint8, full:

| subset | n | fp32 | ORTint8 | full |
|---|---|---|---|---|
| same-lang | 126 | 77.8 / 73.7 | 78.6 / 73.0 | 77.8 / 74.1 |
| cross-lang | 214 | 55.1 / 50.6 | 55.6 / 48.6 | 52.8 / 48.4 |
| exact | 86 | 86.0 / 83.8 | 86.0 / 82.1 | 84.9 / 82.1 |
| morph | 76 | 64.5 / 57.6 | 64.5 / 57.0 | 60.5 / 55.9 |
| paraphrase | 104 | 41.3 / 38.8 | 43.3 / 36.2 | 41.3 / 36.8 |
| temporal | 74 | 67.6 / 60.7 | 67.6 / 60.0 | 66.2 / 61.6 |
| q-ru | 170 | 73.5 / 70.7 | 74.1 / 68.8 | 74.1 / 70.1 |
| q-en | 170 | 53.5 / 47.6 | 54.1 / 46.5 | 50.0 / 45.7 |

Filler 10k, full scheme vs fp32 pooled cosine: min 0.99853, p1 0.99896, median 0.99925, #<0.999 199

### Activation outliers of Linear inputs (fp32, 40 texts; scripts/act_outliers.py)

| layer | input | max/rms | top channel (share of rows) | per-row int8 SNR mean / p5 dB | max abs |
|---|---|---|---|---|---|
| 0 | qkv | 4.9 | 87 (43%) | 40.0 / 32.9 | 4.0 |
| 0 | o | 5.8 | 245 (17%) | 37.7 / 35.1 | 2.1 |
| 0 | fi | 5.8 | 87 (34%) | 38.8 / 31.3 | 19.7 |
| 0 | fo | 16.8 | 1395 (26%) | 29.1 / 25.6 | 32.8 |
| 1 | qkv | 4.6 | 87 (18%) | 40.4 / 34.2 | 5.6 |
| 1 | o | 7.0 | 224 (20%) | 36.2 / 33.5 | 2.1 |
| 1 | fi | 6.2 | 146 (31%) | 37.9 / 31.0 | 31.6 |
| 1 | fo | 13.2 | 71 (4%) | 31.2 / 26.6 | 13.5 |
| 2 | qkv | 4.8 | 146 (20%) | 39.7 / 35.0 | 6.1 |
| 2 | o | 5.7 | 212 (12%) | 38.0 / 35.2 | 1.7 |
| 2 | fi | 6.1 | 146 (38%) | 37.6 / 32.8 | 31.1 |
| 2 | fo | 12.3 | 111 (3%) | 31.7 / 27.6 | 12.1 |
| 3 | qkv | 4.9 | 146 (20%) | 39.4 / 36.5 | 6.4 |
| 3 | o | 4.9 | 221 (3%) | 39.3 / 36.3 | 1.8 |
| 3 | fi | 6.2 | 146 (34%) | 37.3 / 33.2 | 36.5 |
| 3 | fo | 13.2 | 913 (3%) | 31.0 / 27.0 | 6.9 |
| 4 | qkv | 5.0 | 146 (20%) | 39.2 / 36.4 | 5.4 |
| 4 | o | 4.8 | 334 (3%) | 39.4 / 36.4 | 2.0 |
| 4 | fi | 6.2 | 146 (36%) | 37.4 / 33.4 | 20.4 |
| 4 | fo | 13.0 | 255 (3%) | 31.4 / 27.5 | 66.9 |
| 5 | qkv | 5.3 | 146 (21%) | 38.9 / 36.3 | 4.3 |
| 5 | o | 4.8 | 154 (15%) | 39.4 / 36.5 | 1.9 |
| 5 | fi | 6.6 | 15 (39%) | 37.0 / 32.6 | 26.5 |
| 5 | fo | 12.1 | 1203 (4%) | 32.0 / 27.9 | 34.9 |
| 6 | qkv | 5.5 | 15 (25%) | 38.5 / 34.9 | 4.8 |
| 6 | o | 4.9 | 314 (34%) | 39.2 / 36.4 | 1.5 |
| 6 | fi | 7.4 | 15 (61%) | 36.2 / 31.0 | 44.1 |
| 6 | fo | 11.4 | 482 (3%) | 32.6 / 27.7 | 12.9 |
| 7 | qkv | 5.7 | 15 (35%) | 38.3 / 34.2 | 5.6 |
| 7 | o | 4.8 | 254 (18%) | 39.4 / 36.1 | 1.6 |
| 7 | fi | 7.8 | 15 (70%) | 35.6 / 30.9 | 31.6 |
| 7 | fo | 12.0 | 626 (10%) | 32.1 / 27.3 | 11.5 |
| 8 | qkv | 6.1 | 15 (51%) | 37.7 / 33.5 | 5.8 |
| 8 | o | 5.1 | 293 (36%) | 38.8 / 36.0 | 2.1 |
| 8 | fi | 8.2 | 15 (82%) | 35.2 / 30.1 | 33.5 |
| 8 | fo | 11.7 | 122 (6%) | 32.3 / 27.0 | 7.4 |
| 9 | qkv | 6.7 | 15 (67%) | 36.9 / 32.0 | 5.8 |
| 9 | o | 5.9 | 318 (44%) | 38.0 / 32.4 | 1.7 |
| 9 | fi | 9.4 | 15 (89%) | 33.9 / 29.6 | 25.6 |
| 9 | fo | 11.5 | 1264 (5%) | 32.4 / 27.2 | 6.1 |
| 10 | qkv | 7.2 | 15 (57%) | 36.3 / 31.4 | 7.1 |
| 10 | o | 4.0 | 236 (35%) | 40.9 / 38.5 | 1.3 |
| 10 | fi | 10.1 | 351 (57%) | 32.9 / 31.2 | 23.4 |
| 10 | fo | 10.7 | 1168 (18%) | 33.1 / 27.0 | 5.2 |
| 11 | qkv | 5.1 | 351 (45%) | 39.2 / 36.6 | 6.4 |
| 11 | o | 3.7 | 200 (6%) | 41.5 / 39.1 | 3.0 |
| 11 | fi | 6.2 | 35 (46%) | 37.7 / 33.0 | 6.6 |
| 11 | fo | 15.7 | 554 (38%) | 29.0 / 27.7 | 1.0 |

## Experiment B tables (scripts/table_paging.py; 4 KiB pages, table assumed page-aligned)

Generic frequency sample (order 'freqW'): MIRACL ru+en docs-3 prefixes, 41183 passages, 17.8 MB, 3627672 tokens, 37255 distinct ids.

#### Whole corpus, checkpoint row order

| corpus | texts | MB text | tokens | distinct ids | R=384: pages / MiB (of 23441 / 91.6) | R=1024: pages / MiB (of 62510 / 244.2) |
|---|---|---|---|---|---|---|
| synth (288 passages + 376 queries) | 664 | 0.2 | 45401 | 6575 | 5161 / 20.2 | 5858 / 22.9 |
| synth + 1k filler | 1664 | 0.6 | 110908 | 6657 | 5227 / 20.4 | 5930 / 23.2 |
| synth + 10k filler | 10664 | 3.7 | 703502 | 6659 | 5228 / 20.4 | 5931 / 23.2 |
| synth + 100k filler | 100664 | 35.1 | 6602506 | 6659 | 5228 / 20.4 | 5931 / 23.2 |
| MIRACL ru+en wiki sample | 23103 | 15.9 | 2956186 | 41549 | 17897 / 69.9 | 29518 / 115.3 |
| all above (synth+100k+wiki) | 123767 | 51.0 | 9558692 | 41898 | 17961 / 70.2 | 29696 / 116.0 |

#### Held-out half B: MiB touched by row order (freqA = order from half A of the same corpus; freqW = order from the generic sample); floor = distinct_B × R packed

| corpus | distinct B | B ids unseen in A (occ. share) | R | orig | freqA | freqW | floor |
|---|---|---|---|---|---|---|---|
| synth (288 passages + 376 queries) | 4692 | 1890 (11.58 %) | 384 | 14.9 | 9.0 | 9.3 | 1.7 |
| synth (288 passages + 376 queries) | 4692 | 1890 (11.58 %) | 1024 | 16.5 | 11.5 | 13.3 | 4.6 |
| synth + 1k filler | 4828 | 1927 (4.92 %) | 384 | 15.3 | 9.2 | 9.5 | 1.8 |
| synth + 1k filler | 4828 | 1927 (4.92 %) | 1024 | 17.0 | 11.7 | 13.6 | 4.7 |
| synth + 10k filler | 4683 | 1737 (0.68 %) | 384 | 14.9 | 8.6 | 9.4 | 1.7 |
| synth + 10k filler | 4683 | 1737 (0.68 %) | 1024 | 16.5 | 11.1 | 13.3 | 4.6 |
| synth + 100k filler | 4949 | 1941 (0.08 %) | 384 | 15.6 | 9.1 | 9.6 | 1.8 |
| synth + 100k filler | 4949 | 1941 (0.08 %) | 1024 | 17.4 | 11.7 | 13.9 | 4.8 |
| MIRACL ru+en wiki sample | 36757 | 4784 (0.54 %) | 384 | 66.6 | 30.7 | 32.7 | 13.5 |
| MIRACL ru+en wiki sample | 36757 | 4784 (0.54 %) | 1024 | 105.5 | 53.5 | 56.4 | 35.9 |
| all above (synth+100k+wiki) | 36931 | 4675 (0.16 %) | 384 | 66.9 | 30.4 | 32.9 | 13.5 |
| all above (synth+100k+wiki) | 36931 | 4675 (0.16 %) | 1024 | 105.9 | 53.4 | 56.7 | 36.1 |

#### Half B cumulative: MiB of the most-used pages that cover 90 / 99 / 99.9 % of token occurrences

| corpus | R | orig | freqA | freqW |
|---|---|---|---|---|
| synth (288 passages + 376 queries) | 384 | 6.5 / 13.4 / 14.2 | 1.9 / 7.7 / 8.5 | 3.5 / 8.1 / 8.9 |
| synth (288 passages + 376 queries) | 1024 | 8.0 / 15.6 / 16.4 | 4.1 / 10.6 / 11.4 | 6.1 / 12.4 / 13.2 |
| synth + 1k filler | 384 | 2.9 / 12.5 / 14.4 | 0.6 / 6.6 / 8.6 | 1.9 / 7.1 / 9.0 |
| synth + 1k filler | 1024 | 3.7 / 14.8 / 16.8 | 1.4 / 9.5 / 11.5 | 2.9 / 11.4 / 13.4 |
| synth + 10k filler | 384 | 0.9 / 4.6 / 12.9 | 0.1 / 1.0 / 6.8 | 0.8 / 2.8 / 7.7 |
| synth + 10k filler | 1024 | 1.0 / 5.8 / 15.1 | 0.3 / 2.4 / 9.7 | 1.0 / 4.4 / 11.9 |
| synth + 100k filler | 384 | 0.9 / 1.4 / 5.3 | 0.1 / 0.2 / 1.2 | 0.8 / 1.3 / 3.1 |
| synth + 100k filler | 1024 | 0.9 / 1.5 / 6.9 | 0.2 / 0.4 / 2.9 | 0.9 / 1.4 / 5.1 |
| MIRACL ru+en wiki sample | 384 | 19.0 / 46.2 / 59.7 | 3.8 / 11.1 / 24.0 | 5.0 / 13.0 / 26.0 |
| MIRACL ru+en wiki sample | 1024 | 28.7 / 74.1 / 99.7 | 10.1 / 28.9 / 47.7 | 12.4 / 32.1 / 50.6 |
| all above (synth+100k+wiki) | 384 | 4.5 / 34.5 / 54.6 | 0.9 / 7.5 / 16.3 | 1.8 / 9.2 / 19.1 |
| all above (synth+100k+wiki) | 1024 | 6.7 / 53.8 / 89.6 | 2.3 / 19.7 / 38.4 | 3.5 / 22.9 / 41.8 |

## Addendum: block scheme on long inputs, filler pool and bge-m3

Run 2026-11-24 (second session). Same host; every job under `nice`, torch 2 threads (one bge-m3 run at 1 thread, see "cut").
Scripts: `scripts/quant_sim.py` (now generic: `--model e5-small|bge-m3`; sizes, LayerNorm eps and position offset
read from `config.json`; new commands `long`, `sample`, `ort`, `timing N CONFIGS`), `scripts/quant_addendum.py`
(tables below → `reports/quant-sim/addendum.{md,json}`), `scripts/quant_analyze.py` (retrieval; now includes
`full-Ag64` in the 10k pool). Raw results:
- `reports/quant-sim/long/` — e5-small, 144 texts of exactly 256/384/512 tokens: `texts.json`, `pooled-<cfg>.npy`,
  `cos-<cfg>.npy`, `layerr-<cfg>.npy` [144, 13]; `long.log`.
- `reports/quant-sim/filler10k-full-Ag64.npy` (10 000 fillers, B = 64), `ranks-144_docs_+_10k_filler-full-Ag64.npy`,
  regenerated `analysis.{md,json}`; `filler-Ag64.log`.
- `reports/quant-sim/bge-m3/verify.json`, `bge-m3/sample/` (72 texts: `texts.json`, `pooled-`, `cos-`, `layerr-<cfg>.npy`
  [72, 25]), `bge-m3/sample.log`, `bge-m3/sample-wblock.log`.
- `models/bge-m3-fp32/` — `config.json`, tokenizer files, `pytorch_model.bin` (2 271 145 830 B; the repo has no
  `model.safetensors`), from `huggingface.co/BAAI/bge-m3/resolve/main/`.

### Exact scheme definitions used here
Unchanged from above (round half away from zero, clamp ±127, s = absmax/127, int32-exact accumulation, LN/softmax/GELU/
Q·Kᵀ/P·V/biases/position embeddings fp32), plus:
- **full-Ag<B>** (B = 64, 32, 16): int8 weights, one fp32 scale per output channel; every Linear input quantised at run time
  with one scale per (token row, block of B consecutive input channels) = max |x| over that block. Output
  y[t,n] = s_w[n] · Σ_b s_x[t,b] · (Σ_{k∈b} q_x[t,k] q_w[n,k]) + bias[n], the inner sum in int32. Token table int8 per row.
  Q, K and V share one quantised input.
- **full-Ag64-A32v**: as full-Ag64, but the V projection gets its input in fp32 (its weights stay int8).
- **Wg64** (weights only), **full-Ag64-Wg64**, **full-Ag32-Wg32** (bge-m3 probe, added after the first bge-m3 results):
  weights also get one scale per (output channel, block of B input channels); y[t,n] = Σ_b s_x[t,b] s_w[n,b] · int32 partial_b + bias
  (ggml Q8_0-like). Same blocks for both operands.
- Arithmetic of the block GEMM: e5-small: one fp64 GEMM of s_x[t,b]·q_x[t,k] (exact in fp64) against the integer weights —
  bit-identical pooled vectors to the explicit per-block loop of the first session (checked on 5 texts, max |Δ| = 0).
  **bge-m3: the same product in an fp32 GEMM** (`QS_BLOCK_FP32=1`; the fp64 version costs ~3× more because the 1.2 GB of
  weights are converted per forward). This is not bit-exact: on 3 bge-m3 texts the fp32- and fp64-accumulated B = 64 vectors
  differ by 1 − cos = 3.0–5.7·10⁻⁴ (B = 32: 1.3–3.0·10⁻⁴), with no bias (cos vs fp32 0.99800 vs 0.99791, 0.99874 vs 0.99883,
  0.99718 vs 0.99711). bge-m3 with CLS pooling flips different rounding decisions on tiny perturbations, so **any bge-m3 per-text
  value below carries ≈ ±3·10⁻⁴ of jitter from accumulation order**; a Rust kernel will land within that band, not on these exact values.
  e5-small (mean pooling) does not show this (identical to 0 above).

### A.1 e5-small, inputs of exactly 256 / 384 / 512 tokens
48 texts per bucket (16 ru, 16 en, 16 mixed), built exactly like `ort_vs_fp32.py --long` (concatenated synthetic doc
bodies with `passage: `, seed 20261124, truncated to exactly 256/384/512 tokens; asserted). ORT int8 recomputed on the same
texts reproduces `ort_vs_fp32_long.json` (min 0.99270). Pooled (mean) cosine vs PyTorch fp32:

| config | bucket | n | min | p5 | median | min ru / en / mix |
|---|---|---|---|---|---|---|
| full (per row) | 256 | 48 | 0.99910 | 0.99921 | 0.99938 | 0.99910 / 0.99924 / 0.99921 |
| full (per row) | 384 | 48 | 0.99916 | 0.99923 | 0.99939 | 0.99916 / 0.99921 / 0.99920 |
| full (per row) | 512 | 48 | 0.99919 | 0.99923 | 0.99938 | 0.99919 / 0.99927 / 0.99925 |
| full-Ag64 | 256 | 48 | 0.99971 | 0.99973 | 0.99978 | 0.99974 / 0.99972 / 0.99971 |
| full-Ag64 | 384 | 48 | 0.99969 | 0.99971 | 0.99976 | 0.99969 / 0.99969 / 0.99971 |
| full-Ag64 | 512 | 48 | 0.99968 | 0.99970 | 0.99975 | 0.99968 / 0.99970 / 0.99969 |
| full-Ag32 | 256 | 48 | 0.99976 | 0.99979 | 0.99982 | 0.99979 / 0.99979 / 0.99976 |
| full-Ag32 | 384 | 48 | 0.99973 | 0.99976 | 0.99980 | 0.99975 / 0.99977 / 0.99973 |
| full-Ag32 | 512 | 48 | 0.99973 | 0.99974 | 0.99978 | 0.99973 / 0.99976 / 0.99974 |
| ORT int8 | 256 | 48 | 0.99460 | 0.99518 | 0.99604 | 0.99518 / 0.99460 / 0.99517 |
| ORT int8 | 384 | 48 | 0.99401 | 0.99488 | 0.99596 | 0.99487 / 0.99423 / 0.99401 |
| ORT int8 | 512 | 48 | 0.99270 | 0.99384 | 0.99512 | 0.99313 / 0.99270 / 0.99423 |

Long inputs are *not* the hard case for e5-small: every int8 scheme of ours is better at 256–512 tokens than on the short texts
(per row: min 0.99910 vs 0.99830; B = 64: 0.99968 vs 0.99950; B = 32: 0.99973 vs 0.99960) and flat across 256→512 —
mean pooling over more tokens averages the per-token error (per-layer error at L11: per row 0.045, B = 64 0.028, B = 32 0.026,
the same as on short texts). Only ORT's per-tensor activations degrade with length (median 0.9960 → 0.9951).
So for e5-small the worst case is the short query (8–16 tokens), and even the ADR per-row scheme passes 0.999 on all 144 long texts.

### A.2 e5-small, 144 docs + 10 000 fillers with B = 64
Fillers (same `filler-10000.jsonl`) embedded with full-Ag64: vs fp32 min 0.99956, p1 0.99965, median 0.99974, 0 below 0.999
(per row: min 0.99853, 199 below 0.999; ORT: min 0.98898). Retrieval as in the main section (340 queries, 170 question ids;
bootstrap 2000 resamples by question id, ru/en together):

| config | R@1 | R@3 | R@10 | MRR | ΔR@3 vs fp32 [95 % CI] | ΔMRR | #queries top-3 set ≠ fp32 | R@3 lost / gained |
|---|---|---|---|---|---|---|---|---|
| fp32 | 52.65 | 63.53 | 69.12 | 59.13 | — | — | 0 | — |
| full (ADR per row) | 51.18 | 62.06 | 68.53 | 57.91 | −1.47 [−3.24, 0.00] | −1.22 | 147 | 6 / 1 |
| **full-Ag64** | 51.47 | 62.06 | 68.53 | 58.23 | −1.47 [−3.24, +0.29] | −0.90 | **78** | 7 / 2 |
| ORT int8 | 49.71 | 64.12 | 69.12 | 57.63 | +0.59 [−2.35, +3.53] | −1.50 | 227 | 10 / 12 |

| subset (R@3 / MRR) | n | fp32 | ORT int8 | full | full-Ag64 |
|---|---|---|---|---|---|
| same-lang | 126 | 77.8 / 73.7 | 78.6 / 73.0 | 77.8 / 74.1 | 77.0 / 73.1 |
| cross-lang | 214 | 55.1 / 50.6 | 55.6 / 48.6 | 52.8 / 48.4 | 53.3 / 49.5 |
| q-ru | 170 | 73.5 / 70.7 | 74.1 / 68.8 | 74.1 / 70.1 | 72.9 / 70.2 |
| q-en | 170 | 53.5 / 47.6 | 54.1 / 46.5 | 50.0 / 45.7 | 51.2 / 46.3 |

The block scheme halves the number of changed top-3 sets (78 vs 147) and moves MRR closer to fp32, but ΔR@3 is the same −1.47
(5 net queries). All 11 queries that flip in or out of the top 3 under full or full-Ag64 have an fp32 margin of ≤ 0.003 between
the gold doc and the 3rd competitor (14 of the 340 queries sit within ±0.002); 4 of them are lost under both schemes, i.e. the
shared W/T error decides those near-ties. The loss is within resolution (CI touches/includes 0; one question = 0.59 points),
but losses outnumber gains for both of our schemes (6/1, 7/2) while ORT's are balanced (10/12) — a small systematic
drift in the 10k pool is plausible and cannot be excluded with 170 question ids.
Note: the bootstrap now clusters on the question id string (the first session used Python `hash()`, salted per process), so the
regenerated `analysis.md` CIs differ from the tables above in the main section by ≤ 0.3 points (e.g. full in the 10k pool
[−2.94, 0.00] → [−3.24, 0.00]); point estimates are unchanged.

### A.3 Number of scales per Linear call
One fp32 activation scale per (row, block): T·K/B per call, plus N weight scales (per channel) or N·K/B (block weights).
Q, K, V share one quantised input, so one set of activation scales serves all three.

| model | Linear (input width K) | B = 64: scales per row | B = 32 | B = 16 | per call at T = 512, B = 64 / B = 32 |
|---|---|---|---|---|---|
| e5-small | QKV, O, FFN in (384) | 6 | 12 | 24 | 3 072 / 6 144 |
| e5-small | FFN out (1536) | 24 | 48 | 96 | 12 288 / 24 576 |
| bge-m3 | QKV, O, FFN in (1024) | 16 | 32 | 64 | 8 192 / 16 384 |
| bge-m3 | FFN out (4096) | 64 | 128 | 256 | 32 768 / 65 536 |

No Linear input leaves a partial last block for B ∈ {16, 32, 64}: 384 = 6·64, 1536 = 24·64, 1024 = 16·64, 4096 = 64·64
(asserted in the simulator). fp32 scales add 4/B bytes per activation element (6.25 % at B = 64, 12.5 % at B = 32);
kernel cost is one fp32 FMA per (row, block, output) on top of B int8 MACs, i.e. 1/B relative.
Block weight scales (Wg) would add N·K/B scales per matrix: for bge-m3's 24 layers (302 M weights) 18.9 MB (B = 64) /
37.7 MB (B = 32) as fp32, half as fp16; for e5-small 21 M weights → 1.3 / 2.7 MB.

### B. bge-m3
Model: XLMRobertaModel, 24 × 1024, 16 heads × 64, FFN 4096, GELU (erf), LayerNorm eps 1e-5, position ids
padding_idx + 1 + t = 2 + t, one token type, CLS pooling (hidden state of token 0, L2-normalised), no prefixes, truncation 512.
Weights from `pytorch_model.bin` (`torch.load(weights_only=True, mmap=True)`).
**Forward verified** against `transformers.AutoModel` fp32 (eager attention) on 20 texts (16 synthetic + 4 at 512 tokens):
CLS cosine min 0.99999988, mean 0.99999999; max |Δ| of any hidden state 4.5·10⁻³ (median 1.9·10⁻⁴).

Sample: 15 docs + 15 questions (seed 7) in ru and en = 60 synthetic texts (9–203 tokens) + 12 texts of exactly 512 tokens
(4 ru, 4 en, 4 mixed; the long-text builder with an 8-token margin since there is no prefix) = 72.
ORT baseline: `models-onnx/bge-m3/onnx/model_quantized.onnx` (inputs `input_ids`, `attention_mask` only; output
`last_hidden_state`, CLS pooled), ORT 1.32.0. B = 64 had min < 0.999, so B = 16 and "V input fp32" were run as probes; the
block-weight rows were added afterwards because weights alone already fail 0.999.

CLS cosine vs PyTorch fp32:

| config | min all (72) | p5 | median | #<0.999 (of 72) | min ≤203 tok (60) | median ≤203 | min 512 tok (12) | p5 512 | median 512 | #<0.999 at 512 |
|---|---|---|---|---|---|---|---|---|---|---|
| W (per channel) | 0.99865 | 0.99881 | 0.99917 | 16 | 0.99871 | 0.99928 | 0.99865 | 0.99867 | 0.99888 | 10 |
| T (table) | 0.99997 | 0.99999 | 1.00000 | 0 | 0.99999 | 1.00000 | 0.99997 | 0.99998 | 1.00000 | 0 |
| full (ADR per row) | 0.97639 | 0.98096 | 0.98931 | 72 | 0.98389 | 0.99001 | 0.97639 | 0.97831 | 0.98256 | 12 |
| full-Ag64 | 0.99707 | 0.99751 | 0.99838 | 65 | 0.99753 | 0.99856 | 0.99707 | 0.99717 | 0.99757 | 12 |
| full-Ag32 | 0.99799 | 0.99805 | 0.99872 | 47 | 0.99800 | 0.99889 | 0.99799 | 0.99801 | 0.99809 | 12 |
| full-Ag16 (probe) | 0.99838 | 0.99845 | 0.99894 | 39 | 0.99850 | 0.99908 | 0.99838 | 0.99839 | 0.99852 | 12 |
| full-Ag64-A32v (probe) | 0.99788 | 0.99818 | 0.99892 | 45 | 0.99842 | 0.99897 | 0.99788 | 0.99795 | 0.99827 | 12 |
| Wg64 (weights only, block scales) | 0.99934 | 0.99948 | 0.99967 | 0 | 0.99952 | 0.99969 | 0.99934 | 0.99940 | 0.99952 | 0 |
| full-Ag64-Wg64 | 0.99785 | 0.99814 | 0.99886 | 44 | 0.99827 | 0.99895 | 0.99785 | 0.99798 | 0.99823 | 12 |
| full-Ag32-Wg32 | 0.99880 | 0.99891 | 0.99933 | 11 | 0.99890 | 0.99941 | 0.99880 | 0.99885 | 0.99895 | 9 |
| ORT int8 | 0.97531 | 0.97944 | 0.98473 | 72 | 0.98011 | 0.98591 | 0.97531 | 0.97670 | 0.98072 | 12 |

Queries (≤ 27 tokens) are the easiest bge-m3 inputs (B = 32 min 0.99871), docs harder, 512-token texts the hardest —
the opposite of e5-small, because CLS pooling reads one token and does not average the error away.

Relative error ‖h_q − h‖_F/‖h‖_F of the [T, 1024] hidden state after embeddings (E) and selected layers, mean over texts
(full 25-column table in `reports/quant-sim/addendum.md`):

| config | subset | E | L0 | L3 | L7 | L10 | L11 | L12 | L15 | L18 | L19 | L20 | L21 | L22 | L23 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| W | all | 0.000 | 0.007 | 0.013 | 0.018 | 0.020 | 0.027 | 0.035 | 0.041 | 0.045 | 0.049 | 0.049 | 0.043 | 0.035 | 0.049 |
| W | 512 tok | 0.000 | 0.007 | 0.014 | 0.019 | 0.023 | 0.034 | 0.047 | 0.058 | 0.065 | 0.076 | 0.082 | 0.073 | 0.059 | 0.073 |
| full (per row) | all | 0.008 | 0.023 | 0.055 | 0.075 | 0.094 | 0.120 | 0.145 | 0.161 | 0.156 | 0.159 | 0.154 | 0.137 | 0.115 | 0.159 |
| full (per row) | 512 tok | 0.007 | 0.023 | 0.055 | 0.086 | 0.121 | 0.185 | 0.231 | 0.256 | 0.246 | 0.268 | 0.275 | 0.240 | 0.196 | 0.240 |
| full-Ag64 | all | 0.008 | 0.010 | 0.019 | 0.025 | 0.030 | 0.040 | 0.053 | 0.061 | 0.066 | 0.072 | 0.073 | 0.063 | 0.051 | 0.071 |
| full-Ag64 | 512 tok | 0.007 | 0.010 | 0.020 | 0.028 | 0.035 | 0.057 | 0.083 | 0.099 | 0.109 | 0.125 | 0.133 | 0.114 | 0.090 | 0.112 |
| full-Ag32 | all | 0.008 | 0.010 | 0.017 | 0.022 | 0.027 | 0.037 | 0.049 | 0.056 | 0.062 | 0.068 | 0.070 | 0.060 | 0.048 | 0.067 |
| full-Ag32 | 512 tok | 0.007 | 0.010 | 0.018 | 0.024 | 0.032 | 0.053 | 0.080 | 0.097 | 0.110 | 0.128 | 0.135 | 0.113 | 0.091 | 0.112 |
| full-Ag32-Wg32 | all | 0.008 | 0.008 | 0.013 | 0.017 | 0.020 | 0.027 | 0.037 | 0.043 | 0.049 | 0.054 | 0.055 | 0.048 | 0.039 | 0.052 |
| full-Ag32-Wg32 | 512 tok | 0.007 | 0.008 | 0.013 | 0.018 | 0.025 | 0.044 | 0.068 | 0.083 | 0.096 | 0.112 | 0.119 | 0.100 | 0.081 | 0.095 |

Shape of the error over depth (same for every config, scaled): slow linear growth L0–L10, a **step at L11–L12** (×1.3–1.6 per
layer, larger at 512 tokens), slower growth to a maximum at L19–L20, a dip at L21–L22 and a rise at L23. It does not grow
without bound, but it does not level off before L20 either; at 512 tokens it ends ~1.5× higher than the all-text mean.
The per-row scheme is 2.2–2.9× worse than B = 64 at every depth (0.159 vs 0.071 at L23) — the ADR per-row scheme is as bad as
ORT int8 on bge-m3 (min 0.976 vs 0.975). Not investigated: which channels cause the L11–L12 step (act_outliers.py was not
run on bge-m3).

Where the bge-m3 error comes from: weights alone (per channel) already fail 0.999 (min 0.99865); block weight scales fix the
weights (Wg64 min 0.99934) but in the full scheme activations still dominate: activation blocks 64 → 32 → 16 give
0.99707 → 0.99799 → 0.99838 and adding block weights on top gives B = 64: 0.99785, B = 32: 0.99880. Keeping V's input fp32
(the e5 lever) helps less than going from B = 64 to B = 32 at 512 tokens (0.99788 vs 0.99799). **No tested int8 scheme
reaches 0.999 on every bge-m3 text**; the best (Ag32 + Wg32) leaves 11 of 72 texts below it (9 of the 12 long ones).

### What was cut and why
- bge-m3 sample: 60 synthetic texts instead of ~120 (12 × 512 kept; no configuration dropped). The first bge-m3 run (120 + 12,
  1 thread, per-block loop in fp64) projected ~40 min on top of the e5 filler pass and was stopped at 60 of 132 texts; the
  block GEMM was then rewritten (one GEMM, fp32 for bge-m3, see above) and the sample halved.
- bge-m3 retrieval (no bge-m3 filler pool or question set run) and bge-m3 activation-outlier analysis: not done.
- Filler pool with B = 32: not run (only B = 64 as asked).
- Compute used ≈ 80 min instead of ~60: e5 long 13 min, e5 10k fillers B = 64 24 min, bge-m3 sample 11 + 6 min (block-weight
  probe), ORT and verification ~3 min, timing ~5 min, plus ~17 min of the stopped first bge-m3 run.

### C. Conclusions of the addendum
1. **Block size: B = 32 for both models** (one kernel). For e5-small B = 64 would suffice (min 0.99950 short / 0.99968 at
   256–512 tokens / 0.99956 on 10k fillers; B = 32: 0.99960 / 0.99973), but for bge-m3 B = 32 is worth +0.0009 at the worst
   text over B = 64 (0.99799 vs 0.99707) and B = 64 leaves no margin to any bound above 0.997. Cost of B = 32: 12 (e5) / 32
   (bge-m3) scales per row for K = 384 / 1024, fp32 scale storage +12.5 % of the int8 activations, one fp32 FMA per 32 MACs;
   32 int8 = one AVX2 register (ggml's Q8_0 uses the same block). B = 16 gains only +0.0004 more on bge-m3.
2. **Acceptance threshold holding for both: "min pooled (e5: mean, bge-m3: CLS) cosine vs PyTorch fp32 ≥ 0.997 on every
   text, including 512-token inputs"**, with the B = 32 scheme: observed e5-small 0.99960, bge-m3 0.99799 (margin 0.001 ≈
   3× the bge-m3 accumulation-order jitter). Per-model bounds that are tighter and still hold: **e5-small ≥ 0.999**
   (B = 32 min 0.99960, margin 0.0006), **bge-m3 ≥ 0.997 and median ≥ 0.998** (B = 32 median 0.99872). 0.999 for bge-m3 is
   not attainable by any tested int8 scheme (best 0.99880 with block weights too). The test set must include short queries
   (worst case for e5) and 512-token documents (worst case for bge-m3).
3. **Recall in the 10k filler pool with B = 64 (e5-small): survives within the resolution** — R@3 62.06 vs 63.53 fp32,
   ΔR@3 −1.47 [−3.24, +0.29], ΔMRR −0.90 (per row: −1.22), top-3 changes 78 vs 147 (per row) and 227 (ORT). The ΔR@3 is 5 net
   near-tie queries (fp32 margin ≤ 0.003); with losses outnumbering gains (7/2) a small systematic loss cannot be ruled out
   with 170 question ids. bge-m3 retrieval was not measured.
4. **What must differ for bge-m3:**
   - The ADR per-row activation scheme is unusable (min 0.976, no better than ORT int8 0.975); per-block activation scales are mandatory.
   - Weight quantisation is no longer negligible (per-channel W alone: min 0.99865). If bge-m3 must get closer to 0.999,
     the lever is per-block weight scales with the same B (Ag32 + Wg32: min 0.99880, median 0.99933; 9 of 12 long texts
     still < 0.999), costing 18.9 MB (fp16) / 37.7 MB (fp32) of scales against the ≤ 350 MB RSS budget; fp32 V input
     is not worth it (0.99788). Recommended: specify the format so a matrix may carry either per-channel or per-(channel, block)
     weight scales, and enable block weight scales for bge-m3 only if its acceptance bound is raised above 0.998.
   - CLS pooling, LayerNorm eps 1e-5, position ids from 2, no prefixes; the int8 token table stays harmless (≥ 0.99997).
   - Golden tests: the Rust kernel's bge-m3 vectors will differ from this simulator by up to ~3–6·10⁻⁴ (1 − cos) per text
     through accumulation order alone; compare Rust against fp32 with the bound above, not against simulator vectors bit by bit.
