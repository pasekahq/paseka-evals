# E1 (ADR-0071): naive fp32 forward pass in Rust — report

Repo: `$ENCODER_WORK_DIR/ulei`, branch `spike/encoder-e5-small` (based on `adr/0071-encoder-engine` @ c092115),
commit `7bf099b` (local only, not pushed). Status: **E1 accepted for e5-small** (all 16 golden cases, every layer).

## What exists

New crate `crates/infer` (`ulei-infer`, class 2, `contracts = []`, only dependency `serde_json`), ~1,200 lines incl. tests:

- `config`: `Config::from_json(config.json, Pooling)`: vocab, hidden, layers, heads, FFN, `layer_norm_eps`,
  max positions, type vocab; position offset from `model_type` (`bert` → 0, `xlm-roberta` → `pad_token_id + 1`);
  refuses non-`gelu` activations and non-absolute positions. Pooling (`Mean` | `Cls`) is passed in (not in config.json).
- `weights`: own safetensors reader (8-byte LE header length, JSON header, sequential read of data in 1 MiB chunks),
  F32 → owned `Vec<f32>`; non-F32 tensors (`position_ids` I64) are recorded and skipped. The forward pass only sees
  `View { shape, data: &[f32] }`, so an mmap / int8 backing can replace `Checkpoint` without touching it.
- `ops`: `erf` in f64 (positive-term series below 3, continued fraction for erfc from 3; matches glibc to < 1e-15 abs,
  erfc rel < 1e-13), exact GELU, LayerNorm (f64 sums), softmax, 8-lane f32 dot, `linear` (PyTorch `[out,in]` layout),
  L2 normalise (`F.normalize` eps semantics).
- `forward`: `Encoder::new(config, &checkpoint)` binds and shape-checks every tensor, auto-detecting the name prefix
  (none / `bert.` / `roberta.`); `forward(ids, keep_intermediates)` → emb + every layer; `pool`; `embed`.
- Tests: 18 unit tests (erf table and continuity, GELU, LN, softmax, linear, dot tails, safetensors parsing and
  malformed files, config parsing for e5-small and bge-m3 configs, tiny random model: prefixes, CLS/mean, XLM-R
  offset, input errors). Golden integration test `tests/golden.rs`: skips unless `ULEI_INFER_GOLDEN_DIR` and
  `ULEI_INFER_MODEL_DIR` are set; `ULEI_INFER_GOLDEN_CASES=a,b` filters cases; also asserts the checkpoint's
  config.json equals the manifest's `config`.

## Golden diff table (e5-small, 16 cases, max abs diff per tensor; 1-cos of pooled; forward ms)

Run: `CARGO_PROFILE_TEST_OPT_LEVEL=3 CARGO_PROFILE_DEV_OPT_LEVEL=3` (no LTO, no `--release`), `nice -j 2`, separate target dir.

```
case                  T      emb      L00      L01      L02      L03      L04      L05      L06      L07      L08      L09      L10      L11      1-cos     worst        ms
ru-word-q             8   7.2e-7   7.1e-7   1.2e-6   9.5e-7   1.0e-6   1.4e-6   1.9e-6   1.4e-6   1.4e-6   1.3e-6   1.2e-6   1.3e-6   5.9e-7   7.97e-14   1.91e-6      72.4
en-word-q             8   7.2e-7   6.0e-7   1.1e-6   1.3e-6   1.2e-6   1.4e-6   1.7e-6   1.5e-6   1.3e-6   1.4e-6   1.2e-6   1.5e-6   7.3e-7   7.75e-14   1.67e-6      84.1
ru-short-q           15   2.4e-7   1.1e-6   1.7e-6   1.9e-6   1.4e-6   1.6e-6   1.8e-6   1.7e-6   1.7e-6   1.5e-6   1.5e-6   1.2e-6   9.3e-7   7.73e-14   1.91e-6     127.6
en-short-q           12   7.2e-7   7.9e-7   9.2e-7   1.1e-6   1.3e-6   1.1e-6   1.3e-6   1.5e-6   1.6e-6   1.9e-6   1.3e-6   1.0e-6   7.3e-7   9.46e-14   1.91e-6     100.3
ru-short-q2          22   4.8e-7   9.6e-7   1.2e-6   1.7e-6   1.6e-6   2.0e-6   2.2e-6   2.1e-6   2.4e-6   2.1e-6   2.1e-6   1.8e-6   8.6e-7   1.61e-13   2.38e-6     165.0
en-short-q2          19   3.6e-7   8.9e-7   1.2e-6   1.5e-6   1.4e-6   1.5e-6   1.8e-6   2.2e-6   1.9e-6   1.7e-6   1.4e-6   1.4e-6   1.1e-6   1.39e-13   2.22e-6     139.5
ru-chat-p           135   4.8e-7   1.1e-6   1.4e-6   1.8e-6   2.1e-6   2.3e-6   2.7e-6   2.7e-6   2.4e-6   3.5e-6   3.0e-6   2.9e-6   1.3e-6   1.23e-13   3.55e-6     847.3
en-mail-p           132   4.8e-7   1.0e-6   1.5e-6   1.7e-6   1.9e-6   2.5e-6   2.4e-6   2.7e-6   2.8e-6   3.0e-6   2.9e-6   2.3e-6   1.3e-6   1.53e-13   2.98e-6     816.1
ru-note-p            81   4.8e-7   1.1e-6   1.5e-6   1.7e-6   2.0e-6   2.3e-6   2.2e-6   2.4e-6   2.5e-6   2.6e-6   2.0e-6   2.1e-6   1.2e-6   1.19e-13   2.56e-6     491.7
en-cal-p            105   2.4e-7   1.1e-6   1.3e-6   1.7e-6   1.8e-6   2.4e-6   2.2e-6   2.3e-6   2.2e-6   2.2e-6   2.2e-6   2.1e-6   1.1e-6   1.11e-13   2.43e-6     653.9
ru-doc-p            122   4.8e-7   1.2e-6   1.5e-6   1.6e-6   1.8e-6   2.4e-6   2.3e-6   2.6e-6   2.6e-6   2.9e-6   2.4e-6   2.5e-6   1.3e-6   1.34e-13   2.86e-6     773.5
ru-long-trunc-p     512   4.8e-7   1.8e-6   2.1e-6   3.1e-6   3.6e-6   4.1e-6   4.0e-6   5.3e-6   4.6e-6   5.0e-6   8.5e-6   3.4e-6   1.6e-6   1.75e-13   8.46e-6    4062.6
en-long-trunc-p     512   6.0e-7   1.2e-6   1.9e-6   1.9e-6   2.4e-6   3.5e-6   3.3e-6   4.2e-6   4.6e-6   3.8e-6   6.2e-6   3.3e-6   1.5e-6   1.31e-13   6.20e-6    4155.0
mixed-digits-q       46   7.2e-7   8.9e-7   1.4e-6   1.7e-6   1.8e-6   2.7e-6   2.0e-6   2.0e-6   2.1e-6   2.1e-6   1.9e-6   2.0e-6   1.1e-6   1.22e-13   2.74e-6     407.2
emoji-rare-p         39   7.2e-7   1.1e-6   1.2e-6   1.3e-6   1.8e-6   2.0e-6   1.8e-6   2.2e-6   1.9e-6   2.3e-6   2.3e-6   2.3e-6   8.6e-7   9.37e-14   2.32e-6     280.1
empty-p               4   4.8e-7   4.8e-7   1.3e-6   1.1e-6   8.3e-7   8.9e-7   1.0e-6   1.0e-6   1.2e-6   8.2e-7   9.5e-7   1.3e-6   7.0e-7   8.97e-14   1.31e-6      47.0
```

**Worst layer max abs diff 8.5e-6** (ru-long-trunc-p, layer 09; bound 1e-4, margin ~12×). **Worst pooled cosine
1.000000000** (1 - cos ≤ 1.8e-13; bound 0.99999). Errors grow mildly with depth and length, then shrink at L11
(the final LN), as expected for fp32 accumulation-order differences.

Note on the debug run: a first run in the plain debug profile completed 13 of 16 cases (all except mixed-digits-q,
emoji-rare-p, empty-p, killed after 27 min at the coordinator's request; empty-p was checked earlier in a separate
3-case debug run). Its per-tensor diffs are **identical in every printed digit** to the opt-level-3 run; no case moved.
Logs: `e1-golden-debug-partial.log`, `e1-golden-opt3.log` in this directory.

## Timing (informational, shared host with load average ~6 on 3 vCPU)

Single thread, naive portable code, fp32, opt-level 3 non-LTO test profile:
- ~130 tokens (en-mail-p 132 / ru-chat-p 135): **0.82–0.85 s** per forward;
- 512 tokens: **4.1–4.2 s** per forward;
- 8 tokens: ~75 ms; loading the 470 MB checkpoint onto the heap + 16 forwards: 14.5 s total test time.
Debug profile: roughly 30–60× slower (whole 13-case debug run ~27 min, of which the two 512-token cases dominate).
These include keeping all 13 intermediates. No comparison with ONNX Runtime on this host was made in this step.

## Checks

- `cargo fmt --all --check`: green.
- `cargo clippy -p ulei-infer --all-targets -- -D warnings` (workspace pedantic lints): green.
- `cargo test -p ulei-infer`: green (18 unit; golden skips without env, passes with env).
- `cargo xtask check`: **red, not because of the crate**: `arch`, `module-map --check` (regenerated, committed)
  and `contracts` pass; `adr` fails with "ADR numbers must be unique and contiguous from 0001; expected 0070, found
  0071" — ADR-0070 is not on `main` (3d9e71e) nor on the ADR branch.
- `cargo xtask adr --base main` additionally reports "`dep:serde_json` changed without an ADR": the gate counts every
  dependency of a *new* crate as a changed dependency, and ADR-0071's `Affects:` names only `crates/garden, crates/infer`.
- Not run: `python3 -m ci.broad_check` (workspace-wide clippy/test, too heavy for the shared host), release builds
  (forbidden), MSRV 1.89 check (code uses `as_chunks` (1.88), `is_multiple_of` (1.87), let-chains (1.88): should be fine).

## Deviations from ADR-0071

- None in substance for E1. Details the ADR does not fix:
  - the golden test is a skip-when-absent `#[test]`, not `#[ignore]`, matching E0's "a skip when absent";
  - the repository does not yet hold the golden dumps' SHA-256 (ADR E0 says it should); the test only checks the
    checkpoint config against the manifest. The checkpoint SHA-256 is not verified (would need `sha2` in the crate).
  - Pooling is a constructor argument, not read from config.json (it lives in sentence-transformers' `1_Pooling/config.json`
    / the model card). The ADR's "model is a config" will need a defined source for it in the E3 file header.
  - Attention mask/padding: single sequence only, mask implicitly all ones (as briefed). Batch indexing with padding
    (ADR section 5 "Threads") will need a mask.

## Problems found in the ADR or repo rules

1. **Hard rule 1 vs. the ADR's plan.** `cargo xtask arch` forbids any class-2 crate depending on another workspace crate
   other than `ulei-contracts`. `ulei-garden` (helper `ulei-garden-embed`, E6) and the converter (`ulei-garden-embed convert`, E3)
   therefore **cannot depend on `ulei-infer`** as the ADR intends. The ADR needs to either declare a new crate class
   (e.g. a "library" class allowed as a dependency, like `ulei-contracts`), amend ADR-0001 and `xtask/src/arch.rs`, or make
   the encoder the helper binary's own crate. This must be decided before E3/E6. (The tokenizer move in E2 hits the same rule.)
2. **ADR numbering gate**: ADR-0071 cannot pass `cargo xtask check` until ADR-0070 lands first (or 0071 is renumbered).
3. **ADR gate and new crates' deps**: `Affects:` must also list `dep:serde_json` (and any future deps of the crate),
   even though serde_json is already a workspace dependency.
4. `unsafe` for kernels: the ADR lifts the deny for a `kernels` module only; `xtask arch` does not police unsafe, but
   the workspace lint is `deny`, so the crate will need a module-level `#![allow(unsafe_code)]`; worth stating in the
   crate AGENTS.md together with the fuzz rule (done partially).
5. The model table's "Positions from 2, 514" for e5-base/bge-m3 is consistent with the implemented `pad_token_id + 1`
   (pad = 1), and max tokens = 512 / 8192; good.

## Open questions

- Where pooling (and e5 prefixes) come from at run time: E3 file header vs. garden config.
- Should the golden manifest/dumps' SHA-256 be committed now (E0 requirement), and where (`crates/infer/tests/golden.sha256`)?
- Accumulation: kept f32 8-lane dot (closer to future SIMD kernels) and f64 for LN/mean pooling. Error budget is ample
  (12× margin at 512 tokens), so E3 int8 can be judged against these fp32 numbers.

## Next steps

- E2: run the same test on bge-m3 (needs its E0 dumps; config path `xlm-roberta`, CLS pooling, offset 2 already unit-tested
  on a tiny model); move the tokenizer — blocked on problem 1 for the garden side, but can be moved and golden-tested
  inside the encoder crate (`input_ids` of the manifest are the oracle).
- E3: own weight format + converter; int8 per-channel weights, per-row activation quantisation; compare pooled cosine
  ≥ 0.999 vs these fp32 dumps. Keep `ops::linear` as the portable reference for the int8 GEMM fuzz test.
- E4: mmap backing behind the existing `View` interface; buffer pool (forward currently allocates per op).
- Performance is not a goal of E1; the naive path is ~4 s per 512 tokens single-threaded. Attention uses per-row dot loops.

## Library crate class (ADR-0072)

Commit `77ea52f` on `spike/encoder-e5-small` (local, not pushed): "Add the library crate class and make ulei-encoder
its first member (ADR-0072)". Resolves problem 1 above (hard rule 1 vs. the ADR's plan) and problem 3 (gate).

Choices:
- Class name: `class = "lib"` in `[package.metadata.ulei]`, a string like `"contracts"` (modules stay integer `2`).
- Allow-list: yes, `users = ["ulei-garden"]` in the library's metadata. A few lines in `xtask arch`; every
  module→library edge becomes a reviewed ADR decision; the speech port adds itself in its own ADR.
- Library→library: forbidden (a library depends on no workspace crate at all, incl. `ulei-contracts`); a later ADR may allow it.
- Targets: only `lib`/`test`/`example`/`bench`; no `bin`, no build script. Integration tests may read env
  (the golden test does); the source bans apply to `src/` only.
- ADR-0072 (`Affects: xtask, AGENTS.md, crates/infer, crates/garden`) amends ADR-0001 section 3; `Amended by:` lines added
  to ADR-0001 and ADR-0002. ADR-0071: one sentence pointing at ADR-0072, and `dep:serde_json` added to `Affects:`
  (the gate does require it: `xtask adr --base main` was red on it without).

What `xtask arch` now checks:
- library: no workspace dep, `contracts = []`, `users` present and naming existing module crates, allowed target kinds only;
- module: may depend on `ulei-contracts` and on libraries whose `users` name it; module→module stays red;
- library `src/`: no `std::env`, `env::var`, `std::process`, `process::Command`, `std::net`, `os::unix::net`, Unix/TCP/UDP
  socket types, `ulei.toml` (plus the bans all crates keep: `#[path]`, `include!`, Hermes, personal paths, vendor hosts).
- `module-map` shows the class as `lib (users: ...)` and links ADR-0072; map regenerated and committed.
- 5 new unit tests in `xtask/src/arch.rs`.

Check results:
- `cargo fmt --all --check`, `cargo clippy -p xtask -p ulei-infer --all-targets -- -D warnings`, `cargo test -p xtask -p ulei-infer`
  (xtask 32, encoder 18+1): green.
- `cargo xtask arch`, `module-map`, `contracts`: green. `cargo xtask adr` / `check` (with and without `--base main`): only the
  expected red item, "expected 0070, found 0071" (ADR-0070 lives in PR #214).
- Bite tests (temporary, reverted): encoder→`ulei-contracts` red; hive→garden red; hive→encoder red (not in `users`);
  `std::env` in `crates/infer/src` red; garden→encoder **green**.

## Renamed to ulei-infer

Commit `9bf9385` on `spike/encoder-e5-small` (local, not pushed): "Rename ulei-encoder to ulei-infer and split it into
inference layers" (owner decision 2026-11-24). Paths and names above are updated to the new crate; the
module names in "What exists" map as `config` → `bert::config`, `forward` → `bert::{encoder, embeddings, layer, pooling}`,
`ops::{dot, linear}` → `kernels`.

Layout of `crates/infer` (`ulei-infer`, class `"lib"`, `users = ["ulei-garden"]`, only dependency `serde_json`):
- `kernels`: the seam `kernels::linear` / `kernels::dot`, delegating to `kernels::portable` (the E1 fp32 code, the
  future fuzz reference). The int8 GEMM kernels per ISA go next to `portable` behind the same functions.
- `weights`: the safetensors `Checkpoint` / `View`, unchanged.
- `ops`: `erf`, `gelu`, `layer_norm`, `softmax`, `l2_normalize`.
- `bert` (feature `bert`): private submodules `config`, `params` (tensor binding by name/shape, `Linear`, `Norm`),
  `embeddings`, `layer` (attention + FFN), `pooling`, `encoder`; public API `ulei_infer::bert::{Config, Pooling,
  Encoder, Forward}` (re-exported from the private submodules, one path each).
- Crate `Error` / `Result` stay at the root.

Feature choice: `default = []`, `bert = []`. Repo convention (garden `onnx`, engine `web`) is off-by-default features
with CI on `--all-features`; the golden test has `required-features = ["bert"]`. Without features the crate builds,
lints and tests (10 unit tests of kernels/ops/weights).

Docs: crate `AGENTS.md` (layers; "a new model is a feature-gated module, a new kernel goes into `kernels` only";
`unsafe` for `kernels` and the weight `mmap` only), root `AGENTS.md` layout row, module map regenerated. ADR-0071:
`Affects: crates/garden, crates/infer, dep:serde_json`; section 1 describes the layered crate and the speech port as a
second model module (`conformer`, own ADR adds its module to `users`); section 5 "Shared with speech" and open
question 1 resolved (same crate, module `kernels`); `unsafe` paragraph and the matching consequence now name two
modules, `kernels` and the `mmap` in `weights`; card 2 renamed. ADR-0072: `crates/encoder` / `ulei-encoder` → `crates/infer` /
`ulei-infer` only. `xtask/src/arch.rs` test fixtures renamed likewise.

Checks:
- `cargo fmt --all --check`; `cargo clippy -p ulei-infer --all-features --all-targets -D warnings` (also without
  features); `cargo clippy -p xtask --all-targets -D warnings`: green.
- `cargo test -p ulei-infer --all-features`: 18 unit + golden (skips without env); `cargo test -p xtask`: 32: green.
- `cargo xtask arch`, `module-map`: green. `adr`, `check`, `adr --base main`, `check --base main`: only
  "expected 0070, found 0071"; the gate asks for nothing new against `main`. (Against the previous commit it asks for
  `crates/infer` and `dep:serde_json`, expected: the ADRs are not new in that diff.)
- Golden, opt-level 3 (`e1-golden-opt3-infer.log`): 16/16 green, worst layer max abs diff 8.46e-6 (ru-long-trunc-p,
  L09), worst pooled cosine 1.000000000; every printed per-tensor diff and 1-cos identical to `e1-golden-opt3.log`.
