# Encoder engine on Apple Silicon: first NEON run and a real-data check

Date: 2026-11-26. Repository `pasekahq/ulei`, branch `spike/encoder-e5-small`, commit `4286ee0`
(clean checkout, no patch needed to build or run `ulei-infer`). Kit: `kit/` from the build server,
`shasum -a 256 -c SHA256SUMS` 651/651 OK.

**Verdict.** NEON is bit-identical on real hardware. Both models' probe vectors with the `neon`
and `portable` kernels are byte-identical to the Linux AVX2 references (`cmp`). The golden worst
cosines match to the last digit. The long fuzz found no mismatch in 4 000 000 block-sum cases and
200 000 linear-layer cases. NEON is 2.2–3.2× faster than `portable` on the same machine. On this
Mac, though, single-thread PyTorch fp32 is 2–12× faster than the NEON int8 engine. On real texts,
int8 ranks like fp32. For e5-small: cosines ≥ 0.99945, top-1 differs on 1.3–2.9 % of queries, and
no recall loss at 95 % confidence overall. For bge-m3: median cosine 0.9986, 14 of 6 671 texts below
the golden per-case bound 0.997, and retrieval still unchanged.

Every number below is **measured** unless marked *(inferred)*.

## Hardware and conditions

| | |
|---|---|
| CPU | Apple M3 Pro, 6 performance + 6 efficiency cores (`hw.perflevel0/1.physicalcpu` 6 / 6), P-core L2 16 MiB |
| CPU features | `FEAT_DotProd` 1, `FEAT_I8MM` 1, `FEAT_BF16` 1 |
| Memory | `hw.memsize` 19 327 352 832 (18 GiB) |
| OS | macOS 27.2 (26B123) |
| Rust | rustc 1.100.0 (0ef1bc386 2026-11-09), host `aarch64-apple-darwin`, LLVM 23.1.5; cargo 1.100.0 |
| Build | `--release`: workspace profile `release` with `ulei-infer` at `opt-level = 3`, fat LTO, `codegen-units = 1`; native target, no extra `-C` flags. The fuzz run used the documented `CARGO_PROFILE_TEST_OPT_LEVEL=3` test profile. |
| Python reference | Python 3.12, torch 2.15.0, transformers 5.24.1 (the same versions as the golden manifests), numpy 2.5.5 |
| Power | mains (AC), Low Power Mode off |
| Background | Not idle. This is a work laptop with endpoint security software at 11–92 % of one core during runs, plus Chrome and WindowServer; load average 2.8–4.9 on 12 cores. During the first timing pass another job (a pytest suite) ran too. Every timing was then taken twice: pass 1 with that job, pass 2 without it. The passes agree within 1–4 %. Tables show pass 2. |

## Part A — NEON

### A1. Tests and kernel selection

- `cargo test -p ulei-infer --release` (no features): 39 passed, 3 ignored, 0 failed. The fuzz
  tests print `kernel avx2 not available on this CPU: not checked` and run NEON.
- Selection: `Kernel::available()` is true for `Neon` on every `aarch64`. `Kernel::best()`
  returns `Avx2` or `Portable`, so it never picks NEON. Every test that does not name a kernel
  (encoder unit tests, the golden fp32 comparison) therefore runs `portable` on the Mac.
- NEON is exercised explicitly by:
  - `kernels::fuzz`: `arch_tiles()` adds `neon` (SDOT, since `dotprod` is detected) and
    `neon-widening` (the non-SDOT path, forced on a `dotprod` CPU); `linear_cases` uses
    `Kernel::Neon`.
  - `golden_int8::every_kernel_gives_bit_identical_vectors`, which prints
    `kernels on this CPU: ["portable", "neon"]`.
- To run everything on NEON I used a local one-line patch, `neon-default-local.patch`: `best()`
  returns `Neon` on `aarch64`. It was reverted after the run. With it:
  - `cargo test -p ulei-infer --release --all-features`: 68 + 1 + 5 + 2 passed, 0 failed. Five
    are ignored: `fuzz_long` (run separately, A2), the two long `ops` error sweeps (fp32 GELU and
    exp, no kernel involved), and the two tokenizer-parity tests, whose reference cases are not
    in the kit;
  - both golden runs below gave identical lines.

### A2. Fuzz (NEON vs portable, bit for bit)

| Run | Cases | Result |
|---|---|---|
| short fuzz (default test run) | block sums 3 000 shapes × 2 NEON paths = 6 000 kernel cases; linear layers 1 000; plus quantize 2 000, attention 300, softmax 3 000, GELU and exp strided | all equal |
| `fuzz_long` (`CARGO_PROFILE_TEST_OPT_LEVEL=3 cargo test -p ulei-infer --lib fuzz_long -- --ignored`) | block sums 2 000 000 shapes × 2 NEON paths (SDOT, widening) = **4 000 000 kernel cases**; linear layers (full `f32` output, NEON SDOT) **200 000**; 406.5 s | **no mismatch** |

On `aarch64` NEON implements only the integer block sums of `linear_i8`. `attention`, `gelu`,
`quantize_rows` and softmax have no NEON variant and run `portable`. For them the long fuzz cases
(attention 20 000, quantize 200 000, softmax 200 000, GELU and exp over every `f32`) check the
portable code against its reference loop only. They passed, but they say nothing about NEON.

### A3. Golden tests

As in the kit README, with `ULEI_INFER_INT8_FILE` and `ULEI_INFER_GOLDEN_DIR` only. Run with
`--release` (`ulei-infer` at opt-level 3) and `--test-threads=1`.

| Model | worst pooled cosine vs PyTorch fp32 | median | expected | kernels | test time, default `portable` / patched NEON |
|---|---|---|---|---|---|
| e5-small | **0.999562** | 0.999772 | 0.999562 / 0.999772 | portable, neon: bit-identical | 15.0 s / 10.2 s |
| bge-m3 | **0.998485** | 0.998836 | 0.998485 / 0.998836 | portable, neon: bit-identical | 172.5 s / 104.7 s |

5 passed in each run. The two simulation tests print `skipped` because their dumps are not in the
kit, as the README says.

### A4. Probe vectors (decisive check)

`speed_probe … KERNEL N out.f32`, then `cmp out.f32 kit/ref/…`:

| Model | Rounds | `neon` vs `ref/` (Linux AVX2) | `portable` vs `ref/` | `neon` vs `portable` |
|---|---|---|---|---|
| e5-small, 116 inputs | 5 | **byte-identical** | byte-identical | byte-identical |
| bge-m3, 76 inputs | 2 | **byte-identical** | byte-identical | byte-identical |

Repeated in three separate runs (e5) and two (bge); identical every time. No divergence to
localise.

Text-in path too: `Encoder::embed_text_with` on NEON over the kit's 664 synthetic texts gives
vectors byte-identical to `texts/synthetic-664.f32` from the Linux static-musl helper. Tokenizer,
prefixes and pooling match across architectures as well.

### A5. Speed (one thread, this Mac only)

Seconds per round, the sum of per-input milliseconds as `speed_probe` prints them:

| | e5-small, 116 inputs | bge-m3, 76 inputs |
|---|---:|---:|
| engine `neon` | 7.25 (5 rounds, 7.13–7.42) | 56.56 (2 rounds, 55.71–57.42) |
| engine `portable` | 19.55 (5 rounds, 19.29–20.02) | 168.09 (2 rounds, 168.06–168.11) |
| PyTorch fp32, 1 thread, same ids | 1.19 (5 rounds, 1.09–1.53) | 8.74 (2 rounds, 7.64–9.84) |
| pass 1 (with the other job): neon / portable / torch | 7.12 / 19.61 / 1.22 | 57.03 / 172.03 / 8.16 |

PyTorch reference: `AutoModel` fp32, eager, `torch.set_num_threads(1)`, `inference_mode`, batch 1,
fed the probe's token ids. Pooling as in the weight file (e5 mean, bge CLS), L2-normalised. Its
vectors vs `ref/`: e5 min cosine 0.999563, bge 0.998112 (the int8 vs fp32 gap). Process user time
≤ wall time, so it stayed on one thread. *(Inferred: macOS PyTorch runs fp32 GEMM through
Accelerate, which uses the AMX matrix unit. That likely explains why fp32 beats int8 NEON here.)*

Milliseconds per input by length (median over the inputs of each input's median over rounds):

| e5-small, tokens | inputs | neon | portable | torch fp32 | portable / neon | torch / neon |
|---|---:|---:|---:|---:|---:|---:|
| ≤ 16 | 32 | 9.9 | 31.2 | 4.2 | 3.14 | 0.43 |
| 17–64 | 33 | 12.7 | 40.3 | 4.4 | 3.17 | 0.35 |
| 65–192 | 49 | 103.4 | 286.6 | 14.7 | 2.77 | 0.14 |
| 512 | 2 | 616.9 | 1353.4 | 61.6 | 2.19 | 0.10 |

| bge-m3, tokens | inputs | neon | portable | torch fp32 | portable / neon | torch / neon |
|---|---:|---:|---:|---:|---:|---:|
| ≤ 16 | 27 | 102.0 | 303.6 | 53.1 | 2.98 | 0.52 |
| 17–64 | 12 | 155.9 | 490.6 | 55.2 | 3.15 | 0.35 |
| 65–192 | 35 | 1173.4 | 3581.0 | 137.6 | 3.05 | 0.12 |
| 512 | 2 | 5615.9 | 15330.1 | 475.3 | 2.73 | 0.08 |

The probe has no inputs between 193 and 511 tokens. First input of round 0 (cold): e5 34 ms, bge
404 ms.

Where the time goes: `op_probe 384 1536 12 16,64,128,512 15 KERNEL`, one e5-shaped layer, median
of 15 repeats, ms per layer:

| tokens | kernel | 4 linear | attention | GELU | quantise ×4 | LN + residual | total | × 12 layers |
|---:|---|---:|---:|---:|---:|---:|---:|---:|
| 16 | neon | 0.82 | 0.03 | 0.03 | 0.02 | 0.02 | 0.92 | 11 |
| 16 | portable | 2.77 | 0.03 | 0.03 | 0.02 | 0.02 | 2.87 | 34 |
| 64 | neon | 3.34 | 0.38 | 0.12 | 0.06 | 0.09 | 3.99 | 48 |
| 64 | portable | 11.07 | 0.40 | 0.12 | 0.06 | 0.09 | 11.74 | 141 |
| 128 | neon | 6.70 | 1.45 | 0.24 | 0.12 | 0.18 | 8.69 | 104 |
| 128 | portable | 21.80 | 1.41 | 0.23 | 0.12 | 0.17 | 23.74 | 285 |
| 512 | neon | 26.34 | 24.59 | 0.94 | 0.48 | 0.72 | 53.08 | 637 |
| 512 | portable | 88.04 | 24.38 | 0.93 | 0.48 | 0.71 | 114.54 | 1375 |

The ×12 column matches `speed_probe` (128 tokens: 104 vs 103 ms; 512: 637 vs 617 ms).

- NEON speeds up the linear layers 3.3–3.4×. *(Inferred from the table: about 34 GMAC/s at every
  length, vs about 10 for portable. That is roughly 13 % of one M3 P-core's SDOT peak if it issues
  four 128-bit SDOT per cycle.)*
- Attention is portable on `aarch64`. At 512 tokens it takes 46 % of a NEON layer, so the NEON
  speed-up shrinks from 3.2× to 2.2× with length.

### A6. Memory (peak RSS, `/usr/bin/time -l`, bytes)

| | e5-small | bge-m3 |
|---|---:|---:|
| `speed_probe neon` | 51 478 528 (49 MiB) | 356 712 448 (340 MiB) |
| `speed_probe portable` | 51 478 528 (49 MiB) | 353 796 096 (337 MiB) |
| PyTorch fp32 probe (includes the Python runtime) | 510 394 368 (487 MiB) | 1 652 310 016 (1.54 GiB) |

Weight files are 127 MB and 603 MB. RSS counts mapped pages that were touched. *(Inferred: most of
each file is the token-embedding table, of which a probe touches only a few rows.)*

### macOS build notes

- `cargo build/test -p ulei-infer` (all features) builds and runs on `aarch64-apple-darwin`
  unchanged: no warnings, no patch.
- The workspace beyond `ulei-infer`: see the last section.

## Part B — real data (local only, aggregates only)

**Corpus.** Two local sources chosen with the owner: Markdown work notes (one folder) and the
owner's own typed messages from local coding-assistant chat transcripts (tool output, pasted
blocks and system text removed). Paragraphs were capped at 400 tokens (e5 tokenizer); longer ones
were split at sentence ends, and a few single sentences above the cap stay whole (truncated at 512
by both pipelines). Lines under 40 characters were dropped, exact duplicates removed.

- 4 671 passages: notes 3 166, chats 1 505.
- Language by Cyrillic share of letters (ru ≥ 0.8, en ≤ 0.2, else mixed): ru 1 960, mixed 2 168,
  en 540, other 3.
- Length: ≤ 64 tokens 1 754, 65–192 1 500, 193–400 1 281, > 400 136; mean 153 tokens.
- Queries, 1 000 per set, random sample: (a) "first": the first sentence of a passage with ≥ 2
  sentences; (b) "mid": a random inner sentence of a passage with ≥ 3 sentences. The relevant
  document is the source passage, and the query text stays inside it. By language: first ru 441 /
  mixed 524 / en 35; mid ru 300 / mixed 597 / en 103.

**Pipelines.** fp32: PyTorch `AutoModel` fp32, the HF tokenizer (truncation 512), pooling and
prefixes as recorded in the weight file header (e5: mean, `query: ` / `passage: `; bge-m3: CLS, no
prefixes), L2-normalised. int8: `Encoder::embed_text_with` on the kit's weight files, NEON kernel,
through a throwaway example `crates/infer/examples/embed_lines.rs` (not committed).

**Harness check on synthetic data first:**

| Check | Result |
|---|---|
| my fp32, golden cases' `prefixed_text` vs the kit's PyTorch `pooled` dumps | e5: cosine 1.000000 on all 16, max abs diff 2.2e-7 |
| engine text-in (NEON) on the same texts vs the dumps | e5: min 0.999563, median 0.999772 (matches the golden test) |
| engine text-in (NEON), 664 synthetic texts vs `texts/synthetic-664.f32` | **byte-identical** |
| my fp32 vs `texts/synthetic-664.f32` | min 0.999600, p1 0.999676, median 0.999779 |
| bge-m3: my fp32 vs the kit's PyTorch dumps (golden cases) | cosine 1.000000 on all 16, max abs diff 3.6e-7 |
| bge-m3: engine text-in (NEON) vs the dumps | min 0.998485, median 0.998836 (matches the golden test) |

Retrieval: for each engine, the queries and passages from that same engine; cosine ranking over
all passages. The 95 % interval is a paired bootstrap over queries (2 000 resamples) of the mean
of int8 − fp32.

### e5: cosine int8 vs fp32, same text

| set | n | min | p1 | median |
|---|---:|---:|---:|---:|
| passages, all | 4671 | 0.999632 | 0.999731 | 0.999814 |
| passages, ru | 1960 | 0.999667 | 0.999723 | 0.999815 |
| passages, en | 540 | 0.999632 | 0.999727 | 0.999810 |
| passages, mixed | 2168 | 0.999682 | 0.999745 | 0.999815 |
| passages, <=64 tokens | 1754 | 0.999632 | 0.999716 | 0.999813 |
| passages, 65-192 tokens | 1500 | 0.999706 | 0.999746 | 0.999815 |
| passages, 193-400 tokens | 1281 | 0.999745 | 0.999763 | 0.999817 |
| passages, >400 tokens | 136 | 0.999720 | 0.999724 | 0.999788 |
| queries_first | 1000 | 0.999448 | 0.999701 | 0.999811 |
| queries_mid | 1000 | 0.999666 | 0.999732 | 0.999804 |

### e5: retrieval, queries_first (1000 queries over 4671 passages)

| group | n | metric | fp32 | int8 | int8 - fp32 | 95% CI |
|---|---:|---|---:|---:|---:|---|
| all | 1000 | R@1 | 0.8310 | 0.8360 | +0.0050 | [+0.0010, +0.0100] |
| all | 1000 | R@3 | 0.9010 | 0.9010 | +0.0000 | [-0.0050, +0.0060] |
| all | 1000 | R@10 | 0.9380 | 0.9370 | -0.0010 | [-0.0050, +0.0020] |
| all | 1000 | MRR | 0.8710 | 0.8742 | +0.0032 | [+0.0009, +0.0057] |
| ru | 441 | R@1 | 0.7891 | 0.7937 | +0.0045 | [+0.0000, +0.0113] |
| ru | 441 | R@3 | 0.8685 | 0.8707 | +0.0023 | [-0.0068, +0.0113] |
| ru | 441 | R@10 | 0.9138 | 0.9138 | +0.0000 | [-0.0068, +0.0068] |
| ru | 441 | MRR | 0.8352 | 0.8381 | +0.0029 | [-0.0002, +0.0070] |
| en | 35 | R@1 | 0.8571 | 0.8571 | +0.0000 | [+0.0000, +0.0000] |
| en | 35 | R@3 | 0.9143 | 0.9143 | +0.0000 | [+0.0000, +0.0000] |
| en | 35 | R@10 | 0.9429 | 0.9429 | +0.0000 | [+0.0000, +0.0000] |
| en | 35 | MRR | 0.8861 | 0.8934 | +0.0073 | [+0.0000, +0.0191] |
| mixed | 524 | R@1 | 0.8645 | 0.8702 | +0.0057 | [+0.0000, +0.0134] |
| mixed | 524 | R@3 | 0.9275 | 0.9256 | -0.0019 | [-0.0095, +0.0038] |
| mixed | 524 | R@10 | 0.9580 | 0.9561 | -0.0019 | [-0.0057, +0.0000] |
| mixed | 524 | MRR | 0.9001 | 0.9032 | +0.0031 | [+0.0000, +0.0070] |
| <=64 tok | 259 | R@1 | 0.8378 | 0.8378 | +0.0000 | [+0.0000, +0.0000] |
| <=64 tok | 259 | R@3 | 0.8958 | 0.9073 | +0.0116 | [+0.0000, +0.0270] |
| <=64 tok | 259 | R@10 | 0.9537 | 0.9498 | -0.0039 | [-0.0116, +0.0000] |
| <=64 tok | 259 | MRR | 0.8777 | 0.8786 | +0.0009 | [-0.0014, +0.0034] |
| 65-192 tok | 469 | R@1 | 0.8891 | 0.8913 | +0.0021 | [+0.0000, +0.0064] |
| 65-192 tok | 469 | R@3 | 0.9296 | 0.9296 | +0.0000 | [-0.0064, +0.0064] |
| 65-192 tok | 469 | R@10 | 0.9424 | 0.9446 | +0.0021 | [+0.0000, +0.0064] |
| 65-192 tok | 469 | MRR | 0.9110 | 0.9125 | +0.0015 | [-0.0006, +0.0043] |
| 193-400 tok | 272 | R@1 | 0.7243 | 0.7390 | +0.0147 | [+0.0037, +0.0294] |
| 193-400 tok | 272 | R@3 | 0.8566 | 0.8456 | -0.0110 | [-0.0221, +0.0000] |
| 193-400 tok | 272 | R@10 | 0.9154 | 0.9118 | -0.0037 | [-0.0110, +0.0000] |
| 193-400 tok | 272 | MRR | 0.7957 | 0.8038 | +0.0081 | [+0.0012, +0.0166] |

top-10 overlap (mean Jaccard) 0.9193 (min 0.54); top-1 differs on 1.30% of queries (13 of 1000)
- ru: Jaccard 0.9083, top-1 differs 1.59% (n 441)
- en: Jaccard 0.9074, top-1 differs 0.00% (n 35)
- mixed: Jaccard 0.9294, top-1 differs 1.15% (n 524)

### e5: retrieval, queries_mid (1000 queries over 4671 passages)

| group | n | metric | fp32 | int8 | int8 - fp32 | 95% CI |
|---|---:|---|---:|---:|---:|---|
| all | 1000 | R@1 | 0.5920 | 0.6000 | +0.0080 | [+0.0010, +0.0150] |
| all | 1000 | R@3 | 0.7250 | 0.7280 | +0.0030 | [+0.0000, +0.0070] |
| all | 1000 | R@10 | 0.8030 | 0.7980 | -0.0050 | [-0.0120, +0.0010] |
| all | 1000 | MRR | 0.6713 | 0.6759 | +0.0046 | [+0.0011, +0.0084] |
| ru | 300 | R@1 | 0.5467 | 0.5600 | +0.0133 | [-0.0001, +0.0300] |
| ru | 300 | R@3 | 0.6833 | 0.6833 | +0.0000 | [+0.0000, +0.0000] |
| ru | 300 | R@10 | 0.7733 | 0.7567 | -0.0167 | [-0.0333, -0.0033] |
| ru | 300 | MRR | 0.6298 | 0.6366 | +0.0068 | [-0.0013, +0.0163] |
| en | 103 | R@1 | 0.5631 | 0.5631 | +0.0000 | [+0.0000, +0.0000] |
| en | 103 | R@3 | 0.6699 | 0.6796 | +0.0097 | [+0.0000, +0.0291] |
| en | 103 | R@10 | 0.7670 | 0.7476 | -0.0194 | [-0.0485, +0.0000] |
| en | 103 | MRR | 0.6367 | 0.6383 | +0.0015 | [-0.0016, +0.0058] |
| mixed | 597 | R@1 | 0.6198 | 0.6265 | +0.0067 | [-0.0017, +0.0151] |
| mixed | 597 | R@3 | 0.7554 | 0.7588 | +0.0034 | [+0.0000, +0.0084] |
| mixed | 597 | R@10 | 0.8241 | 0.8275 | +0.0034 | [-0.0034, +0.0101] |
| mixed | 597 | MRR | 0.6981 | 0.7021 | +0.0040 | [-0.0001, +0.0085] |
| <=64 tok | 71 | R@1 | 0.5493 | 0.5493 | +0.0000 | [-0.0423, +0.0423] |
| <=64 tok | 71 | R@3 | 0.7042 | 0.7042 | +0.0000 | [+0.0000, +0.0000] |
| <=64 tok | 71 | R@10 | 0.7465 | 0.7465 | +0.0000 | [+0.0000, +0.0000] |
| <=64 tok | 71 | MRR | 0.6376 | 0.6401 | +0.0025 | [-0.0194, +0.0218] |
| 65-192 tok | 412 | R@1 | 0.6408 | 0.6456 | +0.0049 | [-0.0049, +0.0146] |
| 65-192 tok | 412 | R@3 | 0.7403 | 0.7427 | +0.0024 | [+0.0000, +0.0073] |
| 65-192 tok | 412 | R@10 | 0.8155 | 0.8058 | -0.0097 | [-0.0218, +0.0000] |
| 65-192 tok | 412 | MRR | 0.7033 | 0.7068 | +0.0035 | [-0.0011, +0.0088] |
| 193-400 tok | 517 | R@1 | 0.5590 | 0.5706 | +0.0116 | [+0.0039, +0.0213] |
| 193-400 tok | 517 | R@3 | 0.7157 | 0.7195 | +0.0039 | [+0.0000, +0.0097] |
| 193-400 tok | 517 | R@10 | 0.8008 | 0.7988 | -0.0019 | [-0.0116, +0.0058] |
| 193-400 tok | 517 | MRR | 0.6505 | 0.6562 | +0.0057 | [+0.0012, +0.0113] |

top-10 overlap (mean Jaccard) 0.9151 (min 0.54); top-1 differs on 2.90% of queries (29 of 1000)
- ru: Jaccard 0.9109, top-1 differs 3.00% (n 300)
- en: Jaccard 0.9200, top-1 differs 0.00% (n 103)
- mixed: Jaccard 0.9163, top-1 differs 3.35% (n 597)

Counts: e5-small has **0 of 6 671 texts** (passages and queries) below 0.999, the golden test's per-case bound for e5; the lowest is 0.999448.

Top-1 flips (argmax; one exact score tie is counted differently by the table above, hence 12 vs 13):
- "first": 12, of which 5 involve the relevant passage, all 5 with int8 right;
- "mid": 29, of which 12 involve it, 10 with int8 right and 2 with fp32 right.

The rest are swaps between two wrong passages.

### bge: cosine int8 vs fp32, same text

| set | n | min | p1 | median |
|---|---:|---:|---:|---:|
| passages, all | 4671 | 0.995676 | 0.997563 | 0.998556 |
| passages, ru | 1960 | 0.996042 | 0.997678 | 0.998709 |
| passages, en | 540 | 0.995861 | 0.997754 | 0.998470 |
| passages, mixed | 2168 | 0.995676 | 0.997472 | 0.998454 |
| passages, <=64 tokens | 1754 | 0.996014 | 0.997629 | 0.998817 |
| passages, 65-192 tokens | 1500 | 0.997196 | 0.997791 | 0.998524 |
| passages, 193-400 tokens | 1281 | 0.995676 | 0.997485 | 0.998331 |
| passages, >400 tokens | 136 | 0.996944 | 0.997406 | 0.998159 |
| queries_first | 1000 | 0.996460 | 0.998023 | 0.998755 |
| queries_mid | 1000 | 0.996859 | 0.997729 | 0.998789 |

### bge: retrieval, queries_first (1000 queries over 4671 passages)

| group | n | metric | fp32 | int8 | int8 - fp32 | 95% CI |
|---|---:|---|---:|---:|---:|---|
| all | 1000 | R@1 | 0.9070 | 0.9070 | +0.0000 | [-0.0050, +0.0050] |
| all | 1000 | R@3 | 0.9540 | 0.9530 | -0.0010 | [-0.0040, +0.0020] |
| all | 1000 | R@10 | 0.9740 | 0.9750 | +0.0010 | [-0.0020, +0.0040] |
| all | 1000 | MRR | 0.9327 | 0.9331 | +0.0004 | [-0.0023, +0.0032] |
| ru | 441 | R@1 | 0.8821 | 0.8821 | +0.0000 | [-0.0068, +0.0068] |
| ru | 441 | R@3 | 0.9388 | 0.9342 | -0.0045 | [-0.0113, +0.0000] |
| ru | 441 | R@10 | 0.9592 | 0.9615 | +0.0023 | [+0.0000, +0.0068] |
| ru | 441 | MRR | 0.9123 | 0.9118 | -0.0006 | [-0.0042, +0.0031] |
| en | 35 | R@1 | 0.8857 | 0.8857 | +0.0000 | [+0.0000, +0.0000] |
| en | 35 | R@3 | 0.9429 | 0.9429 | +0.0000 | [+0.0000, +0.0000] |
| en | 35 | R@10 | 1.0000 | 0.9714 | -0.0286 | [-0.0857, +0.0000] |
| en | 35 | MRR | 0.9168 | 0.9165 | -0.0003 | [-0.0029, +0.0020] |
| mixed | 524 | R@1 | 0.9294 | 0.9294 | +0.0000 | [-0.0076, +0.0076] |
| mixed | 524 | R@3 | 0.9676 | 0.9695 | +0.0019 | [+0.0000, +0.0057] |
| mixed | 524 | R@10 | 0.9847 | 0.9866 | +0.0019 | [+0.0000, +0.0057] |
| mixed | 524 | MRR | 0.9509 | 0.9522 | +0.0013 | [-0.0030, +0.0056] |
| <=64 tok | 259 | R@1 | 0.9382 | 0.9344 | -0.0039 | [-0.0116, +0.0000] |
| <=64 tok | 259 | R@3 | 0.9614 | 0.9575 | -0.0039 | [-0.0116, +0.0000] |
| <=64 tok | 259 | R@10 | 0.9768 | 0.9730 | -0.0039 | [-0.0116, +0.0000] |
| <=64 tok | 259 | MRR | 0.9526 | 0.9496 | -0.0030 | [-0.0081, +0.0001] |
| 65-192 tok | 469 | R@1 | 0.9190 | 0.9211 | +0.0021 | [-0.0043, +0.0107] |
| 65-192 tok | 469 | R@3 | 0.9659 | 0.9638 | -0.0021 | [-0.0064, +0.0000] |
| 65-192 tok | 469 | R@10 | 0.9808 | 0.9829 | +0.0021 | [+0.0000, +0.0064] |
| 65-192 tok | 469 | MRR | 0.9429 | 0.9442 | +0.0013 | [-0.0027, +0.0059] |
| 193-400 tok | 272 | R@1 | 0.8566 | 0.8566 | +0.0000 | [-0.0110, +0.0110] |
| 193-400 tok | 272 | R@3 | 0.9265 | 0.9301 | +0.0037 | [+0.0000, +0.0110] |
| 193-400 tok | 272 | R@10 | 0.9596 | 0.9632 | +0.0037 | [+0.0000, +0.0110] |
| 193-400 tok | 272 | MRR | 0.8961 | 0.8982 | +0.0022 | [-0.0034, +0.0080] |

top-10 overlap (mean Jaccard) 0.9093 (min 0.67); top-1 differs on 1.20% of queries (12 of 1000)
- ru: Jaccard 0.9109, top-1 differs 1.59% (n 441)
- en: Jaccard 0.8840, top-1 differs 2.86% (n 35)
- mixed: Jaccard 0.9097, top-1 differs 0.76% (n 524)

### bge: retrieval, queries_mid (1000 queries over 4671 passages)

| group | n | metric | fp32 | int8 | int8 - fp32 | 95% CI |
|---|---:|---|---:|---:|---:|---|
| all | 1000 | R@1 | 0.5550 | 0.5540 | -0.0010 | [-0.0100, +0.0080] |
| all | 1000 | R@3 | 0.7170 | 0.7170 | +0.0000 | [-0.0050, +0.0050] |
| all | 1000 | R@10 | 0.8170 | 0.8200 | +0.0030 | [-0.0030, +0.0090] |
| all | 1000 | MRR | 0.6514 | 0.6507 | -0.0007 | [-0.0055, +0.0039] |
| ru | 300 | R@1 | 0.6367 | 0.6233 | -0.0133 | [-0.0267, -0.0033] |
| ru | 300 | R@3 | 0.7700 | 0.7700 | +0.0000 | [-0.0100, +0.0100] |
| ru | 300 | R@10 | 0.8567 | 0.8567 | +0.0000 | [-0.0100, +0.0100] |
| ru | 300 | MRR | 0.7160 | 0.7071 | -0.0089 | [-0.0170, -0.0023] |
| en | 103 | R@1 | 0.5437 | 0.5631 | +0.0194 | [+0.0000, +0.0485] |
| en | 103 | R@3 | 0.6796 | 0.6796 | +0.0000 | [+0.0000, +0.0000] |
| en | 103 | R@10 | 0.7961 | 0.7864 | -0.0097 | [-0.0391, +0.0194] |
| en | 103 | MRR | 0.6342 | 0.6468 | +0.0126 | [+0.0007, +0.0282] |
| mixed | 597 | R@1 | 0.5159 | 0.5176 | +0.0017 | [-0.0117, +0.0151] |
| mixed | 597 | R@3 | 0.6968 | 0.6968 | +0.0000 | [-0.0067, +0.0067] |
| mixed | 597 | R@10 | 0.8007 | 0.8074 | +0.0067 | [+0.0017, +0.0134] |
| mixed | 597 | MRR | 0.6219 | 0.6230 | +0.0011 | [-0.0053, +0.0079] |
| <=64 tok | 71 | R@1 | 0.6761 | 0.6620 | -0.0141 | [-0.0423, +0.0000] |
| <=64 tok | 71 | R@3 | 0.8310 | 0.8310 | +0.0000 | [-0.0423, +0.0423] |
| <=64 tok | 71 | R@10 | 0.9014 | 0.9014 | +0.0000 | [+0.0000, +0.0000] |
| <=64 tok | 71 | MRR | 0.7655 | 0.7581 | -0.0074 | [-0.0251, +0.0052] |
| 65-192 tok | 412 | R@1 | 0.6578 | 0.6602 | +0.0024 | [-0.0121, +0.0170] |
| 65-192 tok | 412 | R@3 | 0.8010 | 0.8010 | +0.0000 | [-0.0073, +0.0073] |
| 65-192 tok | 412 | R@10 | 0.8714 | 0.8689 | -0.0024 | [-0.0121, +0.0049] |
| 65-192 tok | 412 | MRR | 0.7404 | 0.7410 | +0.0006 | [-0.0076, +0.0082] |
| 193-400 tok | 517 | R@1 | 0.4565 | 0.4545 | -0.0019 | [-0.0135, +0.0097] |
| 193-400 tok | 517 | R@3 | 0.6344 | 0.6344 | +0.0000 | [-0.0058, +0.0058] |
| 193-400 tok | 517 | R@10 | 0.7621 | 0.7698 | +0.0077 | [+0.0000, +0.0174] |
| 193-400 tok | 517 | MRR | 0.5648 | 0.5640 | -0.0008 | [-0.0071, +0.0057] |

top-10 overlap (mean Jaccard) 0.8971 (min 0.54); top-1 differs on 5.80% of queries (58 of 1000)
- ru: Jaccard 0.9029, top-1 differs 1.67% (n 300)
- en: Jaccard 0.8717, top-1 differs 17.48% (n 103)
- mixed: Jaccard 0.8985, top-1 differs 5.86% (n 597)

Counts: bge-m3 has **11 of 4 671 passages and 3 of 2 000 queries below 0.997**, the golden test's per-case bound for bge-m3 (ru 5, mixed 5, en 1 among passages). 282 passages are below 0.998; the median over all 6 671 texts is 0.998629, above the 0.998 median bound.

Top-1 flips:
- "first": 12, of which 6 involve the relevant passage (3 int8 right, 3 fp32 right);
- "mid": 58, of which 21 involve it (10 int8 right, 11 fp32 right). 17 of the 58 are swaps between two passages with cosine ≥ 0.98 to each other, i.e. near-duplicates.
- The 17.5 % top-1 change on English "mid" queries is 18 queries. Only 2 involve the relevant passage; the swapped pairs have a median cosine of 0.997 to each other (near-identical short messages).

Reading: the overall paired intervals are narrow, ±0.5–1 pp.

- **Overall:**
  - e5-small: int8 is slightly ahead on R@1 (+0.5 and +0.8 pp, intervals exclude 0) and MRR;
    R@10 is within an interval containing 0.
  - bge-m3: every overall interval contains 0.
- **Subgroups:** with about 200 comparisons (2 models × 2 query sets × 7 groups × 4 metrics), about
  10 would exclude 0 at 95 % by chance. The ones that do point both ways:
  - against int8: e5 ru "mid" R@10 −1.7 pp; bge ru "mid" R@1 −1.3 pp and MRR −0.9 pp;
  - for int8: e5 R@1 in the 193–400-token group; bge en "mid" MRR.
- **Conclusion:** no consistent sign that int8 ranks worse than fp32 on these texts. A thin
  Russian-query effect for bge-m3 is the one item worth re-checking on a larger query set.

Throughput on this corpus (8 single-thread engine processes vs PyTorch with 8 threads, batch 32,
wall time including model load): e5-small: engine 108 s for the 4 671 passages, PyTorch 61 s. bge-m3: engine 1 233 s, PyTorch 501 s. The 8 engine processes spread over 6 P + 6 E cores, so this is not a per-core comparison.

## Workspace on macOS

`cargo check --workspace --all-targets --exclude xtask --keep-going` on macOS:

- **Builds:** `ulei-infer`, `ulei-contracts`, `ulei-hive`, `ulei-glue`, `ulei-connector-mcp-example`.
- **Fails, Linux-only APIs (expected):**
  - `ulei-core`, through the `landlock` crate: `libc::prctl`, `PR_SET_NO_NEW_PRIVS`, `O_PATH`, `SYS_landlock_*`.
  - `rustix` items that macOS lacks: `sockopt::socket_peercred` (SO_PEERCRED) in `garden/src/serve.rs:654`, `memory/src/serve.rs:257`, `engine/src/serve.rs:531`, `runtime-adapters/src/client.rs`, `channels/src/c6/client.rs`; `SocketFlags::CLOEXEC` and `NONBLOCK`, `SendFlags::NOSIGNAL` and `RecvFlags::CMSG_CLOEXEC` in `engine/src/gateway.rs:288`, `channels`, `runtime-adapters` and `connector-test`.

Not investigated further, as the brief says. `ulei-garden --features native`, the one user of `ulei-infer`, fails only on `socket_peercred`.

## Open questions

1. **Enable NEON in `best()` on `aarch64`?** The precondition in ADR-0071 §5 ("no hardware, no
   kernel") is now met for Apple M3: fuzz, golden and probe vectors are bit-identical, and the
   whole test suite is green with NEON as the default. It is 2.2–3.2× faster than portable. Still
   untested: an `aarch64` CPU without `dotprod` running natively (only the forced widening path
   ran here), and Linux `aarch64` (Graviton, Ampere).
2. **Attention on `aarch64`.** It is portable and takes 46 % of a layer at 512 tokens (17 % at 128).
   A NEON attention under the same "same operations in the same order" rule as the AVX2 one would
   help long inputs most.
3. **NEON linear throughput.** About 34 GMAC/s, flat over length *(inferred, ~13 % of a P-core's
   SDOT peak)*. M3 also has `i8mm` (`SMMLA`, 2×8 · 8×2 int8 per instruction). A kernel built on it,
   or more token rows per weight load as in E7k on AVX2, could raise this. Bit-equality is safe
   because the block sums are exact integers.
4. **Engine vs PyTorch fp32 on Mac.** Single-thread PyTorch fp32 beats the int8 engine 2–12× here
   *(inferred cause: Accelerate/AMX)*. If the Mac is a target, the comparison that matters is int8
   NEON vs a CPU runtime without AMX, or the engine using Accelerate. I did not time ONNX Runtime
   on the Mac.
5. Golden test speed on this Mac: e5 10–15 s, bge 105–173 s, against 40 s / 499 s on the build
   host (a different machine; no ratio).
6. **bge-m3's per-case bound on real text.** The golden bound for ≥ 24 layers (every case ≥ 0.997) holds on the 16 golden cases. On these 6 671 real texts, 14 (0.2 %) fall below it (lowest 0.995676), while the median bound (≥ 0.998) holds and retrieval is unchanged. If the bound is meant for real inputs, open question 7 of ADR-0071 may want it stated as a percentile rather than a minimum. The bit-identical NEON result does not depend on this: the same 14 texts would score the same on AVX2.
