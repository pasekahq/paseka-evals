# E6b: buffer pool, the musl gap, the helper's codegen, bge-m3 reconverted

Date 2026-11-25. Repo `ulei/`, branch `spike/encoder-e5-small`, from HEAD `550eccd`. Commits (not pushed):

- `b029533` Reuse the encoder engine's activation buffers (ADR-0071 section 3) — `crates/infer`
- `4b198df` Keep the engine's buffers in the garden's embedder helper — `crates/garden`
- `0c8c4ad` Pack full activation quads without a memcpy call — `crates/infer/src/kernels/avx2.rs`
- `00033c8` ADR-0071: record E6b, the buffer pool, the musl gap and the helper's codegen

Raw data: `e6b/raw/`, binaries `e6b/bin/`, scripts `e6b/{quiet,session,session2,ab,build}.sh`, `e6b/summ.py`,
shims `e6/remeasure/exp/count_alloc.so`, `e6b/exp/count_mem.{c,so}`. Labels: **[measured]** a number from a run in
`raw/`; **[inferred]** a conclusion not observed directly.

## Method

As `reports/e6-remeasure.md`: pilot host (KVM, Skylake, 3 vCPU, no PMU), rustc 1.100.0, release profile as
committed (`"s"`, `ulei-infer` at 3, fat LTO, one codegen unit), no `RUSTFLAGS`; musl with
`CC_x86_64_unknown_linux_musl=gcc AR_x86_64_unknown_linux_musl=ar`. One thread, 116 inputs (8 615 tokens), 1 warm-up
+ 5 rounds, bucket = sum of the bucket's latencies per round, median over rounds; bge-m3: 76 inputs (5 914 tokens),
1 warm-up + 3 rounds; ORT 1.28.0 from `venv-ort128` in the same session (bge ORT: a warm-up pass, then 3 rounds).

- **Quiet check before every run** (`e6b/quiet.sh`: busy vCPUs of other processes over 10 s, waits while ≥ 0.3,
  up to 15 min). Session 1 (13:30–16:10 local, before/after the pool, HEAD binaries side by side): other load 0.08 to
  0.27 vCPU at each check (one first check at 0.39, waited 10 s); session 2 (16:28–, final code): 0.09 to 0.15.
  During runs the host was 1.09 to 1.12 vCPU busy (the measured thread + ~0.1), steal 0.03 to 0.14 %; one run
  (`p-fin-musl`) saw 1.27 vCPU (another process for part of it; spread 11.55–13.05 s). Files `raw/*.stat*`,
  `raw/*.load*`, `raw/quiet.log`.
- "HEAD" binaries are those of `e6/remeasure/bin/` (built from `550eccd`, code `417fe8c`), re-timed in session 1.

## Part 1: the buffer pool

**What changed.** `bert::Workspace` holds every activation of the forward pass (token states, attention context,
Q/K/V, the feed-forward inner layer, one dequantised table row, the quantised linear input) and a
`kernels::Scratch` with the kernels' own buffers (AVX2 quads, packed weight tile, block sums, transposed keys,
attention probabilities). Each buffer grows to the largest input it has seen and is never shrunk; slices of the
needed length are handed out, so a buffer is zeroed only where it grows. `Workspace::release` frees everything. The
kernels gained `_into` forms (`linear_into`, `quantize_rows_into`, `linear_i8_into`; `attention` takes the scratch);
their arithmetic is unchanged. `Encoder::embed_with` / `embed_text_with` take a workspace; `embed`, `embed_text`,
`forward` keep their signatures (a new workspace per call), so tests and the converter are untouched. The AVX2
kernel's per-tile `Vec<&[i8]>` became a fixed array. No `unsafe`, no `MaybeUninit`.

**API.** `Encoder` stays `&self` and `Sync`; the workspace is an explicit argument (one per thread). The helper
keeps one `Workspace` in a `Mutex` inside `NativeEmbedder` (the `Embedder` trait is `&self`), so the daemon-side
code and the trait are unchanged.

**Release rule** (ADR-0071 section 6 idle row: dirty ≤ 20 MB). After each call the helper releases the workspace if
it holds more than `KEEP_BYTES` = 16 MiB. e5-small's buffers at 512 tokens hold 9.2 MiB (kept for the life of the
helper); bge-m3's hold 24.4 MiB after a 512-token input and are released after that call. No timer.

**Zeroing that stays.** A buffer is zeroed (by `Vec::resize`) only when it grows. One `fill(0)` per attention call
stays on purpose: the padding columns of the transposed keys (≤ 7 per channel row), whose scores are computed and
not used; it is 38 400 `memset` calls per round, 0.6 MB in total [measured with `count_mem.so`], too small to time.

### Allocations and faults per round (116 inputs, `speed_probe`, round 2 minus round 1) [measured]

| | allocator calls / round | per forward pass | of them ≥ 128 KiB / round | minor faults / round, gnu | musl |
|---|---|---|---|---|---|
| HEAD | 676 396 (607 956 malloc + 68 440 calloc) | 5 831 | 5 665 (1.70 GB) | 12 411 | 586 436 |
| pool | 1 044 (928 malloc + 116 calloc) | 9 | 0 | 1 | 2 |

- The 9 left per forward pass are outside the layers (the pooled vector, the mean-pooling sum, the probe's own JSON
  line). The buffers grow in the first round only: 21 allocations ≥ 128 KiB, 12.5 MB once.
- Six-round runs (warm-up + 5): HEAD musl 3.51 M faults and 11.8 s system time; pool musl 4 116 faults, 0.09 s.
- Counted with the `LD_PRELOAD` shim of the E6 re-measure on the gnu build (the musl build is static; its faults by
  `/usr/bin/time`).

### memcpy: 89 million calls per round, found and removed [measured]

Counting `memcpy`/`memset` with a second shim (`e6b/exp/count_mem.c`) after the pool showed **89.3 million
`memcpy` calls per round of 4 bytes each** (357 MB), unchanged by the pool: the AVX2 kernel cuts every token row
into quads (`quads` → `quad`), and the byte loop of a quad, of a length the compiler cannot see, became a call to
`memcpy` per quad. musl's `memcpy` (`rep movsq`) has a high start-up cost, so this was most of the musl gap left after
the pool. Commit `0c8c4ad` makes a full quad one fixed 4-byte load (the row's short last quad keeps the loop): **4 176
`memcpy` calls per round** after it, the quads and so the outputs unchanged.

### Speed, e5-small, 116 inputs, ms per bucket and s per round [measured]

Session 1 (HEAD and pool side by side, ORT 5.09 s):

| Build | 4–16 | 17–64 | 65–192 | 512 | per round (min–max) | / ORT |
|---|---|---|---|---|---|---|
| bare engine gnu, HEAD | 629 | 883 | 8 489 | 2 027 | 12.07 (11.53–12.23) | 2.37 |
| bare engine gnu, pool | 639 | 925 | 8 406 | 2 025 | 11.97 (11.80–12.14) | 2.35 |
| bare engine musl, HEAD | 837 | 1 316 | 11 344 | 2 440 | 16.06 (15.79–16.56) | 3.16 |
| bare engine musl, pool | 759 | 1 111 | 10 187 | 2 277 | 14.31 (13.97–14.52) | 2.81 |
| helper gnu, HEAD | 827 | 1 237 | 12 413 | 3 216 | 17.76 (17.49–18.04) | 3.49 |
| helper gnu, pool | 878 | 1 290 | 13 002 | 3 478 | 18.72 (18.13–19.03) | 3.68 |
| helper musl, HEAD | 1 135 | 1 780 | 16 321 | 3 804 | 23.10 (22.34–23.21) | 4.54 |
| helper musl, pool | 947 | 1 399 | 14 012 | 3 369 | 19.73 (19.23–20.49) | 3.88 |
| ORT 1.28.0 (Python) | 367 | 482 | 3 406 | 827 | 5.09 (5.04–5.13) | 1 |

Session 2 (final code: pool + quads, ORT 5.15 s) — **the table to use**:

| Build | 4–16 | 17–64 | 65–192 | 512 | per round (min–max) | / ORT | vs HEAD (session 1) |
|---|---|---|---|---|---|---|---|
| bare engine gnu | 624 | 889 | 8 355 | 2 022 | **11.89** (11.57–12.52) | **2.31** | −1.5 % |
| bare engine musl | 625 | 897 | 8 794 | 2 205 | **12.49** (11.55–13.05) | **2.43** | −22 % |
| helper gnu | 897 | 1 345 | 12 970 | 3 568 | **18.79** (18.47–20.49) | **3.65** | +6 % |
| helper musl | 896 | 1 357 | 13 044 | 3 290 | **18.52** (18.39–19.56) | **3.60** | −20 % |
| ORT 1.28.0 (Python) | 355 | 474 | 3 499 | 790 | 5.15 (4.93–5.62) | 1 | |
| *helper gnu, `ulei-garden` at opt-level 3 (not committed)* | 685 | 960 | 9 089 | 2 252 | 12.95 (12.04–13.90) | 2.51 | |
| *helper musl, same* | 662 | 935 | 8 359 | 1 923 | 11.88 (11.70–12.78) | 2.31 | |

- **musl vs glibc, bare engine: 1.33× (HEAD) → 1.05×**; helper 1.30× → 0.99×. The pool removed the faults (the
  allocator half of the E6 re-measure's diagnosis); the quad fix removed the `memcpy` half. What is left (0.6 s, 5 %,
  inside the spread of the musl run, which shared the host for part of the run) is not attributed.
- glibc gains little (−1.5 %, inside the spread): glibc already reused the big blocks.
- **Helper gnu +5 to 6 % slower than HEAD** (18.72 vs 17.76 in the same session, non-overlapping rounds; 18.79 in
  session 2). Not isolated. The helper's code is the binary crate's `"s"` codegen without vectorisation (Part 2); the
  `_into` forms and slices change what LLVM does there [inferred]. The bare engine and the opt-level-3 helper do not
  show it.
- Vectors: every build's 116 vectors are byte-identical to HEAD's (`cmp`, all rows of both sessions).

### bge-m3, 76 inputs, bare engine [measured]

| Build | 4–16 | 17–64 | 65–511 | 512 | per round (min–max) | / ORT |
|---|---|---|---|---|---|---|
| HEAD gnu (session 1) | 5 185 | 3 879 | 58 085 | 18 919 | 86.05 (85.60–86.47) | 2.59 |
| pool gnu (session 1) | 5 461 | 4 075 | 60 210 | 18 836 | 88.98 (88.14–90.41) | 2.68 |
| pool musl (session 1) | 5 755 | 4 276 | 63 966 | 19 492 | 93.52 (91.89–96.09) | 2.81 |
| ORT 1.28.0 (session 1) | 2 229 | 1 609 | 22 949 | 6 126 | 33.24 (30.97–33.52) | 1 |
| final gnu (session 2) | 5 321 | 4 150 | 62 976 | 18 746 | 91.72 (90.76–93.27) | 2.73 |
| final musl (session 2) | 5 211 | 3 944 | 58 712 | 17 849 | 84.69 (83.78–87.61) | 2.52 |
| ORT 1.28.0 (session 2) | 2 489 | 1 671 | 23 343 | 6 220 | 33.56 (32.61–34.49) | 1 |

- **bge-m3 runs drift by ±5 % between runs on this host**, more than e5-small's: HEAD gnu was 86.1 s in session 1
  and 90.4–91.4 s an hour later. Two interleaved A/B runs settle the pool's effect:
  - the 39 inputs of ≤ 64 tokens, HEAD vs pool (gnu), 3 passes × 3 rounds (`raw/ab-*`): medians 9.20 vs 9.25 s,
    both spread 8.3–10.2 s;
  - all 76 inputs, HEAD gnu / final gnu / final musl interleaved, 2 passes × (warm-up + 1 round) (`raw/ab2-*`, other
    load 0.09–0.16 vCPU): HEAD gnu 90.4–91.4 s, final gnu 87.4–92.2 s, final musl 83.9–87.4 s.
  So no change on glibc beyond the drift, and **static musl is now about 5 % faster than glibc on bge-m3** (both
  sessions and the A/B; not explained) [measured]. Against ORT: 2.5 to 2.8×, unchanged from the E6 re-measure (2.51×).
- The 76 vectors of every build are byte-identical to E4's (`bge/v-mem-ids-76.f32`, HEAD on the format-2 file).

### Memory, `mem_probe` (anonymous = dirty), KiB [measured]

Run with the pool build (before the quad fix, which changes no buffer).

e5-small, `e4/inputs.json` (16 golden cases with the two 512-token inputs, then 100 texts):

| | after 1 | after 16 (peak during) | after 116 (peak during) | workspace held | after `release` |
|---|---|---|---|---|---|
| HEAD gnu | 852 | 2 516 (8 724) | 3 948 (3 948) | — | — |
| HEAD musl | 704 | 788 (8 608) | 976 (3 776) | — | — |
| pool gnu | 916 | 10 532 (10 532) | 10 672 (10 532) | 9 403 (9.2 MiB) | 1 420 |
| pool musl | 900 | 10 232 (10 232) | 10 416 (10 408) | 9 403 | 952 |

The helper itself after the 116 inputs (`drive.py`, `smaps_rollup`): anonymous 10 020 KiB gnu, 9 688 KiB musl (HEAD
3 408 / 312). **Against section 6 (e5-small): while embedding ≤ 60 MB — 10.3 MiB; idle ≤ 20 MB — 9.8 MiB, the
buffers kept.**

bge-m3, `bge/inputs-ids-60.json` (16 golden incl. two of 512 tokens, then 60):

| | after 1 | after 16 (peak) | after 76 | workspace held | after `release` |
|---|---|---|---|---|---|
| pool gnu | 1 520 | 26 768 (26 768) | 27 216 | 25 020 (24.4 MiB) | 4 656 |
| pool musl | 960 | 25 792 (25 792) | 26 060 | 25 020 | 976 |
| HEAD (ADR-0071 section 4.1) | 1.4 MiB | 5.0 MiB (21.3 MiB) | 7.2 MiB | — | — |

**Against section 6 (bge-m3): while embedding ≤ 150 MB — 26.6 MiB; idle ≤ 20 MB — the helper releases its 24.4 MiB
after a long input (`KEEP_BYTES` 16 MiB), leaving 1.0 (musl) to 4.6 (gnu) MiB in the probe.** Through the pipe: the
final static musl helper on the bge-m3 file, the 116 e5 inputs once (two of 512 tokens, the last ones ≤ 192): 9.3 MiB
anonymous after them (the buffers of the shorter inputs kept, under 16 MiB); ready after 3.68 s (the hash of 603 MB).

### Start-up (spawn to ready, 9 runs after a discarded one, `startup.py`) [measured]

| | ready median (min–max) | first vector |
|---|---|---|
| HEAD gnu / musl | 730 (679–775) / 783 (713–946) ms | 754 / 823 ms |
| pool gnu / musl | 745 (725–818) / 712 (674–779) ms | 772 / 747 ms |
| final gnu / musl | 767 (712–927) / 700 (690–829) ms | 794 / 727 ms |

Unchanged: the identity hash is still 98 % of it (not touched, owner's decision pending).

## Part 2: the helper is 1.6× the bare engine; what it is and what closes it

- **Non-inlined entry point: no effect [measured, rough].** `#[inline(never)]` on `Encoder::embed_with` and
  `embed_text_with` (the only engine functions the helper calls; nothing generic of the engine is instantiated in
  `ulei-garden`): 19.7 s vs 18.8 s without, 3 rounds each while a test ran on another vCPU. Reverted.
- **Fat LTO off: the gap closes [measured, rough].** The same helper with `CARGO_PROFILE_RELEASE_LTO=false`: 13.5 s
  per round against the bare engine's 13.0 s in the same conditions (762 704 B, not proposed).
- **Why [inferred from the above and LLVM's LTO design].** With fat LTO each crate is compiled with LLVM's *pre-link*
  pipeline at its own opt-level, which leaves loop vectorisation and unrolling to the *link-time* pipeline; that one
  runs once for the whole binary at the opt-level of the binary's package, and rustc runs no loop or SLP vectoriser
  at `"s"`. So `ulei-infer`'s opt-level 3 is kept for inlining and scalar optimisation, but its auto-vectorised loops
  (the portable source compiled with AVX2: activation quantisation, GELU, softmax, the dot products of the scores,
  LayerNorm, the residual adds, the `f32` combination of the block sums) are vectorised only when the binary's
  package is at 2 or 3: in `ulei-infer`'s own examples, not in `ulei-garden-embed`. No attribute in `ulei-infer`'s
  source can change that; only explicit SIMD in those loops would (a kernel change, out of scope).
- **The alternative for the owner (not applied):** `[profile.release.package.ulei-garden] opt-level = 3`, measured
  with the final code:

| Binary | as committed | `ulei-garden` at 3 | delta | budget |
|---|---|---|---|---|
| `ulei-garden-embed` native, gnu | 649 984 B | 725 784 B | +75 800 | 2 097 152 |
| `ulei-garden-embed` native, musl (the shipped one) | 750 328 B | 824 056 B | +73 728 | 2 097 152 |
| `ulei-garden-embed` onnx, gnu | 704 360 B | 779 360 B | +75 000 | 2 097 152 |
| `ulei-garden` daemon, gnu | 2 013 368 B | 2 319 160 B | **+305 792** | 2 621 440 (musl) |
| `ulei-garden` daemon, musl | not built here (no `musl-gcc`; bundled SQLite does not link with `CC=gcc`) | | +~300 KB [inferred] | 2 621 440 |

  Speed with it: helper gnu 12.95 s (1.09× the bare engine), musl 11.88 s (0.95×) — 2.51× / 2.31× ORT. Start-up
  unchanged (E6 re-measure). The daemon shares the package and would grow by about 0.3 MB against its 2.5 MiB row;
  the helper's binary could instead get its own profile (`[profile.release-embed]` inheriting `release`, with the
  package override only there) so the daemon stays at `"s"` [not measured; a build-script change]. Owner's decision.

## Part 3: bge-m3 reconverted to format 3 [measured]

`e6/remeasure/bin/embed-gnu-native convert --checkpoint models/bge-m3-fp32 --token-order
models/token-order/miracl-ru-en-docs3-bge-m3.u32 --pooling cls --query-prefix "" --passage-prefix "" --act-block 32
--tokenizer models/bge-m3-fp32/tokenizer.json --tokenizer-pipeline whitespace-split --out
models/bge-m3-int8/bge-m3-b32-v3.uiw` (HEAD helper, release): 29.5 s, peak RSS 2.70 GiB.

- **602 605 584 bytes (64 more than the format-2 file: the prefixes in the header), SHA-256
  `44bd8f569f9d5f20cea3c9c1771213e5596b4733ba6528a5bdd64b50996e5d26`.**
- `golden_int8` on it (HEAD code and final code): the 16 per-case cosines equal `bge/e3-golden-int8.log` digit for
  digit, **min 0.998485** (the report's 0.99848); the test fails its 0.999 assertion on the same 10 cases as before
  (open question 7); every kernel bit-identical; text in = ids in.
- The old format-2 file `bge-m3-b32.uiw` was deleted after this check.

## Bit-identity [measured]

- 16 golden cases: `golden_int8` output (every layer's error, every cosine) identical to HEAD's on e5-small (pool and
  final) and bge-m3 (pool); fp32 `golden` identical to E5c's.
- 116 probe vectors: byte-identical to HEAD, every build of both sessions (gnu, musl, helpers incl. opt-level 3).
- 664 helper vectors (`e2/sets/synthetic.jsonl`): pool helper gnu and musl byte-identical to E6's
  `syn-native-gnu.f32`; the final helpers (with the quad fix) too, gnu and musl (`raw/syn-fin-*.f32`).
- bge-m3: 76 vectors byte-identical to E4's.
- `fuzz_long` (pool, before the quad fix): 1 483 087 block-sum cases, 200 000 linear layers, 20 000 attention
  shapes, all green in 1 184 s; the fuzz tests now share one dirty scratch across all cases and kernels. Final code:
  the normal fuzz tests green, `fuzz_long` green too (`e6b/logs/fin-fuzz-long.log`).

## Gates (each code commit)

`cargo fmt --all --check`; `cargo clippy -p ulei-infer -p ulei-garden --all-targets --all-features --locked -- -D
warnings` (CI's flags, per package); `cargo test -p ulei-infer --all-features` (65 + 1 + 4 + 2, 3 + 2 ignored);
`cargo test -p ulei-garden --all-features` (22 binaries green, incl. the new
`the_embedder_keeps_the_engines_buffers_between_calls_and_its_vectors_do_not_change`); `cargo xtask arch`;
`cargo xtask module-map --check`; `cargo check --target aarch64-unknown-linux-gnu -p ulei-infer --all-features`
(also `--all-targets`); `cargo xtask adr`: red only for "expected 0070, found 0071".

## Not run / limits

- No `perf` (no sysctl change); the attribution is by call counts and ablation.
- The musl daemon was not built (no `musl-gcc` here); its size delta is inferred from the gnu build.
- bge-m3 through the helper: one pass for memory only (not timed); no 600 s idle run.
- The helper's +5 % on gnu (Part 1) is not isolated.
- The 5 % left between musl and glibc (bare engine) is not attributed.
- Disk: `ulei/target` 3.5 GB at most, free ≥ 18 GB; nothing in `/tmp`.
