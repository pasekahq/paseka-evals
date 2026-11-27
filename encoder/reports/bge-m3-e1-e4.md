# bge-m3 through the Rust encoder engine: E1, E3, E4 (ADR-0071) — report

Date 2026-11-25. Worktree `ulei-bge/`, branch `spike/encoder-bge-m3`, created from `fda2319` of
`spike/encoder-e5-small`. **No engine code change was needed** (below); the only commit is the ADR addition, `9fad4ab` (new section 4.1).
Everything here is [measured] unless marked [inferred].

## Host

- Intel Xeon (Skylake, IBRS), KVM guest, 3 vCPU, 1 thread per core; flags incl. AVX2, AVX-512F/BW/VL, no VNNI;
  L1d 32 KiB, L2 4 MiB per vCPU ("12 MiB (3 instances)"), no L3 reported.
- 7.8 GiB RAM shared with another job (6.1 to 6.7 GiB available during the runs), swap 6 GiB unused.
- Kernel 6.8.0-149-generic; rustc 1.100.0; torch 2.15.0+cpu, transformers 5.24.1, safetensors 0.8.0; ONNX Runtime
  1.28.0 (`venv-ort128`).
- Load: another agent built and tested in the main clone at the same time. Per timed run, from `/proc/stat`
  (of 3 vCPU): 88 inputs user 1.11 / idle 1.82 / steal 0.008; 664 texts user 1.28 / idle 1.62 / steal 0.006;
  76-input clean speed run user 2.62 / idle 0.04 / steal 0.005 (the other job used ~1.6 vCPU then); timer run
  user 2.19; ORT run user 1.95. Load average 1.2 to 3.6. Speed figures are therefore **under load, informational**.
- Disk: at about 13:12 free space fell to 270 MB, caused by the other clone's `ulei/target` (20 GB at that moment,
  0.4 GB a minute later), not by this work. I deleted this work's own `target-bge` (0.8 GB, rebuildable) at that
  point; free space was 21 GB right after (the other job had cleaned up too). No run failed.

## Step 0: checkpoint

| | SHA-256 |
|---|---|
| `pytorch_model.bin` (2 271 145 830 B, as downloaded) | `b5e0ce3470abf5ef3831aa1bd5553b486803e83251590ab7ff35a117cf6aad38` |
| `model.safetensors` (2 271 064 456 B, written here) | `993b2248881724788dcab8c644a91dfd63584b6e5604ff2037cb5541e1e38e7e` |
| `tokenizer.json` (bge-m3's own) | `21106b6d7dab2952c1d496fb21d5dc9db75c28ed361a05f5020bbba27810dd08` |

- `scripts/bge_bin_to_safetensors.py`: `torch.load(..., weights_only=True, mmap=True)` only; 391 tensors, all
  float32, names without prefix (`embeddings.*`, `encoder.layer.N.*`, `pooler.*`); `save_file`, then every tensor
  read back and compared with `torch.equal` (dtype, shape, values): **all 391 equal**. 33.6 s, peak RSS 4.5 GiB.
  Record in `models/bge-m3-fp32/conversion.json`. `pytorch_model.bin` deleted after the check.

## Step 1: golden dumps (`golden/bge-m3/`)

- `scripts/dump_golden_noprefix.py`: a copy of `dump_golden.py` (the e5 script untouched) with `prefixed_text = text`,
  the last layer's name from the config (layer_23), the checkpoint hashed in a stream, and a size check before
  writing (planned 177.9 MB, under 400 MB, so **every layer of every case** is dumped). Same 16 cases as e5-small,
  no prefixes, `pooling = "cls"`; T from 2 (empty) to 512; 1 737 ids in all. 170 MiB on disk, 42 s.
- transformers 5.24.1 `AutoTokenizer` (pipeline `whitespace-split`, as every e5 baseline).
- Extra, for the E1 question below: `scripts/bge_f64_ref.py` writes a float64 reference (weights cast to f64 per
  layer, HF XLM-R arithmetic, exact erf GELU) for 6 cases into `golden/bge-m3-f64/` (tensors rounded to f32),
  137 MiB.

## Step 2: E1, fp32 reference path

Run: `tests/golden.rs`, `CARGO_PROFILE_TEST_OPT_LEVEL=3`, log `bge/e1-golden-fp32.log`; 7 min 14 s,
peak RSS 2.19 GiB (owned fp32 weights).

**Pooled: all 16 cases 1 − cos ≤ 1.6·10⁻¹² (bound 0.99999): pass.**
**Layers: 12 of 16 cases are within 1e-4 everywhere; 4 are not** (en-mail-p, en-cal-p, ru-long-trunc-p,
en-long-trunc-p), from layer 11 on. Worst 8.9·10⁻⁴ (ru-long-trunc-p, L19). The bound was not loosened; the test
fails as written.

Why: depth 24 makes PyTorch's own fp32 error larger than 1e-4. Against the float64 reference on the 6 cases
(`bge/e1-golden-vs-f64.log`, `bge/f64-ref.log`), worst max abs diff per tensor over those cases:

| Tensor | Rust fp32 vs PyTorch fp32 (all 16) | Rust fp32 vs f64 | PyTorch fp32 vs f64 |
|---|---|---|---|
| emb | 9.5e-7 | 4.8e-7 | 9.4e-7 |
| L00 | 9.5e-6 | 4.8e-6 | 9.1e-6 |
| L05 | 1.1e-5 | 6.9e-6 | 1.2e-5 |
| L09 | 1.6e-5 | 8.6e-6 | 1.4e-5 |
| L10 | 5.8e-5 | 1.6e-5 | 4.9e-5 |
| L11 | 1.7e-4 | 6.3e-5 | 1.6e-4 |
| L13 | 2.4e-4 | 1.3e-4 | 2.0e-4 |
| L15 | 3.4e-4 | 2.0e-4 | 2.3e-4 |
| L17 | 2.5e-4 | 2.1e-4 | 4.6e-4 |
| L18 | 5.6e-4 | 3.4e-4 | 6.1e-4 |
| L19 | 8.9e-4 | 4.1e-4 | 5.6e-4 |
| L20 | 8.0e-4 | 7.0e-4 | 1.0e-3 |
| L21 | 8.0e-4 | 4.3e-4 | 6.3e-4 |
| L23 | 6.4e-4 | 4.5e-4 | 6.6e-4 |

- The Rust path is closer to float64 than PyTorch fp32 is, at every layer (worst over the 6 cases 7.0e-4 vs
  1.0e-3). The 1e-4 bound sits below PyTorch fp32's own rounding error after ~10 layers of bge-m3.
- Growth: flat ~1e-5 through L09, a step at L10–L11 (×10), then 2e-4 to 9e-4 through L23. Larger on longer inputs.
  Hidden-state max |x| is 22 to 30 in every layer (channel 386 / 297), so the relative max error is ~3·10⁻⁵.
- Earlier evidence the same way: the simulation's own fp32 vs `AutoModel` on 20 bge-m3 texts had max abs diff
  4.5e-3 (`reports/quant-sim/bge-m3/verify.json`).
- Proposal, not applied: for 24 layers, state the per-layer bound against a float64 reference (Rust ≤ PyTorch fp32's
  error, or ≤ 1e-3), or keep 1e-4 for 12-layer models only. The owner decides; the test file is unchanged.

**Engine changes needed for bge-m3: none.** `bert::Config` already reads everything from `config.json`: positions
offset `pad_token_id + 1` = 2 for `xlm-roberta`, eps 1e-5, 16 heads (head width 64), 24 layers, FFN 4096,
`type_vocab_size` 1, `max_position_embeddings` 8194 (max_tokens 8192; truncation 512 comes from the tokenizer
section). Tensor names without prefix are found; `pooler.*` is ignored. CLS pooling from the manifest / header.

## Step 3: E3, int8

### Token order

- Piece → id mapping of e5-small and bge-m3 `tokenizer.json`: identical for all 250 002 pieces; normalizer,
  pre-tokenizer, post-processor and decoder equal; scores differ for 65 856 pieces (the non-`f32` scores). e5-small's
  table has 250 037 rows, bge-m3's 250 002, so the e5 file (250 037 ids) cannot be passed as is.
- Built the same way (`scripts/freq_order_model.py`, a copy of `freq_order.py` with `FREQ_MODEL`; same MIRACL
  sample, same `passage: ` text, bge-m3's tokenizer): `models/token-order/miracl-ru-en-docs3-bge-m3.u32`,
  SHA-256 `ee3384390349fcbe7650f9418a641e67602819d30a1fb69ecb086ada2d886961`. It equals the first 250 002
  entries of the e5 order exactly (the 35 extra e5 ids are the last, unseen rows).

### Conversion

`ulei-garden-embed convert --checkpoint models/bge-m3-fp32 --token-order …-bge-m3.u32 --pooling cls --out
models/bge-m3-int8/bge-m3-b32.uiw` (B = 32 default, pipeline `whitespace-split` default; dev profile at
opt-level 3, no converter change). **24.9 s, peak RSS 2.70 GiB** (2 833 496 KiB: the owned fp32 checkpoint
plus the output).

- File: **602 605 520 bytes = 602.6·10⁶ B = 574.7 MiB**, SHA-256
  `78b05392954ba1e6b9ef9a5fc47c33061e971f4d4736ddb719035c764c5f6b58`. Against "≤ 580 MB": **over in 10⁶ bytes
  (by 22.6 MB), under in MiB** — open question 9 again.
- Breakdown: linear int8 288.0 MiB; token table int8 244.1 MiB; **position embeddings fp32 32.0 MiB (8 194 rows, of
  which 514 are reachable at 512 tokens)**; tokenizer section 6.5 MiB; table scales + id map 1.9 MiB; biases and
  LayerNorm 1.2 MiB; linear scales 0.8 MiB.
- [inferred] Writing only the reachable position rows would save 31.5 MB and put the file at 571.0·10⁶ B, under the
  row in either unit. Not done (converter change; the owner's call).

### Accuracy, Rust int8 (AVX2 kernel) vs PyTorch fp32 `AutoModel`, CLS pooled cosine

The fp32 reference is `AutoModel` (1 thread, batch 1) on the same ids (`scripts/bge_ref72.py`); it equals the golden
pooled dumps (min cos 0.99999994) and the simulation's fp32 on the 72 texts (min 0.99999988).

| Set | n | min | p5 | median | < 0.999 | < 0.998 | < 0.997 |
|---|---|---|---|---|---|---|---|
| golden cases | 16 | 0.99848 | 0.99851 | 0.99884 | 10 | 0 | 0 |
| simulation's 72 texts, Rust | 72 | **0.99783** | 0.99810 | **0.99874** | 45 | 1 | 0 |
| same 72, simulation B = 32 | 72 | 0.99799 | 0.99805 | 0.99872 | 47 | 2 | 0 |
| same 72, simulation B = 32 + block weight scales | 72 | 0.99880 | 0.99891 | 0.99933 | 11 | 0 | 0 |
| — 60 synthetic (≤ 203 tokens), Rust | 60 | 0.99811 | 0.99833 | 0.99890 | 33 | 0 | 0 |
| — 12 × 512 tokens, Rust | 12 | 0.99783 | 0.99795 | 0.99812 | 12 | 1 | 0 |
| — 30 queries, Rust | 30 | 0.99876 | 0.99887 | 0.99919 | 4 | 0 | 0 |
| 664 synthetic texts (no prefixes), Rust | 664 | 0.99808 | — | 0.99894 | 361 | 0 | 0 |

Golden per case: the 7 queries 0.99875 to 0.99932; passages 0.99852 to 0.99889, the empty input (2 tokens) 0.99932;
512-token cases 0.99848 (ru) and 0.99872 (en). Text in: the file's tokenizer gives each golden case's dumped ids and `embed_text` is
bit-identical to the ids path (in `golden_int8.rs`; its 0.999 assertion fails on the 10 cases above, as expected).

- **Rust against the simulation's B = 32, per text: difference −1.5·10⁻⁴ to +1.5·10⁻⁴, mean 0.00000**, inside the
  ±3·10⁻⁴ accumulation-order jitter the simulation report states; the vectors themselves agree at min cos 0.99964
  (median 0.99985). The worst text is a 512-token one (long512-ru-02: Rust 0.99783, simulation 0.99799). No gap
  to explain.
- Against the proposal of open question 7 (min ≥ 0.997, median ≥ 0.998): **met on every set** (worst min 0.99783,
  worst median 0.99812 on the 512-token subset). Against 0.999 on every text: not met (10 of 16 golden, 45 of 72,
  361 of 664 below), as the simulation predicted. Not decided here.
- Block weight scales: the Rust numbers sit where the simulation put plain B = 32, so the simulation's +0.0008 at the
  minimum from block weight scales should carry over [inferred]. They are needed only if the owner picks a bound
  above ~0.998 at the minimum; not implemented.
- Every kernel bit-identical: `every_kernel_gives_bit_identical_vectors` (portable vs AVX2 on the 16 golden
  inputs) passes.
- Per-Linear check against the simulation's inputs: **skipped**. No per-Linear dumps exist for bge-m3, and producing
  them means a new simulation dump run (several GB of activations at 24 × 1024). The end-to-end agreement within
  the jitter above, and the bit-identical converter on e5-small, are what there is.

## Step 4: tokenizer

`tests/tokenizer_parity.rs` on the produced weight file against bge-m3's `AutoTokenizer` (truncation 512),
`scripts/bge_tok_cases.py`, log `bge/tok-parity.log`:

| Set | Texts | Ids | Mismatching texts |
|---|---|---|---|
| golden (no prefixes) | 16 | 1 737 | 0 |
| 664 synthetic, prefixes stripped (the bge-m3 input) | 664 | 43 409 | 0 |
| 664 synthetic with e5 prefixes | 664 | 45 113 | 0 |

Text in → vector equals ids in → vector: `mem_probe` with 76 texts (16 golden + 60 synthetic) as strings writes
vectors **byte-identical** to `mem_probe` with the `AutoTokenizer` ids, and to `speed_probe`'s ids-in vectors.

## Step 5: E4 memory and start-up

`mem_probe` (release, `ulei-infer` at opt-level 3, fat LTO, gnu, no `-C` flags), text in, 16 golden then the 60
synthetic texts (5 914 tokens), `bge/mem-text-60.jsonl` (ids in: `bge/mem-ids-60.jsonl`, within 0.3 MiB):

| After | RSS | Anonymous (dirty) | Clean, weight file | Peak anonymous during the step |
|---|---|---|---|---|
| bind | 5.0 MiB | 1.4 MiB | 1.2 MiB | — |
| 1 input (5 tokens) | 298.8 MiB | 1.4 MiB | 294.8 MiB | 1.4 MiB |
| 16 golden (1 737 tokens) | 330.3 MiB | 5.0 MiB | 322.7 MiB | **21.3 MiB** (512-token inputs) |
| + 60 texts (5 914 tokens) | 345.7 MiB | 7.2 MiB | 335.9 MiB | 7.2 MiB |
| ONNX Runtime int8 helper (ADR-0070 §9.2) | 891 MB peak, all anonymous | | | |
| ONNX Runtime 1.28.0, Python, this host, same 76 inputs | 847 MiB peak (`/usr/bin/time`) | | | |

- Of the clean pages: all linear weights 288 MiB (every input needs them), token table 36 MiB resident for
  7.9 MiB of rows read (fault-around), tokenizer 5 MiB.
- Budgets (§6, bge-m3): **dirty ≤ 150 MB: met (peak 21.3 MiB)**. **Clean ≤ 350 MB: 335.9 MiB = 352.2·10⁶ B:
  under in MiB, just over in 10⁶ bytes** (open question 9 again). The worst case on a broad corpus is the whole
  file, 575 MiB [inferred], clean and reclaimable; the linear weights alone are 288 MiB of it.
- Start-up (`scripts/bge_startup.py`, a copy of `e4_startup.py`; 5 runs each, an 8-token query):
  - warm page cache: **bound in 4.7 to 8.0 ms** from process start (budget ≤ 100 ms: met); first vector 180 to
    201 ms after spawn;
  - weight file evicted: bound in 11.5 to 17.3 ms; first vector 1.36 to 1.46 s (292 MiB read from disk).
  - ADR's ONNX Runtime figure for bge-m3: 25.3 s to load and warm.

## Speed (informational, under load)

One pass, one thread, release build as above, AVX2 kernel picked at run time.

| Tokens (inputs) | Rust int8, 88 inputs | Rust int8, 76 inputs | ONNX Runtime 1.28.0 int8, 76 inputs | ratio (76) |
|---|---|---|---|---|
| 4–16 | 205 ms (27) | 191 ms (27) | 94 ms | 2.0 |
| 17–64 | 365 ms (12) | 269 ms (12) | 129 ms | 2.1 |
| 65–203 | 1 793 ms (35) | 1 711 ms (35) | 707 ms | 2.4 |
| 512 | 10.0 s (14) | 9.4 s (2) | 3.66 s | 2.6 |
| total | 211.8 s, 12 058 tokens | 88.5 s, 5 914 tokens | 36.4 s | 2.4 |

- 664 texts: 644 s for 43 409 tokens (medians 250 / 320 / 1 852 ms per bucket).
- The ONNX Runtime run was not in the same minute as the Rust run, and the load differed (other job 1.6 vCPU during
  the Rust 76-input run, ~1 during ORT); the ratio is rough. "≤ 1.5× ONNX Runtime" is not met (as for e5-small).
- About 14 to 19 ms per token at every length: short inputs cost as much per token as long ones.

Where the time goes (temporary coarse timers, `scratch/bge_prof3.py` applied, built, reverted; tree clean; one pass
over the 76 inputs):

| Inputs | int8 linear | attention (whole kernel) | activation quantisation | GELU | LayerNorm |
|---|---|---|---|---|---|
| ≤ 64 tokens | 92.2 % | 1.4 % | 3.7 % | 1.1 % | 1.1 % |
| 65–203 | 84.3 % | 8.6 % | 4.2 % | 1.3 % | 1.2 % |
| 512 | 64.2 % | 30.7 % | 3.0 % | 0.9 % | 0.8 % |
| all | 80.4 % | 13.0 % | 3.9 % | 1.2 % | 1.1 % |

- Input for the kernel layout (no optimisation done): the linear layers are 80 % (92 % on queries), against 58 % on
  e5-small. One layer's int8 weights are 12 MiB (FFN matrices 4 MiB each), above the 4 MiB L2 of a vCPU, and the
  time per token does not fall with length, so the weights are streamed from memory once per token row
  [inferred from the constant ms/token; no hardware counters in this KVM guest]. Several token rows per pass
  (ADR §5.3 (b)) is the first lever for bge-m3; attention matters only at 512 tokens.

## Step 6: retrieval (run)

Estimate first: 43 409 tokens at ~15 ms ≈ 11 min Rust plus ~12 min PyTorch: under 45 min, so run.
Protocol of E2c / `e2/retrieval.py` (copy `scripts/bge_retrieval.py`): 144 documents (original language), 340
queries (170 questions × ru/en), no prefixes, ids from bge-m3's `AutoTokenizer`, 2 000 paired cluster bootstrap
resamples by question, seed 0. Rust int8 ids in (= text in, step 4).

| | R@1 | R@3 | R@10 | MRR |
|---|---|---|---|---|
| PyTorch fp32 | 77.94 | 92.06 | 98.82 | 85.64 |
| Rust int8 | 78.24 | 92.35 | 98.82 | 85.76 |

**ΔR@3 +0.29, 95 % interval [+0.00, +0.88]; ΔMRR +0.12 [−0.40, +0.66]**; 35 of 340 top-3 lists changed, 13 gold
ranks changed. Within ±2 points. Wall: PyTorch 746 s, Rust 644 s.

## Deviations and notes

- E1 per-layer bound 1e-4 not met on 4 cases (above); reported, not loosened.
- No code commit: nothing in `crates/infer` or the converter needed changing. Gates were therefore not run.
- The int8 golden test asserts 0.999 and fails on bge-m3 (10 cases); expected under open question 7.
- `target-bge` deleted during the disk incident; the probe binaries used are copies in `bge/bin/`.
- Scripts written (experiment dir only): `bge_bin_to_safetensors.py`, `dump_golden_noprefix.py`, `bge_f64_ref.py`,
  `freq_order_model.py`, `bge_tok_cases.py`, `bge_inputs.py`, `bge_ref72.py`, `bge_ref_ids.py`, `bge_acc.py`,
  `bge_speed.py`, `bge_startup.py`, `bge_ort_speed.py`, `bge_retrieval.py`; raw outputs in `bge/`.

## Not run

- Per-Linear check against simulation inputs (no bge-m3 dumps; not cheap).
- Idle RSS after 10 min (E6). Several speed rounds (one pass only). Retrieval against ONNX Runtime int8.
