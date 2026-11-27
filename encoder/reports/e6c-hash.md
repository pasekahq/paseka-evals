# E6c: the weight file's content digest as the helper's identity (ADR-0071 open question 12)

Clone `ulei`, branch `spike/encoder-e5-small`, on top of `00033c8`. Not pushed.

| Commit | Subject |
|---|---|
| `3f3df29` | Seal a content digest into the engine's weight file (ADR-0071 E6c) |
| `fc05cc1` | ADR-0071: record E6c, the weight file's content digest |

Raw data and scripts: `e6c/` (`startup.py`, `session.sh`, `verify_time.sh`, `cmpfmt.py`, `quiet.sh`; `raw/`, `logs/`).

## Scheme [implemented]

- Weight file **version 3** (container), BERT format **`ulei-infer/bert-int8/4`**. Preamble 64 bytes:
  magic (0..8), version (8..12), reserved 0 (12..16), JSON header length (16..24), **total file length**
  (24..32), **content digest** (32..64); JSON header from byte 64, data section at the next multiple of 64
  (alignment rules unchanged).
- **Content digest = SHA-256 of the whole file, every byte 0..len, with bytes 32..64 read as zeros.** One
  definition, trivial to recompute (`dd`+`sha256sum` after zeroing 32 bytes would do it), covers preamble, all of
  `meta` (config, pooling, prefixes, B, tokenizer object, provenance), the tensor table, padding and every blob
  incl. the tokenizer section.
- Hashing stays out of `ulei-infer` (no new dependency): it writes the slot as zeros and exposes
  `file::canonical` (the bytes to hash) and `file::seal`; `ulei-garden` (existing `sha2`) hashes the stream as
  `convert` writes it (`embed::digest::Hashing`), seals, `fsync`s, renames. `WeightFile::digest()` returns the
  sealed value unchecked (`None` if all zero).
- Older files: container version 1 or 2 → `Error::Weights` "format version N, expected 3: the file predates
  …; convert the model again"; BERT `/1`–`/3` in a v3 container → "convert the model again".
- New `ulei_infer::Error::Corrupt` ("model file corrupted: …") for every layout failure: truncated, length ≠
  preamble's length, bad magic, reserved ≠ 0, header too large / not JSON / bad table, misaligned, overlapping,
  past the end, bytes after the last tensor.

## Helper [implemented]

- Start (`NativeEmbedder::load`): opens and maps, runs the cheap checks above, requires a sealed digest; no
  read of the blobs. Failure → refusal `model file corrupted: <path>: <reason>`; old format → `<path>: weights:
  format version 2, expected 3: …; convert the model again`.
- Ready line: `model_sha256` = `tokenizer_sha256` = the sealed content digest (lowercase hex). Same shape as
  before (both slots were the file hash), so garden's `Identity::model_id` = `name/digest/digest` works
  unchanged. **The value changes once** vs the old file hash → one full re-embed on first start with a format-4
  file (as at E6).
- `ulei-garden-embed verify FILE`: start checks + full hash. Match → stdout
  `OK FILE: content sha256 <hex>, <bytes> bytes, ulei-infer/bert-int8/4`, exit 0. Mismatch → stderr
  `ulei-garden-embed verify: FILE: model file corrupted: content SHA-256 is <actual>, the preamble says
  <expected>`, exit 1; truncated / appended → `… model file corrupted: the file is N bytes, its preamble says M`;
  unsealed → `… no content digest in the preamble`; old format → the format refusal (not "corrupted"); I/O
  error → its message; usage → exit 2.
- `convert` now prints `{"bytes", "content_sha256", "sha256"}` (`sha256` = plain file hash, as `sha256sum`).
- `ci/garden_encoder.py` runs `verify` after `convert` (checked locally with the debug binary).
- Docs updated: `crates/infer/AGENTS.md`, `crates/garden/AGENTS.md`, root `AGENTS.md` (CI row), module docs,
  `pipe::Identity` doc comment. C9 wording untouched (open question 13). Nothing in garden's daemon, store,
  schema or search changed.

## Tests [run, green]

- `ulei-infer` `weights::file`: round trip records length, digest zero, `digest()` None; `seal` +
  `canonical` over chunkings 1, 7, 31, 32, 33, 64, 1 MiB and a 40-byte prefix; versions 1/2 → Weights
  "convert the model again", 4 → "version 4"; too short / too long → Corrupt "its preamble says"; reserved;
  every truncation → Corrupt; header edits (now recompute total); random corruption never panics.
  `tests/weight_file_mmap.rs` → Corrupt. `bert::encoder`: `/1`, `/2`, `/3` refused.
- `ulei-garden` `tests/embed_verify.rs` (new, all builds): convert → verify OK (digest = independent recompute,
  `convert` line, determinism); flipped byte in a weight blob, the token table, `tokenizer.pieces.bytes`,
  `tokenizer.pieces.scores`, a meta string (`passage: ` → `pasrage: `, file still opens), padding, reserved
  field, the digest itself → verify fails with both digests; unsealed; truncated (−1 byte, half, 100, 40, 0) and
  appended garbage; bad magic; old version → Format, not corrupted; missing file / directory; usage exit 2.
- `tests/embed_native.rs` (feature `native`): identity = sealed digest ≠ file hash; start refuses half / −1 /
  empty / garbage / appended / unsealed / bad tensor offset as "model file corrupted: <path>: …" with the exact
  reason and never "convert the model again"; a flipped blob byte still starts under the sealed identity (by
  design); BERT `/3` and container v2 → "convert the model again", not "corrupted".
- Gates: `cargo fmt --check`; `cargo clippy -p ulei-infer -p ulei-garden --all-targets --all-features -D
  warnings` plus `ulei-garden` with no features and `native` only, `ulei-infer` no features; `cargo test -p
  ulei-infer -p ulei-garden --all-features` (all green) plus `embed_*` under `native` only and no features;
  `cargo +1.89 check` both crates all targets all features; `cargo xtask arch`, `module-map --check` ok;
  `cargo check --target aarch64-unknown-linux-gnu -p ulei-infer --all-features --all-targets` ok;
  `cargo xtask adr` red only for the known "expected 0070, found 0071". Budgets: the helper section of
  `ci/budgets.sh` checked by hand (whole script needs every release binary): native musl 754 424 B ≤ 2 097 152,
  static; ONNX gnu 722 880 B, dynamic, `ldd` = vdso, libgcc_s, libc, ld-linux.
  Tests ran with `TMPDIR` under `e6c/tmp`.

## Reconverted models [measured]

| | e5-small | bge-m3 |
|---|---|---|
| command | `convert --checkpoint models/e5-small-fp32 --token-order models/token-order/miracl-ru-en-docs3.u32 --pooling mean --query-prefix "query: " --passage-prefix "passage: " --act-block 32 --tokenizer models/e5-small-fp32/tokenizer.json --tokenizer-pipeline whitespace-split` | `convert --checkpoint models/bge-m3-fp32 --token-order models/token-order/miracl-ru-en-docs3-bge-m3.u32 --pooling cls --query-prefix "" --passage-prefix "" --act-block 32 --tokenizer models/bge-m3-fp32/tokenizer.json --tokenizer-pipeline whitespace-split` |
| file | `models/e5-small-int8/e5-small-b32-v4.uiw` | `models/bge-m3-int8/bge-m3-b32-v4.uiw` |
| bytes | 127 294 800 (+64) | 602 605 584 (+0: absorbed by header padding) |
| content digest (identity) | `a06d503fdcb8b1e5062128bd72cf6ed198c314536b7a25c4108ff700bc25d923` | `606910506167edbea1c03fec1767d97fa909e41d6158f9eca49ca89d37349270` |
| plain file SHA-256 | `d067657400a175297b0cfa916ab28d2e04841c5194ec194e0239c8e2efe5c787` | `90f3a21d906b2a17eaea79635c9849dc18166262bc3eae4fd323c9ffc3438547` |
| convert | 7.4 s, peak RSS 619 MiB | 34.8 s, peak RSS 2.70 GiB |
| data section vs format 3 | byte-identical (127 265 424 B) | byte-identical (602 548 752 B) |
| header vs format 3 | equal except `meta.format` | equal except `meta.format` |

`e6c/cmpfmt.py` also recomputes the digest independently in Python: equal to the sealed one for both.

Bit-identity:
- `golden_int8` (opt-level 3) on e5-small v4: every non-timing line identical to `e6b/logs/quad-golden-int8-e5.log`
  (worst 0.999562). bge-m3 v4: identical to `e6b/logs/new-golden-int8-bge.log` except the panicking thread's id
  (worst 0.998485; the 0.999 assertion fails as before, open question 7).
- Helper, 664 synthetic texts (`e2/sets/synthetic.jsonl`), new gnu and musl builds on the v4 file:
  `cmp`-identical to `e6b/raw/syn-fin-{gnu,musl}.f32` (which equal E6's `syn-native-gnu.f32`).

Deleted after these checks: `e5-small-b32-e6.uiw` (`9c70de0d…c4ef`) and `bge-m3-b32-v3.uiw` (`44bd8f56…5d26`)
(`e6c/raw/deleted-format3.sha256`). fp32 sources kept. Not deleted (older formats, not asked):
`e5-small-b32{,-b64}.uiw` (v1), `e5-small-b32-e2{,-A}.uiw` (v2). Now-dangling symlinks: `e6/model-native`,
`e6b/model-bge`, `e6c/model-e5`, `e6c/model-bge`.

## Start-up [measured]

Host: Intel Xeon (Skylake, IBRS), KVM, 3 vCPU, AVX2/AVX-512, 7.8 GiB RAM (≈ 6.8 GiB available), swap 6 GiB,
kernel 6.8.0-149-generic. Before every series `quiet.sh` (busy vCPU over 10 s < 0.3): max busy 0.17 vCPU, max
steal 0.27 % across all series; load average 0.3 to 1.1. Builds: release as committed (`"s"`, `ulei-infer` at 3,
fat LTO), gnu and static musl (`CC=gcc`); "before" = E6b's final binaries (code = `00033c8`) on the format-3
files, "after" = `3f3df29` on the format-4 files. `startup.py`: spawn → ready line, then one 8-token query;
median of 9 (e5) / 5 (bge) after one warm-up (warm). Cold = `posix_fadvise(DONTNEED)` on the weight file before
each start (no sudo; verified by `mincore` = 0 KiB cached before start). This drops only the guest's page cache;
whatever the hypervisor caches is not reachable, so "cold" may be warmer than a real cold boot.

| | e5 before | e5 after | bge before | bge after |
|---|---|---|---|---|
| gnu warm, ready (median; min–max) | 837 ms (764–885) | 3.28 ms (2.77–4.59) | 3 500 ms (3 436–3 546) | 3.50 ms (3.36–4.95) |
| gnu cold, ready | 887 ms (855–989) | 12.2 ms (10.7–13.2) | 4 642 ms (4 099–4 881) | 10.5 ms (10.2–13.6) |
| musl warm, ready | 694 ms (687–717) | 3.32 ms (3.12–4.19) | 3 674 ms (3 441–3 735) | 4.39 ms (4.38–4.59) |
| musl cold, ready | 847 ms (809–888) | 11.4 ms (10.1–12.9) | 4 060 ms (3 860–4 122) | 12.4 ms (11.0–13.0) |
| gnu warm, first vector | 871 ms | 42 ms | 3 823 ms | 293 ms |
| gnu cold, first vector | 928 ms | 207 ms | 4 930 ms | 1 332 ms |
| musl cold, first vector | 881 ms | 201 ms | 4 344 ms | 1 394 ms |
| weight file in page cache after a cold start (mincore) | 124 312 KiB = all | 1 664 KiB | 588 484 KiB = all | 1 664 KiB |
| helper's own mapping Rss of the file at ready (smaps) | 1 276 KiB | 1 276 KiB | 1 212 KiB | 1 212 KiB |
| smaps_rollup at ready, gnu: Rss / Anonymous | 4 256 / 508 KiB | 4 244 / 504 KiB | 4 552 / 840 KiB | 4 552 / 836 KiB |

- **Ready ≤ 100 ms is met** for e5-small and bge-m3, warm and cold, gnu and musl.
- Before, the hash read the whole file through `read()` into the page cache (all of it cached after start);
  after, a cold start brings in 1.6 MiB of the file (preamble, header, tokenizer arrays bound at load).
- What the remaining 3–12 ms is [inferred, not profiled]: process `exec` and dynamic/static start, `mmap`,
  reading and parsing the JSON header (29 KiB e5, 57 KiB bge), binding the tensor views and the tokenizer
  arrays; cold adds disk reads of those first pages. The first vector then faults in the weights it touches
  (the bulk of "first vector, cold").

## `verify` wall time [measured]

Release, 3 runs each after a warm-up, same host conditions (max busy 0.17, steal ≤ 0.10 %):

| | e5-small warm | e5-small cold | bge-m3 warm | bge-m3 cold |
|---|---|---|---|---|
| gnu | 0.75–0.76 s | 0.80–0.87 s | 3.52–4.00 s | 3.78–3.95 s |
| musl | 0.70–0.77 s | 0.80–0.84 s | 3.30–3.40 s | 3.56–4.63 s |

About 170 MB/s SHA-256 on one vCPU (`sha2` software; the vCPU has no SHA extensions). Peak RSS 1.7 (musl) to
4.4 (gnu) MiB.

## Deviations / not done

- Two version numbers move: the container (`file::VERSION` 2 → 3, where length and digest live) and the BERT
  format string (`/3` → `/4`, as the brief asked). A v2 container is refused at the container level with
  "convert the model again".
- `convert` now `fsync`s the file before the rename (new; small cost, offline).
- Bad magic (e.g. an ONNX file under the engine's name) is reported as "model file corrupted: not a weight file
  (bad magic)".
- Full `ci/budgets.sh` and `python3 -m ci.broad_check` not run (they build/run the whole workspace); the
  helper's budget section checked by hand as above.
- The musl daemon was not built (no `musl-gcc`; unchanged code anyway).

## Owner decisions applied after the hash work

| Commit | Subject |
|---|---|
| `4053804` | Build the garden's package at opt-level 3 (ADR-0071 open question 14) |
| `7d91010` | Bound the golden test's fp32 cosine by the model's depth (ADR-0071 OQ 7) |
| `c57435b` | ADR-0071: record the owner's decisions on questions 7, 9 and 14 |

### Q14: `ulei-garden` at opt-level 3 [measured]

`[profile.release.package.ulei-garden] opt-level = 3, strip = true`; ADR-0001 §8 names it next to `ulei-infer`.

- Vectors: 664 synthetic texts, gnu and musl, `cmp`-identical to `e6b/raw/syn-fin-*.f32` (`raw/syn-o3-*`).
- Speed, one session (`speed.sh`): e5-small, the 116 E4 inputs, one thread, 1 warm-up + 5 rounds, median; format-4
  file; quiet check before every run (max busy 0.10 vCPU, max steal 0.17 %):

| Build | `"s"` (3f3df29) | opt-level 3 | / ORT |
|---|---|---|---|
| helper gnu | 18.22 s (17.74–19.32) | 11.81 s (11.76–12.12) | 2.22× |
| helper static musl | 18.20 s (17.98–18.83) | 12.69 s (11.76–13.39) | 2.38× |
| ORT 1.28.0 (Python, same ids) | 5.33 s (5.10–5.50) | | 1 |

  Per bucket (4–16 / 17–64 / 65–192 / 512 tokens), o3 gnu: 641 / 914 / 8 385 / 1 907 ms (`raw/speed-summary.txt`).
- Sizes: helper native gnu 656 392 → 735 360 B; static musl 754 424 → 832 248 B (≤ 2 097 152, static: pass);
  ONNX gnu 722 880 → 803 256 B (dynamic, `ldd` vdso/libgcc_s/libc/ld-linux: pass); daemon `ulei-garden` gnu
  2 013 368 → 2 325 304 B (+311 936).
- **Musl daemon: not measured.** Tried again; it does not link here (no `musl-gcc`/musl headers, no sudo; with
  `CC=gcc` the bundled SQLite is compiled against glibc headers: undefined `open64`, `__memcpy_chk`,
  `__memmove_chk`; log `logs/daemon-musl-build.log`). CI's budgets job will be the first real measurement against
  the 2 621 440 B row. The glibc delta (+0.31 MB) is not a substitute for that number.
- Budgets: the helper rows checked by hand as above; the full `ci/budgets.sh` was not run (it needs every
  release binary, the musl daemon included).

### Q7: per-model golden bound [run]

`golden_int8`: models of ≥ 24 layers need min ≥ 0.997 on every case and median ≥ 0.998; others ≥ 0.999 on every
case (median printed and checked too). New unit test `the_fp32_bounds_follow_the_models_depth` (runs without
model files) pins the bounds, the median and that 0.9969 fails. Runs on the format-4 files at opt-level 3:
bge-m3 **passes** (min 0.998485, median 0.998836; 5/5 tests), e5-small passes (min 0.999562, median 0.999772)
(`logs/golden-int8-*-oq7.log`).

### Q9 and the speed line [ADR only]

- §6 e5-small weight-file row: ≤ 130 MB in 10⁶ bytes, tokenizer included (file 127 294 800 B); bge-m3 left open
  (602.6 MB = 574.7 MiB against "≤ 580 MB": over in 10⁶ bytes, under in MiB).
- Speed column kept at "≤ 1.5× ORT", to be revisited after the multi-row linear kernel; number unchanged.
