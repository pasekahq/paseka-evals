# Encoder port: measurements, soak harness, judge eval

The paseka's own int8 encoder engine, `paseka-infer` (Rust; BERT / XLM-R; e5-small and bge-m3),
replaced ONNX Runtime in the garden's embedder helper `paseka-garden-embed`. Then came the
night judge for related facts. This directory holds the reports of every experiment
along the way, the 24 h soak harness for the `paseka-garden` daemon, the scripts of the memory
diagnosis, the judge eval outputs and the report from the owner's Mac.

- Design: ADR-0087 *encoder engine* in `pasekahq/paseka`. During the spike it was ADR-0071 and was
  renumbered at the rebase (`reports/e16-rebase.md`). Reports up to E16 still say ADR-0071. ADR-0090,
  the fuzz crate, and ADR-0091, the hardware profiles (spike numbers 0073 and 0070), are now parts
  of ADR-0087.
- Night judge: ADR-0096 *reconcile judge* (`reports/e17-reconcile-judge.md`). The engine's stage d
  shows a model each new fact with its 5 nearest earlier facts of the same entity. The model
  says `duplicate`, `supersedes`, `contradiction` or nothing.
- Where the results landed in `pasekahq/paseka`:
  - #248: the port, merged as one chain with #215, #216, #223, #244, #245, #251, #249 and #254
    (`reports/e16-rebase.md`);
  - #280: the reconcile judge (ADR-0096);
  - #292: tolerant judge parser (`judge-v2`) and the undo fix;
  - #295: the judge eval CI job;
  - #301: the matrix row buffer fix (`reports/e18-*.md`).
- The int8 quantisation pre-study (E0, E1, E3) keeps its scripts in `scripts/` and its aggregate
  results in `reports/quant-sim/`; see "Quantisation pre-study" below.

**No owner data is stored here.** Everything ran on the synthetic corpus (`../synth/`, the kit's
`synthetic-664`), public sets or generated inputs. The one exception is part B of `mac/results.md`.
It ran on the owner's own texts on their Mac, and the report holds aggregate numbers only.

## Hardware

Every report records the machine it measured on, with the load during the runs. Numbers from
different machines are not compared as ratios. The machines:

- **pilot host:** KVM, Intel Xeon Skylake, 3 vCPU, AVX2 and AVX-512, no VNNI, 7.8 GiB, shared
  with other jobs. Timings are informational unless the report shows a quiet check (E6-remeasure
  onwards).
- **BitLaunch `nibble-1024`:** Xeon Gold 6150, 1 vCPU, 961 MiB, no swap. This is the 1 GB
  target: E10r, E12a, E13f, the soak and E18.
- **Other rented machines:** DigitalOcean c-2, Vultr vhf-1c-1gb (no AVX-512) and Linode EPYC 7713
  (E10r).
- **GitHub runners:** Xeon 6975P-C, `ubuntu-24.04-arm` and macOS M1 (E12a, E13f).
- **The owner's Mac:** Apple M3 Pro (`mac/`).

## Reports, in the order they were written

| Date | Report | What was measured | Headline |
|---|---|---|---|
| 11-24 | `reports/e0-baseline.md` | ORT int8 vs PyTorch fp32, e5-small, 664 synthetic texts | pooled cosine min 0.9913 |
| 11-24 | `reports/e1-rust-fp32.md` | naive Rust fp32 forward pass vs golden dumps | 16/16 golden cases, every layer |
| 11-24 | `reports/e3-quant-sim.md` | simulation of int8 schemes; token-table paging | block-scale B = 32: min 0.9996; frequency row order cuts touched table 69.9 → 32.7 MiB |
| 11-24 | `reports/e3-rust-int8.md` | Rust int8 weight file, converter, forward pass | golden min 0.999390 ≥ 0.999 (B = 64; B = 32 0.999576) |
| 11-24 | `reports/e4-mmap-rss.md` | read-only mmap of the weight file | bit-identical to E3; RSS 51 MiB of which 3.5 MiB anonymous (ORT helper 295 MB); ready in 2–9 ms |
| 11-25 | `reports/e5-kernels.md` | AVX2 and NEON kernels, run-time dispatch, fuzz | AVX2 bit-identical, 3.0× portable end to end |
| 11-25 | `reports/e2-tokenizer.md` | Rust tokenizer (text → ids) | 0 mismatching ids of 45 113 (664 texts) against `transformers`; 114 µs/text |
| 11-25 | `reports/e2-tokenizer-ab.md` | tokenizer pipeline A vs B (owner chose B) | differ only on trailing whitespace; retrieval effect not distinguishable from 0 |
| 11-25 | `reports/bge-m3-e1-e4.md` | bge-m3 through the same engine, no code change | golden min 0.998485; dirty ≤ 150 MB met (21.3 MiB peak) |
| 11-25 | `reports/e6-helper.md` | the garden's helper on the engine (`native` feature) | integrated; static musl helper 742 kB; timings under load |
| 11-25 | `reports/e6-remeasure.md` | E6 on a quiet host; why musl is slower | helper start 736 ms vs ONNX 1 411 ms; musl gap = page faults of large allocations |
| 11-25 | `reports/e6b-pool.md` | activation buffer pool; bge-m3 reconverted | musl/glibc 1.33× → 1.05×; e5 helper 10.3 MiB while embedding |
| 11-25 | `reports/e6c-hash.md` | content digest sealed in the weight file (format 3/4) | ready ≤ 100 ms met for both models, warm and cold |
| 11-25 | `reports/e8g-garden-verify.md` | the garden and a corrupted weight file | exit code 3 / `corrupted` class; daemon starts lexical-only; periodic check |
| 11-25 | `reports/e7k-multirow.md` | several token rows per pass over the weights (AVX2) | e5 engine 1.79–2.04× ORT (was 2.3–2.6×); the 1.5× line not reached |
| 11-26 | `mac/results.md` | first NEON run on Apple M3 Pro; int8 vs fp32 on the owner's texts (aggregates) | NEON byte-identical to AVX2, 2.2–3.2× portable; e5 0 of 6 671 texts < 0.999, no recall loss |
| 11-26 | `reports/e10r-bitlaunch.md` | engine on rented 1 GB / 2 vCPU cloud CPUs, portable kit | byte-identical on every machine; engine runs bge-m3 in 1 GB with 26 MiB dirty, ORT OOM-killed |
| 11-26 | `reports/e12a-assurance.md` | CI on x86_64/arm64/macOS, mutants, fuzzing, sanitizers, Miri, e2e, 1 GB truth run | NEON on Linux aarch64 green; 87.3 % of viable mutants caught; no product crash in fuzzing |
| 11-26 | `reports/e9q-query-lane.md` | a query lane in the helper | 16-token query while a passage is in flight, one core: median 409 → 21 ms, p95 620 → 33 ms |
| 11-26 | `reports/e13c-reconcile-threshold.md` | `reconcile_min_cosine` 0.85 with e5-small (F8) | threshold flags 73 % of synthetic and 98 % of unrelated public pairs: not an encoder regression |
| 11-26 | `reports/e13r-review-engine.md` | independent review of `crates/infer` | core sound; 1 major (a crafted header aborts the helper on the first input), 5 minor, 1 test gap |
| 11-26 | `reports/e14-rebase-scout.md` | how to rebase the encoder stack onto `main` | conflicts mapped; ADR renumbering plan |
| 11-26 | `reports/e13r-review-garden.md` | independent review of the garden daemon and helper | 1 major (late answer handed to the next caller); fixed in #249/#254 |
| 11-26 | `reports/e13f-index-starvation.md` | indexing starved under one query a second (F7) | fixed; search p95 during long indexing 57 ms on Actions, 95–132 ms on the 1 GB machine (target 75) |
| 11-26 | `reports/e15-contradiction-hints.md` | candidates for the judge: top 5 same-entity facts by cosine | hint recall e5-small 0.886, bge-m3 0.973, lexical 0.629 |
| 11-26 | `reports/e16-rebase.md` | the stack rebased onto `main` as one chain, merged as #248 | final numbers ADR-0087/0090/0091; `ulei-garden` 3 MiB temporary budget |
| 11-27 | `reports/e17-reconcile-judge.md` | implementation of the judge (#280) | selection eval recall@5 e5 0.886 in CI; all budgets met |
| 11-27 | `reports/e12a-soak.md` | first soak, 1 GB / 1 vCPU, stopped at 19.2 h | 13 714 queries, 0 errors, p95 70 ms, every vector exact; daemon RSS +194 kB/h |
| 11-27 | `reports/e19-judge-eval.md` | judge on 419 synthetic cases, Haiku / Sonnet / Opus, before and after #292 | 0 silent damage; Haiku cheapest that passes the provisional gate |
| 11-27 | `reports/e18-daemon-rss.md` | why the daemon grows in the soak | not a leak: a dead 1.5 kB vector buffer per resident row |
| 11-27 | `reports/e18-fix-verification.md` | #301 measured under load, base vs fix ×2 | 3.07 → 1.29 kB per fact; start −4.8 MB; identical top-10 |

`reports/*.log` are the test logs the E1–E5 reports quote. `reports/*.json` are the E0 outputs.
`reports/e18-daemon-rss.patch` is the first version of the #301 fix.

## Other directories

| Path | What |
|---|---|
| `soak/` | 24 h soak harness for `paseka-garden serve` and its helper. Successor of the E12a driver: it writes latency per query, measures real helper recovery and runs the scripted judge. See `soak/README.md` |
| `memory-diagnosis/` | E18: `phases.py` (driver of the accelerated, phase-isolated run), `an_phases.py`, `smapsdiff.py`, `vm-build.sh`, `vm-run.sh`; `fix/` for the #301 verification (`fixrun.py`, `analyse.py`, `analysis.md`, per-run `stats.json`, `phases.jsonl` and `startup.json`, driver logs, `hw/`); `results/` holds the diagnosis run's phase marks and `hw/` |
| `judge-eval/` | E19 outputs of `ci/judge_eval.py --claude` (synthetic cases): `{haiku,sonnet,opus}.json` and the failed first Sonnet run (judge-v1), `v2/` after #292 with two Haiku runs, rescorings and the raw Sonnet replies that had a malformed attempt or a dropped fact |
| `mac/` | `MAC-INSTRUCTIONS.md` (the brief given to the session on the Mac), `results.md`, `neon-default-local.patch` (a local experiment, reverted), `timing/` (per-input milliseconds of the probe, no text) |
| `GOLDEN-FORMAT.md` | format of the fp32 golden dumps |
| `OPEN.md` | open items after the port and the judge |

## Quantisation pre-study (E0–E3)

### Models and checkpoints

- multilingual-e5-small, fp32 `model.safetensors` SHA-256
  `1a55775f53449dac10a2bcbc312469fac40b96d53198c407081a831f81c98477`;
  ONNX `model_quantized.onnx` SHA-256 `f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193`
  (E0 report). SHA-256 of the converted int8 files, of the token-order file and of the engine
  outputs are in `reports/e3-rust-int8.md`.
- bge-m3: fp32 checkpoint and `model_quantized.onnx` of `Xenova/bge-m3`; the reports give no
  SHA-256 for them.
- onnxruntime 1.32.0 (E0) and 1.28.0 (compared in `reports/ort_versions.json`).

### Running the scripts

Set `ENCODER_WORK_DIR` (default `.`) to a directory holding `models/<name>-fp32/`,
`models-onnx/<name>/`, `golden/` and `reports/`, and `SYNTH_DIR` (default `synth`) to the
synthetic corpus of this repository. The scripts are listed in the order of the work:
`onnx_inspect.py`, `ort_versions.py`, `ort_vs_fp32.py`, `retrieval_effect.py`, `table_paging.py`
(E0), `dump_golden.py` (golden dumps), `quant_sim.py`, `quant_analyze.py`, `quant_addendum.py`,
`act_outliers.py`, `ort_embed.py`, `freq_order.py` (E3), `e4_inputs.py`, `quant_sim_dump.py`
(comparison with the Rust engine). Reports quote the original invocations. They were produced
with absolute paths on the measuring host; those were replaced here and no number was changed.
The scripts were not re-run after the path edit.

## Rerunning the soak

Follow `soak/README.md`. In short:

1. Take the static musl `paseka-garden` and `paseka-garden-embed --features native` of the commit under
   test. Use the same commit's `ci/`, its release's `paseka-garden-e5-small.paseka-infer` and the
   `synthetic-664.jsonl` of `ci/encoder-ref/`.
2. Run the local smoke first (10 minutes, compressed schedule).
3. For the full run, rent a 1 GB / 1 vCPU machine with `soak/bitlaunch/bl.py`. The API token
   comes from `BITLAUNCH_TOKEN_CMD` or the environment, never from a file here. Then run
   `go.sh prep|bin|start IP 24h`, `status` and `pull`, and tear the machine down.
4. `soak.json` holds the verdict per check. Every run records the machine under `hw/`.

## Left out (kept on the measuring host)

The following are large or regenerable and stay off the repo:

- raw run data: `e12a/results` (145 MB), `e13c` (122 MB), `e15` (59 MB), `e10r`, `e6*`, `e7k`, `e9q`;
- E18 sample dumps (`samples.jsonl`, `queries-*.json`, smaps snapshots), build logs and source
  tarballs;
- `reports/vectors/` (56 MB) and the raw dumps of `reports/quant-sim/` (208 MB; only its aggregates are in the repo);
- the test kit `kit/`, model and weight files, golden dumps;
- the later one-off scripts under the work directory's `scripts/` (the E0–E4 ones are in `scripts/`).

`e12a/SOAK.md`, `e12a/PLAN.md` and the E12a BitLaunch scripts are superseded by `soak/` and are
not included. A report that names a scratch directory (`e6/`, `e13f/`, `e12a/results/`, …) or
`<work dir>` means the measuring host: that raw data is kept off-repo.
