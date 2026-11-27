# E6: the garden's embedder helper on the encoder engine (e5-small)

Date 2026-11-25. Branch `spike/encoder-e5-small`, code commit `417fe8c` (on `fda2319`).
Artifacts: `<work dir>/e6/` (kept off-repo) (binaries `bin/`, driver `drive.py`, summaries `summ.py`,
`cos.py`, runs `runs/`, garden-eval corpus `eval/`, tiny CI model `enc-ci/`).

## Host and builds

- Host: the pilot host's class, KVM guest, Intel Xeon (Skylake, IBRS), 3 vCPUs, 7.9 GiB RAM,
  kernel 6.8.0-149, rustc 1.100.0.
- **All timings are under load.** Another agent ran bge-m3 work (debug tests, ~1 vCPU busy)
  the whole session: load average 1.85 to 2.6 during every timed run, steal 0.10 to 0.25 %.
  Every speed and start figure below is to be re-measured on an idle host (list at the end).
- Release profile of the workspace: fat LTO, one codegen unit, `panic = "abort"`, strip,
  `opt-level = "s"`, `ulei-infer` at opt-level 3 (ADR-0071 section 5.2). No `-C` flags, no
  `RUSTFLAGS`. The helper is a `ulei-garden` binary, so its own code is at `"s"`.
- Binaries (all `cargo build --release --locked -p ulei-garden --bin ulei-garden-embed`):

| Name | Features | Target | Bytes |
|---|---|---|---|
| ONNX helper at `fda2319` (before E6) | `onnx` | gnu | 694 312 |
| ONNX helper, E6 (the CI/deployment build) | `onnx` | gnu | 704 024 |
| native helper | `native` | gnu | 644 280 |
| both backends | `native,onnx` | gnu | 805 784 |
| **native helper, static** | `native` | **musl** | **742 136** (`static-pie linked`) |

- **musl build on this host.** There is no `x86_64-linux-musl-gcc` here (no `musl-tools`, no
  root). The garden crate depends on `rusqlite` with bundled SQLite, which `cc` compiles for
  every target even though the helper never calls it. The local musl build therefore used
  `CC_x86_64_unknown_linux_musl=gcc AR_x86_64_unknown_linux_musl=ar`: SQLite's object is
  compiled against glibc headers but **not linked** (no `sqlite` symbol or string in the
  stripped binary; the helper references none). CI installs `musl-tools` and builds it the
  normal way; the binary is expected to be the same [inferred]. No crate restructuring was
  needed: with `onnx` off nothing in the helper uses a C library or `dlopen`.
- The musl helper runs: it writes the 664 synthetic vectors byte-identical to the gnu helper
  and to the engine (below), serves the CI check below, and idles at 0 wake-ups.

## How the backend is selected

- `ulei-garden-embed --embedder auto` (new default) looks at `--model-dir`:
  `model.ulei-infer` → `native`; `onnx/model_quantized.onnx` → `onnx`; both → refused
  ("holds both ...; keep the one to run"); neither → refused. `--embedder native|onnx|fake`
  forces one. The daemon's command line (`--model-dir --ort-lib --threads`) is unchanged, so
  a deployment that keeps the ONNX model runs exactly as before (checked: `onnx_tiny` ignored
  tests 4/4 and `ci/garden_onnx.py serve` pass with the `native,onnx` binary).
- `native` exists only with the cargo feature `native`; a build without it refuses
  `model.ulei-infer` with "this build has no native feature" (test). It ignores `--ort-lib`
  and `--threads`; one text at a time on the main thread, no thread pool.
- Identity on the wire, unchanged protocol: `name` = `ulei-infer-bert-int8-<pooling>-<max
  tokens>` (`ulei-infer-bert-int8-mean-512` for e5-small), `model_sha256` and
  `tokenizer_sha256` both the SHA-256 of the weight file, which holds the tokenizer. It is
  hashed by reading the same open file descriptor the engine maps.
- Prefixes (open question 11): `meta.prefixes = {"query", "passage"}` in the weight file
  header, written by `convert --query-prefix --passage-prefix` (both required, may be empty).
  Format `ulei-infer/bert-int8/3`; `/1` and `/2` are refused with "convert the model again".
  The helper puts the prefix of the request's `kind` before the text. Pooling comes from the
  header (`--pooling`, since E3).
- New e5-small file: 127 294 736 B (`9c70de0d...c4ef`), 64 B more than the E2 file (header).
  Its 664 synthetic vectors are byte-identical to E2's; golden int8 worst pooled cosine
  against fp32 0.999562, unchanged.
- C9 is unchanged: `garden.embedder.ort_library` is still required by the daemon, so a native
  deployment must name some path (ignored). Its description and `model_dir`'s ("Directory of
  `onnx/model_quantized.onnx` and `tokenizer.json`") are now incomplete: a C9 change for the
  owner, not made here.

## (a) Helper-level tests

Repository tests (`crates/garden/tests/`), all green, debug build:

- `embed_native.rs` (feature `native`), on a tiny checkpoint converted at run time
  (`tests/tiny_bert`): auto picks the engine; ready line name, both digests = file SHA-256,
  dim; query and passage vectors equal `Encoder::embed_text(prefix + text)` bit for bit, for
  the empty text, a batch of five, and a 1 MB text (500 000 words, answered in under 2 s in a
  debug build, truncated); empty batch; unit length; a file without prefixes embeds the raw
  text. The pipe's refusals on one request stream (not JSON, bad kind, texts not a list, a
  non-string text, no texts) are the same lines as the fake backend's, and the pipe stays in
  step. Failure paths (each a refusal line at start, exit 1, no panic): missing file (auto:
  "holds neither ..."; native: the path and "No such file"), truncated half, empty, garbage,
  a header with a renamed key ("names no pooling"), format `/2` ("convert the model again"),
  an ONNX file under the engine's name (bad magic), a weight file of another family
  (`ulei-infer/conformer/3` "is not a BERT int8 weight file"), both model files. Rename into
  place while running: the running helper keeps its mapping, answers the same vectors under
  its old identity, also with the file removed; the next start has the new identity.
- `embed_pipe.rs`: without `native` the engine's file is refused with its reason.
- `worker.rs`: **the re-embedding path, verified.** A store embedded by the fake helper over
  ONNX-shaped artifacts (dim 256), then the helper started as the daemon starts it
  (`EmbedderSettings::start`, with an `--ort-lib` that does not exist) on a directory holding
  only `model.ulei-infer`: new model id, both facts stale, the worker deletes the old vectors
  and embeds both under the engine's id and dimension (4).
- `embed_convert.rs`: prefixes in the header, empty prefixes, each prefix flag required.
- `embed_backends.rs` (ignored; needs the real model in both forms and ONNX Runtime): one
  stream to `native` and to `onnx --onnx-pooling mean --onnx-*-prefix`: same answer lines,
  same counts and dimension (384); cosine 0.9966 to 0.9969 on ordinary texts, 0.9890 on a
  50 000-character passage, 0.9595 / 0.9622 on the empty text. Run with ONNX Runtime 1.28.0:
  pass.

On the real model (measured, release builds, `drive.py`, one text per request):

- **Native helper vectors equal the engine's own text-in vectors bit for bit** on the 664
  synthetic texts (`tokenize_probe --embed` on the same file): gnu and musl, `cmp` equal.
- Against PyTorch fp32 (664 texts): native min 0.999600, median 0.999779 (as E3); ONNX
  helper min 0.990000, median 0.995648.
- **Native against the ONNX helper (ONNX Runtime 1.28.0, one thread), 664 texts: cosine min
  0.989680, p5 0.993301, median 0.995364, max 0.997605.** Different quantisations (the
  published ONNX int8 export against our block-scaled int8), and different tokenizer
  pipelines: the ONNX helper's tokenizer is `collapse-spaces` (A), the engine's
  `whitespace-split` (B, open question 10). The 288 texts ending in whitespace: min 0.98968,
  median 0.99493; the other 376: min 0.99061, median 0.99570. Within the expected 0.991 to
  0.996 at the median; the minimum is 0.0013 below the expected range, on a text the pipelines
  split differently.
- The ONNX helper against the Python ONNX Runtime int8 vectors of E3 (pipeline B ids): min
  0.99392, median 0.99792 (version and pipeline differences).

## (b) garden integration

- The garden tests run with the native helper where a real helper is spawned: `worker.rs`
  (the backend switch above) and `embed_native.rs`; the rest use the fake, unchanged. All
  garden tests pass with no features, `native`, `onnx` and all features.
- `ci/garden_encoder.py` (new CI job `garden-encoder`): a tiny BERT checkpoint whose mean
  pooling is the character histogram, converted by the helper; the daemon `ulei-garden
  serve` with the static musl helper: health `dense: ready` 16 ms after spawn, the reversed-word
  query finds the fact by letters alone. Run locally with a gnu daemon (no musl-gcc here):
  pass.
- **End to end through garden's real path** (`garden-eval`, which now has `--embedder helper`:
  the helper process over the pipe, started as the daemon starts it; store, passages of at
  most 1200 characters, lexical + dense RRF, k = 3). Corpus: the 144 synthetic needles in their
  original language, 340 queries (170 questions × ru/en), `e6/build_eval.py`. Hybrid, i.e.
  not the dense-only protocol of E3:

| Helper | recall@3 | MRR | lexical alone recall@3 / MRR | embed 144 passages | passage call p50 / p95 / max |
|---|---|---|---|---|---|
| native (gnu) | 0.5316 | 0.5967 | 0.3488 / 0.4223 | 47.5 s | 318 / 463 / 554 ms |
| ONNX Runtime 1.28.0, 1 thread | 0.5248 | 0.5995 | same | 13.3 s | 90 / 125 / 162 ms |

  garden-eval's recall@3 is fractional over multi-gold questions and the report has no
  per-query rows, so no paired interval is given; the differences (+0.68 points recall,
  −0.28 MRR) are within the E3 intervals for the dense side. Timing columns under load.

## (c) Budgets of section 6 on the real helper (e5-small, release)

Method: `drive.py` spawns the helper, one request per text, the 116 E4 inputs (8 615 tokens;
32 of 4–16 tokens, 33 of 17–64, 49 of 65–192, 2 of 512) for 1 warm-up and 5 timed rounds,
`/proc/<pid>/smaps_rollup` and `status` after every request of the first round and after the
rounds, then 600 s of real idle (`time.sleep(600)` in the driver) with per-thread
`status` context switches and `schedstat` before and after, then one more query. ONNX
Runtime limited by the helper's `--threads 1` (one intra-op, one inter-op thread; the
process had 1 thread throughout). The three runs in one session, each next helper starting
when the previous one's rounds were done (its idle overlapped the next one's rounds).

Speed, sum per bucket, median of 5 rounds (ms):

| Tokens (inputs) | native gnu | native musl | ONNX helper | gnu / ORT | musl / ORT |
|---|---|---|---|---|---|
| 4–16 (32) | 880 | 1 114 | 371 | 2.37 | 3.00 |
| 17–64 (33) | 1 300 | 1 742 | 497 | 2.62 | 3.50 |
| 65–192 (49) | 12 894 | 16 665 | 3 604 | 3.58 | 4.62 |
| 512 (2) | 3 388 | 3 841 | 832 | 4.07 | 4.62 |
| all 116, per round | 18.68 s | 23.56 s | 5.31 s | 3.52 | 4.44 |

- The helper is slower than the E5c probe (12.75 s per round, 2.41× ORT) [measured then]:
  its code is a `ulei-garden` binary at `"s"` under fat LTO, which section 5.2 measured at
  1.5× slower than the library's own example [inferred cause], plus the load here.
- musl is 26 % slower than gnu on the same code [measured]; the int8 path calls no `libm`, so
  the difference is most likely the allocator and `memset`/`memmove` (activation buffers are
  allocated per operation, no pool yet) [inferred, not profiled].

Memory (MiB; `RssAnon` = anonymous = dirty here, `RssFile` = clean pages of the weight file):

| | ready | after the 116 inputs: RSS / anon / clean file | VmHWM | sampled peak anon | after 600 s idle | wake-ups in 600 s idle |
|---|---|---|---|---|---|---|
| native gnu | 4.2 | 56.4 / 3.3 / 53.0 | 61.1 | 3.3 | 56.4 / 3.3 / 53.0 | 0 voluntary, 0 involuntary, 0 ns run |
| native musl | 2.1 | 51.6 / 0.3 / 51.3 | 59.2 | 0.4 | 51.6 / 0.3 / 51.3 | 0, 0, 0 ns |
| ONNX helper | 184.5 | 243.2 / 225.3 / 17.9 | 287.5 | 224.9 | 243.2 / 225.3 / 17.9 | 0, 0, 0 ns |

- `Private_Dirty` equals `RssAnon` in every row. No memory pressure during the idle, so the
  clean pages stayed (section 6 allows it). A query after the idle took 54 ms (gnu), 34 ms
  (musl), 10.5 ms (ORT).
- VmHWM samples include the clean pages; the dirty peak is the sampled anon (sampling after
  each request misses within-request peaks; E4 measured 7.8 MiB at 512 tokens in the probe).

Start (spawn to ready line / to the first vector, an 8-token query first):

| | ready line | first vector |
|---|---|---|
| native gnu | 791 ms | 813 ms |
| native musl | 779 ms | 808 ms |
| ONNX helper | 1 513 ms | 1 525 ms |

- **Where the ready time goes** (`strace -tt`, musl, under load): the weight file is mapped
  4 ms after exec and bound (header, tensor table, tokenizer checks) by 13 ms; the SHA-256 of
  the 127 MB file then takes 0.9 s (strace overhead included); the ready line follows. Without
  the hash the helper is ready in about 10 ms [inferred from the strace split]. `sha256sum`
  of the same file: 0.43 to 0.46 s; the `sha2` crate here (no SHA-NI on Skylake) about
  0.75 s [inferred: ready minus bind]. The ONNX helper hashes 118 + 17 MB as well.

Section 6 rows, e5-small:

| Row | Target | Measured | |
|---|---|---|---|
| Weight file | ≤ 120 MB | 127 294 736 B = 127.3·10⁶ B = 121.4 MiB | **red** in either unit; open question 9, for the owner |
| Dirty RSS while embedding | ≤ 60 MB | 3.3 MiB gnu, 0.4 MiB musl (sampled) | green |
| Clean RSS while embedding | ≤ 100 MB | 53.0 MiB gnu, 51.3 MiB musl | green |
| RSS idle after 10 min | dirty ≤ 20 MB | 3.3 / 0.3 MiB, 0 wake-ups | green |
| Ready after start | ≤ 100 ms | 779–791 ms (bound in ~10–13 ms; the rest is the identity hash) | **red** |
| Passage embed time vs ONNX Runtime | ≤ 1.5× (provisional) | 3.52× gnu, 4.44× musl, 2.6–4.6× on passages (under load) | **red** |
| Helper binary (ADR-0047 section 7) | ≤ 2 MiB | 704 024 B onnx gnu, 742 136 B native musl | green |

`ci/budgets.sh`: only the helper rows can run here (the other sections need every musl
daemon, which needs musl-gcc). Its two helper sections, extracted and run on the binaries
above: `ulei-garden-embed` 704 024 B, dynamic, libraries ld-linux, libc, libgcc_s, vDSO:
green; the new `ulei-garden-embed-native` row 742 136 B, static: green. The new row is the
same size budget (`ULEI_GARDEN_EMBED_MAX_BINARY_BYTES`, 2 MiB) plus a static check; no budget
was raised. The other section 6 rows need the real model and are not CI rows.

## (d) Failure paths

All in `embed_native.rs` (above): missing, truncated, empty, garbage, a damaged header, an
older format, an ONNX file under the engine's name, another model family, both model files
present, a rename into place while running. Each is a refusal line naming the file and the
reason, exit 1, no panic. Writing the weight file in place while a helper maps it is not
supported (the mapping would see the change; the converter always writes beside and renames).

## Conflicts with the ADR and deviations

1. E6 row "`garden-onnx` replaced by an encoder job": decision 1 keeps ONNX selectable, so
   `garden-encoder` runs **beside** `garden-onnx` until E7.
2. E6 row "the helper's budget row (section 6) holds in CI": only the binary row can be a CI
   row (no model in CI); the section 6 rows are measured here.
3. Decision 2 (identity = SHA-256 of the weight file) against section 6 "ready ≤ 100 ms": the
   hash costs ~0.75 s per start. Options for the owner: accept (it is per helper start, the
   daemon waits up to `load_timeout`), a digest written by the converter and checked lazily,
   or a cache keyed by inode, size and mtime. Not changed here.
4. ADR-0047 section 1 (`--embedder onnx|fake`, default `onnx`) is amended by `auto`.
5. C9 not changed (`ort_library` still required, `model_dir` described as ONNX files).
6. Added beyond the brief: ONNX backend options `--onnx-pooling`, `--onnx-query-prefix`,
   `--onnx-passage-prefix` (to compare on e5; default unchanged, model id unchanged by default),
   and `garden-eval --embedder helper`.
7. A query waits for the passage in flight (ADR-0047 section 2): with the engine a 512-token
   passage takes about 1.7 s in the helper (under load), against the 150 ms deadline of
   ADR-0047 section 3b and the 5 s call deadline (still met). On garden-eval's passages
   (≤ 1200 characters) the longest call was 554 ms against 162 ms for ORT.

## Gates and `broad_check`

- Before the code commit: `cargo fmt --check`; `cargo clippy --workspace --all-targets
  --all-features -- -D warnings` (pedantic) and `-p ulei-garden -p ulei-infer` with `native`,
  `onnx` and no features; `cargo test -p ulei-infer --all-features`; `cargo test -p
  ulei-garden` with no features, `native`, `onnx`, all features; `cargo xtask arch`; `cargo
  xtask module-map --check`; `cargo check --target aarch64-unknown-linux-gnu -p ulei-infer
  --all-features`; `golden_int8` on the new file: all green. `cargo xtask adr`: red only for
  "expected 0070, found 0071", as known.
- `python3 -m ci.broad_check` (first run on this branch): fmt and clippy passed; in the test
  step every `ulei-core` `connectors` test failed and one hung (killed after 9 min). Cause: the
  socket paths under `TMPDIR` (set to the experiment directory, 35 characters, to keep tests out
  of `/tmp`) exceed 107 bytes ("broker socket ... is over 107 bytes"): the environment, not this
  branch (`crates/core` is untouched). A second run of the rest then hit a full disk (the debug
  test binaries of the workspace grew `target/debug` to 17 GB): linker bus errors. The debug
  directory was deleted and the workspace tests rerun without debug info
  (`CARGO_PROFILE_DEV_DEBUG=0`, `CARGO_PROFILE_TEST_DEBUG=0`, `CARGO_INCREMENTAL=0`): `cargo
  test --workspace --all-features --exclude ulei-core` plus every `ulei-core` target but
  `connectors`: 1 500 passed, 0 failed, 21 ignored. `cargo xtask check`: red only for the
  known ADR numbering. Not run here: `ulei-core`'s `connectors` tests with a short `TMPDIR`
  (they need `/tmp` or a path of at most about 30 characters). Nothing to fix from this branch.
- The full disk lasted a few minutes (about 13:2x UTC); the other agent's builds in the
  same file system may have failed in that window.

## To re-measure on an idle host

Every speed and start figure: the per-bucket table, totals and ratios (both builds), ready
and first vector times, the strace split, garden-eval embed and passage call times, the
`sha256sum` time.

## Not run / failed

- `ci/budgets.sh` as a whole (needs every musl daemon; no musl-gcc on this host).
- The musl build with a real musl C compiler (see "musl build on this host").
- The `garden-encoder` CI job with the musl daemon (run with a gnu daemon).
- NEON, AVX-512, VNNI: unchanged from E5.
- bge-m3 through the helper (its weight file is the other agent's work).
