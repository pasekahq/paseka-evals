# E5 (ADR-0071): int8 kernels per instruction set, e5-small

Repo `ulei/`, branch `spike/encoder-e5-small`, on top of `d9a023b` (E4). Commits, local, signed off, not pushed:

- **`fcc54fb`** (docs): E4 folded into ADR-0071 (result, "ready" defined, fault-around, `weights::map`, pool not done,
  idle to E6, flags named).
- **`add0af9`** (code): `kernels::avx2`, `kernels::neon`, run-time dispatch, fuzz and golden bit-equality tests,
  Q/K/V quantised once, fp32 attention products and quantisation compiled a second time with AVX2,
  `examples/speed_probe.rs`, `[profile.release.package.ulei-infer] opt-level = 3` (ADR-0071 §5.2, ADR-0001 §8).
- **`ffe42a9`** (docs): the E5 result in ADR-0071 §4, §5 and §6.

Model multilingual-e5-small, weight file `models/e5-small-int8/e5-small-b32.uiw` (B = 32, the E3/E4 file, unchanged).

Labels: **[measured]** = a number from a run recorded here; **[inferred]** = a conclusion, not measured directly.
**The host was rebooted at 06:32 UTC during this work (kernel 6.8.0-147 → 6.8.0-149). Every number below was measured
after the reboot, on 6.8.0-149**, except where marked "pre-reboot, not re-measured".

## Summary

- **AVX2 kernel: bit-identical, 3.0× faster end to end than portable at the same build** [measured]. 116 inputs
  (8 615 tokens) per round: portable 81.8 s → AVX2 27.0 s at opt-level 3; 142.4 s → 59.7 s at `"s"`.
- **Bit-equality holds everywhere it was checked** [measured]:
  - integer block sums and `f32` outputs of the AVX2 kernel equal portable on 1.33 million random block-sum cases and
    200 000 random linear layers (`fuzz_long`, opt-level 3), plus the quick fuzz tests in every `cargo test`;
  - the 116 pooled vectors are byte-identical to E4's (`cmp`) for portable and AVX2, at `"s"` and at 3;
  - the golden test output is unchanged: min pooled cosine 0.999576, per-Linear `|d|/(1+|y|)` 7.13e-7; the new golden
    test `every_kernel_gives_bit_identical_vectors` passes on all 16 cases.
- **Against ONNX Runtime 1.28.0 (one thread): 5.1× slower in total** with AVX2 at opt-level 3 (27.0 s vs 5.3 s), 4.0×
  on short queries, 5.0× at 512 tokens [measured]. The provisional "≤ 1.5× ORT" line of §6 is **not met**.
- **Start-up** [measured]: bound in 2.2–2.4 ms warm (unchanged); **first vector of an 8-token query 34–35 ms warm**
  (was 248–266 ms at E4), 149–170 ms with the weight file evicted. Build: probe at opt-level 3.
- **Where the time goes now** (AVX2, opt-level 3, all 116 inputs) [measured]: GELU 41 %, int8 linear 37 %, attention
  (scores + softmax + weighted sum) 15 %, activation quantisation 4 %, LayerNorm 1 %. GELU is the exact `erf` in `f64`;
  making it cheap changes outputs, so it is proposed, not done.
- **Build flags:** `opt-level = 3` for `ulei-infer` is applied (§5.2): 1.52× faster in a `ulei-garden` binary under
  fat LTO, `ulei-garden-embed` +38 200 B (620 200 → 658 400 B, budget 2 MiB).
- **NEON: compiled and linted only, never executed.** No ARM host, no `qemu-aarch64`. It is not picked by
  `Kernel::best()` (ADR-0071 §5, "no hardware, no kernel").
- **AVX-512BW: skipped.** See "Decisions".

## Host [measured]

- Intel Xeon Processor (Skylake, IBRS), KVM guest, 3 vCPU (1 thread per core), L1d 32 KiB and L2 (reported) 4 MiB per
  vCPU, no L3 reported; flags avx2, avx512f/bw/cd/dq/vl, fma; **no VNNI**.
- **Kernel 6.8.0-149-generic** (after the reboot). THP `madvise`. rustc 1.100.0; MSRV check with 1.89.0.
- RAM 7.8 GiB, ~1.5 GiB used, 6.4 GiB page cache; swap 6 GiB, 0 used.
- During the speed campaign (06:46–07:18 UTC): load average 1.2–2.4 (the campaign itself plus the post-reboot
  settling; user CPU 35 % ≈ one of three vCPUs). `vmstat 5`: steal 0 % in 374 of 381 samples, 1 % in 6, 2 % in 1.
- No other heavy job ran during timing; builds were never run concurrently with a timed run.

## What changed in the code

### Kernel interface and dispatch (`kernels/mod.rs`)

- `pub enum Kernel { Portable, Avx2, Neon }`, `Kernel::best()` (AVX2 if detected, else portable),
  `Kernel::available()`, `kernels::active()`, `kernels::select(k)` (process-wide; for measurements and tests).
  `select` is safe to use concurrently because every kernel's output is the same.
- `linear_i8` dispatches to `linear_i8_on(kernel, ...)`. A kernel only produces **integer block sums**, handed per
  (output tile of 8, token row) to a closure that calls the shared `combine`: `acc[o] += xs[b] * (sum as f32)` over
  blocks in order, then `acc * ws + bias`, the exact sequence of `portable::linear_i8`. Rust never contracts to FMA, so
  the `f32` result is bit-identical whenever the integer sums are.
- `portable::linear_i8` is unchanged and stays the public reference; `portable::block_sums` is new (the per-block
  integer reference). Portable dispatch goes through the same tiled `combine` (fuzz-checked bit-equal to the reference).
- Odd block sizes go to the portable path (the AVX2 pairing needs even blocks; B = 32 in every file so far).

### `kernels::avx2` (x86_64)

- Inputs and weights are sign-extended to `i16` (`VPMOVSXBW`) and held as pairs of neighbouring channels in one `i32`.
  The token rows are widened once per layer call; each tile of 8 weight rows is widened and transposed (8×8 `i32`
  transpose: unpack/permute) once per tile, so one 256-bit load holds pair `p` of 8 output channels.
- Per pair: broadcast the row's pair, `VPMADDWD` against the 8 channels, add into that row's accumulator. **One output
  channel per lane: no horizontal sums.** Four token rows share each weight load; a tail of 1–3 rows runs one at a time.
- **Exactness:** each product ≤ 2^14 in magnitude, a pair sum ≤ 2^15 (`-128·-128·2 = 32768` fits `i32`), so
  `VPMADDWD` neither saturates nor rounds; summing ≤ B/2 pairs per block in `i32` is exact; integer addition is
  order-free. Pairs never straddle a block (even B); an odd last channel pairs with 0. **No `maddubs`.**
- Also in this module: `quantize_rows`, `scores` and `weighted_sum` — **the portable source**, `#[inline(always)]`,
  compiled a second time inside a `#[target_feature(enable = "avx2")]` function. Same source and order of
  operations → same bits; the gains are `round` in registers instead of a `roundf` call, and 8-wide `f32` vectors.
- `unsafe`: the `#[target_feature]` calls behind a zero-size token `Avx2` that only `Avx2::detect()` makes, and
  `loadu`/`storeu` on fixed-size arrays. Each block has a `// SAFETY:` comment; `#[allow(unsafe_code)]` sits on the
  `mod avx2;` line only.

### `kernels::neon` (aarch64) — compiled only

- With `dotprod`: `SDOT` per 16 channels, via `asm!` with `.arch_extension dotprod` (the `vdotq_s32` intrinsic is
  unstable at the MSRV 1.89; checked with 1.89.0). Without: `SMULL`/`SMULL2` + `SADALP` (exact: products ≤ 2^14 in
  `i16`). `ADDV` per row and block; scalar tail.
- Per-row tiles through the shared driver and `combine`. A test-only `Neon::widening()` makes the fuzz test also run the
  widening path on a `dotprod` CPU.
- `cargo check`, `cargo clippy -D warnings` (with and without features, all targets) for
  `aarch64-unknown-linux-gnu` with rustc 1.100.0, and `cargo +1.89 check` for both targets: green. **Never executed**:
  no ARM host and no `qemu-aarch64` here.

### Model side (bert), bit-identical changes only

- `params::apply_all`: Q, K and V quantise their shared input once (was three times).
- `Layer::attention` calls `kernels::scores` and `kernels::weighted_sum` instead of its inline loops; same arithmetic.

### Tests

- `kernels::fuzz` (unit tests, deterministic xorshift64*, no dependency):
  - `block_sums_equal_portable`: 3 000 random cases. Widths 1..700 incl. 16k±1, 16k+15/17, 31/33/47/65; blocks 1..80,
    16/32/48/64/96/2 and larger than the row; 1–9 rows (the 4-row grouping and its tails); 1–27 outputs (tile tails);
    a quarter of cases only −128/−127/127.
  - `linear_i8_bit_equal_to_portable`: 1 000 random layers, `f32` outputs compared by `to_bits`, random scales and
    biases of varied magnitude and sign, for the portable tiling and every available kernel.
  - `extremes_at_the_widest_inputs`: ±128/127 everywhere, widths up to 16 384 and blocks up to 16 384, mixed-sign rows.
  - `fuzz_long` (ignored; opt-level 3): **1 333 014 block-sum kernel cases + 200 000 linear layers × 2 kernels, all
    equal** [measured, 344 s]. (Cases with odd B are not sent to AVX2.)
  - Mutation check during development (first draft): a deliberate error in the scalar tail and one in the horizontal
    reduction were each caught by all three tests. In the committed design, a real bug in the first version (widening
    of a row whose width is not a multiple of 16) was caught by the fuzz tests before any measurement.
- `tests/golden_int8.rs::every_kernel_gives_bit_identical_vectors`: each golden case embedded with every available
  kernel; pooled vectors equal bit for bit.

## Gates [measured]

- `cargo fmt --all --check`: green.
- `cargo clippy -p ulei-infer -p ulei-garden --all-features --all-targets -- -D warnings`, and `-p ulei-infer` without
  features: green (workspace pedantic lints). The same for `--target aarch64-unknown-linux-gnu`: green.
- `cargo test -p ulei-infer`: 26 + 2 green (1 ignored: `fuzz_long`). `--features bert`: 36 + 1 + 4 + 2 green, golden
  tests skipped without env. `cargo test -p ulei-garden`: all green.
- `golden_int8` with env at opt-level 3: 4/4 green, log `reports/e5-golden-int8-b32.log`; identical to the E4 log
  except timings and the added test.
- `cargo xtask arch`: ok. `cargo xtask module-map --check`: ok. `cargo xtask adr`: only the known "expected 0070, found
  0071".
- `cargo +1.89 check -p ulei-infer --all-features` (x86_64 all targets; aarch64 lib and tests): green.
- Not run: `python3 -m ci.broad_check`, `cargo deny`, the full MSRV job, `ci/budgets.sh`, the musl build (no musl
  target installed).

## Speed [measured]

Method: `examples/speed_probe.rs` embeds the 116 inputs of E4 (`e4/inputs.json`: 16 golden + 100 ru/en texts,
4–512 tokens, 8 615 tokens) in 6 rounds, one thread; round 0 is dropped as warm-up, so 5 rounds count. Per input the
median of 5; a bucket's value is the median over its inputs; the total is the sum per round (min / median of the 5
rounds). ORT: `scripts/e5_ort_speed.py` with `venv-ort128` (onnxruntime **1.28.0**), `models-onnx/e5-small/onnx/
model_quantized.onnx`, `intra_op_num_threads = 1`, `inter_op_num_threads = 1`, sequential, a warm-up pass over every
input, then 6 rounds (round 0 dropped likewise); timed: `sess.run` + mean pooling + L2 norm, same token ids.
Raw: `e5/runs/speed-*.jsonl`.

**Builds** (all `cargo build --release --locked -p ulei-infer --features bert --example speed_probe`, target
`x86_64-unknown-linux-gnu`, glibc, fat LTO, `codegen-units = 1`, `panic = "abort"`, strip, no `-C` flags, no
`target-cpu`):
- `-s`: the workspace release profile before E5, `opt-level = "s"` everywhere.
- `-o3`: plus `[profile.release.package.ulei-infer] opt-level = 3` (as committed). The probe is an example of
  `ulei-infer`, so here the whole binary is at 3 (see §5.2 for a garden binary).

| Bucket (tokens) | inputs | portable `s` | portable 3 | AVX2 `s` | **AVX2 3** | **ORT 1.28** | AVX2 3 / ORT | portable 3 / ORT |
|---|---|---|---|---|---|---|---|---|
| 4–16 | 32 | 221.1 ms | 132.0 | 81.4 | **45.8** | **11.5** | **3.97** | 11.44 |
| 17–64 | 33 | 291.3 | 175.7 | 104.8 | **56.0** | **13.4** | **4.18** | 13.10 |
| 65–192 | 49 | 2 074.3 | 1 196.1 | 848.6 | **379.7** | **71.5** | **5.31** | 16.74 |
| 512 | 2 | 9 888.3 | 5 448.9 | 5 314.0 | **2 082.9** | **413.0** | **5.04** | 13.19 |
| total per round, min / median | 116 | 140 330 / 142 427 | 80 276 / 81 808 | 58 862 / 59 660 | **26 481 / 27 027** | **5 089 / 5 310** | **5.09** | 15.41 |

- Single inputs, min / median of 5: 8-token query `ru-word-q` AVX2 3: 26.9 / 27.4 ms, ORT 8.4 / 8.5 ms, portable 3:
  69.8 / 71.2 ms. 512 tokens: AVX2 3 2 001–2 128 ms, ORT 388–416 ms.
- AVX2 over portable: 3.0× at opt-level 3, 2.4× at `"s"`. Opt-level 3 over `"s"`: 2.2× with AVX2, 1.7× portable.
- All four builds wrote byte-identical vectors (`cmp` against `e4/vectors-mmap.f32`).
- Against §6's provisional "passage embed time ≤ 1.5× ONNX Runtime": **5.0–5.3× on passages (65–512 tokens), not met.**

### Build profile in a garden binary (the helper's situation) [measured]

Fat LTO optimises the whole binary at the linking package's level, so the per-package override was also measured in a
`ulei-garden` binary: a temporary example of `crates/garden` (a copy of the speed probe; **not committed**), 16 golden
inputs, 4 rounds (3 counted), AVX2:

| Build | total per round, min / median | 512-token median |
|---|---|---|
| `"s"` everywhere | 15 058 / 15 071 ms | 5 451 ms |
| `ulei-infer` at 3 (committed) | 9 899 / 9 919 ms (**1.52×**) | 3 629 ms |
| `ulei-garden` at 3 instead | 9 279 / 9 370 ms (1.61×) | 3 073 ms |
| for comparison: the `ulei-infer` example at 3 | 6 106 / 6 265 ms (2.41×) | 2 038 ms |

**Sizes** (release, `x86_64-unknown-linux-gnu`, `--features onnx`) [measured]: `ulei-garden-embed` 620 200 → 658 400 B
(+38 200 B; budget 2 097 152 B); daemon `ulei-garden` 2 023 096 B both ways. The helper holds only the converter of
`ulei-infer` today; the forward-pass example grows 417 928 → 455 368 B (+37 440 B), the order of what E6 adds
[inferred]. Musl not measured (no target).

## Start-up [measured]

`scripts/e4_startup.py` (unchanged from E4) with `examples/mem_probe.rs` built as above, AVX2 picked by `best()`,
5 runs each; "cold" evicts the weight file with `POSIX_FADV_DONTNEED`.

| Probe build | Cache | Bound (in process) | First vector, 8-token query (in process) | First vector (wall from spawn) |
|---|---|---|---|---|
| opt-level 3 (`ulei-infer`, whole example) | warm | 2.2–2.4 ms | **31.9–32.6 ms** | **34.0–34.8 ms** |
| opt-level 3 | cold | 7.6–8.8 ms | 147–168 ms | 149–170 ms |
| `"s"` | warm | 2.2–2.7 ms | 53.0–55.6 ms | 54.8–57.3 ms |
| `"s"` | cold | 7.6–8.1 ms | 163–170 ms | 165–172 ms |
| E4 (portable, `"s"`, pre-E5, kernel 6.8.0-147) | warm | 2.3–3.9 ms | 245–264 ms | 248–266 ms |

Both readings of §6's "ready ≤ 100 ms warm" now hold on this host (bound and first short vector). In a garden binary
the first vector would be about 1.5× the opt-level-3 example's [inferred from the table above], ~50 ms.

## Where the time goes now [measured]

Coarse `Instant` timers around each operation (a temporary patch, **not committed**: `scratch/prof2.py`), AVX2,
opt-level 3 example build, round 1 of 2 over the 116 inputs (round 0 dropped). Timer overhead ~1 % [inferred: untimed
remainder 1 %].

| Part | ≤ 8 tokens (3 inputs) | 81–135 tokens | 512 tokens (2 inputs) | all 116 inputs |
|---|---|---|---|---|
| total | 68 ms | 9 077 ms | 3 942 ms | 25 066 ms |
| GELU (exact `erf` in `f64`) | 41 % | 43 % | 31 % | **41 %** |
| int8 linear (block sums + combine) | 52 % | 38 % | 28 % | **37 %** |
| attention scores (Q·Kᵀ) | 0 % | 5 % | 15 % | 6 % |
| softmax (`expf`) | 0 % | 4 % | 10 % | 5 % |
| attention weighted sum | 0 % | 3 % | 10 % | 4 % |
| activation quantisation | 4 % | 4 % | 3 % | 4 % |
| LayerNorm | 1 % | 1 % | 1 % | 1 % |
| embeddings, residuals, pooling | < 1 % | < 1 % | < 1 % | < 1 % |

- **Int8 linear.** 181 GMAC per round in 9.3 s ≈ 20 GMAC/s [inferred]. On short inputs a large share is reading and
  repacking the 20 MiB of weights per forward: an experiment that skipped the products but kept the packing took about
  40 % of the linear time on ≤ 8-token inputs (pre-reboot, kernel 6.8.0-147, **not re-measured**).
- **GELU** costs about as much as all linear layers: 18.9 M calls for two 512-token inputs at ~64 ns each [inferred
  from the table].
- **Attention** is 35 % at 512 tokens and 6–15 % below: ADR §5.1's threshold (15 %) is crossed at long inputs only.
- An AVX2-compiled `quantize_rows` and the attention products, and quantising Q/K/V once, were the bit-identical wins
  taken. Their before/after was measured only before the reboot and is not quoted.

## Proposals (change outputs or are larger than "cheap"; not done)

1. **GELU in `f32` with a vectorisable `erf`** (minimax or rational, ~1e-7 relative): the largest single item (41 %).
   Changes outputs by a few ulp of `f32`, so the golden bound (≥ 0.999) must be re-run; expected end-to-end gain about
   1.6× [inferred: removing ~95 % of 41 %].
2. **`VPMADDUBSW` with a proven bound.** The format clamps weights and activations to [−127, 127] (`quantize`, the
   converter). With `abs(x)` as the unsigned operand and `sign(w, x)` as the signed one, a pair sum is at most
   2·127·127 = 32 258 < 32 767: no saturation, and 32 products per instruction instead of 16, no widening. It needs the
   [−127, 127] guarantee enforced at load (a scan of the weights, about 20 MiB once) and in `quantize_rows`, and a fuzz
   test that excludes −128 by construction. Not done: decision 1 asked for it only with a proof; this is the proof, for
   the architect to accept.
3. **AVX-512BW of the current design** (16 output lanes per register, same pairing). Skylake lowers its clock under
   512-bit integer work; to be measured.
4. **Fused attention (§5.1)** for long inputs: scores as a small fp32 GEMM over all keys at once (keys transposed per
   head), keeping each score's order of operations, so bit-identical is possible.
5. **Weight packing once per process** (the transposed pair layout), in place of per call: saves the repacking on short
   inputs but costs ~40 MiB anonymous (2× the int8 weights) against the dirty budget. Not recommended for e5-small's
   RSS profile; a smaller variant packs per call but keeps the tile of the last call.
6. The buffer pool of §3 (still open from E4).

Even with 1 and 2, ORT's 5.3 s per round implies the 1.5× line needs roughly another 2× from the linear and attention
kernels on this host [inferred]. §6 calls the line provisional; it needs a decision (below).

## Decisions made here, and deviations from the brief

1. **AVX2 kernel shape differs from a per-row dot kernel.** A first draft (per row, 8 outputs, `VPMADDWD` on
   sign-extended `i8`, horizontal sums per block) was bit-exact but slow; it was replaced by the one-output-per-lane
   design above before any committed measurement. Exactness reasoning unchanged (widening + `madd_epi16`).
2. **The fp32 combine lives in shared code** (`kernels::combine`) as decision 1 asked; the arch kernel calls it through
   a closure per (tile, row), so the combine is also compiled into the AVX2 function — the same source, so the same
   bits (checked by the fuzz test with `to_bits`).
3. **NEON is not enabled.** Decision 2 said "sdot when dotprod is detected"; ADR-0071 §5 says a kernel is enabled only
   after a run on hardware with its flag. Resolved for the ADR: it is compiled, linted and wired into `Kernel`, testable
   with `select(Kernel::Neon)`, but `best()` does not pick it. Enabling it is one line after `cargo test -p ulei-infer`
   (and `fuzz_long`) pass on an `aarch64` host with and without `dotprod`.
4. **AVX-512BW skipped** (decision 4: optional). A 512-bit variant of the first draft was written and fuzz-tested, and
   ran slower than that draft's AVX2 path on this host (pre-reboot, **not re-measured**; first-draft code only). It was
   removed together with the first draft, and porting the current design was not "a small addition".
5. **Opt-level 3 applied for `ulei-infer`** (decision 5: (b) is clearly faster, +38 200 B within budget). Recorded in
   ADR-0071 §5.2 and in ADR-0001 §8's text, as ADR-0027's `ulei-engine` exception is recorded there; **no `Amended by:`**
   line, since ADR-0027 has none either and ADR-0001's text does not ask for one.
6. **Three more functions in the kernel seam**: `kernels::scores`, `kernels::weighted_sum` (the attention loops, moved
   from `bert::layer` unchanged), and dispatch in `kernels::quantize_rows`. They let the AVX2 build of the same source
   be used without the model calling an arch module.
7. **A public kernel selector** (`Kernel`, `select`, `active`) for the probe and the golden test. It is process-wide
   global state in a library; acceptable only because outputs do not depend on it.
8. Odd activation block sizes run on the portable path. Every file so far has B = 32; the converter accepts any B.

## Not settled by the ADR

- §6 "≤ 1.5× ONNX Runtime": measured 5.1×; whether the line stands, moves, or waits for proposals 1–4 is for the owner.
- Whether a library may carry a per-package opt-level permanently (done here with measurements, §5.2), and whether
  `ulei-garden` itself should go to 3 at E6 (6 % more, but its daemon shares the package).
- Whether `kernels::select` stays public.

## Not done / not run

- NEON executed anywhere (compiled only); any `aarch64` timing.
- AVX-512BW (skipped), VNNI (no hardware).
- The musl build and `ci/budgets.sh`; `ci.broad_check`; `cargo deny`; the full MSRV job (only `cargo +1.89 check`).
- Memory under the new kernel was not re-measured in full (the AVX2 path adds the widened rows, `tokens × width × 2`
  bytes, 1.5 MiB at 512 tokens for FFN out, and a 24 KiB packed tile [inferred]).
- bge-m3; the recall half of E3.

## Reproduce

```sh
E=$ENCODER_WORK_DIR; cd $E/ulei
nice cargo build --release --locked -p ulei-infer --features bert --example speed_probe --example mem_probe --target-dir ../target-e5
cd $E && scripts/e5_speed_runs.sh                     # portable/AVX2 x s/3 (needs both binaries in e5/bin), then ORT
python3 scripts/e5_speed_table.py portable-o3=e5/runs/speed-portable-o3.jsonl avx2-o3=e5/runs/speed-avx2-o3.jsonl ort=e5/runs/speed-ort.jsonl --ref ort
venv/bin/python -I scripts/e4_startup.py e5/bin/mem_probe-o3 models/e5-small-int8/e5-small-b32.uiw warm 5
cd ulei && CARGO_PROFILE_TEST_OPT_LEVEL=3 CARGO_PROFILE_DEV_OPT_LEVEL=3 cargo test -p ulei-infer --lib fuzz_long -- --ignored
```

---

# E5 follow-up (2026-11-25): `f32` GELU, `VPMADDUBSW`, attention

Repo `ulei/`, branch `spike/encoder-e5-small`, on top of `ffe42a9`. Commits, local, signed off, not pushed:

- **`20e5f6c`** (code): `f32` GELU formula in the int8 path. **Changes outputs.**
- **`fc34a28`** (code): `VPMADDUBSW` in the AVX2 kernel. Bit-identical to `20e5f6c`.
- **`f53cf1f`** (code): `kernels::attention` with the keys transposed per head. Bit-identical to `fc34a28`.
- **`b9898a1`** (docs): ADR-0071 §2, §3, §4, §5, §5.1, §6.

Same model and weight file as above (`e5-small-b32.uiw`, unchanged). **[measured]** / **[inferred]** as above.

## Summary

- **Speed, all 116 inputs, one thread, median round** [measured, one session, quiet host]: E5 25.6 s → `f32` GELU
  14.4 s → `VPMADDUBSW` 14.1 s → attention 13.2 s. ONNX Runtime 1.28.0: 4.64 s. **Ratio to ORT 5.52 → 3.11 → 3.03 →
  2.84.** The "≤ 1.5× ORT" line is still not met; it stays as the owner's decision.
- **Accuracy after the GELU change** [measured]: golden min pooled cosine against PyTorch fp32 **0.999562** (was
  0.999576; the 4-token `empty-p` both times), all 16 ≥ 0.999. Steps 2 and 3 are bit-identical (116 vectors `cmp`-equal,
  golden output table identical).
- **GELU formula**: rational `erf` for |z| < 2, rational `erfc` for 2 ≤ |z| < 4, `x` or `0·x` beyond; plain `f32`
  operations only. **Max abs error vs exact GELU over every finite `f32`: 6.1e-7 (at x = 2.77)** [measured, exhaustive].
- **±127 premise: held, and the kernel does not depend on it for the weights.** See "Step 2".
- **Time split now** [measured, timer build]: int8 linear 61 %, attention 25 % (scores 11, softmax 9, weighted sum 5),
  quantisation 7 %, LayerNorm 2 %, GELU 2 %.

## Host and load [measured]

- Same host as above: Intel Xeon (Skylake, IBRS), KVM, 3 vCPU, avx2 + avx512f/bw/cd/dq/vl, no VNNI; **kernel
  6.8.0-149-generic**; rustc 1.100.0. `lscpu`: 1 thread per core, L1d 32 KiB and L2 4 MiB per vCPU (reported), no L3.
- **Reported campaign `c1`, 08:29–08:37 UTC**: before each run the 1-minute load average was 1.14–1.50 (falling from an
  earlier burst of the owner's processes, 5-minute average 2.1–4.7); during the runs `vmstat 2` showed user CPU 36–37 %
  of 3 vCPU against 33 % for the probe alone, i.e. **other load about 0.1 vCPU**; steal mean ≤ 0.12 %, max 4 % (one
  sample in the E5 baseline run), 0–1 % elsewhere. Not marked "under load". Files: `e5b/runs/host-*-c1.txt`,
  `vmstat-*-c1.txt`.
- **Under load, not used (listed for completeness)**: a first set of timer profiles at 08:16–08:20 UTC ran while the
  owner started several processes (load average 7.5–10.9, `vmstat` user 90 %); discarded and re-run in `c1`. Quick A/B
  checks during development (two rounds, some at load 2–10) are not quoted.
- An earlier pass outside `c1` (07:47–08:13 UTC, load average 0.8–1.6, others 0.2–0.3 vCPU) gave E5 25.0 s, GELU 15.2 s,
  `VPMADDUBSW` 14.0 s, ORT 4.75 s (medians). It agrees with `c1` within 6 %; `c1` is the one reported because all five
  builds ran back to back in it.

## Step 1 — `f32` GELU (`20e5f6c`)

- `ops::gelu_f32` (doc comment holds the full definition) with `z = x · FRAC_1_SQRT_2` (`f32`), `a = |z|`, `t = z²`:
  - `a < 2`: `(0.5x) · (1 + (z·P1(t)) / Q1(t))`, P1 = [1.1283816, 0.14728093, 0.040004592, 0.00055564323],
    Q1 = [1, 0.4638774, 0.09001685, 0.008015547] (lowest degree first, Horner from the top);
  - `2 ≤ a < 4`: `c = P2(u) / Q2(u)`, `u = a − 2`, P2 = [0.004677686, −0.010261694, 0.008611778, −0.0032639985,
    0.00046958876], Q2 = [1, 2.2227058, 2.8700864, 2.2020743, 2.2811027]; `h = (0.5x) · c`; `x − h` if `x > 0`, else `h`;
  - `a ≥ 4`: `x` if `x > 0`, else `0 · x` (`−0`; `NaN` for `NaN` and `−∞`, as the exact form).
  - Fitted here with a weighted Lawson iteration (weight |z|, the GELU error's factor) in `numpy`, coefficients rounded
    to `f32`, then checked in Rust. Scratch: `scratch/gelu/fit2.py`. Eigen's single-interval rational `erf` was tried
    first: 1.37e-6 max error (above the target), from `f32` rounding near |z| = 4.
- **Error** [measured]: `ops::tests::gelu_f32_error_over_every_f32` (ignored; 3 threads, 123 s at opt-level 3) compares
  every finite `f32` with the exact GELU in `f64` (the crate's `erf`; for |z| ≥ 6, `x` or 0, below 1e-15 off):
  **max abs error 6.11e-7 at x = 2.7727**.
- **Bit-equality** [measured]: `kernels::gelu` = the portable source, compiled a second time under
  `#[target_feature(enable = "avx2")]` (LLVM vectorises it, branches become selects). Fuzz `gelu_bit_equal_to_portable`
  (every 4 093rd bit pattern + branch edges + 200 000 values in ±12, slices of every length 0–40) in every `cargo test`;
  `fuzz_long` checks **every one of the 2³² bit patterns**, AVX2 against the scalar formula. NEON: same source, compiled
  only.
- fp32 reference path unchanged: `golden` (E1) worst layer max abs diff 8.46386e-6, as before.
- **Accuracy** [measured]:

| Check | E5 (exact GELU) | `f32` GELU |
|---|---|---|
| golden 16 vs PyTorch fp32, min pooled cosine | 0.999576 | **0.999562** (`empty-p`; all ≥ 0.999) |
| 116 inputs vs PyTorch fp32 (`scripts/e5b_fp32_vectors.py`, torch 2.15 fp32, 1 thread), min / median | 0.999576 / 0.999780 | 0.999562 / 0.999781 |
| 116 inputs, new int8 vs old int8 (`e4/vectors-mmap.f32`), min / median | — | 0.999929 / 0.999968 |
| per-Linear vs simulation, max \|d\|/(1+\|y\|) | 7.13e-7 | 7.13e-7 (linear layers unchanged) |
| teacher-forced layers vs simulation, max abs diff | 7.98e-3 | 7.98e-3 (share > 1e-4: 1.21 % → 1.37 %) |

  Logs: `reports/e5b-golden-int8-gelu.log`, `reports/e5b-golden-int8-final.log`, `reports/e5b-golden-fp32-final.log`.
- **The Python simulation scripts are not updated**: they still use the exact GELU, so the int8 engine and the simulation
  now also differ by the GELU formula (the end-to-end bound against the simulation, 0.999, still passes: 0.999833).

## Step 2 — `VPMADDUBSW` (`fc34a28`)

- **Premise checked in code** [measured by reading and tests]:
  - run-time activations: `quantize_rows` → `portable::quantize`: `(v / scale).round().clamp(-127.0, 127.0) as i8`;
    `NaN` becomes 0 (saturating cast), ±∞ give a `NaN`/∞ scale and 0 values. **Never −128.** New test
    `quantize_never_gives_minus_128` (extremes, negative maximum, ±∞, `NaN`, subnormals, 64 000 random values).
  - converter: linear weights (`quantize_rows_of` → `kernels::quantize`) and the token table (same function): **never
    −128.** New assertion in `int8_file_round_trips_and_runs_close_to_fp32`: every int8 tensor of a converted file is free
    of −128.
  - The token table is not a GEMM operand (it is dequantised row by row in the embeddings), so it does not matter here.
- **Design that needs the premise only for the activations**: unsigned operand = `VPABSB(w)` (−128 → exact unsigned 128),
  signed operand = `VPSIGNB(x_broadcast, w)` (−x where w < 0, 0 where w = 0). Exact iff x ∈ [−127, 127]. |product| ≤
  128·127 = 16 256, pair sum ≤ 32 512 < 32 767 (and ≥ −32 512): **no saturation for any weight byte**. So a weight file
  holding −128 (not from our converter) is memory-safe and gives the same numbers as portable; **no format invariant had
  to be added and nothing scans the mapped file**. The activations are checked per call instead (`Avx2::takes`:
  `x.values.contains(&i8::MIN)`, one pass over `rows × k` bytes, plus block % 4 == 0); a refused call runs portable.
- **i16 accumulation: none.** Every `VPMADDUBSW` result goes straight into `VPMADDWD` by ones (exact, i32), then
  `VPADDD`.
- Layout: quads of 4 input channels as one `i32`; the 8-row weight tile transposed as 8×8 `i32` straight from the
  bytes (no widening; packed tile 12 KiB instead of 24 KiB at k = 1536); token rows cut into quads per call. Blocks
  that are not a multiple of 4 (none in any file so far, B = 32) run portable — previously odd blocks did.
- **Fuzz** (activations as quantisation makes them, weights any `i8`; one case in 32 has −128 activations):
  - `every_pair_of_extremes_at_every_lane`: each of 3 × 3 activation pairs (−127, 127, 0) × 4 × 4 weight pairs
    (−128, −127, 127, 0) filling every quad of every row and output (and the swapped pair on odd rows/outputs, so both
    byte positions of a pair see both values): block sums and `f32` layer outputs bit-equal;
  - `extremes_at_the_widest_inputs`: ±127 activations × −128/±127 weights, widths up to 16 384;
  - `minus_128_activations_run_portable_and_stay_exact`;
  - `block_sums_equal_portable` (3 000 cases, 2 235 taken by AVX2), `linear_i8_bit_equal_to_portable` (1 000 layers);
  - `fuzz_long`: see "Gates".
  - Mutation checks [measured]: putting the magnitude on the activation side (wrong for w = −128) fails four tests;
    dropping the weight signs fails four tests.
- **116 vectors byte-identical to step 1's** (`cmp`), and `every_kernel_gives_bit_identical_vectors` passes.
- Effect [measured, `c1`]: int8 linear time 9 325 → 8 538 ms per round (−8 %), total −2.4 % (median rounds; −5 to −8 %
  on 17–192 tokens). Smaller than "2× the products per instruction" suggests: on Skylake `VPSIGNB`, `VPMADDUBSW` and
  `VPMADDWD` all issue on ports 0/1, so 32 products cost 3 p0/p1 µops instead of 2 `VPMADDWD` for 2 × 16 [inferred];
  the gain comes from no widening and the halved tile.

## Step 3 — attention (`f53cf1f`)

- `kernels::attention(query, key, value, tokens, heads, scale, context)` replaces `kernels::scores` /
  `kernels::weighted_sum`; the model calls it once per layer.
- `portable::attention`: the old per-query loop, the reference. `avx2::attention`: per head the keys transposed once
  (`keys_t[d][j]`), eight keys per register; per query the scores of 8 keys per pass with **the 8 running sums, tail
  and `((s0+s4)+(s1+s5))+((s2+s6)+(s3+s7))+tail` of `portable::dot` in the same order**, times `scale`; `ops::softmax`
  (shared, unchanged); weighted sums of 2 queries (width 32) or 1 (width 64) held in registers over all values, added in
  key order from zero (= the old `+=` into a zeroed context). Intrinsics, not the portable source recompiled: LLVM did
  not vectorise the lane-wise portable form (checked in the disassembly: scalar stores to the stack) and that first try
  was slower at 512 tokens.
- **Bit-identical, no reordering needed**: fuzz `attention_bit_equal_to_the_reference_loop` (300 cases: tokens 1–70
  around multiples of 8, 1–4 heads, widths 1, 5, 8, 13, 16, 24, 32, 36, 40, 64; values of order 1 so softmax is neither
  flat nor one-hot, some of every magnitude); a mutation of the final sum order is caught. 116 vectors byte-identical.
- Effect [measured, `c1`]: total −6.2 % (14.08 → 13.21 s), 512 tokens −14 % (1 334 → 1 145 ms), 65–192 tokens −5 %.
  Attention 4 058 → 3 425 ms per round: **weighted sum −45 %, scores −8 %, softmax 0 %**. Kept: ≥ 5 % overall.
- Tried and dropped: keys in contiguous panels of 8 (one run per pass instead of 32 strided rows): −2.4 % at 512
  tokens, +1.6 % at ~120 tokens [measured, A/B 2 × 3 rounds]: not worth it.
- Why the scores barely moved [inferred]: with the dot product's order fixed, each score needs 8 independent running
  sums, so the transposed form costs 32 broadcasts + 32 loads + 64 add/mul per 8 scores at width 32 (≈ 4 cycles per
  score, ports 0/1), about what the old horizontal form cost. Faster scores need fewer partial sums (a different order)
  or FMA: both change outputs.

## Speed [measured, campaign `c1`]

Method unchanged (`examples/speed_probe.rs`, 116 inputs of `e4/inputs.json`, 6 rounds with round 0 dropped, per-input
median of 5, bucket = median over its inputs, total = per-round sum, min / median of 5; ORT `scripts/e5_ort_speed.py` with
`venv-ort128`, onnxruntime **1.28.0**, `model_quantized.onnx`, 1 intra + 1 inter thread, re-measured in the same session).
Builds: `cargo build --release --locked -p ulei-infer --features bert --example speed_probe`, gnu, fat LTO, 1 codegen
unit, `panic = "abort"`, strip, `ulei-infer` at opt-level 3 (the probe is its example, so all of it), no `-C` flags, no
`target-cpu`. AVX2 kernel. Runner `scripts/e5b_campaign.sh c1` → `scripts/e5b_speed.sh`; table `scripts/e5_speed_table.py`.

| Bucket (tokens) | inputs | E5 (`ffe42a9`) | + GELU (`20e5f6c`) | + maddubs (`fc34a28`) | + attention (`f53cf1f`) | ORT 1.28 | ratio E5 → GELU → maddubs → attention |
|---|---|---|---|---|---|---|---|
| 4–16 | 32 | 43.9 ms | 22.1 | 21.5 | **21.0** | 9.8 | 4.48 → 2.25 → 2.19 → **2.14** |
| 17–64 | 33 | 52.9 | 28.2 | 26.0 | **25.1** | 11.7 | 4.53 → 2.42 → 2.22 → **2.14** |
| 65–192 | 49 | 361.0 | 199.2 | 188.4 | **178.2** | 63.6 | 5.68 → 3.13 → 2.96 → **2.80** |
| 512 | 2 | 1 955.2 | 1 358.2 | 1 334.1 | **1 145.0** | 340.7 | 5.74 → 3.99 → 3.92 → **3.36** |
| total per round, min / median | 116 | 24 839 / 25 625 | 14 264 / 14 426 | 13 303 / 14 081 | **12 693 / 13 206** | 4 590 / 4 643 | 5.52 → 3.11 → 3.03 → **2.84** |

- Step gains on the median total: GELU −43.7 %, maddubs −2.4 %, attention −6.2 %; together **1.94× faster than E5**.
- Vectors: E5 build = `e4/vectors-mmap.f32` byte for byte; GELU = maddubs = attention builds byte for byte.
- Raw: `e5b/runs/speed-*-c1.jsonl`, `vectors-*-c1.f32`.

## Where the time goes after each step [measured]

Timer builds (the coarse `Instant` timers of E5, now `scripts/e5b_prof.py` / `e5b_prof3.py`, applied to each commit by
`scripts/e5b_prof_build.sh`, **not committed**), rounds 1–3 of 4 summed, all 116 inputs, ms per round (the timers add
about 4–5 % to the total):

| Part | E5 | + GELU | + maddubs | + attention | 512 tokens, last |
|---|---|---|---|---|---|
| total | 26 942 | 15 130 | 14 524 | 13 769 | 2 741 |
| int8 linear | 11 078 (41 %) | 9 325 (62 %) | 8 538 (59 %) | 8 410 (**61 %**) | 1 095 (40 %) |
| GELU | 10 295 (38 %) | 281 (2 %) | 282 (2 %) | 279 (**2 %**) | 37 (1 %) |
| attention scores | 1 538 (6 %) | 1 543 (10 %) | 1 604 (11 %) | 1 468 (**11 %**) | 632 (23 %) |
| softmax (`libm` `expf`) | 1 213 (5 %) | 1 209 (8 %) | 1 224 (8 %) | 1 276 (**9 %**) | 474 (17 %) |
| attention weighted sum | 1 211 (4 %) | 1 130 (7 %) | 1 231 (8 %) | 680 (**5 %**) | 266 (10 %) |
| activation quantisation | 994 (4 %) | 1 026 (7 %) | 1 040 (7 %) | 1 020 (**7 %**) | 127 (5 %) |
| LayerNorm | 297 (1 %) | 298 (2 %) | 300 (2 %) | 300 (**2 %**) | 36 (1 %) |

- GELU 37× cheaper (10.3 s → 0.28 s). The int8 linear time also fell 16 % with the GELU change alone [measured; the
  cause is not isolated — the exact GELU's long scalar loop between the two FFN products is the likely one, inferred].
- After all three: **linear 61 %, attention 25 %**, quantisation 7 %. Nothing else dominates.

## Gates [measured]

Before each code commit: `cargo fmt --all --check`; `cargo clippy -p ulei-infer -p ulei-garden --all-features
--all-targets -- -D warnings` and `-p ulei-infer --all-targets` (workspace pedantic lints); the same clippy for
`--target aarch64-unknown-linux-gnu` and `cargo check --target aarch64-unknown-linux-gnu -p ulei-infer --features bert`;
`cargo test -p ulei-infer` (32 + 2 green at the last commit, 2 ignored), `--features bert` (42 + 1 + 4 + 2 green, golden
skipped without env), `cargo test -p ulei-garden` (all green); `cargo xtask arch` ok; `cargo xtask module-map --check`
ok. Docs commit: `cargo xtask adr` red only for the known "expected 0070, found 0071".

Long and golden runs (opt-level 3 test profile):
- `fuzz_long` at `20e5f6c`: 1 333 014 block-sum kernel cases, 200 000 layers × 2 kernels, every `f32` bit pattern
  through GELU: green, 500 s (`reports/e5b-fuzz-long-gelu.log`; the AVX2 kernel then was still the `VPMADDWD` one).
- `fuzz_long` at `f53cf1f` (all three steps): 1 483 087 block-sum kernel cases (AVX2 `VPMADDUBSW`), 200 000 layers ×
  2 kernels, 20 000 attention cases, every `f32` bit pattern through GELU: green, 620 s
  (`reports/e5b-fuzz-long-final.log`).
- `golden_int8` with env at `f53cf1f`: 4/4 green, output table identical to the run at `20e5f6c`.
- `golden` (fp32, E1) at `f53cf1f`: green, unchanged (worst layer 8.46386e-6).

## Proposals (not done)

1. **An own vectorised `exp` in softmax** (9 % in total, 17 % at 512 tokens): one `f32` formula like the GELU (range
   reduction + polynomial, no `libm`). Changes outputs, so the golden bound is re-run. It would also make softmax the
   same bits under glibc and musl: today it calls `libm` `expf`, and the E6 helper is a static musl binary whose `expf`
   is not guaranteed to round like glibc's [inferred; not checked] — the same question the GELU step removed for GELU.
2. **Attention scores** (11 %, 23 % at 512): fewer partial sums per score (e.g. one running sum per lane over the
   transposed keys) or FMA. Changes outputs (a new order, defined once in portable code).
3. **Int8 linear (61 %)**: AVX-512BW `VPMADDUBSW` (32 lanes of pairs; Skylake's 512-bit clock drop to measure), the
   weight packing once per process (RSS cost, see above), VNNI on a rented host. 8.4 s per round for 181 GMAC ≈
   21.5 GMAC/s [inferred].
4. **Activation quantisation (7 %)**: vectorise the per-block max and division explicitly; bit-identical if done in the
   same order.
5. The 1.5× line: ORT is 4.64 s; the engine is 13.2 s. Reaching 1.5× needs another 1.9× [inferred]; proposals 1–3 are
   the candidates. Owner's decision.

## Deviations from the brief and not done

- **Step 2's ±127 premise is needed only for the activations**, by putting the weights on the unsigned side; so no
  format invariant was introduced, the converter test is an extra check, and §2 states that a file holding −128 is
  memory-safe and numerically exact (stronger than "only numerically wrong").
- The AVX2 kernel's old `VPMADDWD` path was removed: blocks that are not a multiple of 4 (or −128 activations) now run
  portable, where before odd blocks did.
- Step 3's AVX2 attention is intrinsics, not "the portable source compiled with AVX2" (LLVM did not vectorise the
  lane-wise form). The order of operations is still defined by `portable::dot` / `portable::weighted_sum`, and the fuzz
  test checks it.
- `kernels::scores` and `kernels::weighted_sum` are gone from the public API (replaced by `kernels::attention`);
  `portable::scores` / `portable::weighted_sum` stay as the reference.
- Portable timing was not re-measured (only AVX2 runs on this host's default path); NEON compiled only, never run.
- Not run: `python3 -m ci.broad_check`, `cargo deny`, the MSRV job (`cargo +1.89`), the musl build, `ci/budgets.sh`,
  start-up and memory probes (no change expected: the AVX2 linear kernel no longer allocates the widened rows, `rows ×
  k × 2` bytes, and holds `rows × k` bytes of quads instead [inferred]).
- The Python simulation scripts are not updated (exact GELU there).

## Reproduce

```sh
E=$ENCODER_WORK_DIR; cd $E/ulei
git checkout f53cf1f   # or ffe42a9 / 20e5f6c / fc34a28 for each step
nice cargo build --release --locked -p ulei-infer --features bert --example speed_probe --target-dir ../target-e5
cp ../target-e5/release/examples/speed_probe ../e5b/bin/speed_probe-attn      # likewise -base, -gelu, -maddubs
cd $E && scripts/e5b_prof_build.sh f53cf1f attn $E/scripts/e5b_prof3.py       # timer builds (e5b_prof.py for 20e5f6c/fc34a28, scratch/prof2.py for ffe42a9)
scripts/e5b_campaign.sh c1
python3 scripts/e5_speed_table.py base=e5b/runs/speed-base-c1.jsonl gelu=e5b/runs/speed-gelu-c1.jsonl maddubs=e5b/runs/speed-maddubs-c1.jsonl attn=e5b/runs/speed-attn-c1.jsonl ort=e5b/runs/speed-ort-c1.jsonl --ref ort
python3 scripts/e5b_breakdown.py e5b/runs/prof-attn-c1.jsonl
venv/bin/python -I scripts/e5b_fp32_vectors.py models/e5-small-fp32 e4/inputs.json e5b/runs/vectors-fp32-torch.f32
venv/bin/python scripts/e5b_cos.py e5b/runs/vectors-attn-c1.f32 e5b/runs/vectors-fp32-torch.f32 e4/inputs.json
cd ulei && CARGO_PROFILE_TEST_OPT_LEVEL=3 CARGO_PROFILE_DEV_OPT_LEVEL=3 cargo test -p ulei-infer --lib -- --ignored --nocapture   # fuzz_long + GELU error sweep
```

---

# E5c (2026-11-25): estimates in the ADR, instruction-level profile, own `exp` in softmax

Repo `ulei/`, branch `spike/encoder-e5-small`, on top of `b9898a1`. Commits, local, signed off, not pushed:

- **`a0188c1`** (docs): ADR-0071 §5.3 "Where the remaining speed is", the architect's **estimates**, labelled as such.
- **`983eeba`** (code): `ops::exp_f32` / `ops::softmax_f32` in the int8 path's attention. **Changes outputs.**
- **`eceec25`** (docs): ADR-0071 §5.3 measured results, kept apart from the estimates; §3, §4, §5.1.

Same model and weight file (`e5-small-b32.uiw`). **[measured]** / **[inferred]** as above. Raw files: `e5c/`.

## Summary

- **Profile** [measured, `perf` `cpu-clock` sampling at 4 kHz — the KVM guest exposes no hardware PMU, `cycles`
  unsupported]: on all 116 inputs int8 linear 58.3 %, attention 23.6 %, quantisation 7.5 %, `libc` memset/memmove
  4.2 %, LayerNorm 2.2 %, GELU 2.1 %. Inside the linear layers: integer MAC 56 %, per-block `f32` work 18 %
  (combine 14 % + storing the block sums 4 %), loads/packing/loop overhead 20 %, per-row epilogue 7 %.
- **Bound on the per-block float work** [measured, experiment build]: replacing it by one combine per row (wrong
  outputs, timing only) cuts the total 13.44 → 11.12 s (−17 %): **at most ~30 % of the linear time** on the 116
  inputs, ~36 % at 512 tokens. Below a third overall, so the "order" rule of §5.3 selects **AVX-512BW and several rows
  per pass first**; at 512 tokens the bound is just over a third (see "Order rule").
- **`exp_f32`**: Cody–Waite range reduction + degree-7 polynomial (Cephes `expf` coefficients rounded to `f32`),
  `2^k` from exponent bits; **max relative error 8.1e-8 over every `f32` in [−87.33, 0]** [measured, exhaustive].
  Portable and AVX2 bit-identical (every `f32` bit pattern) [measured].
- **Accuracy** [measured]: golden min pooled cosine against PyTorch fp32 **0.999562** (unchanged, `empty-p`), all 16 ≥
  0.999. 116 inputs: new vs previous int8 min 0.999919 / median 0.999971; vs fp32 min 0.999562 / median 0.999781
  (previous int8 0.999562 / 0.999781).
- **Speed** [measured, committed build flags, 3 alternating A/B runs]: total unchanged (12.70 → 12.75 s per round,
  noise), **512 tokens −5 %**, short inputs **+6–7 %**; ratio to ONNX Runtime 1.28.0 2.40 → 2.41 in this session.
  The short-input loss is code placement [inferred]: with LLVM's `-x86-branches-within-32B-boundaries` on both builds
  (the JCC-erratum diagnostic of §4) the same change gives **−7.4 % in total, −15 % at 512 tokens, −2 to −4 % on short
  inputs**.
- **glibc vs musl** [measured]: the musl build of the probe writes the 116 vectors **byte-identical** to the glibc
  build (for this change, and also for `b9898a1`). After this change the int8 path calls no `libm` function.
- `perf`: no package installed (`linux-tools-6.8.0-149-generic` was already present). `kernel.perf_event_paranoid`
  4 → 1 for the profile, **restored to 4** (verified); `kernel.kptr_restrict` 1, never changed.

## Host and load [measured]

- Same host: Skylake KVM guest, 3 vCPU, kernel 6.8.0-149-generic, rustc 1.100.0. No hardware PMU
  (`/sys/bus/event_source/devices` has no `cpu`; `perf stat -e cycles` "not supported").
- Campaign `c2` (09:51–09:54 UTC) **ran under load and is not used**: during the exp and ORT runs another user's
  processes took the load average from 1.4 to 8.2, `vmstat` user 61 % and 88 % (the probe alone is 33 %).
- Campaigns `c3` (09:57–10:00), `c4` (10:00–10:10) and `c5` (10:10–10:15): load average before each run 0.7–1.7,
  `vmstat` user 36.7–38.5 % (other load ≈ 0.1–0.15 vCPU), steal mean ≤ 0.3 %, max 7 % in one sample (`c5`) and 13 % in
  one sample of the ORT run of `c3`. `c3` is a single pass and is superseded by `c4` (three alternating passes); `c3`'s
  ORT run (5.94 s) was noisier than `c4`'s (5.30 s).
- The rowcombine experiment (`p1`, `p2`, 09:38–09:47): load 0.7–1.6, user 37–40 %, steal max 14 % in one sample of
  `head-p1`.
- Profiles (09:36, 09:50, 10:15) were taken at load 0.9–1.6; shares, not absolute times, are quoted from them.

## Task 1 — ADR §5.3 (`a0188c1`)

ADR-0071 §5.3 "Where the remaining speed is", after §5.2: the linear layers (block scales, multi-row, AVX-512BW,
VNNI/SDOT), attention (`exp`, scores and the FMA question), wall time (threads, length grouping), the order rule, the
expectation (1.8–2× ORT; 1.5× not without VNNI) and the decision to stop e5-small after the profile and the `exp`.
Labelled "Estimates of the architect, not measurements". The measured results are added in a separate block
(`eceec25`).

## Task 2 — instruction-level profile (no engine change)

### Method

- Probe built with symbols into a separate target dir without touching the committed profile:
  `cargo build --release --locked -p ulei-infer --features bert --example speed_probe --target-dir ../target-e5c-sym
  --config 'profile.release.debug="line-tables-only"' --config 'profile.release.strip=false' --config
  'profile.release.package.ulei-infer.strip=false' --config 'profile.release.package.ulei-infer.debug="line-tables-only"'`.
  Same `.text` size as the normal build (481 925 vs 481 959 B), same vectors (`cmp`); speed 12.1–12.5 s vs 13.0–14.0
  s per round for the normal build in back-to-back 4-round runs (within the layout noise this host shows, below).
- `perf record -e cpu-clock -F 4000` (hrtimer sampling; the only event available), the 116 inputs × 2 rounds
  (104 773 samples) and the two 512-token golden inputs × 6 rounds (57 627 samples). Files `e5c/perf-*.data` (2–4 MB).
- Attribution: `scripts/e5c_classify.py` resolves each sampled address with `addr2line -i` and takes the innermost
  inline frame in `crates/infer/src`; categories by source line (anchors found in the source of the profiled
  revision: `e5c/src-head/` for `b9898a1`). The combine is a separate (non-inlined) function, the closure
  `linear_i8_on::{closure#0}`, so the line between (i) and (ii) is a function boundary, not a skid guess. Inside the
  MAC loop the skid of timer sampling moves samples between neighbouring instructions; all of them are category (i).
- `libm` samples are `__expf_fma` (glibc's ifunc variant, identified by disassembly at the sampled addresses);
  `libc` samples are `rep stosb` (memset, zeroing new `vec!`s) and `memmove`.

### Shares [measured], `b9898a1`, `cpu-clock`

| Part | all 116 inputs | 512 tokens |
|---|---|---|
| **int8 linear** | **58.3 %** | **35.2 %** |
| (i) integer MAC: `VPABSB`/`VPSIGNB`/`VPMADDUBSW`/`VPMADDWD`/`VPADDD`, broadcasts, tile loads | 32.5 % (56 % of linear) | 21.2 % (60 %) |
| (ii) per block: `i32`→`f32`, × activation scale, add (combine) | 8.1 % (14 %) | 5.1 % (15 %) |
| (ii) per block: store of the eight `i32` block sums for the combine | 2.2 % (4 %) | 1.4 % (4 %) |
| (iii) block loop overhead (per-block slicing and loop) | 4.7 % (8 %) | 2.8 % (8 %) |
| (iii) packing the weight tile (loads from the mapping + transpose) | 4.7 % (8 %) | 0.4 % (1 %) |
| (iii) driver (tiles, rows, emit loop) and cutting activations into quads | 2.2 % (4 %) | 1.4 % (4 %) |
| (iv) per row: × weight scale + bias, store | 2.3 % (4 %) | 1.7 % (5 %) |
| (iv) per (tile, row) call of the combine: slicing, bounds checks | 1.7 % (3 %) | 1.1 % (3 %) |
| **attention** | **23.6 %** | **50.9 %** |
| scores Q·Kᵀ | 9.5 % | 23.0 % |
| softmax: `libm` `expf` | 5.5 % | 11.1 % |
| softmax: max, subtract, sum, divide | 3.3 % | 5.8 % |
| weighted sum | 4.9 % | 9.8 % |
| keys transpose, buffers | 0.5 % | 1.1 % |
| **activation quantisation** | **7.5 %** | **4.6 %** |
| divide, round, clamp, store | 5.3 % | 3.2 % |
| max \|x\| per block | 2.1 % | 1.3 % |
| `libc` memset / memmove (allocation zeroing) | 4.2 % | 2.9 % |
| LayerNorm | 2.2 % | 1.4 % |
| GELU | 2.1 % | 1.5 % |
| kernel / unknown | 0.9 % | 2.7 % |

These agree with the timer profile of the E5 follow-up (linear 61 %, attention 25 %, quantisation 7 %); the
`libc` 4 % was hidden inside the timed operations there.

### Bound on the per-block float work [measured, experiment]

- Experiment build, **not committed** (patch `e5c/experiment-row-combine.patch`, applied to the work tree, built,
  reverted; the HEAD rebuild afterwards was byte-identical to the one before): `rows_tile` keeps one `i32` accumulator
  over all blocks and stores once per row and tile; the combine converts and scales only that one sum. Outputs are
  wrong; it only times what one combine per row instead of one per block would cost.
- Two alternating passes each (`p1`, `p2`, 10 counted rounds per build):

| Bucket (tokens) | `b9898a1` | one combine per row | ratio |
|---|---|---|---|
| 4–16 | 21.1 ms | 17.4 | 0.82 |
| 17–64 | 25.7 | 20.8 | 0.81 |
| 65–192 | 182.5 | 153.5 | 0.84 |
| 512 | 1 151.9 | 1 005.4 | 0.87 |
| total per round, min / median | 12 452 / 13 441 | 10 735 / 11 124 | 0.83 |

- Removing all per-block float work saves 2.32 s of 13.44 s. With linear at 58.3 % of the time (7.84 s), that is
  **≤ 30 % of the linear time** on the 116 inputs; at 512 tokens 146 ms of 405 ms, **≤ 36 %** [inferred from the
  two measurements]. It is an upper bound: the experiment also drops the per-block loop structure (8 % of linear in
  the profile) and the block-sum stores, which a scheme with a common row scale and integer multipliers still needs in
  part. The sampling attribution alone gives 18 % (combine + stores), 26 % with the block loop overhead.

### Order rule

§5.3: "if the float combine of blocks is a third or more of linear time, the scale scheme is revisited first;
otherwise AVX-512 and multi-row". Measured: 18 % by sampling, ≤ 30 % by the experiment's upper bound on the whole
set → **AVX-512BW and several rows per pass first**. At 512 tokens alone the upper bound is 36 %; and the short-input
buckets gain 18–19 % from it, so it is not small anywhere. Flagged for the architect, not decided here.

## Task 3 — own `exp` in softmax (`983eeba`)

### Formula (`ops::exp_f32`)

Plain `f32` operations in a fixed order, no FMA, no library call (doc comment has the definition):

- `c = x.max(−87.5).min(88.375)`;
- `s = c · log2(e) + 1.5·2²³`; `k = s − 1.5·2²³` (nearest integer, ties to even); `ki = bits(s) − bits(1.5·2²³)`;
- `r = (c − k · 0.69314575) − k · 1.4286068e-6` (Cody–Waite; the high part has 15 significant bits, so `k · hi` is
  exact);
- `P(r) = ((((p5 r + p4) r + p3) r + p2) r + p1) r + p0`, p = [1.9875691e-4, 1.3981999e-3, 8.333452e-3, 4.1665796e-2,
  1.6666666e-1, 0.5] (highest first; Cephes `expf`, rounded to `f32`); `p = ((r·r)·P(r) + r) + 1`;
- `y = p · f32::from_bits((ki + 127) << 23)`.
- Edges: `x < −87.5` (−∞ included) → `+0`; `x > 88.375` → `+∞` (exact `e^x` overflows only above 88.72; softmax never
  passes `x > 0`); `NaN` → `NaN`.

`ops::softmax_f32`: max over eight running maxima then the tail; `exp_f32(v − max)`; sum in the order of
`portable::dot` (eight running sums, tail, `((s0+s4)+(s1+s5))+((s2+s6)+(s3+s7))+tail`); divide each by the sum.
`ops::Softmax { Exact, F32 }` picks `ops::softmax` (libm `expf`, the fp32 reference path, unchanged) or `softmax_f32`
(the int8 path); `kernels::attention` takes it. In `attention_avx2` the same source is compiled with AVX2: the
disassembly shows the exp loop as 8-wide `vmulps`/`vaddps`/`vpslld`/`vblendvps`, the max as `vmaxps` (+ unordered
blend), the divide as `vdivps`.

### Error [measured, exhaustive]

`ops::tests::exp_f32_error_over_every_input` (ignored; 3 threads, 63 s at opt-level 3): every `f32` from −0 to −∞
against `f64::exp`: **max relative error 8.1e-8 at x = −5.889** over the normal results (`x ≥ −87.33`); below that
(subnormal results and the flush to 0 under −87.5) max absolute error 1.0e-38, at x just below −87.5.

### Bit-equality [measured]

- `exp_bit_equal_to_the_scalar_formula`: every 4 093rd bit pattern + clamp edges ± 1 ulp + 200 000 values in
  [−100, 0], slices of every length 0–40, AVX2 vs scalar formula — in every `cargo test`.
- `softmax_f32_bit_equal_to_portable`: 3 000 random rows (1–600 values, spreads 1 to 10⁴, at times `NaN`, ±∞,
  `f32::MAX`, −0).
- `attention_bit_equal_to_the_reference_loop` now runs both softmaxes.
- `fuzz_long`: + 200 000 softmax rows and **every one of the 2³² bit patterns through `exp_f32`** (with the earlier 1.5 million block-sum cases, 200 000 layers, 20 000 attention shapes, now with both softmaxes, and every bit pattern through GELU): green, 1 066 s at opt-level 3 (`reports/e5c-fuzz-long-exp.log`).
- NEON: same source; `cargo check` and `clippy -D warnings` for `aarch64-unknown-linux-gnu`: green; not executed.
- fp32 reference path: `golden` (E1) output table identical to `b9898a1`'s (worst layer 8.46386e-6).

### Accuracy [measured]

| Check | `b9898a1` | own `exp` |
|---|---|---|
| golden 16 vs PyTorch fp32, min pooled cosine | 0.999562 (`empty-p`) | **0.999562** (`empty-p`; all 16 ≥ 0.999; others move by ≤ 5e-5) |
| 116 inputs vs PyTorch fp32 (`e5b/runs/vectors-fp32-torch.f32`), min / median | 0.999562 / 0.999781 | 0.999562 / 0.999781 |
| 116 inputs, new vs previous int8 (`e5b/runs/vectors-attn-c1.f32`), min / median | — | 0.999919 / 0.999971 |
| per-Linear vs simulation, max \|d\|/(1+\|y\|) | 7.13e-7 | 7.13e-7 |

Logs: `reports/e5c-golden-int8-exp.log`, `reports/e5c-golden-fp32-exp.log`.

### Speed [measured, campaign `c4`]

Method as before (116 inputs, one thread, 6 rounds with round 0 dropped, per-input median, bucket = median over its
inputs, total = per-round sum); here three alternating passes per build (head, exp, head, exp, head, exp; 15 counted
rounds each), then ORT 1.28.0 twice (10 rounds), all in one session; `scripts/e5c_ab.sh`, table
`scripts/e5c_pool.py`. Build: as committed (gnu, fat LTO, `ulei-infer` at opt-level 3, no `-C` flags).

| Bucket (tokens) | inputs | `b9898a1` | own `exp` | ORT 1.28.0 | `b9898a1` / ORT | own `exp` / ORT |
|---|---|---|---|---|---|---|
| 4–16 | 32 | 19.8 ms | 21.1 | 11.7 | 1.69 | 1.80 |
| 17–64 | 33 | 24.0 | 25.6 | 13.6 | 1.77 | 1.89 |
| 65–192 | 49 | 172.8 | 175.6 | 69.7 | 2.48 | 2.52 |
| 512 | 2 | 1 113.9 | **1 061.0** | 407.7 | 2.73 | **2.60** |
| total per round, min / median | 116 | 11 924 / 12 696 | 11 783 / 12 750 | 5 116 / 5 296 | 2.40 | **2.41** |

- Per pass (median totals): head 12 497 / 13 692 / 12 058, exp 12 844 / 12 588 / 12 484 ms: pass-to-pass spread of
  one build (up to 13 %) is larger than the difference.
- The short-input slowdown is consistent across passes (+6 to +11 %), although softmax is under 1 % of a short input's
  time [inferred from the profile]. **Code-placement check** (`c5`, both builds with `RUSTFLAGS="-C
  llvm-args=-x86-branches-within-32B-boundaries"`, 2 alternating passes each, vectors byte-identical to the normal
  builds; a diagnostic, not a proposal):

| Bucket | `b9898a1` aligned | own `exp` aligned | ratio |
|---|---|---|---|
| 4–16 | 20.0 ms | 19.2 | 0.96 |
| 17–64 | 24.3 | 23.9 | 0.98 |
| 65–192 | 171.2 | 162.5 | 0.95 |
| 512 | 1 126.6 | 960.4 | 0.85 |
| total per round, min / median | 11 569 / 12 393 | 11 254 / 11 471 | **0.93** |

  So the change itself is −7 % in total and −15 % at 512 tokens; without branch alignment the moved code costs the
  short inputs about as much [inferred: Skylake JCC erratum, as at E4].
- The ORT ratio of this session (2.40 for `b9898a1`) is lower than the E5 follow-up's 2.84 for the same build: ORT
  measured 5.30 s here against 4.64 s then, the engine 12.7 s against 13.2 s. Same scripts and binaries; the host
  differs between sessions [inferred]. Ratios are quoted within a session only.
- Profile after the change (`cpu-clock`, same method): softmax 8.7 % → **4.9 %** of all samples (all 116), 16.9 % →
  7.8 % at 512 tokens; no `libm` samples left. Attention 23.6 → 19.4 %.

### glibc vs musl [measured]

- `libm` symbols the probe imports after the change: `exp` and `expf` only. `exp` is `ops::erf` (`f64`, the exact GELU
  of the fp32 reference path), `expf` is `ops::softmax` (`Softmax::Exact`, fp32 reference path). The int8 path calls
  neither: the profile of the new build has no `libm` sample. Other float functions on the int8 path are not library
  calls: LayerNorm's and L2 normalisation's `f64` `sqrt` are `sqrtsd` (IEEE exact), `round` / `abs` / `max` / `min` /
  `clamp` are inlined and exact.
- `rustup target add x86_64-unknown-linux-musl` (no root), probe built for `x86_64-unknown-linux-musl` (static-pie):
  **the 116 vectors are byte-identical to the glibc build** — for this change, and also for `b9898a1` (musl's `expf`
  happened to agree with glibc's `__expf_fma` on every call here; both derive from the same algorithm [inferred]).
  After this change that agreement no longer depends on the C library.

## Gates [measured]

Before `983eeba`: `cargo fmt --all`; `cargo clippy -p ulei-infer -p ulei-garden --all-features --all-targets -- -D
warnings`, `-p ulei-infer --all-targets`, and `--target aarch64-unknown-linux-gnu --all-features --all-targets`:
green; `cargo check --target aarch64-unknown-linux-gnu -p ulei-infer --features bert`: green; `cargo test -p
ulei-infer` (36 + 2 green, 3 ignored), `--features bert` (46 + 1 + 4 + 2 green, golden skipped without env), `cargo
test -p ulei-garden`: green; `cargo xtask arch` ok; `cargo xtask module-map --check` ok. Docs commits: `cargo xtask
adr` red only for "expected 0070, found 0071". No new dependency.

## Deviations, not done

- `perf` was already installed for the running kernel; nothing was installed with `apt`. `kptr_restrict` was left at 1
  (kernel symbols were not needed; kernel samples stay unresolved, 0.9–2.7 %).
- `cpu-clock`, not `cycles`: no hardware PMU in the guest.
- The profile build's target dir (`target-e5c-sym`) was also used for the JCC diagnostic builds (`c5`); deleted at
  the end (the binaries are kept in `e5c/bin/`). The musl build lives in `target-e5` (target subdirectory).
- `exp_f32` returns `+∞` from 88.375 up, where the exact value is finite up to 88.72 (documented; never reached by
  softmax).
- The Python simulation scripts still use `exp` from `numpy` and the exact GELU (not updated).
- Not run: `ci.broad_check`, `cargo deny`, the MSRV job, `ci/budgets.sh`, the start-up and memory probes.

## Reproduce

```sh
E=$ENCODER_WORK_DIR; cd $E/ulei
# profile (needs perf_event_paranoid <= 2 for user-space cpu-clock; restore afterwards)
cargo build --release --locked -p ulei-infer --features bert --example speed_probe --target-dir ../target-e5c-sym \
  --config 'profile.release.debug="line-tables-only"' --config 'profile.release.strip=false' \
  --config 'profile.release.package.ulei-infer.strip=false' --config 'profile.release.package.ulei-infer.debug="line-tables-only"'
perf record -e cpu-clock -F 4000 -o $E/e5c/perf-all.data -- PROBE $E/models/e5-small-int8/e5-small-b32.uiw $E/e4/inputs.json avx2 2
E5C_SRC=$E/e5c/src-head/crates/infer/src python3 $E/scripts/e5c_classify.py $E/e5c/perf-all.data PROBE
# speed
cd $E && scripts/e5c_ab.sh && R=e5c/runs && python3 scripts/e5c_pool.py head=$R/speed-head-c4-1.jsonl,... exp=... ort=... --ref ort
# exp error sweep and fuzz
cd ulei && CARGO_PROFILE_TEST_OPT_LEVEL=3 CARGO_PROFILE_DEV_OPT_LEVEL=3 cargo test -p ulei-infer --lib -- --ignored --nocapture
```
