# E13r: independent review of the encoder engine `crates/infer` (branch spike/assurance)

Date 2026-11-26. Worktree `<work dir>/ulei-assure-wt` at `e63952f` (read-only; nothing edited,
committed or pushed). The contracts were taken from `crates/infer/AGENTS.md` and ADR-0071 (sections 2, 3, 5, 8, 10),
and the code was checked against them.

Probe program (outside the worktree): `<work dir>/e13r/engine/` (`src/main.rs`, path dependency
on `ulei-infer` with `bert`; dev profile at opt-level 1 with overflow checks and debug assertions on). Built with
`cd <work dir>/e13r/engine && CARGO_TARGET_DIR=<work dir>/ulei-assure-wt/target nice -n 19 cargo build -j2 --offline`.
Below, `B=$CARGO_TARGET_DIR/debug/e13r-engine` and `M=kit/models/e5-small-b32-v4.uiw`. Every modified model was
built in memory or as a copy in the scratch directory. The kit files are hard-linked three times, so none was
touched.

## Summary

The core is sound. I found no defect in any `unsafe` block, SIMD tail, dispatch, saturation or rounding path. All
the findings sit at the edges: config validation, NaN handling, the converter's input parser, and resource bounds
driven by the file or the text. None is critical. One is major: a crafted header passes every check at load and then
aborts the helper on the first input. Everything was reproduced except F7, which is a coverage gap.

| Id | Severity | Where | Status |
|---|---|---|---|
| F1 | major | `bert/config.rs:125-140` (no check that sizes are > 0) | CONFIRMED |
| F2 | minor | `bert/config.rs:93` (`pad_token_id + 1`) | CONFIRMED |
| F3 | minor | `ops.rs:284-293` (`l2_normalize` turns a NaN norm into 1e-12) | CONFIRMED |
| F4 | minor | `weights.rs:124,136` (`Checkpoint::read`: `product()` overflow, `with_capacity` from the header) | CONFIRMED |
| F5 | minor | `weights/file.rs:73` (`MAX_HEADER` 16 MiB, `meta` kept as a `serde_json::Value`) | CONFIRMED |
| F6 | minor | `text/mod.rs` / `text/unigram.rs:128` (work bounded by the text, not by `max_tokens`) | CONFIRMED (documented behaviour; impact measured) |
| F7 | minor (tests) | fuzz targets and unit tests skip `Encoder::from_file` + forward on crafted headers | gap, see "Test adequacy" |
| N1 | note | `weights/map.rs` (truncating the file under the mapping gives SIGBUS) | CONFIRMED; a documented precondition, not a new defect |

## Findings

### F1 (major): a zero `hidden_size` or `intermediate_size` in the header passes `Encoder::from_file`, then panics (abort in release) on the first input

- **Where.** `bert/config.rs:125-140`. `Config::from_json` checks `num_heads > 0` and `hidden % heads == 0`, and
  `0 % h == 0`, so `hidden_size = 0` passes. `intermediate_size` (and `vocab_size`, `num_layers`) are not checked
  at all. Every tensor then has a shape with a 0 in it, which `WeightFile` and `params::shaped` accept. The
  forward pass then panics:
  - `ops::layer_norm`: `chunks_exact_mut(0)`, "chunk size must be non-zero", `ops.rs:131`;
  - `kernels::quantize_rows_into` asserts "zero width or block" (`avx2.rs:144` / `portable.rs:199`);
  - `pooling::pool` also uses `chunks_exact(h)`;
  - the converter panics in `quantize_rows_of` (`chunks_exact_mut(0)`) or divides by zero.
  The release profile has `panic = "abort"`. The helper takes the digest unchecked at start (`open_sealed`, by
  design in ADR-0071 E6c), so it starts and announces itself ready, then dies on the first request. That runs
  against AGENTS.md ("a malformed … file is an `Error::Corrupt`, never a panic") and the brief's rule that the
  helper refuses rather than crashes.
- **Scenario.** e5-small re-written with `meta.config.hidden_size = 0` and every 384 dimension set to 0 (data
  emptied), then `Encoder::from_file` → `Ok`, `embed_text("query: hello")` → panic. The same holds for
  `intermediate_size = 0`.
- **Run.**
  ```
  $ $B zero-dim $M hidden_size
  embedding ...
  thread 'main' panicked at crates/infer/src/ops.rs:131:18: chunk size must be non-zero
  $ $B zero-dim $M intermediate_size
  embedding ...
  thread 'main' panicked at crates/infer/src/kernels/avx2.rs:144:5: quantize_rows: zero width or block
  ```
  `embedding ...` is printed only after `Encoder::from_file(...).unwrap()` has succeeded.
- **System impact.** The daemon's first-tick `verify` finds a digest mismatch and holds the model as corrupted. Until
  then the helper is in a start → abort → restart loop. A converter fed such a `config.json` panics instead of
  refusing.
- **Fix.** In `Config::from_json`, refuse 0 for `hidden_size`, `intermediate_size`, `vocab_size`,
  `max_position_embeddings` and `num_attention_heads`, and a `layer_norm_eps` that is not finite and positive.
  Add a test per key.

### F2 (minor): `pad_token_id + 1` overflows

- **Where.** `bert/config.rs:93`, `usize_key(&v, "pad_token_id")? + 1`.
- **Scenario.** An `xlm-roberta` config (in a checkpoint, or in a weight file's `meta.config`) with
  `pad_token_id = 18446744073709551615`. Debug or overflow-checked builds panic. Release wraps to
  `position_offset = 0`, so the model silently runs with the wrong positions (no crash; the wrong row of the
  position table).
- **Run.**
  `$ $B pad` → `panicked at crates/infer/src/bert/config.rs:93:30: attempt to add with overflow`.
- **Fix.** Use `checked_add(1)` and return `Error::Config`. Better still, require the offset to be below
  `max_position_embeddings` before adding.

### F3 (minor): `ops::l2_normalize` hides a NaN. It returns a non-unit vector, about 1e11 in magnitude, as `Ok`

- **Where.** `ops.rs:284-293`. `sum.sqrt()` is NaN when any component is NaN, and `f64::max(NaN, 1e-12)` returns
  `1e-12`, so every finite component is multiplied by 1e12. PyTorch's `F.normalize` (`clamp_min`) propagates the
  NaN. This port does not.
- **Scenario.** One NaN `f32` in a blob, for example `encoder.layer.11.output.LayerNorm.weight[5]` (one bit-flip
  class in the residual window of ADR-0071 section 8, where the digest is not checked at load). `embed_text` returns
  `Ok` with 1 NaN and 383 values around ±1e11, not a unit vector. The garden's own `l2_normalize` leaves it as it
  is (its norm is not finite), and its dot products against it are NaN. (A NaN in a linear layer's scale or in a
  token-table scale is swallowed differently: quantisation maps NaN to 0, so the vector stays finite but wrong.)
- **Run.**
  ```
  $ $B nan $M encoder.layer.11.output.LayerNorm.weight 5
  "query: hello": Ok, 384 values, 1 non-finite, first [79109950000.0, 46344540000.0, -142131720000.0, -242727440000.0]
  ```
- **Fix.** Propagate the NaN in `l2_normalize` (`if !norm.is_finite()`). Make `embed_with` return an error for a
  non-finite pooled vector, so a broken model is refused per input instead of being stored. Add a test with a NaN
  component.

### F4 (minor): `Checkpoint::read` (the converter's input) panics on a shape overflow and aborts on an allocation the header chooses

- **Where.** `weights.rs:124`, `e.shape.iter().product()` (unchecked), and `weights.rs:136`,
  `Vec::with_capacity(count)` for `count` taken from the header before any data byte is read.
- **Scenario A.** An 85-byte safetensors file `{"a":{"dtype":"F32","shape":[2^38],"data_offsets":[0,2^40]}}`
  makes `Vec::with_capacity` ask for 1 TiB, and the process aborts (not a `Result`).
- **Scenario B.** `shape [2^32, 2^32]` panics on the multiply overflow in an overflow-checked build. In release it
  wraps to 0 and `0*4 == end-begin` with `data_offsets [0,0]` is accepted, so the tensor's shape disagrees with its
  data.
- **Run.**
  ```
  $ $B ckpt 274877906944 274877906944
  memory allocation of 1099511627776 bytes failed          (abort)
  $ $B ckpt 0 4294967296 4294967296
  panicked at .../iter/traits/accum.rs:206:1: attempt to multiply with overflow
  ```
- **Impact.** Only `ulei-garden-embed convert` and the fp32 reference path read these files, from a pinned Hugging
  Face revision, so this is minor.
- **Fix.** Use `try_fold(checked_mul)` for the count as `weights/file.rs` does. Grow the `Vec` while reading
  (`try_reserve`, or reserve only after `end - begin` has been checked against the bytes the stream actually has).

### F5 (minor): a 16 MiB JSON header holds about 270 MB of heap for the life of the `WeightFile`

- **Where.** `weights/file.rs:73` (`MAX_HEADER = 16 MiB`), with `parse_header` keeping `meta` as a
  `serde_json::Value`. That is about 32 bytes per JSON scalar, held by `WeightFile`, which the garden leaks for
  the life of the process.
- **Scenario.** A valid file whose `meta` is an array of 8.3 million zeros, with no tensors.
- **Run.**
  ```
  $ $B bigheader big.uiw 8300000 && /usr/bin/time -f maxrss=%MkB $B open big.uiw
  wrote 16600128 bytes / open: true / maxrss=278144kB
  $ /usr/bin/time -f maxrss=%MkB $B open $M          → maxrss=3328kB
  ```
  On the 961 MiB target host that is more than a quarter of RAM before any input is read. A real header is a few
  tens of KB.
- **Fix.** Lower `MAX_HEADER` to around 1 MiB (still far above any real header), or parse only the keys that are
  used and drop the rest of `meta`.

### F6 (minor): tokenizer work and memory grow with the text, not with `max_tokens`

- **Where.** `text/mod.rs` (`sections` scans the whole text; `Walk` collects a whitespace-free run whole) and
  `text/unigram.rs:128` (the Viterbi table takes 24 bytes per byte, plus a `Vec` per character). The module docs
  state this ("as the reference does"), but `Encoder::embed_text` has no input cap, and AGENTS.md says the
  library's callers own budgets. Whether every caller bounds its input I did not verify: the helper's request lines
  are outside this crate.
- **Run.** (opt-level 1)
  ```
  $ /usr/bin/time $B longword $M 65536      → 512 ids in 0.21 s,  maxrss 9.5 MB
  $ /usr/bin/time $B longword $M 20000000   → 512 ids in 66.3 s, maxrss 697 MB
  ```
- **Fix.** Give `embed_text` an optional byte cap, or cap the length of one Unigram piece. The reference's ids
  only change beyond a size where the output is truncated anyway, but proving that needs care. At least state the
  bound in `Encoder::embed_text`'s docs and enforce it in the helper.

### N1 (note): truncating the mapped file gives SIGBUS

- `weights/map.rs`. A copy of e5 was mapped and bound, then `set_len(1 MiB)` was called and the next `embed_text`
  was run: `Bus error`, exit 135 (`$B truncate <copy>`). An in-place write (`cp` over the file, or an editor
  saving in place) instead changes `MAP_PRIVATE` pages that have not been touched yet, so the model changes under a
  `&[u8]`.
- This is the module's single documented precondition. The converter renames, and ADR-0071 section 8 covers
  replacement by rename. The SAFETY comments in `of_file` and `bytes` are accurate under that precondition, and
  the precondition is not enforced. Optional hardening if operators may `cp` over the model: copy-on-open into an
  anonymous mapping (RSS cost), or `F_SETLEASE` (a read lease, so the helper is told about an open for writing).

## Checked and found sound (no finding)

- **`kernels/avx2.rs`.**
  - Every intrinsic load and store goes through a `&[T; 8]` / `&[i8; 32]` produced by a bounds-checked slice
    (`load8f`, `storef`, `load32`, `store8`), so tails cannot read or write out of bounds. The SAFETY comments are
    true.
  - Short tiles go through `load_padded` and a `tmp` array (`rows_out`). Rows `1..3` go through the remainder
    match. The last quad of a row and the last partial pack are zero-padded.
  - Calls to `#[target_feature]` code only happen behind `Avx2`, whose field is private to the module, so only
    `detect()` makes one.
  - `VPMADDUBSW`: |w| ≤ 128 and |x| ≤ 127 gives a pair sum of at most 32 512 < 32 767, so it never saturates.
    -128 weights are handled; -128 activations are refused by `takes`, and `quantize` never makes them.
  - `quantize_avx2`: NaN, ±inf, ties, subnormal scale and the all-NaN block behave as in the portable code. MAXPS
    returns its second operand on NaN, the same as `f32::max`. Truncate and step reproduce `round()`, and NaN is
    masked to 0 as `as i8` does.
  - Attention: the panels' tail lanes are zeroed on every call, not only when the buffer grows. `vals` is used only
    for widths 32 and 64 and is rewritten per head. The order of operations matches `portable::dot` and
    `weighted_sum`.
  - `combine` ordering is the same in registers and in code.
- **`kernels/neon.rs`.** `SDOT` via `asm!` (`pure, nomem`); `SMULL`: -128 × -128 = 16 384 fits in i16; the `dotprod`
  flag comes only from `detect()`. Only full tiles reach it; the dispatcher sends short tiles to portable. I did
  not run it (no aarch64 here); CI and E11m did.
- **`kernels/mod.rs` / `portable.rs`.** `per_row` reuses the `lanes` buffer correctly. Block sums fit in i32 for
  widths below about 133k. For a block above 1 032 channels a sum can exceed 2^24 and lose bits when converted to
  f32. The "exact" comments then no longer hold, but every kernel converts the same way, so the kernels stay
  bit-identical; it matters only if someone picks `act_block` > 1032.
- **`weights/file.rs` parsing.** Every offset, count and product is checked (`checked_mul`, `checked_add`, `≤ len`),
  as are alignment on the real address, ascending offsets, duplicates and trailing bytes. The header slice is
  bounded and JSON nesting is limited by serde. The `canonical` arithmetic is right.
- **`weights/map.rs`.** `cast` checks alignment with `align_offset` (the F1 fix of E12a). `Plain` is implemented
  only for padding-free, all-bit-patterns-valid types. `copy_of` → `mprotect` and `Drop` are correct.
  `Send`/`Sync` are correct under the precondition.
- **`bert` forward pass.** Positions stay within the table (`len ≤ max_tokens`). `row_of_id` is checked below the
  vocabulary at bind. Token ids are checked per token. The type-0 row exists (`type_vocab_size ≥ 1`). Every
  `Workspace` buffer is written before it is read for the current `n` (hidden, qkv, context, attended, inner, word,
  quant values/scales, kernel scratch). Error paths leave the workspace reusable. Sequence lengths 0, 1 and max are
  handled; max+1 is refused.
- **`text`.** Every index into the trie, strings, offsets, ids and scores is `get`-checked. Empty added tokens are
  refused (they would otherwise loop forever in `sections`). Ids are checked against the vocabulary after encode.
  `max_tokens ≥ 2`. NaN piece scores do not panic. `Graphemes` carries regional-indicator parity correctly across
  clusters.
- **Concurrency.** The only global is `ACTIVE`, an atomic whose kernels are bit-identical. `Encoder` and `Tokenizer`
  are read-only borrows, and each lane has its own `Workspace`.

## Test adequacy (mutations that would survive)

- **F7.** No unit test and no fuzz target reaches `Encoder::from_file` plus a forward pass on a crafted header.
  `fuzz/` stops at `WeightFile` and `Tokenizer`, and `random_corruption_never_panics` stops at `WeightFile`
  accessors. F1 and F2 survive every existing test.
- **Survivors.**
  - Deleting the whole "tokenizer does not fit the model" check (`bert/encoder.rs:96-106`): no test builds such a
    file, and the converter refuses to write one.
  - Deleting `.max(1e-12)` in favour of a NaN-propagating guard, or the reverse: only the zero-vector test exists,
    and nothing pins NaN behaviour.
  - Changing the mean-pooling divisor (`pooling.rs:365`, `tokens` → `tokens + 1`): L2 normalisation cancels it
    except for one rounding, so only the env-gated bit-exact reference vectors in CI would catch it, not the
    default `cargo test`.
  - `config.rs:125`, `num_heads == 0 ||`: removable, because `is_multiple_of(0)` is false for hidden > 0.
- A test that is missing (no specific mutant): a `Workspace` reused across two different encoders (hidden 8 vs
  16). I believe it is fine by reading (`grown`), but nothing tests it.

## Coverage of this review

- **Read fully:** `kernels/mod.rs`, `kernels/avx2.rs`, `kernels/neon.rs`, `kernels/portable.rs`, `kernels/tests.rs`;
  `weights/map.rs`, `weights/file.rs`, `weights.rs`; `ops.rs`; `bert/{config,params,encoder,layer,embeddings,workspace,pooling,mod,convert}.rs`;
  `text/mod.rs`, `text/unigram.rs`, `text/charsmap.rs`; `lib.rs`; `crates/infer/AGENTS.md`; ADR-0071 section 8;
  the garden's `embed/digest.rs` and `embed/native.rs` (to judge reachability).
- **Skimmed:** `kernels/fuzz.rs` (structure, shapes, attention and linear cases, shared scratch), `text/grapheme.rs`
  (iterator and context), `text/convert.rs` (first 250 lines), `text/tests.rs` (names only), `tests/*.rs` (names),
  `fuzz/fuzz_targets/*` (what they reach), the E12a report.
- **Not looked at:** `text/grapheme_table.rs` (generated) and `grapheme.rs`'s rule table against UAX #29; the rest of
  `text/convert.rs` (`split_charsmap`, `base64`, `specials`); `examples/`; most of ADR-0071 besides section 8 and
  the contracts quoted in AGENTS.md. No test was run on aarch64 or under Miri, and parity with the reference
  tokenizer was not re-checked.

## Resolution (2026-11-26)

Branch `spike/infer-review-fixes` (base `spike/assurance` at `e63952f`), draft PR pasekahq/ulei#251. The failing tests
for F1 to F6 are one commit (`7fbcd46`), the fixes follow one commit per finding. Each fix keeps every finite result
bit-identical. Checked locally: the kit's e5-small file gives byte-identical vectors for the first 3 synthetic texts
(`texts/synthetic-664.f32`), and bge-m3 loads and embeds. `encoder.yml` checks the golden and reference vectors in CI.

### F1: Resolution
`Config::from_json` refuses 0 for `vocab_size`, `hidden_size`, `num_hidden_layers`, `num_attention_heads`,
`intermediate_size`, `max_position_embeddings` and `type_vocab_size`, and a `layer_norm_eps` that is not finite and
positive as f32, with `Error::Config("<key> is 0")`. The converter reads the config through this function first, so it
refuses the same configs. Commit `62e76a0`. Tests: `bert::config::tests::zero_sizes_are_refused`,
`layer_norm_eps_must_be_finite_and_positive`, `bert::encoder::tests::a_zero_width_in_the_header_is_refused_at_load` (the
review's scenario: a file with `intermediate_size` 0 and zero-width FFN tensors) and a converter case in
`bad_conversions_and_files_are_refused`.

### F2: Resolution
`pad_token_id.checked_add(1)`, and an overflow is `Error::Config`. Commit `e1c0621`. Test:
`bert::config::tests::pad_token_id_at_the_top_of_the_range_is_refused`.

### F3: Resolution
`l2_normalize` computes `if norm < 1e-12 { 1e-12 } else { norm }`. This keeps a NaN, and every other norm gets the same
bits as `max`. `embed_with` (and through it `embed` and `embed_text*`) reads the pooled vector once and returns
`Error::Weights` if any component is not finite. Cost: `hidden_size` comparisons per input after a forward pass of
millions of multiply-adds, and no value changes. Commit `59b2b03`. Tests:
`ops::tests::l2_normalize_keeps_a_nan`, `l2_normalize_unit_and_zero` (now also covers the clamp),
`bert::encoder::tests::a_non_finite_vector_is_an_error`.

### F4: Resolution
The byte size is a checked product that must equal the `data_offsets` span. `Checkpoint::open` checks each tensor's end
against the file's length before it allocates once. `Checkpoint::read` on a stream of unknown length grows its buffer
with the bytes it reads (doubling, capped at the tensor's size), so the buffer is at most twice the data. Commits
`5836e83` and `1fcbfae` (the file test moved to `tests/checkpoint_open.rs`, since `std::env` in a library's `src/`
fails `cargo xtask arch`). Tests: `weights::tests::a_shape_whose_size_overflows_is_refused`,
`a_header_cannot_size_an_allocation_beyond_the_data`,
`checkpoint_open::a_header_naming_more_than_the_file_is_refused_before_allocating`.

### F5: Resolution
Measured headers: bge-m3 56 751 bytes, e5-small 29 260 bytes. `MAX_HEADER` is now 1 MiB (18× the largest), and both
`WeightFile::open` and `file::write` enforce it. The format version is unchanged; the format description says that
this is a limit in the reader. Both kit v4 files load. Commit `5da1b86`. Test:
`weights::file::tests::a_header_above_one_mib_is_refused`.

### F6: Resolution
(a) `Tokenizer::encode` reads only the first `Tokenizer::max_text_bytes()` bytes, cut at a char boundary. That is
`max(64 KiB, max_tokens × longest piece × 4)`: 96 KiB for both kit models (512 × 48 × 4). The longest piece is found by
one pass over the offsets at the first encode; load reads nothing more. The documentation states that pathological
inputs (content starting after the cut) may give ids that differ from the uncapped result. Commit `c03916c`. Test:
`text::tests::only_the_head_of_a_long_text_is_read`.
(b) The helper (`crates/garden/src/embed/pipe.rs`, `serve` and `serve_lanes`) reads request lines with unbounded
`BufRead::read_line`, so nothing on the pipe bounds the size of a request. The daemon reads helper output through
`read_line_bounded` (64 KiB), but that limit covers only the replies. On the sending side, queries are cut by
`search::bounded_query` (about 3 900 characters). Passages are sent whole (`worker.rs`, `embed_passages(&[text])`), so
their only bound is indirect: the C7 HTTP body limit `serve::MAX_BODY` of 1 MiB on how a fact arrived. With (a), the
engine's work per text is bounded whatever the line size. The helper still buffers the whole line plus its JSON parse.
The protocol is unchanged, as decided.

### F7: Resolution
- Tokenizer/model mismatch check: `bert::encoder::tests::a_tokenizer_that_does_not_fit_the_model_is_refused`
  (`vocab_size` and `max_tokens`; asserts the message). In `7fbcd46`.
- Mean-pooling divisor: `pooling::mean` was split out with the same operations in the same order. Test
  `bert::pooling::tests::mean_divides_by_the_token_count` checks the result before normalisation. Commit `95e304e`.
- `num_heads == 0`: the guard is now the per-key zero check, and `zero_sizes_are_refused` asserts
  `num_attention_heads is 0` by message.
- Fuzz target `encoder_crafted` (`fuzz/fuzz_targets/encoder_crafted.rs`, body `ulei_fuzz::crafted_model`). Twelve
  config bytes plus blob bytes produce a small BERT int8 file (width ≤ 16, ≤ 2 layers, zero sizes, bad eps, NaN/inf
  blobs, one wrong dimension, a bad id→row map), which is loaded with `Encoder::from_file` and embedded from 3 probe
  texts and from ids. Every `Ok` vector must have the model's width and be finite. Seeds are in `make_seeds.py`, and
  the target has a row in the `assurance.yml` fuzz matrix (max_len 4096). Commit `a2c955a`. A local driver ran the
  same body on 20 000 inputs: on `e63952f` it gave 20 panics (`ops.rs:131`, `avx2.rs:144`) and 27 310 non-finite `Ok`
  vectors; on the fixed code, 0. A 5-minute CI run (Assurance run 45850014194, dispatched on the branch, fuzz only):
  15 814 executions, 611 new corpus units, no finding, peak RSS 86 MB. The speed is low (52 executions/s with ASan
  and debug assertions): each input writes and re-reads a whole file.
- Not added: a `Workspace` reused across two encoders of different widths. The review names no mutant for it.

### N1: Resolution
No code change. `crates/garden/README.md` (the operator section on the embedder and the model directory) now says
that `model.ulei-infer` is replaced by writing beside it and renaming, never by writing or truncating in place.
`crates/infer/AGENTS.md` notes F1, F3, F5 and F6. Commit `09b59a0`.

### CI on head `1fcbfae`
Every check of PR #251 is green except `architecture`. Its source-ban step passes; it fails in the known `xtask adr`
numbering error ("expected 0070, found 0071") of the whole stack. `encoder.yml` golden is green on ubuntu-24.04,
ubuntu-24.04-arm and macos-15. The earlier head `09b59a0` also failed `architecture` on `std::env` in a
`weights.rs` unit test; `1fcbfae` fixed that.
