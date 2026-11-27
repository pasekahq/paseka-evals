# E3 (ADR-0071): int8 weight file, converter and int8 forward pass in Rust (e5-small)

Repo `ulei/`, branch `spike/encoder-e5-small`, commit **`33066d9`** on top of `81d236a` (local, not pushed).
Model multilingual-e5-small, checkpoint SHA-256 `1a55775f…c98477` (the same as the E0 golden manifest).
Status: **E3 on the 16 golden texts passes the pooled-cosine bound (min 0.999390 ≥ 0.999).** The
other half of the E3 criterion (recall@3 interval on the ADR-0070 §9.2 sets) was **not run**.

Labels: **[measured]** is a number from a run recorded here; **[inferred]** is a conclusion drawn from
measurements, not measured directly.

## What exists

`ulei-infer` (library, still only `serde_json`, `unsafe` still denied):
- `weights::file`: the engine's weight file. Layout: magic `ULEIINFW`, `u32` version 1, `u32` 0,
  `u64` JSON length, JSON `{"meta": {...}, "tensors": [{"name","dtype","shape","offset"}]}`, zero
  padding to 64, then a data section of blobs (`f32` / `i8` / `u32`), each at a 64-aligned offset relative
  to the data section; the file ends with the last blob. Deterministic writer; reader into owned buffers (E4: mmap).
- `kernels::{quantize, quantize_rows, linear_i8}` → `kernels::portable`: symmetric int8 (`max|x|/127`, 1 if 0;
  `f32::round` = half away from zero; clamp ±127); activations one scale per token row and per block of
  B input channels (a short last block if B does not divide K); `linear_i8`: i8×i8 summed in `i32` per block,
  `acc_f32 += s_x[block] * sum`, then `acc * s_w[out] + bias`.
- `bert::convert`: checkpoint → weight file. Linear weights (Q, K, V, O, FFN in/out) int8 per output channel
  (`.weight` i8 `[out,in]`, `.scale` f32 `[out]`, `.bias` f32); token table `embeddings.word_embeddings.weight`
  i8 `[250037,384]` in the given row order, `.scale` f32 `[250037]` in the same order, `.row_of_id` u32
  `[250037]`; positions, token type, all LayerNorms fp32. Header `meta`: `format` = `ulei-infer/bert-int8/1`,
  `config` (config.json as an object), `pooling`, **`act_block` (B, default 64, a header field)**, `source`
  (`checkpoint_sha256`, `token_order_sha256`).
- `bert::Encoder::from_file(&WeightFile)` (config, pooling and B from the header), int8 linears through
  `kernels`, LayerNorm / softmax / GELU / attention products fp32 (as in the simulation). The fp32 path
  `Encoder::new(config, &Checkpoint)` is unchanged; `Encoder::forward_layer` added for layer-wise checks.

`ulei-garden`: `ulei-garden-embed convert --checkpoint DIR --token-order FILE --pooling mean|cls
[--act-block N] --out FILE` (the place ADR-0071 §2 names). It reads config.json and model.safetensors,
hashes the checkpoint and the order file, writes `OUT.part` and renames; prints `{"bytes","sha256"}`.
`ulei-garden` now depends on `ulei-infer` (feature `bert`); ADR-0071 `Affects:` gained `dep:ulei-infer`,
module map regenerated.

Work-dir scripts (not in the repo):
- `scripts/freq_order.py`: the row order = `freqW` of `table_paging.py` (MIRACL ru-docs-3 + en-docs-3, 41 183
  texts, 3 627 672 tokens, 37 255 distinct ids; `passage: ` prefix, truncation 512; descending count, ties and
  unseen ids by id). Output `models/token-order/miracl-ru-en-docs3.u32` (SHA-256 `4d730c58285b2297ff6d5472584e1f29b26dd16e7aa3818f6ae76e2add8659fc`, details in `.json`).
- `scripts/quant_sim_dump.py` (imports `quant_sim.py` unchanged): `dump` (scheme outputs on the golden cases,
  golden format; `SIM_LN64=1` swaps the simulation's LayerNorm for the engine's f64 one), `linears` (input and
  output of every Linear call), `weights` (weight file vs the simulation's own quantisation), `compare`.
- Outputs: `models/e5-small-int8/e5-small-b64.uiw`, `golden/e5-small-sim-full-Ag64{,-ln64,-linears}/`,
  run log `reports/e3-rust-int8-golden.log`.

## 3a. Rust int8 vs the Python simulation `full-Ag64` (16 golden texts)

| Check | Result |
|---|---|
| Converter vs simulation quantisation (`quant_sim_dump.py weights`) | **bit-identical** [measured]: 0 of 21 233 664 linear int8 values, 0 of 41 472 linear scales, 0 of 96 014 208 table values, 0 of 250 037 table scales differ |
| Every Linear on the simulation's own input (288 calls, 4 cases, 8 169 984 outputs) | max abs diff **9.2e-5** on an output of 213.09 (FFN out, L5); max `|d| / (1+|y|)` **4.75e-7** [measured]: float rounding of the block combination (f32 in Rust, f64 in the simulation) |
| Embedding output | max abs **4.8e-7** (torch f32 LayerNorm vs ours); **0.0** against the simulation with the engine's LayerNorm [measured] |
| End to end, every tensor | worst max abs diff **0.119** (L09, 512-token case); pooled 1−cos 3.6e-5 … **3.2e-4** (min cos **0.999680**, empty-p) [measured] |
| Teacher forced (each layer on the simulation's previous layer) | worst layer max abs **1.5e-2**; 1.26 % of values off by > 1e-4; empty-p ≤ 1e-6 on every layer [measured] |

**End to end it is not ≈1e-5, and I found why.** The arithmetic is the same (rows 1–3). The scheme is
chaotic under float rounding: a value a few ulp from an int8 rounding boundary (`x/s` near k+0.5) rounds the
other way under any change of float order in LayerNorm, softmax, GELU or the Q·Kᵀ sums. One such flip moves one
activation by a whole step `s = blockmax/127`. Blocks that hold an outlier channel (ch. 146 / 15) have a large
step, so the flip gives ~1e-3 in a layer output, and it grows through the layers.

Proof [measured]: the **simulation against itself**, with only its LayerNorm changed from torch f32 to the
engine's f64 form (a ~1e-7 relative change), diverges the same way: worst tensor max abs **0.123**, pooled 1−cos
up to **1.6e-4** (min cos 0.999843). The size and pattern match Rust vs simulation (0.119, 3.2e-4).
Rust against that LN-matched simulation: embedding output identical (0.0), then divergence starts where the next
non-identical op is (softmax, GELU), worst 0.095, min cos 0.999699.

[inferred] Bit-equal agreement end to end would need every fp32 op bit-identical to torch. That is not a goal:
fp32 vs int8 noise (pooled 1−cos 2–6e-4) is larger than Rust vs simulation. The test therefore checks the
arithmetic per Linear (bound `|d| ≤ 1e-5·(1+|y|)`) and checks end to end only against 0.999.

## 3b. Rust int8 vs PyTorch fp32 golden (ADR acceptance ≥ 0.999 on every text)

[measured] ‖int8 − fp32‖/‖fp32‖ per tensor ranges from 0.012–0.03 (emb) up to 0.033–0.044 (L10); pooled cosine:

| case | T | cos | case | T | cos |
|---|---|---|---|---|---|
| ru-word-q | 8 | 0.999707 | ru-note-p | 81 | 0.999755 |
| en-word-q | 8 | 0.999668 | en-cal-p | 105 | 0.999762 |
| ru-short-q | 15 | 0.999640 | ru-doc-p | 122 | 0.999733 |
| en-short-q | 12 | 0.999484 | ru-long-trunc-p | 512 | 0.999732 |
| ru-short-q2 | 22 | 0.999680 | en-long-trunc-p | 512 | 0.999792 |
| en-short-q2 | 19 | 0.999665 | mixed-digits-q | 46 | 0.999741 |
| ru-chat-p | 135 | 0.999754 | emoji-rare-p | 39 | 0.999779 |
| en-mail-p | 132 | 0.999748 | **empty-p** | 4 | **0.999390** (min) |

**All 16 pass ≥ 0.999, including both 512-token texts** [measured]. For comparison, the Python `full-Ag64` on the
same 16 texts gives min 0.999437 (empty-p), with every case 1−cos 2.2–5.6e-4 [measured]. The ADR's 664-text min
(0.99950) is on longer texts. The shortest inputs are the weakest here (empty-p: 4 tokens; en-short-q 0.99948).
The margin on them is 4–5e-4.
Not done: the recall@3 half of the E3 criterion; texts beyond these 16 in Rust.

## 3c. Unit and integration tests

- `kernels::portable` (6 tests): rounding half away from zero and the clamp; zero block → scale 1; block scales
  with a short last block; `linear_i8` with power-of-two scales equals the plain f32 linear on the dequantised
  operands exactly; against an f64 naive reference of the dequantised operands (rel ≤ 1e-5) for K = 5…1536,
  B ∈ {1, 32, 64} and B > K, including K not a multiple of B; ±127 everywhere over K = 4096 (no overflow).
- `weights::file` (2): exact round trip of f32 (bit patterns incl. −0, min positive, 3e38), i8 incl. −128, u32 incl.
  MAX; 64-byte alignment of every blob; determinism; truncated / extra bytes / bad magic / bad version /
  shape-size mismatch / duplicate names refused.
- `bert` (2 new): tiny model converted (reversed row order, B = 3 with a short block), round trip of rows,
  scales and map, determinism, int8 vs fp32 cosine > 0.99, bad order / B = 0 / wrong format refused.
- `garden/tests/embed_convert.rs` (2): the real binary on a tiny checkpoint: output SHA-256 printed = file,
  byte-identical second run, digests in the header, default B = 64, opened by `Encoder::from_file`; bad order,
  B = 0, bad pooling, unknown flag → exit 1 and no file left.
- `tests/golden_int8.rs` (3, env-gated): end to end vs fp32 and simulation, teacher-forced per layer, per Linear.
- E1 `tests/golden.rs` re-run: unchanged, worst layer 8.46e-6, pooled 1.000000000 [measured].

## 3d. File size, conversion, timing (informational)

- **Weight file: 120 474 496 bytes = 114.9 MiB** [measured]: table 96.01 MB, linears 21.23 MB, table scales +
  id→row map 2.00 MB, positions 0.79 MB, the rest < 0.5 MB. ADR §6 budget "≤ 120 MB": **under if MiB, over by
  0.47 MB (0.4 %) if 10⁶ bytes**. The id→row map (1.0 MB) is what crosses. Storing the scales as f16 would bring it back under the budget; not done.
- Conversion (opt-level 3 dev build): 6.1–6.7 s wall, peak RSS 570 MiB (fp32 checkpoint on the heap); two runs
  byte-identical, SHA-256 `a5db7451d179f4f30c7ed23111e84ac1d2999e14f57eb9743b71c1fa01e4eddc` [measured].
- Reading the weight file into owned buffers: 138 ms (warm page cache) [measured].
- Forward, one thread, opt-level 3 non-LTO test profile, same process, int8 / fp32 [measured]:
  8 tok 131–142 / 60 ms; 12–22 tok 227–447 / 83–170 ms; 81 tok 1372 / 594 ms; 132–135 tok 2365–2657 / 898–971 ms;
  512 tok 10.7–10.9 / 4.2 s. **The portable int8 path is 2.4–2.9× slower than the naive fp32 path** (the int8
  run keeps intermediates; fp32 timing does not). [inferred, not profiled: `perf` is blocked by
  `perf_event_paranoid`] the i8→i32 widening multiply per 64-element block does not vectorise well on the
  baseline x86-64 target (SSE2, no `pmovsx`/`pmulld`), and each block adds a horizontal reduction and an f32 FMA.
  Rewriting the product in `i16` gave no gain (one try, reverted). Speed is E5's job, not E3's. The portable
  kernel stays the simple bit-exact reference.
- Host while measuring, **shared with another job** (`quant_sim.py --model bge-m3`, 1.3–1.7 cores): Intel Xeon
  (Skylake, IBRS), KVM, 3 vCPU, 1 thread per core, L2 12 MiB; flags avx2, avx512f, avx512bw, **no avx512_vnni /
  avx_vnni**; RAM 7.8 GiB (1.0–3.4 GiB used by others during the runs), swap 6 GiB (0.45 GiB used); load
  average 1.7–3.0; `vmstat` steal 0–14 %. rustc 1.100.0. All timings are noisy accordingly.

## Deviations from the ADR text, and decisions the ADR did not settle

1. **Pooling lives in the header** (`meta.pooling`, set by `--pooling` at conversion): the proposal of open
   question 5, now implemented. config.json is embedded whole as `meta.config`.
2. **B is a header field** (`meta.act_block`, default 64, `--act-block`); the engine reads it from the file.
   Pending: the bge-m3 block-size decision.
3. **Converter placement**: as ADR §2 says, `ulei-garden-embed convert`, quantising in Rust. No Python.
   The quantisation code is in `ulei-infer::bert::convert` (pure computation); the CLI is in garden. This adds
   the garden → `ulei-infer` dependency now (E3), not at E6, and `dep:ulei-infer` to ADR-0071 `Affects:`.
   The helper's binary size budget (`ULEI_GARDEN_EMBED_MAX_BINARY_BYTES`) was **not** re-measured: no release
   build was made.
4. **The frequency sample is not in the repository.** The order is an input file (`--token-order`, `vocab_size`
   LE u32 ids). Only its SHA-256 is recorded in the header. ADR §2 says the list is "recorded with the converter".
   Open: commit the 1 MB order file (or the script plus the sample's hashes) to pasekahq/paseka-evals or to the
   repo.
5. **Row order of the scales**: a parallel f32 array in row order (ADR allows "with its row, or in an array in
   the same order"). The map is a separate u32 tensor `row_of_id`, as the ADR describes.
6. **File format details** the ADR leaves open: own magic/version, JSON header (serde_json, no new dependency),
   offsets relative to a 64-aligned data section, tensor names = Hugging Face names without the `bert.` /
   `roberta.` prefix. The checkpoint's SHA-256 is in the header, as the ADR says.
7. **Combination of block sums in f32** (ADR §3 "combined in fp32"); the simulation does it in f64. The
   difference is ≤ 4.75e-7·(1+|y|) per Linear (3a).
8. **Activations are quantised per Linear call**: Q, K and V each quantise the same input, so the values are
   identical; no shared buffer yet (E4 buffer pool). A **short last block** is supported (none occurs in e5-small
   or bge-m3); the simulation asserts K % B = 0.
9. Rounding: Rust `f32::round`. The simulation's `sign·floor(|x|+0.5)` can differ by one ulp at an exact
   ±0.5 tie after the f32 add. It did not occur in the 117 M converted values (0 mismatches).
10. `Encoder::forward_layer` is public API added for verification only.
11. Weight file size over the 120 MB budget if MB means 10⁶ (3d).

## Gates

- `cargo fmt --all --check`: green. `cargo clippy -p ulei-infer -p ulei-garden --all-features --all-targets
  -- -D warnings`, and `-p ulei-infer` without features: green.
- `cargo test -p ulei-infer --features bert`: 27 unit + golden/golden_int8 (skip without env), green; with env at
  opt-level 3: `golden` green, `golden_int8` 3/3 green. `cargo test -p ulei-infer` (no features): 17 green.
- `cargo test -p ulei-garden` (default features): all green, including `embed_convert` 2/2.
- `cargo xtask arch`: ok. `cargo xtask module-map --check`: ok. `cargo xtask adr` (and `--base main`): only the
  known "expected 0070, found 0071".
- Not run: `python3 -m ci.broad_check` (workspace-wide), release / musl builds, MSRV 1.89 (code uses
  `as_chunks`, `is_multiple_of`, let-chains: all ≤ 1.88), `cargo deny`.

## Reproduce

```sh
E=$ENCODER_WORK_DIR
venv/bin/python scripts/freq_order.py models/token-order/miracl-ru-en-docs3
CARGO_PROFILE_DEV_OPT_LEVEL=3 cargo build -j 4 -p ulei-garden --bin ulei-garden-embed --target-dir ../target-opt3
target-opt3/debug/ulei-garden-embed convert --checkpoint models/e5-small-fp32 \
  --token-order models/token-order/miracl-ru-en-docs3.u32 --pooling mean --out models/e5-small-int8/e5-small-b64.uiw
QS_THREADS=1 venv/bin/python scripts/quant_sim_dump.py weights models/e5-small-int8/e5-small-b64.uiw
QS_THREADS=1 venv/bin/python scripts/quant_sim_dump.py dump golden/e5-small golden/e5-small-sim-full-Ag64
QS_THREADS=1 venv/bin/python scripts/quant_sim_dump.py linears golden/e5-small golden/e5-small-sim-full-Ag64-linears \
  empty-p,en-short-q,ru-chat-p,mixed-digits-q
SIM_LN64=1 QS_THREADS=1 venv/bin/python scripts/quant_sim_dump.py dump golden/e5-small golden/e5-small-sim-full-Ag64-ln64
venv/bin/python scripts/quant_sim_dump.py compare golden/e5-small-sim-full-Ag64-ln64 golden/e5-small-sim-full-Ag64
cd ulei && CARGO_PROFILE_TEST_OPT_LEVEL=3 CARGO_PROFILE_DEV_OPT_LEVEL=3 \
  ULEI_INFER_INT8_FILE=$E/models/e5-small-int8/e5-small-b64.uiw ULEI_INFER_GOLDEN_DIR=$E/golden/e5-small \
  ULEI_INFER_SIM_DIR=$E/golden/e5-small-sim-full-Ag64 ULEI_INFER_SIM_LINEAR_DIR=$E/golden/e5-small-sim-full-Ag64-linears \
  ULEI_INFER_MODEL_DIR=$E/models/e5-small-fp32 \
  cargo test -j 4 -p ulei-infer --features bert --target-dir ../target-opt3 --test golden_int8 -- --nocapture --test-threads 1
```

## Update: B = 32 (default since commit `7bb1de3`), ADR commit `0b9115a`

The bge-m3 addendum to `reports/e3-quant-sim.md` set B = 32 for both models. B is still a header field. The default
of `convert` is now 32, and the garden test now expects 32. Commits, all local and signed off:
`33066d9` (E3 code), `7bb1de3` (B = 32 default), `0b9115a` (ADR-0071, docs only).

**e5-small reconverted with B = 32** [measured]:
- File `models/e5-small-int8/e5-small-b32.uiw`: 120 474 496 bytes, the same size as with B = 64, since only the
  header value differs.
- SHA-256 `5c0dccd86466eb9556e9d1bf7c9a959bec7890a32e717d921e3b3c033b925dcc`; two runs byte-identical.
- Weights still bit-identical to `quant_sim` (0 mismatches).

**3a with B = 32: Rust vs simulation `full-Ag32`** [measured; dumps in `golden/e5-small-sim-full-Ag32{,-linears}`]:
- **Per Linear on the simulation's input** (288 calls, 8.17 M outputs): max abs diff 1.37e-4 on an output of 222.1;
  max `|d|/(1+|y|)` **7.1e-7**.
- **End to end:** worst tensor max abs diff 0.082; pooled cosine min **0.999870**.
- **Teacher forced:** worst layer 8.0e-3; 1.21 % of values off by more than 1e-4.
- Same picture as B = 64: the arithmetic agrees to float rounding, and end to end the rounding flips amplify.

**3b with B = 32: Rust int8 vs PyTorch fp32** [measured]:
- **All 16 cases ≥ 0.999. Min 0.999576** (empty-p); the others are 0.999686 to 0.999833.
- The two 512-token cases: 0.999767 and 0.999780.
- B = 64 for comparison: min 0.999390.
- The Python `full-Ag32` on the same 16 texts: min 0.999535 (empty-p).

| case | B=32 | B=64 | case | B=32 | B=64 |
|---|---|---|---|---|---|
| ru-word-q | 0.999740 | 0.999707 | ru-note-p | 0.999833 | 0.999755 |
| en-word-q | 0.999755 | 0.999668 | en-cal-p | 0.999825 | 0.999762 |
| ru-short-q | 0.999722 | 0.999640 | ru-doc-p | 0.999781 | 0.999733 |
| en-short-q | 0.999686 | 0.999484 | ru-long-trunc-p | 0.999767 | 0.999732 |
| ru-short-q2 | 0.999749 | 0.999680 | en-long-trunc-p | 0.999780 | 0.999792 |
| en-short-q2 | 0.999724 | 0.999665 | mixed-digits-q | 0.999775 | 0.999741 |
| ru-chat-p | 0.999793 | 0.999754 | emoji-rare-p | 0.999830 | 0.999779 |
| en-mail-p | 0.999799 | 0.999748 | empty-p | 0.999576 | 0.999390 |

**3d timing with B = 32** [measured]:
- **Host:** no longer shared with the simulation job; load average 1.0–1.9.
- **Reading the file:** 190 ms.
- **Forward pass, one thread, int8 / fp32:**
  - 8 tokens: 137–147 / 58–62 ms
  - 132–135 tokens: 2.48–2.57 / 0.87 s
  - 512 tokens: 10.3–10.8 / 4.0–4.9 s
- B = 32 costs nothing measurable over B = 64 in the portable kernel. Int8 is still 2.3–3× slower than naive fp32.
- Log: `reports/e3-rust-int8-b32-golden.log`.

**Helper binary size** [measured]:
- **Build:** `cargo build --release --locked -p ulei-garden --features onnx --bin ulei-garden-embed --target
  x86_64-unknown-linux-gnu` (fat LTO, `opt-level = "s"`, stripped), the build `AGENTS.md` names for the helper.
- **Before E3** (`81d236a`, built in a temporary worktree, since removed): **538 976 bytes**.
- **After** (`7bb1de3`): **620 216 bytes**.
- **Delta: +81 240 bytes (+15.1 %).** That is the `convert` subcommand plus `ulei-infer`'s converter, weight-file
  writer and safetensors reader.
- Budget `ULEI_GARDEN_EMBED_MAX_BINARY_BYTES` default 2 097 152 (`ci/budgets.sh`): it holds with 1.48 MB to spare.
- Not measured: the daemon `ulei-garden` musl binary. It does not call `ulei-infer`, so it should be unchanged
  [inferred].

**ADR-0071 edits (`0b9115a`, docs only):**
- **Section 3:**
  - B = 32 fixed for both models as a header field, replacing the "pending" text, with the block-size table.
  - The bge-m3 findings: per-row min 0.976 vs ONNX Runtime 0.975; B = 32 min 0.99799 / median 0.99872, with the
    512-token inputs the worst; 0.999 not reached by any tested scheme; block weight scales min 0.99880 at about
    19 MB (fp16); ±3e-4 accumulation-order jitter; bge-m3 is published as `.bin` only.
- **Section 4:**
  - The E3 row names e5-small ≥ 0.999 and sends bge-m3 to an open question.
  - The E3 result for e5-small, and why the check against the simulation is per Linear plus the fp32 bound.
- **Section 6:** the unit of the size budget is an open point.
- **New open questions:**
  - 7: the bge-m3 bound, for the owner, not decided. The simulation proposes min ≥ 0.997 and median ≥ 0.998;
    e5-small stays ≥ 0.999.
  - 8: where the frequency-order file lives.
  - 9: the unit of the weight-file budget, MB or MiB.
- **Open question 5** (pooling) is marked as implemented.
