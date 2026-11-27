# E12a — assurance of the encoder engine and the garden's embedder path

Date 2026-11-26 (written 14:40Z). Branch `spike/assurance` (draft PR pasekahq/ulei#245, base `spike/garden-query-lane`
at `2d00205`; pushed head `e63952f`), worktree `<work dir>/ulei-assure-wt`. Raw results, scripts, BitLaunch
control: `e12a/` (`e12a/results/…`, `e12a/bitlaunch/`, `e12a/SOAK.md`). Every figure below was read from a run's log or
artifact; "pending" marks what had not finished when this was written.

## What ran where

| What | Where | Run(s) | Result |
|---|---|---|---|
| CI job `aarch64`: workspace clippy -D warnings, `ulei-infer` tests with NEON as default, MSRV 1.89 check of `ulei-infer` on aarch64 | GitHub `ubuntu-24.04-arm` (Neoverse-class: asimddp, i8mm, sve2) | CI 45820903015 and later | success every time |
| `encoder.yml`: e5-small from HF at revision 614241f6, converted in the job; golden int8, tokenizer parity, probe vectors of every kernel, helper vectors | `ubuntu-24.04` (Xeon 6975P-C), `ubuntu-24.04-arm`, `macos-15` (M1: dotprod 1, i8mm 0) | Encoder 45820903172, 45826699140, 45836405339 | success on all three |
| mutation testing: `ulei-infer` (16 shards), the garden's encoder diff (12 shards), NEON on arm64 | GitHub | 45822310879, 45831033285, 45826683824 | see "Mutants" |
| fuzzing, 8 targets × 45 min | GitHub x86_64 (ASan) | 45822310879, 45826683824, 45836393739, 45838179540 | no product crash |
| ASan, TSan, Miri (pinned nightly-2026-11-20) | GitHub x86_64 | 45822310879 … 45836393739 | below |
| garden e2e scenarios (static musl binaries, as root) | GitHub x86_64 | 45824090881, 45829916994, final 45836393739 | 10 of 11 PASS, index_query pending |
| CI on the final head | GitHub | CI 45838192201 | green except `architecture` (pre-existing P1); `budgets` pending |
| 1 GB truth run: index_query, memory_pressure with bge-m3, idle | BitLaunch nibble-1024 `enc-bench-e12a-truth` (Xeon Gold 6150, 1 vCPU, 961 MiB, no swap) | 12:53–13:54Z | destroyed, verified via the API |
| 24 h soak | BitLaunch nibble-1024 `enc-bench-e12a-soak` | since ~12:53Z | running |

Binaries on both rented machines: static musl `ulei-garden` / `ulei-garden-embed` from the Actions job `e2e-build` of
run 45822310879 (commit `fb03e4f`: final lanes code + F1, F3, F5 fixes; not F2, F4), sha256 `857fe6f1…` / `9e53b338…`.

## NEON on Linux aarch64 (first run ever) and the real model

- CI `aarch64`: clippy of the whole workspace on aarch64 (the NEON module had never been compiled by CI), 69
  `ulei-infer` tests incl. `kernels::fuzz` (every kernel against portable) with NEON picked by `Kernel::best()`,
  MSRV check — green.
- `encoder.yml` on the arm64 runner and on macOS M1: `golden_int8` worst pooled cosine 0.999562, median 0.999772 —
  identical to x86_64 and to the kit; `every_kernel_gives_bit_identical_vectors` ok; the 116 probe vectors byte for
  byte equal to `kit/ref/e5-116.f32` for portable and NEON; the static helper's 664 synthetic vectors identical
  (Linux arm64 and x86_64). Tokenizer parity on cases generated in the job with transformers 5.24.1 — passed.
- The conversion from the pinned HF revision reproduced the content digest `a06d503f…` byte for byte.
- Reference data: small files committed in `ci/encoder-ref/` (2.3 MB: token orders, probe inputs/vectors, synthetic
  texts/vectors, golden cases' texts); fp32 golden dumps and parity ids generated in the job with pinned torch 2.15.0 /
  transformers 5.24.1 (no release asset was needed). Owner to confirm committing them.

## Findings

| Id | What | How found | Reproduced? | Fixed in |
|---|---|---|---|---|
| F1 | `weights::map::cast` refused any buffer unless `align_to` put everything in the middle, which its docs do not promise | reading; Miri `-Zmiri-symbolic-alignment-check` | red under Miri not observed separately (the old map tests cannot run under Miri: `mprotect`); the new test passes under symbolic alignment with the fix | test `051b572`, fix `752e4a6` |
| F2 | daemon read helper lines unbounded (`read_line`) | reading | yes: +261 MB peak for a 256 MiB line without `\n` | test `2a46d7e`, fix `9fc7156` (64 KiB bound) |
| F3 | helper SIGKILLed from outside counted toward `PASSAGE_TRIES` → fact skipped for good (owner: bug) | reading | yes (`Run` instead of `Down`) | test `d37972a`, fix `7de342a`; e2e helper_kills: 0 passages counted after kills |
| F4 | wall clock stepped back after a passed check kept vectors of a possibly corrupted model | reading | yes (2 vectors survived the failed check) | test `f9298f3`, fix `b7f86ca` |
| F5 | model file replaced by an older format / removed under a running daemon: no verdict, `health` ready (owner: bug) | reading | yes | test `0829b4d`, fix `86eb511`; e2e `unusable_while_running` PASS |
| F7 | indexing never progresses under one query per second (`worker::QUIET`) | reading | yes | **owner decision**; test `7c2a242` `#[ignore]` |
| F8 | e5 + default `reconcile_min_cosine` 0.85: 2 036 of 2 991 new facts became `contradiction` digest items | 1 GB run | measured | **owner decision** (ADR-0047 says an enabled model needs its own value) |
| F9 | the garden edge's secret screen refuses synthetic texts mentioning "token"/"passports" (9 of 3 000) | e2e | yes | not encoder; for the garden owner |
| T1 | flaky lanes test `nice_by_thread` (unwrap on a vanished `/proc` task) broke 5 mutation baselines | Actions | yes | `f7fc252` (test robustness only) |
| T2–T7 | tooling, not product: TSan "race" from rustix raw-syscall mmap/munmap (green with `--cfg rustix_use_libc`); LSan on the deliberate `Box::leak` of the weight file (suppressed); Miri NaN-sign/expf nondeterminism (deterministic floats); libFuzzer SIGPIPE and a leaked Box in my harness; gitleaks generic-api-key on SHA-256 next to "tokenizer"; e2e harness defects (socket dir mode, artifact modes, page cache in memory tests, reconcile not awaited before idle, old-model vectors counted) | Actions | — | workflow/harness commits |
| P1 | pre-existing on the whole stack: `cargo xtask adr`/`check` fail "expected 0070, found 0071" (ADR-0070 on another branch) | CI `architecture` | — | not mine |

## Mutants

`ulei-infer`, x86_64, fast tests (opt-level 1, `--tests`), 14 of 16 shards (one lost to a runner shutdown, one late):
1 350 mutants — 1 077 caught, 149 missed, 8 timeouts, 116 unviable → 87.3 % of viable caught. Survivors: `kernels/mod.rs`
49 (dispatch fallbacks to portable give the same bits → equivalent; NEON arms compiled out on x86 → tested on arm64;
wrappers, `Scratch::bytes`, availability → tests `3171d1d`), the fp32 reference path in `bert/*` and `weights.rs` 54
(checked only by `tests/golden.rs`, which needs the fp32 checkpoint; the survivors' pass now fetches it — pending),
`weights/file.rs` 9, `text/convert.rs` 7, `avx2.rs` 7, `ops.rs` 5 (strong pass pending).
NEON on arm64: 105 caught, 12 missed — each a fallback to portable (same bits, only speed) or Avx2 code compiled out on
aarch64: equivalent.
Garden encoder diff (rerun with the flake fixed, 11 of 12 shards): 275 mutants — 147 caught, 65 missed, 25 timeouts,
38 unviable; 41 of the missed are in `embed/onnx.rs` (not built in these tests; its job is `garden-onnx`); the real
gaps got tests (`3b75189`, `b783e33`, `94ca1b0`, `2c8f830`); equivalent or log-only: the EINTR guard of `sha256_file`,
`Supervisor::corrupt`'s log dedupe, `Hashing::flush`, the native workspace release threshold (the tiny model never
reaches it); `garden-eval`/`index_missing_where` lie outside the selected targets (full-suite pass decides).
Strong second pass and the final garden rerun: pending (runs 45822310879, 45838179540).

## Fuzzing (45 min per target under ASan; no product crash)

weight_file_raw 7.85 M runs; tokenizer_encode 89 k (inputs up to 1 MiB); tokenizer_section 176 k; canonical_seal
15.6 M; verify_file 6.39 M; pipe_helper_side 3.82 M; weight_file_structured: numbers pending. Harness failures fixed:
pipe_daemon_side SIGPIPE (twice), tokenizer_encode's leaked Box at exit. Final reruns with every harness fix:
45836393739, 45838179540 (pending).

## Sanitizers and Miri

ASan `ulei-infer`, ASan golden on the mapped real file, ASan garden (deliberate leak suppressed), TSan garden lanes,
TSan `ulei-infer` (libc backend): green in the final run. Miri: `weights::` 7 tests unsupported (`mprotect`), the rest
passed incl. the F1 test under symbolic alignment; plain/AVX2 passes with deterministic floats pending; 6 kernel fuzz
tests time out at 15 min under Miri (listed, not hidden).

## E2E

GitHub runner, final harness, run 45836393739 (latency informational there): helper_kills PASS (797 vectors exact,
0 passages counted after the kills, every query answered, a query killed mid-call answered within 53 ms);
daemon_kills PASS (15 kills, integrity after each, 994 records once each, all vectors exact); corrupt_inplace PASS
(down 18 s after a layer-0 byte flip, exactly the 100 post-check vectors dropped, earlier ones byte-equal, back after
restore, 397 exact); truncate_inplace PASS (SIGBUS path; daemon alive, every query answered); replace_model PASS
(another weight file of another width renamed in: all re-embedded, exact); unusable_while_running PASS (F5);
start_states PASS; upgrade PASS (an ONNX-backend store of the previous release: migration 14→15, re-embedded with e5
in 80 s, queries answered throughout, 297 exact); disk_full PASS (0 bytes free: 310 proposes and the night refused
with `store_failed`, counted in health, searches answered, daemon alive; space back → 587 exact, integrity ok);
memory_pressure PASS (e5, page cache dropped: peaks 146/100/50 MB at 192M/96M/48M, 0/333/1 571 `max` events, no OOM
kill, exact). index_query: pending (the 1 GB run below is its truthful version).

## 1 GB truth run (static musl, nibble-1024, 1 vCPU, no swap)

2 991 facts indexed in 393 s with a query every 4 s; short search p50 33 ms, p95 49.9 ms, max 53 ms (target 75 ms;
only 26 short samples); medium p95 65 ms; pointers p95 64 ms; quiet search p50 29 ms, p95 48 ms over 376 queries;
dense top-1 inside the top-5 for 376/376 (mean dense overlap@5 0.64); every one of 2 991 vectors byte-equal to an
independent helper; helper dirty 7.3 MB, clean 65.6 MB while embedding; daemon RSS 15.6 MB. Idle after the
reconciliation had finished: daemon 0 and helper 0 context switches in 600 s (the first measurement, taken while the
worker still reconciled, counted 77 893). bge-m3 under a cgroup `MemoryMax`: 512M — 230 s, peak 365 MB, 149/149 exact;
192M — 331 s, 160 076 `max` events, no OOM kill, exact; 96M — completed in 321 s, no OOM kill, store consistent.

## Soak

Running (`e12a/SOAK.md`): after 95 min daemon RSS 13.5 MB (13.3 MB at 9 min), 4 threads, 11–12 fds; helper dirty
3.8 MB; a fact added each minute; dense ready; no restart. It stops by itself 24 h after its initial index (~13:00Z on
2026-11-27); only the destroy call (in `SOAK.md`) remains. Its harness predates two fixes: its result will show a
failed "3000 proposes accepted" check (the 9 secret refusals, F9), which is not a soak failure.

## Spend

BitLaunch $0.10 so far (balance 18.794 → 18.694): soak (running, $0.02/h), truth (destroyed), one creation that ended
in `error` (deleted at once). Cap $3.00.
