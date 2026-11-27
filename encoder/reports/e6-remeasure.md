# E6 re-measure on a quiet host: speed, start-up, and why static musl is slower than glibc

Date 2026-11-25. Repo `ulei/`, branch `spike/encoder-e5-small`, HEAD `550eccd` (code = `417fe8c`; the two
commits after it are ADR text only). **Nothing was committed; `git status` in `ulei/` is clean** (checked at the
end). Raw output: `e6/remeasure/raw/`, binaries `e6/remeasure/bin/`, experiment patches
`e6/remeasure/exp-*.patch` (all discarded from the tree).

Labels: **[measured]** = a number from a run recorded in `raw/`; **[inferred]** = a conclusion drawn from
measurements, not observed directly.

## Host and conditions

- KVM guest, Intel Xeon (Skylake, IBRS), 3 vCPU (1 thread/core), L1d 32 KiB, L2 "12 MiB (3 instances)", no L3
  reported, avx2/avx512 present, **no VNNI, no SHA-NI**; kernel 6.8.0-149-generic; RAM 7.9 GiB (about 6.3 GiB page
  cache, swap unused); rustc 1.100.0 (targets gnu and `x86_64-unknown-linux-musl`, the latter's C code via the
  host `gcc`, as in E6); no hardware PMU, so `perf` used `cpu-clock`.
- **Quiet check before every timing run** (`quiet.sh`: busy vCPUs of 3 and steal from two `/proc/stat` samples, 10-20 s
  apart; `ps` for the top processes). The only other busy process was an idle-ish `claude` session (3.8 % of one
  vCPU). **Load from other processes: 0.08 to 0.16 vCPU in every check** (limit 0.3), so no waiting was needed and
  **no number below is "under load"**. The 1-minute load average printed by `uptime` (0.9 to 1.2 during runs) is the
  measured process itself.
- Per table: during each run the whole host was 1.10 to 1.12 vCPU busy (the measured single thread plus about 0.1
  vCPU of the rest), idle 1.88 to 1.90 vCPU; **steal 0.04 to 0.24 %** (helpers gnu 0.08 %, musl 0.24 %, ONNX 0.23 %,
  ORT python 0.04 %, probes 0.10 / 0.20 %, bge probe 0.09 %, bge ORT 0.17 %, diagnosis matrix 0.14 %). Files
  `raw/*.stat0/.stat1/.load0/.load1`.
- Builds: `cargo build --release --locked` with the repo's profile, into `ulei/target` only (no `RUSTFLAGS` for the
  baseline binaries; free disk 19 GB before and after). The binaries in `e6/bin/` were **not** reused: their sizes
  differ from a rebuild at HEAD (gnu native 644 280 vs 644 504 B, ONNX 704 024 vs 704 360 B), so all were rebuilt.
  musl: `CC_x86_64_unknown_linux_musl=gcc AR_x86_64_unknown_linux_musl=ar` as in E6 (`static-pie linked`, 742 136 B,
  same size as E6's).
- Method as in E5/E6: 116 inputs (8 615 tokens), one thread, one warm-up round dropped, median of 5 rounds
  (4 for the ONNX/musl g3 re-runs where marked); the bucket value is the **sum of the latencies of the bucket's
  inputs per round, median over rounds**; total = sum per round. ORT 1.28.0 from `venv-ort128`, measured in the same
  session.

## 1. e5-small helper: gnu vs static musl vs ONNX helper, 116 inputs [measured]

`drive.py` as in E6 (one request per text over the pipe, 1 warm-up + 5 timed rounds). Sums per bucket, ms.

| Tokens (inputs) | native gnu | native musl | ONNX helper (ORT 1.28.0) | gnu / ORT | musl / ORT | musl / gnu |
|---|---|---|---|---|---|---|
| 4-16 (32) | 865 | 1 171 | 393 | 2.20 | 2.98 | 1.35 |
| 17-64 (33) | 1 315 | 1 808 | 514 | 2.56 | 3.52 | 1.37 |
| 65-192 (49) | 13 160 | 17 123 | 3 738 | 3.52 | 4.58 | 1.30 |
| 512 (2) | 3 434 | 3 956 | 819 | 4.19 | 4.83 | 1.15 |
| **all 116, per round (median)** | **18.9 s** | **24.1 s** | **5.5 s** | **3.43** | **4.37** | **1.27** |
| min to max of 5 rounds | 18.3-19.1 | 22.9-25.7 | 5.2-5.7 | | | |

- Same code and vectors: the gnu and musl helpers' last-round vectors are byte-identical (`cmp`).
- E6 under load had 18.68 / 23.56 / 5.31 s (3.52 and 4.44x). On the quiet host: 18.9 / 24.1 / 5.5 s. Load had
  almost no effect on these figures; the E6 numbers stand and the "3.5x gnu, 4.4x musl vs ORT" conclusion is unchanged.
- ORT through Python on the same ids (`scripts/e5_ort_speed.py`, same session): 358 / 485 / 3 571 / 829 ms,
  **5.2 s per round**, i.e. the ONNX helper adds 0.3 s (6 %) of its own (pipe, JSON, tokenizer).
- Section 6 row "passage embed time vs ORT <= 1.5x": still **red** (3.43x gnu, 4.37x musl).

## 2. The library's own `speed_probe` (bare engine) vs the helper [measured]

`speed_probe` (example of `ulei-infer`, `--features bert`, AVX2, same weight file `e5-small-b32-e6.uiw`, same
`e4/inputs.json`, 1 warm-up + 5 rounds), built gnu and static musl (it builds; `static-pie`).

| Tokens (inputs) | probe gnu | probe musl | ORT python | gnu / ORT | musl / ORT | musl / gnu |
|---|---|---|---|---|---|---|
| 4-16 (32) | 618 | 894 | 358 | 1.72 | 2.50 | 1.45 |
| 17-64 (33) | 876 | 1 411 | 485 | 1.80 | 2.91 | 1.61 |
| 65-192 (49) | 8 774 | 11 985 | 3 571 | 2.46 | 3.36 | 1.37 |
| 512 (2) | 2 071 | 2 508 | 829 | 2.50 | 3.02 | 1.21 |
| **all 116, per round (median)** | **12.3 s** | **16.7 s** | **5.2 s** | **2.35** | **3.19** | **1.36** |
| min to max of 5 rounds | 12.0-12.8 | 16.6-18.5 | 5.2-5.4 | | | |

(E5c under load: 12.75 s, 2.41x. The bare engine is unchanged within noise; the vectors of the gnu and musl probes
are byte-identical.)

**Does the helper add overhead over the bare engine? Not by itself; its crate's codegen does.**

| Build | total per round (median of rounds) | vs probe |
|---|---|---|
| helper gnu (release profile as committed) | 18.9 s | 1.54x |
| helper musl (as committed) | 24.1 s | 1.44x |
| helper gnu, `ulei-garden` package at opt-level 3 (uncommitted patch `exp-garden-o3.patch`) | 12.4 s (12.17-13.51), 4 rounds | 1.01x |
| helper musl, same patch | 17.3 s (16.56-17.54), 4 rounds | 1.03x |

With the `ulei-garden` binary crate at opt-level 3 the helper runs as fast as the probe (the pipe/JSON work is
about 0.3 s per 116 requests, as the ONNX helper's 0.3 s above suggests). The loss is the binary crate's
opt-level `"s"` applying to code instantiated in it [inferred: generic kernel code monomorphised in the calling
crate; E5 section 5.2 saw the same 1.5x]. Cost of the patch: helper gnu 644 504 -> 718 368 B, musl 742 136 ->
815 864 B (budget 2 MiB). Not committed; for the owner to decide (it is the single biggest speed gain here: -34 %).
The helper's start-up is unchanged by it (section 5).

## 3. bge-m3 on the bare engine vs ORT 1.28.0 int8 [measured]

76 inputs (16 golden + 60 synthetic; 5 914 tokens; `bge/inputs-ids-60.json`), one thread, `speed_probe` (AVX2) vs
`scripts/bge_ort_speed.py` with `models-onnx/bge-m3/onnx/model_quantized.onnx` (a warm-up pass over every shape,
then 3 rounds). The probe ran 1 warm-up round + 3 timed rounds (round totals 93.1 [warm-up], 87.2, 84.0, 85.7 s);
ORT 3 rounds (34.2, 33.7, 34.3 s).

**Binary note:** the bge-m3 weight file is format `/2` (made before E6, which moved the format to `/3`). The HEAD probe
refuses it ("convert the model again"). Reconverting 600 MB was out of scope, so the probe used here is the HEAD
code plus an uncommitted 2-line patch that accepts `/2` and treats the missing prefixes as empty
(`exp-accept-format2.patch`, binary `bin/speed_probe-gnu-fmt2`; kernels and forward pass untouched; the diff
`fda2319..HEAD` in `crates/infer` does not touch the forward pass). The earlier `bge/bin/speed_probe` (12:28) was
not used.

| Tokens (inputs) | Rust int8, sum, ms | ORT int8, sum, ms | ratio | per-input median, Rust / ORT, ms |
|---|---|---|---|---|
| 4-16 (27) | 5 130 | 2 508 | 2.05 | 193 / 92 |
| 17-64 (12) | 3 781 | 1 697 | 2.23 | 276 / 122 |
| 65-511 (35) | 58 154 | 23 488 | 2.48 | 1 697 / 660 |
| 512 (2) | 17 915 | 6 434 | 2.78 | 8 958 / 3 217 |
| **total, 76 inputs** | **85.7 s** (84.0-87.2) | **34.2 s** (33.7-34.3) | **2.51** | |

(The bge report's rough figure under load: 88.5 s vs 36.4 s, 2.4x; same picture. "<= 1.5x ORT" is not met for
bge-m3 either.)

## 4. Start-up of the e5-small helper [measured]

Spawn to the ready line, and to the first vector of an 8-token query ("Which cafe has a green door?"), warm page
cache, 9 runs per binary after one discarded run (`startup.py`):

| | ready, median (min-max) | first vector, median |
|---|---|---|
| native gnu | **736 ms** (707-766) | 763 ms |
| native musl | **738 ms** (681-857) | 780 ms |
| ONNX helper | **1 411 ms** (1 367-1 628) | 1 420 ms |
| native gnu, `ulei-garden` at opt-level 3 | 718 ms (693-754) | 740 ms |
| native musl, same | 711 ms (683-799) | 743 ms |

(E6 under load: 791 / 779 / 1 513 ms. The single-shot `drive.py` runs in this session read 892 / 778 / 1 635 ms;
the 9-run medians above are the figures to use.)

**Where it goes: the identity hash.** `strace -f -ttt -T` of three starts per build (`raw/strace-*.txt`,
`raw/strace-split.txt`; strace adds some overhead, about 1 944 `read` calls):

| | mmap of the weight file | first read of the hash loop | last read returns | ready line written | after the hash |
|---|---|---|---|---|---|
| gnu, 3 runs | 6.2-6.7 ms | 7.9-9.0 ms | 793 / 888 / 808 ms | 793 / 888 / 808 ms | 0.1 ms |
| musl, 3 runs | 1.6 ms | 8.4-9.0 ms | 800 / 820 / 908 ms | 800 / 820 / 908 ms | 0.4-0.7 ms |

- The file is mapped at 1.6 to 6.7 ms (musl static: no dynamic loading), binding (header, tensor table, tokenizer
  checks) is finished by about 8 to 9 ms, then the helper reads the 127 294 736 B in 64 KiB chunks
  (1 944 reads) and the ready line is written **0.1 to 0.7 ms after the last read**. The hash loop is
  785-899 ms under strace, about 725 ms without it (ready median 736 ms minus about 10 ms for the rest).
- **Confirmed: the ~0.75 s is the SHA-256 of the weight file, 98 to 99 % of the time to ready.** Without it the
  helper is ready in about 10 ms [inferred from the split; not run with the hash removed, since nothing may be
  committed or changed].
- The `sha2` code path hashes at about 175 MB/s; `sha256sum` (coreutils 9.4) on the same file takes 0.35-0.38 s
  (5 runs, `raw/sha256sum.txt`), i.e. twice as fast, so the crate is 2x slower than coreutils here (no SHA-NI on
  this CPU). It does **not** depend on the opt-level of the binary crate: with `ulei-garden` at opt-level 3 ready is
  the same (718 / 711 ms). A faster hash would at best halve it; the budget (<= 100 ms) needs the hash off the start path
  (a digest written by the converter, or a cache keyed by inode, size and mtime, as listed in the E6 report).

## 5. Why static musl is slower than glibc [measured; the attribution rows are measured by ablation]

Reported 26 % in E6, now 27 % (helper) and 36 % (probe) on the quiet host. The diagnosis uses the probe (same engine,
no pipe; the helper's 27 % is the same effect diluted by its slower codegen). A matrix of 11 configurations was
timed interleaved, 2 passes x (1 warm-up + 3 rounds), so 6 timed rounds each (`raw/matrix/`, `raw/matrix-summary.txt`):

| Config | median s/round | min-max | vs gnu | sys CPU, 4 rounds+warm-up | minor faults |
|---|---|---|---|---|---|
| gnu (baseline) | 12.97 | 12.27-13.35 | 0 | 0.3 s | 57 k |
| gnu, `MALLOC_ARENA_MAX=1` | 12.77 | 12.27-12.90 | -1.6 % (noise) | 0.2 s | 57 k |
| gnu, `-x86-branches-within-32B-boundaries` | 13.09 | 12.86-13.66 | +0.9 % (noise) | 0.2 s | 57 k |
| gnu + caching allocator for blocks >= 64 KiB | 13.04 | 12.49-13.51 | +0.5 % (noise) | 0.1 s | 7 k |
| gnu, `GLIBC_TUNABLES=glibc.malloc.mmap_threshold=131072` (musl-like mmap behaviour) | 14.21 | 13.73-15.36 | **+9.6 %** | 6.7-7.0 s | 1.72 M |
| **musl static-pie (baseline)** | **17.01** | 16.27-17.50 | **+31.2 %** | 8.8-9.7 s | 2.35 M |
| musl, `-x86-branches-within-32B-boundaries` | 16.61 | 16.33-17.19 | +28.1 % | 8.9-9.7 s | 2.35 M |
| musl, non-PIE static (`-C relocation-model=static`) | 17.15 | 16.87-17.77 | +32.2 % | 9.3-9.5 s | 2.35 M |
| musl + caching allocator (>= 64 KiB) | 14.88 | 14.10-16.18 | +14.7 % | 2.0-2.3 s | 393 k |
| musl + SSE2 `memcpy`/`memset` | 14.87 | 14.47-16.18 | +14.7 % | 9.2-9.4 s | 2.35 M |
| **musl + both** | **13.22** | 12.22-14.28 | **+1.9 %** | 2.0-2.4 s | 393 k |

(The gap: 17.01 - 12.97 = **4.04 s per round**. The vectors of every variant are byte-identical to gnu's.)

**What the gap is made of:**

1. **(a) Allocator: large buffers go through `mmap`/`munmap` on every operation in musl, and each new buffer is
   page-faulted and zeroed by the kernel.** Counted with an `LD_PRELOAD` shim on the gnu build, one round of the
   116 inputs: 611 948 `malloc` + 68 441 `calloc` + 770 `realloc` calls (about 5 900 per forward pass), of which
   637 k are < 1 KiB, 36.8 k < 64 KiB, 1.4 k < 128 KiB and **5 666 are >= 128 KiB (49 per forward pass, 1.70 GB per
   round, up to 3 MiB each)**. glibc's dynamic mmap threshold lets it reuse those from its heap (57 k faults
   for 5 rounds); musl's mallocng maps and unmaps them every time (2.35 M faults, **9.7 s of kernel time in a 69.7 s run,
   14 %**). Test: giving the musl probe a 40-line caching global allocator for blocks >= 64 KiB (reuse instead of
   unmap; experiment only, `exp-cache-alloc.patch`) removes 2.13 s of the 4.04 s per round (**53 %**) and
   cuts the faults from 2.35 M to 0.39 M. Sensitivity on glibc: forcing a fixed 128 KiB mmap threshold makes the gnu
   build +9.6 % with 1.7 M faults, i.e. the same mechanism (glibc's version costs 1.2 s per round; musl's costs more,
   2.1 s, because mallocng also does `munmap`/`madvise` work and a cold map each time [inferred]). The caching
   allocator does nothing on glibc (+0.5 %, noise), and `MALLOC_ARENA_MAX=1` does nothing (-1.6 %, noise): glibc is
   insensitive to arena count in a single thread. Time in `malloc`/`free` themselves is small in both (`perf`:
   0.04 s gnu, 0.48 s musl per 2 rounds): the cost is the page faults, not the allocator's bookkeeping.
2. **(b) `memcpy`/`memset`: musl's x86_64 `rep movsq` / `rep stosq` versions are 5x slower than glibc's AVX ones on
   this workload.** `perf` (`cpu-clock`, 999 Hz, 2 rounds, `raw/perf-*`): libc mem* functions took 0.71 s (3.0 %)
   in the gnu build and 3.94 s (11.5 %) in the musl build; with the caching allocator in both: 1.00 s vs 4.99 s
   (`memcpy` 4.1 s, `memset` 0.86 s). Replacing them in the musl probe with plain SSE2 loops (`exp-mem-override.patch`,
   link with `--allow-multiple-definition`; experiment only) removes 2.14 s of the 4.04 s per round (**53 %**).
3. **Both together** (cache + SSE2 mem*) take musl from 17.01 to 13.22 s: **3.79 s of 4.04 s (94 %)** explained; the two
   effects overlap slightly (2.13 + 2.14 = 4.27 > 3.79: a copy into a freshly faulted page pays for both).
4. **(c) Code layout/alignment: not significant.** `-x86-branches-within-32B-boundaries` changes gnu by +0.9 % and musl
   by -2.4 %, the gap from 31.2 % to 26.9 %; both are inside the run-to-run spread (musl 16.27-17.50 s). At most
   a few points, not distinguishable from noise; it does not explain the gap.
5. **(d) static-pie vs non-pie and target features: nothing.** Non-PIE static is +0.8 % (noise). `rustc --print cfg` for
   the two targets differs only in `target_feature="crt-static"`; the baseline CPU features are identical
   (`fxsr`, `sse`, `sse2`; `raw/cfg-*.txt`), and the hot kernels pick AVX2 at run time and via `target_feature`, so
   the baseline cannot matter. `libm` is not called in the int8 path (as stated in E6).
6. Under `perf` without any fix the 10.4 s difference over two rounds splits (by samples, **proportions only** because
   perf adds its own cost) into: kernel (page faults and unmapping) 48 %, libc mem* 31 %, engine Rust code 17 %
   (24.5 vs 22.7 s), allocator code 4 %. The engine's own code runs 8 % slower in musl under `perf` but, in the matrix,
   with both fixes in place musl is only +1.9 % of gnu overall, so that 8 % is a side effect (cache and TLB pollution
   from the zeroed pages) rather than code generation [inferred].

**Unexplained:** 0.25 s per round (6 % of the gap, +1.9 % of gnu), inside gnu's own spread of 12.27-13.35 s: nothing
to attribute with these runs. Also not separated: the 2.13 / 2.14 split is by ablation, not additive (overlap of about
0.5 s). The experiments are crude (a bucketed cache with exact-recycling and SSE2 copy loops); they show where the
time is, not what to ship. Two ways to remove it in the product, not tried: reuse the activation buffers in the
engine (the ADR's pool; fixes (a) on both libcs and reduces copies for (b)), and avoid whole-buffer copies; a
better `memcpy` for the static build is the only thing left that needs a libc-level change.

## Not run / limits

- No musl C compiler: SQLite's C is compiled with host `gcc` and not linked (as in E6). The musl `ulei-garden-embed`
  is the `native`-only build; the `garden-encoder` CI job was not run.
- The ONNX helper's start was measured, but its 118 + 17 MB hash was not split by strace.
- The hash was timed from the strace timestamps and `sha256sum` only; no run with the hash removed or replaced
  (nothing may be changed in the engine/helper in this task).
- bge-m3 through the helper: not run (its file is format `/2`; no reconvert). bge-m3 on the musl build: not run.
- ORT bge ran 3 rounds, the probe 3 timed rounds, as asked; no confidence intervals beyond min-max.
- `perf` ran with `kernel.perf_event_paranoid` lowered 4 -> 1 and **restored to 4** (verified: `cat` reads 4;
  `raw/sysctl.txt`); `/etc/sysctl*` untouched; nothing installed; nothing written in `/tmp`.
- Experiment patches (uncommitted, discarded; `git status` in `ulei/` empty at the end):
  `exp-accept-format2.patch`, `exp-cache-alloc.patch`, `exp-mem-override.patch`, `exp-cache-mem.patch`,
  `exp-garden-o3.patch` (strip=false and the `RUSTFLAGS` variants for `perf` symbols and layout were applied and
  reverted the same way).
