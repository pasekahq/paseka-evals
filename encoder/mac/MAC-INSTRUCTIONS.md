# Encoder engine on a Mac: first NEON run and a real-data check

You are helping the owner of Paseka test a Rust encoder engine (ADR-0071 in the
`pasekahq/ulei` repository) on this Mac. Two goals:

1. **NEON.** The engine has an aarch64 NEON kernel that has only ever been
   compiled, never executed. Run it on real hardware and find out whether it is
   correct (bit-identical to the portable kernel and to the Linux AVX2
   reference) and how fast it is.
2. **Real data.** Compare the engine's int8 embeddings with the fp32 reference
   on the owner's own texts, which exist only on this Mac.

## Rules (binding)

- The owner's texts (notes, messages, voice transcripts) never leave this Mac:
  no upload, no paste into any service, no commit. Report **aggregate numbers
  only** — no text snippets, file names or titles in the report.
- Do not push anything to GitHub and do not open PRs or issues. If you must
  patch code to make it build on macOS, keep the patch local and save it as a
  `.patch` file next to the report; describe it.
- If you ever commit locally: `git commit -s`, no AI attribution (no
  `Co-Authored-By` trailers, no "generated with" footers).
- Record the hardware with every measurement: `sysctl -n machdep.cpu.brand_string`,
  `sysctl hw.memsize hw.perflevel0.physicalcpu hw.perflevel1.physicalcpu`,
  `sw_vers`, `rustc -Vv`, power source (battery or mains), and what else was
  running. Take timings on mains power with the machine otherwise idle.
- If this Mac is Intel, not Apple Silicon: say so, skip part A's NEON steps,
  run the same steps with kernel `avx2` instead, and still do part B.
- Label every number as measured or inferred. Report failures plainly; a NEON
  mismatch is a valuable result, not something to work around.

## Setup

1. Code: `gh repo clone pasekahq/ulei && cd ulei && git checkout spike/encoder-e5-small`
   (expected commit `4286ee0` or later). Read `docs/architecture/adr/0071-encoder-engine.md`
   (sections 3, 5, 5.3, 6) and `crates/infer/AGENTS.md` first. The engine is the
   crate `crates/infer` (`ulei-infer`); the kernels are in `crates/infer/src/kernels/`
   (`portable`, `avx2`, `neon`, `fuzz`). Rust toolchain: MSRV is 1.89.
2. Test kit: the owner copies it from the build server, about 750 MB:
   `rsync -av <server>:paseka-exp/encoder/kit/ ~/encoder-kit/`
   Read `~/encoder-kit/README.md`: it lists every file, the exact commands used
   on the Linux host and the numbers measured there. Check `SHA256SUMS`.
   Layout: `models/e5-small-b32-v4.uiw`, `models/bge-m3-b32-v4.uiw` (int8 weight
   files), `inputs/*-probe.json` (token ids), `ref/e5-116.f32`, `ref/bge-76.f32`
   (reference vectors from the Linux AVX2 build), `golden/` (golden test data),
   `texts/` (synthetic texts).

## Part A — NEON

Work only in `crates/infer` (build with `-p ulei-infer`; the rest of the
workspace is Linux-oriented and may not build on macOS — do not spend time on
it beyond noting what fails).

1. `cargo test -p ulei-infer --release`. Note which kernels the tests actually
   exercised on this CPU. Find how the kernel is selected at run time
   (`kernels::Kernel`, detection in `kernels/mod.rs`, and `neon.rs`: it uses
   `SDOT` when the `dotprod` feature is present). If the tests do not run NEON
   by default, find the switch and run them with NEON.
2. Fuzz: run the kernel fuzz tests (`kernels::fuzz`, including the long one —
   see `AGENTS.md` for how it is enabled) so that NEON is compared with
   `portable` bit for bit. Report the number of cases and any mismatch with the
   smallest reproducing input.
3. Golden tests: `cargo test -p ulei-infer --release --test golden_int8` with
   the environment variables given in the kit's README, for e5-small and
   bge-m3. Expected worst cosines: 0.999562 (e5-small), 0.998485 (bge-m3) —
   they should match to the last digit if NEON is bit-identical.
4. Probe vectors, the decisive check:
   `cargo run -p ulei-infer --release --example speed_probe -- ~/encoder-kit/models/e5-small-b32-v4.uiw ~/encoder-kit/inputs/e5-probe.json neon 5 /tmp/e5-neon.f32`
   then the same with `portable`. Compare both outputs with
   `~/encoder-kit/ref/e5-116.f32` using `cmp`. Repeat for bge-m3 (1–2 rounds;
   it is about 8 times heavier). Byte-identical is the pass criterion. If the
   vectors differ, report the maximum absolute difference and the minimum
   cosine per vector, and try to localise the first diverging operation
   (`examples/op_probe.rs` times and can help isolate single operations).
5. Speed: from the same runs, seconds per round for `neon` and `portable`, by
   input length (≤16, 17–64, 65–192, 512 tokens; the probe prints tokens and
   milliseconds per input). For a rough reference on the same machine, time
   the fp32 model in PyTorch or ONNX Runtime on the same inputs, single
   thread, if that is quick to set up (`intfloat/multilingual-e5-small` and
   `BAAI/bge-m3` are public); say exactly what you compared with. The Linux
   numbers in the kit's README are from a 3-vCPU Skylake VM — a different
   machine, so do not compute ratios across machines.
6. Memory: peak RSS of the probe for each model (`/usr/bin/time -l`).

## Part B — real data (local only)

Goal: on the owner's real texts, does the int8 engine rank documents the same
way as the fp32 reference?

1. Ask the owner which local folder(s) to use (for example an Obsidian vault or
   an export of notes). Use only what they point to. Split into passages the
   simple way (paragraphs, capped at about 400 tokens); aim for 2 000–20 000
   passages. Keep all intermediate files in one local directory that the owner
   can delete afterwards, and tell them where it is.
2. Reference: `intfloat/multilingual-e5-small` in PyTorch fp32
   (sentence-transformers or transformers; mean pooling, L2 normalisation,
   prefixes `query: ` and `passage: ` — the weight file's header records the
   same prefixes). Engine: the int8 file `e5-small-b32-v4.uiw` through
   `ulei_infer::bert::Encoder::embed_text` (write a small throwaway example
   binary in `crates/infer/examples/`; do not commit it). Check on the kit's
   synthetic texts first that your two pipelines agree with the cosines in the
   kit's README before touching real data — this validates the harness.
3. Queries: there are no labelled queries, so build two proxy sets from the
   corpus itself, at least 200 each: (a) a passage's title or first sentence
   as the query for that passage; (b) a random sentence from the middle of a
   passage. The "relevant" document is the source passage (excluded text is
   fine to leave in the passage; this is a relative comparison).
4. Report, for int8 vs fp32: cosine between the two embeddings of the same
   text (min, 1st percentile, median); recall@1/@3/@10 and MRR of each engine
   on both query sets with a bootstrap 95 % interval of the difference;
   overlap of the top-10 lists (mean Jaccard); the share of queries whose
   top-1 differs. Split the numbers by language (Russian / English / mixed)
   and by passage length bucket if the corpus allows.
5. If time permits, repeat with bge-m3 (`bge-m3-b32-v4.uiw` vs `BAAI/bge-m3`
   dense, CLS pooling — check the weight file header for pooling and prefixes).

## What to hand back

One Markdown report (aggregates only) with: hardware; part A results — tests,
fuzz, golden, the `cmp` verdicts, speed and memory tables; part B tables;
anything that did not build or run on macOS and the local patch if any; open
questions. The owner will pass the report on to the session that leads the
port.
