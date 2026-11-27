# E4 (ADR-0071): read-only mmap of the int8 weight file, memory and start-up (e5-small)

Repo `ulei/`, branch `spike/encoder-e5-small`, on top of `0b9115a`: commits **`53e4f43`** (mmap, tests, `dep:rustix`) and **`d9a023b`** (the probe example), local, signed off, not pushed.
Model multilingual-e5-small, weight file `models/e5-small-int8/e5-small-b32.uiw` (B = 32, 120 474 496 bytes,
SHA-256 `5c0dccd8…5dcc`, the E3 file, not reconverted).

Labels: **[measured]** is a number from a run recorded here; **[inferred]** is a conclusion, not measured directly.
All sizes in MiB (2^20 bytes) unless marked.

## Summary

- `WeightFile::open` now maps the file `MAP_PRIVATE` + `PROT_READ`. The tensors are slices into the mapping, checked
  once at open for range and alignment. There is no copy, and the old owned-buffer reader is gone.
- **The output is bit-identical to E3** [measured]:
  - The 116 pooled vectors (16 golden + 100 texts) are byte-identical between the E3 owned build and the mmap build
    (`cmp`).
  - The golden test output (every table: fp32, simulation, per layer, per Linear) is identical to the E3 B = 32 log;
    only the timing lines differ.
- **Memory after 116 inputs** [measured]:
  - RSS 51.2 MiB. Of this, 45.0 MiB is clean pages of the weight file and **3.5 MiB is anonymous**. The peak anonymous
    memory while embedding was 7.8 MiB.
  - The E3 owned build held 119.2 MiB anonymous, and the ORT helper 295 MB.
- **Start-up** [measured]:
  - The model is bound and ready to embed **2.3–3.9 ms** after process start with a warm cache, and 7.5–8.5 ms with the
    weight file evicted.
  - The first vector of an 8-token query is ready after 248–266 ms warm and 359–375 ms cold. That time is the forward
    pass at the size-first release profile (see the speed note). The E3 owned build needed 212–280 ms just to read the
    file.
- **Not met in spirit:** "only pages of rows actually used get touched". The kernel's fault-around maps 64 KiB around
  each page fault on file pages that are already cached. Table residency is **3.3× the pages the rows need** (21.7 vs
  6.6 MiB), and `MADV_RANDOM` does not change it on this kernel [measured].

## What changed in the code

- **`crates/infer/src/weights/map.rs` (new, private).** This is the only `unsafe` in the crate. It is lifted by
  `#[allow(unsafe_code)]` on its `mod map;` line in `weights.rs`; the workspace lint `unsafe_code = "deny"` is unchanged
  everywhere else. Its safe API:
  - `Mapping::of_file(&File)`: maps the file at its current length, private and read-only.
  - `Mapping::copy_of(&[u8])`: an anonymous mapping, filled, then `mprotect` read-only. This is for weight files that
    are not on disk (tests, `WeightFile::read`).
  - `Mapping::bytes() -> &[u8]`, and `Drop` → `munmap`.
  - `cast::<T: Plain>(&[u8]) -> Option<&[T]>`: built on `align_to`. It returns `None` unless the start is aligned for
    `T` and the length is a whole number of values.
  - `Plain` is an `unsafe trait` implemented for `i8`, `u32` and `f32` (any bit pattern is valid, no padding). A new
    impl needs `unsafe`, so the crate's lint keeps it inside this module.
  - There are 8 `unsafe` sites: 2 × `mmap`, `copy_nonoverlapping`, `mprotect`, `from_raw_parts`, `munmap`,
    `align_to`, and the `Send`/`Sync`/`Plain` impls. **Every one has a `// SAFETY:` comment.**
- **The one precondition that is not checked:** the file is not written or truncated while it is mapped. Truncation
  raises `SIGBUS` on the next touch; a write changes bytes behind a shared borrow. It is documented on the module and
  on `WeightFile::open`. The converter already writes `OUT.part` and renames it into place, and a test shows that a
  rename over the path leaves the live mapping's bytes unchanged.
- **New dependency: `rustix`** (`{ workspace = true, features = ["mm"] }`). It was already in the lock file (1.1.6)
  and used by 7 module crates. Its `linux_raw` backend makes raw syscalls, so there is no libc and it fits a static
  musl build. ADR-0071 `Affects:` gained `dep:rustix`, and the module map was regenerated. `Cargo.lock` changed only in
  `ulei-infer`'s dependency list. The library still depends on no workspace crate.
- **`weights/file.rs`, the reader** (the writer is unchanged). It parses the mapped bytes with checked arithmetic:
  - preamble length, magic, version, and the header length against `MAX_HEADER` and the file;
  - JSON header, then `data_start = align64(24 + n) ≤ len`;
  - per tensor: offset a multiple of 64 and ascending without overlap; `count × width` without overflow;
    `start + bytes ≤ len`; and **the real address aligned for `f32` and `u32`**, checked rather than assumed;
  - no bytes after the last blob.

  A malformed file gives `Error::Weights`, never a panic or an access out of bounds. `f32()`, `i8()` and `u32()` return
  slices into the mapping. On a big-endian target `open` is refused, because the format is little-endian and read in
  place.
- **Tests:**
  - `weights::file` unit tests (3 new):
    - every truncation length 0..len is refused;
    - 17 header edits are refused with the expected message: misaligned offsets 68 and 1; overlap; offset past the end
      and offset `u64::MAX − 63`; a shape larger than the data, and 2^62; shape overflow; dtype `f64`; negative and
      fractional offsets; negative dim; non-string name; duplicate name; trailing bytes; no `meta`; `tensors` not an
      array;
    - header length fields `len`, `MAX_HEADER + 1` and `u64::MAX`, a non-JSON header, and a file cut after the header;
    - 20 000 rounds of random byte corruption (biased to the preamble and header), a third also truncated. None
      panics, some corrupted files still open, and every accessor is called on each one that does.
  - `weights::map` (2): `cast` refuses a misaligned start and a partial value; the mapping is page aligned; an empty
    mapping is refused.
  - `tests/weight_file_mmap.rs` (2, on real files under `CARGO_TARGET_TMPDIR`):
    - the mmap round trip, including NaN, −0 and `u32::MAX`, every blob 64-byte aligned in memory, and a rename over
      the path while it is mapped;
    - truncated files on disk at 0, 1, 23, 24, 40, half and len − 1 bytes, trailing bytes, a missing file (`Io`) and a
      directory are refused.
- **`examples/mem_probe.rs`** (feature `bert`): the measuring harness (below).
- **Docs:** crate `AGENTS.md` (the `unsafe` rule and how it is confined, the dependency, the probe), the module docs,
  `lib.rs`, `kernels/mod.rs` (one sentence).

## Gates

- `cargo fmt --all --check`: green.
- `cargo clippy -p ulei-infer -p ulei-garden --all-features --all-targets -- -D warnings` and
  `cargo clippy -p ulei-infer --all-targets -- -D warnings`: green. These are the workspace's pedantic lints.
- `cargo test -p ulei-infer`: 22 + 2 green. With `--features bert`: 32 + 1 + 3 + 2 green, golden tests skipped without
  env.
- `cargo test -p ulei-garden`: all green, including `embed_convert` 2/2, which opens a converted file through mmap.
- `golden_int8` with env at opt-level 3 (`CARGO_PROFILE_TEST_OPT_LEVEL=3 CARGO_PROFILE_DEV_OPT_LEVEL=3`): 3/3 green.
  Log: `reports/e4-golden-int8-b32.log`. **Identical** to `reports/e3-rust-int8-b32-golden.log` except timings:
  min pooled cosine 0.999576 (empty-p), per Linear max `|d|/(1+|y|)` 7.13e-7. The weight file now "reads" in 2 ms
  instead of 190 ms.
- `cargo xtask arch`: ok. `cargo xtask module-map --check`: ok after regeneration. `cargo xtask adr` (and
  `--base main`): only the known "expected 0070, found 0071".
- Not run:
  - `python3 -m ci.broad_check` (workspace-wide), `cargo deny`, MSRV 1.89.
  - The fp32 `golden` test with env. Its path (`Checkpoint`) is untouched.

## Measuring harness and method

- **Where.** `crates/infer/examples/mem_probe.rs`, an example of the library crate. ADR-0072 allows examples; the
  `/proc` reads are banned in `src/`, not in examples.
  - I chose it over a hidden `ulei-garden-embed` subcommand: it adds no surface to a shipped binary, and it measures
    the engine without the garden's code.
  - Caveat: it is not the E6 helper binary.
- **What it runs.** Open → bind (`Encoder::from_file`) → embed golden case 1 → golden cases 2–16 → 100 texts.
  - After each step it prints one JSON line: `/proc/self/smaps_rollup`, `/proc/self/status`, the weight file's own
    VMA from `/proc/self/smaps`, and resident pages per tensor group from `/proc/self/pagemap` (present bit).
  - It also prints the pages of table rows and scales that the inputs so far actually need, and the peak `Anonymous` /
    `Private_Dirty`, sampled every 2–5 ms by a thread while the step ran.
  - It writes the pooled vectors for a bit comparison.
- **Inputs** (`scripts/e4_inputs.py`, output `e4/inputs.json`):
  - the 16 golden `input_ids`;
  - 100 texts taken at stride 6.64 from `reports/quant-sim/texts.json`, tokenised by `venv` `transformers` (truncation
    512): 56 queries and 44 passages, 52 ru and 48 en, 12–189 tokens (median 22), 6 843 tokens.
  - Together 116 inputs, 8 615 tokens.
- **Build.** `cargo build --release --locked -p ulei-infer --features bert --example mem_probe`, with the repo's release
  profile (`opt-level = "s"`, fat LTO, 1 CGU, `panic = "abort"`).
  - **Target `x86_64-unknown-linux-gnu`, dynamic glibc**: the musl target is not installed (`rustup target list
    --installed` shows only gnu), and neither is `musl-gcc`.
  - So the allocator is glibc malloc. Under musl's mallocng the anonymous numbers will differ, likely downwards after
    frees [inferred].
- **Baseline.** The same probe built at `0b9115a` (E3, owned buffers, same release profile).
- **Start-up** (`scripts/e4_startup.py`): wall time from `Popen` to the probe's `first_vector` line, plus the probe's
  own times since `main`.
  - **Cold** = the weight file evicted with `posix_fadvise(POSIX_FADV_DONTNEED)` (no root needed). `mincore` confirmed
    0 KiB cached before each cold run.
  - The binary and libc stay cached. This is a KVM guest, so the "disk" read may be served by the host's cache. Cold
    here means "not in this guest's page cache", not a cold physical disk.
- Outputs: `e4/probe-{owned,mmap}.jsonl`, `e4/startup-*.jsonl`, `e4/vectors-*.f32` (not in the repo).

## Memory [measured]

Release, gnu, one thread. Columns from `smaps_rollup` (Rss, Pss, Anonymous, Private_Dirty, Private_Clean) and `status`
(RssFile, VmHWM). "Weight VMA" is the `smaps` entry of the weight file. "Peak anon" is sampled during the step.

**mmap (this E4):**

| After | Inputs / tokens | Rss | Pss | Anonymous | Private_Dirty | Private_Clean | RssFile | Weight VMA Rss | VmHWM | Peak anon during step |
|---|---|---|---|---|---|---|---|---|---|---|
| start | 0 | 2.4 | 0.5 | 0.1 | 0.5 | 0.0 | 2.3 | — | 2.4 | — |
| open (mmap + header) | 0 | 2.8 | 0.9 | 0.5 | 0.8 | 0.1 | 2.3 | 0.1 | 2.8 | — |
| bind | 0 | 3.9 | 2.0 | 0.5 | 0.8 | 1.1 | 3.4 | 1.1 | 3.9 | — |
| 1 input (8 tok) | 1 / 8 | 25.6 | 23.3 | 0.8 | 1.1 | 22.1 | 24.8 | 22.1 | 25.6 | 0.8 |
| 16 golden (incl. 2 × 512 tok) | 16 / 1 772 | 41.4 | 39.1 | 1.4 | 1.4 | 37.5 | 39.9 | 37.2 | 46.7 | **7.8** |
| + 100 texts | 116 / 8 615 | **51.2** | 49.0 | **3.5** | 3.5 | **45.4** | 47.7 | 45.0 | 51.2 | 3.5 |

**E3 owned buffers (baseline, same probe):**

| After | Rss | Anonymous | Private_Dirty | VmHWM | Peak anon during step |
|---|---|---|---|---|---|
| open | 119.5 | 117.2 | 117.5 | 120.4 | — |
| 1 input | 119.9 | 117.2 | 117.6 | 120.4 | 117.2 |
| 16 golden | 120.1 | 117.3 | 117.3 | 126.6 | 124.0 |
| + 100 texts | 121.9 | 119.2 | 119.2 | 126.6 | 119.2 |

**Weight-file pages resident per tensor group (mmap, from `pagemap`):**

| After | Linear weights (20.25 total) | `row_of_id` (0.95) | Table rows (91.57) | Table scales (0.95) | Table rows needed by the inputs | Scales needed |
|---|---|---|---|---|---|---|
| bind | 0 | 0.96 | 0.04 | 0.05 | — | — |
| 1 input | 20.25 | 0.96 | 0.26 | 0.15 | 0.02 | 0.02 |
| 16 golden | 20.25 | 0.96 | 14.01 | 0.84 | 2.46 | 0.29 |
| + 100 texts | 20.25 | 0.96 | **21.70** | 0.96 | **6.56** | 0.52 |

- **Linear weights.** The first forward pages in every linear weight, 20.25 MiB, which every input needs.
- **`row_of_id`** is fully paged at bind. `Tensors::table` checks every entry is below the vocabulary size, which
  touches the whole 1 MB map once. It is needed anyway for random id lookups.
- **The table** is the only part that grows with the text seen. "Needed" counts the 4 KiB pages that hold the rows of
  the ids actually looked up.

### Which part is reclaimable, which is anonymous

- **File-backed, clean, reclaimable: 45.0 MiB of the weight file plus 2.4 MiB of binary and libc text.**
  - `Private_Clean` 45.4 MiB is the weight file's page-cache pages. They count as "private" only because no other
    process maps the file; a second embedder process mapping the same file would see them as `Shared_Clean` and split
    their Pss [inferred].
  - The kernel can drop them under pressure with no write-back and refault them from the file.
  - They are not anonymous memory: no swap, and they are not charged as dirty.
- **Anonymous, dirty: 3.5 MiB after the run, 7.8 MiB peak** (during the 512-token inputs). It holds:
  - ~0.4 MiB after open/bind: the parsed JSON header (`meta`, kept), the tensor table (`BTreeMap` of ~200 entries),
    and the `Encoder`'s per-layer bindings;
  - the activations of one forward pass, all on the heap, allocated per op and freed (detail below);
  - glibc arena retention. 3.5 MiB stay resident after the last forward returned, against 1.4 MiB after the golden
    set, though nothing of the forward is live. That is freed heap kept by malloc [inferred: `VmData` grew from 0.5 to
    5.7 MiB while live data stayed at ~0.4 MiB].
- **No LayerNorm or bias copies:** biases, LayerNorm γ/β, scales and position embeddings are read in place from the
  mapping (f32, alignment checked). The only per-forward copy of weights is the dequantised token row, one 384-float
  buffer (1.5 KiB) per sequence.

## Start-up [measured]

5 runs each for mmap, 3 each for the E3 baseline. "Bound" = mmap + header + `Encoder::from_file`, i.e. ready to accept
input. "First vector" = ready + one 8-token query (`ru-word-q`) embedded.

| Build | Cache | Bound (in process) | First vector (in process) | First vector (wall from spawn) |
|---|---|---|---|---|
| E4 mmap | warm | **2.3–3.9 ms** | 245–264 ms | 248–266 ms |
| E4 mmap | cold (weight file evicted) | **7.5–8.5 ms** | 356–373 ms | 359–375 ms |
| E3 owned | warm | 216–230 ms | 344–350 ms | 346–352 ms |
| E3 owned | cold | 271–283 ms | 386–400 ms | 388–401 ms |
| E4 mmap, built with `-C llvm-args=-x86-branches-within-32B-boundaries` (diagnostic) | warm | 2.2–2.3 ms | 135–137 ms | — |

- Cold mmap pages in 22.6 MiB (`mincore` after the run: 23 164 KiB cached), which costs ~110 ms on top of warm.
- The process-spawn overhead (wall minus in-process) is ~2 ms.
- **Against the ADR's "ready ≤ 100 ms with a warm page cache":**
  - **met** if "ready" means bound and able to take input: 2–4 ms warm, 8 ms cold;
  - **not met** if it means "first vector out": 250 ms warm. That remaining time is the portable int8 forward pass of
    8 tokens at `opt-level = "s"`, E5's job. With the branch-alignment flag it is 135 ms, and at opt-level 3 about
    130–140 ms (E3 log). The ADR should say which one it means (proposal below).

### Speed note: a Skylake code-layout artifact, not an mmap cost [measured]

- **The slowdown.** In the size-first release build the mmap probe ran the forward passes ~1.9× slower than the E3
  owned build:
  - 15 golden inputs: 59–61 s vs 31 s;
  - 7 short inputs: 6.7 s vs 3.4 s user.
  - It is all user time, and the fault counts are flat (1 530 minor, 0 major).
- **Evidence it is not mmap:**
  - At **opt-level 3** the two builds are equal: 2.2–2.3 s vs 2.2–2.3 s on the same 7 inputs. The opt-3 golden test
    timings also match E3 within noise, for example 512 tokens in 10.2 s vs 10.3–10.8 s.
  - With `#[inline]` on `dot_i8`: unchanged, 6.7 s (reverted).
  - The same opt-s mmap build with LLVM's `-x86-branches-within-32B-boundaries` takes 3.8 s.
- [inferred] So the cause is where the portable kernel's inner loop lands in the code. Skylake's microcode fix for the
  JCC erratum penalises jumps that cross or end on a 32-byte boundary, and `opt-level = "s"` does not align loops. Any
  unrelated code change can move the loop across such a boundary.
- Nothing was changed for it here: the profile is the repo's, and the portable kernel is the reference E5 replaces.
  Recommendation below.

## Against the budgets (ADR-0071 section 6) and the ORT helper

| | e5-small budget | Measured here (116 inputs, ≤ 512 tok) | ORT helper (ADR-0070 §9.2) | E3 owned |
|---|---|---|---|---|
| Weight file | ≤ 120 MB | 120.47·10⁶ B = 114.9 MiB (unchanged, open question 9) | 118 MB ONNX | same file |
| Dirty RSS while embedding | ≤ 60 MB | **3.5 MiB after, 7.8 MiB peak** (Private_Dirty / Anonymous) | 295 MB, all anonymous | 119–124 MiB |
| Clean RSS while embedding | ≤ 100 MB | **45.4 MiB** (weight file 45.0) | — | 0.3 MiB |
| Total RSS | — | 51.2 MiB (VmHWM 51.2) | 295 MB | 121.9 MiB (VmHWM 126.6) |
| Idle after 10 min: clean may stay, dirty ≤ 20 MB | | **not measured**; 3.5 MiB dirty right after the run [inferred: unchanged at idle without pressure] | | |
| Ready after start | ≤ 100 ms | 2–4 ms bound; first vector 250 ms (see above) | 25.3 s for bge-m3 (e5-small not in the ADR) | 216–230 ms bound |

- **Dirty:** 7.8 MiB peak against 60 MB. That is 38× less anonymous memory than the ORT helper's 295 MB, and 15× less
  than E3's owned buffers.
- **Clean:** 45 MiB against 100 MB on this input set. The clean figure grows with vocabulary coverage, and fault-around
  inflates it (next section). On a large mixed corpus the table could approach its full 91.6 MiB, giving ~115 MiB of
  clean pages, the whole file [inferred]. That is over the 100 MB target, though reclaimable and shareable.
- Both are the glibc gnu build. The static musl build of E6 has to repeat this.

### Why the table pages are 3.3× what the rows need

- Rows needed: 6.56 MiB. Resident: 21.70 MiB. On a read fault of a file VMA, Linux maps the faulting page and up to
  `fault_around_bytes` (default 64 KiB = 16 pages) of neighbouring pages that are already in the page cache.
- After the first touch of a table region, the whole surrounding 64 KiB window is in the cache: readahead brought it
  in. So each first touch maps up to 16 pages.
- **`MADV_RANDOM` on the mapping changes nothing** on kernel 6.8. A temporary build with it gave identical numbers:
  14.01 MiB table pages after the golden set either way [measured]. The fault-around path does not consult it, and
  `fault_around_bytes` is a debugfs knob (root, host-wide). The experiment was reverted.
- These extra pages are clean, reclaimable and cost no I/O beyond the readahead already done. ADR-0071 §2 and §6
  assume page granularity; what a process actually holds is 64 KiB-window granularity.

## Where the anonymous memory goes, and what would cut it (recommendations only)

**Largest allocations of one forward pass** [inferred from the code, `bert/layer.rs` and `kernels/portable.rs`;
consistent with the 7.8 MiB peak at T = 512; T = tokens, H = 384, F = 1536]:

| Allocation | Size at T = 512 | Lifetime |
|---|---|---|
| FFN inner activations `ffn_in.apply` (f32 T×F), then GELU in place | **3.0 MiB** | until FFN out has run |
| `quantize_rows` of the FFN-out input (i8 T×F + T×F/32 f32 scales) | 0.84 MiB | one call |
| Q, K, V outputs (3 × f32 T×H) | 3 × 0.75 MiB | the attention |
| `quantize_rows` for Q, K and V: the same input quantised three times | 3 × 0.21 MiB, sequential | one call each |
| context, attended, out, x (f32 T×H each) | 0.75 MiB each, 2–3 live at once | per step |
| attention scores (T floats per query row) | 2 KiB | reused |

Peak live ≈ inner 3.0 + its quantised copy 0.84 + attended 0.75 + x 0.75 + the output being built 0.75 ≈ 6.1 MiB,
plus the header and table (~0.4 MiB) and malloc slack.

What would cut it, in order of payoff:
1. **The buffer pool of ADR-0071 §3** (E4 scope in the ADR's table; not done here). Preallocate per process for
   `max_tokens` and reuse across layers and calls. That makes the dirty footprint fixed (~6–7 MiB at T = 512 for
   e5-small) and ends the glibc retention seen after the run (3.5 MiB with nothing live). It also removes ~10
   allocations per layer.
2. **Quantise straight out of GELU.** Fuse GELU into the per-block quantisation of the FFN-out input, so the f32 T×F
   buffer never exists. This saves 3.0 MiB of the 7.8 MiB peak at 512 tokens (×2.7 for bge-m3's F = 4096).
3. **Quantise the Q/K/V input once.** It is the same input, so one `QuantRows` serves all three. This is compute more
   than memory: it saves 2 of 3 quantisations per layer.
4. **Allocator.** Measure again on static musl (E6); mallocng returns freed memory more eagerly. On glibc,
   `malloc_trim(0)` after a batch, or `M_TRIM_THRESHOLD`, would release the 3.5 MiB tail. The pool (1) makes this moot.
5. **Clean side:**
   - Fault-around cannot be turned off per mapping without root. If the clean target must hold on large corpora,
     options are:
     - read table rows with `pread` into a small owned row cache instead of through the mapping (no fault-around;
       one syscall per distinct id per batch);
     - or keep the mmap and accept a bound of "the whole table" for clean pages, since they are reclaimable.
   - Measure the table's residency on the ADR-0070 MIRACL sample before choosing.
6. Keep the `row_of_id` range check at bind. It touches 1 MiB once, and moving it to lookup time would add a branch
   per token for no RSS gain, since the map is needed anyway.

## Decisions the ADR did not settle (made here)

1. **How mmap is called: `rustix::mm` (dependency added, `dep:rustix` in ADR-0071 `Affects:`).**
   - Rejected alternatives: `libc` (in the lock file only transitively, and a C ABI binding) and hand-written
     `syscall` asm (more `unsafe`, per architecture).
   - `rustix` was already a workspace dependency of 7 module crates. It uses raw syscalls with no libc, so it is
     musl-static friendly.
   - It is taken as `workspace = true`, which also enables the workspace's `net` feature for this crate. That feature
     is unused here and unified anyway in the garden.
   - The library still depends on no workspace crate.
2. **The lint exception.** `#[allow(unsafe_code)]` on the single line `mod map;` in `weights.rs`. The workspace lint
   stays `deny` and nothing is allowed at crate level. `Plain` is an `unsafe trait`, so the cast cannot be widened to a
   new type without `unsafe` outside the module.
3. **A safe `WeightFile::open`** with the "not modified while mapped" precondition documented, instead of an
   `unsafe fn` as `memmap2` does. ADR §5 asks for a safe API. Writing once and renaming into place makes the
   precondition hold for files the converter wrote.
4. **The owned path.**
   - `WeightFile::read<R: Read>` is kept: unit tests and `garden/tests/embed_convert.rs` read in-memory files.
   - It now copies into an anonymous read-only mapping, so in-memory and on-disk files share one parser, one
     alignment check and one in-place view. No `Vec`-backed tensor storage remains.
   - Error kinds changed: a truncated stream is now `Error::Weights("truncated file …")` instead of `Error::Io`.
5. **`MAP_PRIVATE`, `PROT_READ`, no `MAP_POPULATE` and no `madvise`.** Populating would page in the whole 115 MiB;
   `MADV_RANDOM` was tested and has no effect.
6. **Endianness.** Big-endian targets are refused at open, because the format is little-endian and read in place.
7. **Alignment is verified on the real address**, per tensor, at open (`align_to` prefix and suffix empty). A
   misaligned or partial tensor is an error. Offsets not a multiple of 64 were already refused.
8. **The measuring harness** is an example of `ulei-infer`, not a hidden `ulei-garden-embed` subcommand (see method).
9. **gnu, not musl**, because the musl target is not installed. Cold start is approximated by evicting the weight
   file only.

## Proposed ADR corrections (not edited; only `Affects:` was)

1. **§4 E4 acceptance, "ready within 100 ms":** say whether "ready" means "model bound, accepting input" (2–4 ms here)
   or "first vector out". The second is set by kernel speed (E5) and the input length, not by E4.
2. **§2 and §6 "only the pages holding rows of seen tokens are paged in":**
   - True for what the rows need. But the process's clean RSS also includes the kernel's 64 KiB fault-around of
     cached neighbours: 3.3× on this set, and `MADV_RANDOM` does not prevent it.
   - The clean target should be stated against measured residency, or the table read by `pread`.
   - The frequency-order simulation table in §2 is at 4 KiB granularity; it should note the 64 KiB effect.
3. **§5 "the read-only mmap … needs one `unsafe` call":** it needs a small module. That is `mmap`, `munmap`, the
   in-place view of bytes as `f32`/`u32`, and `Send`/`Sync`, plus an anonymous mapping for non-file sources. Suggested
   wording: "the private module `weights::map`".
4. **§4 E4 row "mmap, buffer pool":** the buffer pool is not done. Either keep it in E4 (open) or move it to E5 with the
   kernels. Its measured payoff is in the section above.
5. **Speed measurements for E5:** on Skylake-class hosts, `opt-level = "s"` with unaligned loops makes the portable
   kernel's speed swing by ~1.9× on unrelated code changes (JCC erratum). E5's per-host speed records should name the
   build flags. The release profile may need loop alignment (`-C llvm-args=-align-loops=32` or
   `-x86-branches-within-32B-boundaries`) for the kernel crate, to be decided with measurements.
6. **§6 "RSS idle after 10 min"** was not measured. It is to be done on the E6 helper, where idle is a real state of
   the process.

## Host [measured]

- Intel Xeon (Skylake, IBRS), KVM, 3 vCPU (1 thread per core, 1 socket), L1d 96 KiB, L2 12 MiB; flags avx2, avx512f,
  avx512bw, no VNNI.
- Kernel 6.8.0-147-generic. THP `madvise` (the heap gets no huge pages either way).
- RAM 7.8 GiB: ~1.2 GiB used, 0.5–1.2 GiB free, 6.4 GiB page cache. Swap 6 GiB, 0.44 GiB used.
- Load average 0.5–2.1 during the runs, mostly from these runs; not shared with another heavy job this time.
- `vmstat` steal 0–5 %. rustc 1.100.0.

## Not done / not run

- The static musl build: no musl target in the toolchain.
- The buffer pool.
- The 10-minute idle measurement.
- The full ADR-0070 recall half of E3 (unchanged from E3).
- bge-m3.
- `ci.broad_check`, `cargo deny`, MSRV 1.89.
- The helper binary size: `ulei-garden-embed` does not call `WeightFile::open` outside its tests yet, so it is
  unchanged [inferred].

## Reproduce

```sh
E=$ENCODER_WORK_DIR
venv/bin/python scripts/e4_inputs.py                       # e4/inputs.json
cd ulei && nice cargo build --release --locked -p ulei-infer --features bert --example mem_probe --target-dir ../target-e4
cd .. && target-e4/release/examples/mem_probe models/e5-small-int8/e5-small-b32.uiw e4/inputs.json e4/vectors-mmap.f32 > e4/probe-mmap.jsonl
venv/bin/python -I scripts/e4_startup.py target-e4/release/examples/mem_probe models/e5-small-int8/e5-small-b32.uiw warm 5
venv/bin/python -I scripts/e4_startup.py target-e4/release/examples/mem_probe models/e5-small-int8/e5-small-b32.uiw cold 5
cd ulei && CARGO_PROFILE_TEST_OPT_LEVEL=3 CARGO_PROFILE_DEV_OPT_LEVEL=3 \
  ULEI_INFER_INT8_FILE=$E/models/e5-small-int8/e5-small-b32.uiw ULEI_INFER_GOLDEN_DIR=$E/golden/e5-small \
  ULEI_INFER_SIM_DIR=$E/golden/e5-small-sim-full-Ag32 ULEI_INFER_SIM_LINEAR_DIR=$E/golden/e5-small-sim-full-Ag32-linears \
  ULEI_INFER_MODEL_DIR=$E/models/e5-small-fp32 \
  cargo test -p ulei-infer --features bert --target-dir ../target-opt3 --test golden_int8 -- --nocapture --test-threads 1
```
