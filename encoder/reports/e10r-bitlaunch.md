# E10r: the encoder engine on rented cloud CPUs (BitLaunch), and a portable test kit

Date 2026-11-26. Binaries of commit `4286ee0` (E7k final, `e7k/bin/*-fin-musl`, static musl), format-4 models.
Scratch, scripts, raw data: `e10r/` (driver `bundle/run.sh`, setup `bundle/setup.sh`, sampler
`bundle/scripts/sample.py`, summary `summ.py`, raw per machine in `e10r/results/<machine>/`). Kit: `kit/`.
Nothing committed.

**Teardown: all 3 created servers destroyed (HTTP 200 each, then absent from `servers`); account has 0 servers,
`costPerHr` back to 0 (was 0 before), ephemeral SSH key deleted from the account (only the pre-existing key
remains), local private key removed. Balance 19.644 → 19.120 $ = $0.524 charged; pro-rata from the hourly
prices $0.124. The difference: BitLaunch charged each server's hourly rate at creation (balance −$0.238 at 07:39,
right after the first two creates) and again at 08:00 [inferred: billing per started clock hour]. Within the $3 cap.**

## Machines

| Machine | Host / region | Created → destroyed (UTC) | Rate | Pro-rata |
|---|---|---|---|---|
| `enc-bench-nibble-1024` | 4 BitLaunch, ams3 | 07:37:20 → 08:06:41 | $0.020/h | $0.010 |
| `enc-bench-c-2` | 0 DigitalOcean CPU-Optimized, ams3 | 07:37:30 → 08:05:58 | $0.218/h | $0.103 |
| `enc-bench-vhf-1c-1gb` | 1 Vultr High Frequency, ams | 07:39:29 → 08:06:04 | $0.024/h | $0.011 |
| `g6-dedicated-2` (Linode) | 2 | **not created**: `400 {"message":"This host is not available"}`; `user.availableHosts` has `2: false` | | |

Per rules no substitute plan was tried, so **no AMD EPYC was measured**. The first create attempts of the Linode
also hit 429 (rate limit, nothing created). Ubuntu 24.04, key-only SSH (cloud-init on DO/BitLaunch images enables
`PasswordAuthentication yes`; a drop-in `00-enc-bench-keyonly.conf` turned it off, checked with `sshd -T`); only
port 22 listening. Uploaded: the three static musl binaries, the two `.uiw` files (sha256 checked on arrival),
probe inputs, synthetic texts, reference vectors, scripts. ONNX files were downloaded on the machines from Hugging
Face (`Xenova/multilingual-e5-small`, `Xenova/bge-m3`, `onnx/model_quantized.onnx`) and checked against the sha256
of this host's files (identical, so the same models as E6b/E7k). ORT 1.28.0 + numpy 2.5.5 from pip in a venv — the
same versions as `venv-ort128` here. Unattended upgrades, apt timers and snapd stopped before measuring. Each machine's
run took 24–27 min.

| | nibble-1024 | c-2 | vhf-1c-1gb | this host (E7k) |
|---|---|---|---|---|
| CPU (lscpu) | Intel Xeon Gold 6150 @ 2.70 GHz (Skylake-SP) | Intel Xeon Platinum 8168 @ 2.70 GHz (Skylake-SP) | "Intel Core Processor (Skylake, IBRS, no TSX)" (model masked) | Intel Xeon (Skylake, IBRS) |
| vCPU | 1 | 2 (dedicated) | 1 | 3 |
| avx2 / fma | yes / yes | yes / yes | yes / yes | yes / yes |
| avx512f / bw / vl | yes / yes / yes | yes / yes / yes | **no / no / no** | yes |
| avx512_vnni / avx_vnni | no / no | no / no | no / no | no |
| RAM (`free -m` total) | 961 MiB, **no swap** | 3915 MiB, no swap | 955 MiB, **3 GiB swap file** (image default) | 7.8 GiB |
| used at start / available | 288 / ~657 MiB | 423 / ~3475 MiB | 297 / ~643 MiB | |
| virtualisation | KVM | KVM | KVM with Hyper-V enlightenments (`systemd-detect-virt`: microsoft) | KVM |
| kernel | 6.8.0-117 | 6.8.0-149 | 6.8.0-149 | 6.8.0-149 |
| steal during series | ≤ 0.03 % | ≤ 0.07 % | ≤ 0.16 % | ≤ 0.2 % |

No machine had VNNI, so (f) reduces to: the two Skylake-SP Xeons expose AVX-512BW (where a future AVX-512BW kernel
could be measured), Vultr HF exposes AVX2 only. No AMD host.

## Bit identity (measured)

On all three machines every comparison is **byte-identical** (`cmp`), 7 of 7 per machine:
`speed_probe` avx2 and portable e5 (116) vs `kit/ref/e5-116.f32`; helper on the same 116 texts vs the same
reference; helper on the 664 synthetic texts vs `kit/texts/synthetic-664.f32`; `speed_probe` avx2 and portable
bge-m3 (76) and `mem_probe` bge-m3 vs `kit/ref/bge-76.f32`. Including the Vultr CPU without AVX-512 and the
two Skylake-SP parts. `ulei-garden-embed verify` gives the same content digests everywhere
(e5 `a06d5035…`, bge `60691050…`). The golden cosines follow from byte identity (not re-run there).

## Speed, one thread (measured; medians)

e5-small, 116 inputs, seconds per round: speed_probe and helper 1 warm-up + 3 timed rounds, ORT 1 warm-up pass +
3 rounds. bge-m3, 76 inputs: engine 2 rounds in one process after `drop_caches` (round 1 cold, round 2 warm), portable
1 round, ORT 1 warm-up pass + 1 round.

| | nibble-1024 | c-2 | vhf-1c-1gb | this host, E7k session |
|---|---|---|---|---|
| e5 engine avx2 | 9.42 | 7.68 | 7.18 (rounds 6.19, 6.27, 7.37, 7.18) | 8.54 |
| e5 engine portable | 75.66 | 66.15 | 60.02 | not timed |
| e5 helper (musl) | 9.56 | 7.98 | 6.31 | 9.25 |
| e5 ORT 1.28.0 | 4.88 | 3.58 | 4.51 | 4.77 |
| **e5 engine / ORT** | **1.93** | **2.15** | **1.59** (1.39 on its best rounds) | 1.79 |
| **e5 helper / ORT** | **1.96** | **2.23** | **1.40** | 1.94 |
| e5 portable / ORT | 15.5 | 18.5 | 13.3 | |
| bge engine avx2, round 1 (cold) / round 2 | 71.09 / 69.39 | 61.76 / 60.52 | 57.41 / 48.32 | 70.19 |
| bge engine portable (1 round) | 701.3 | 609.8 | 570.3 | |
| bge ORT 1.28.0 | **OOM-killed** | 24.86 | 30.66 (swapping, see below) | 32.12 |
| **bge engine (round 2) / ORT** | — | **2.43** | **1.58** | 2.19 |

Ratios compare within one machine and session only. The host column is the E7k session of 2026-11-25, not re-run
today (the host is shared with another agent's builds).

By length (ms, sum over the bucket, median of timed rounds; e5 tokens ≤16 / 17–64 / 65–192 / 512):

| e5 | nibble-1024 | c-2 | vhf-1c-1gb | host E7k (engine gnu) |
|---|---|---|---|---|
| engine avx2 | 508 / 743 / 6726 / 1423 | 401 / 593 / 5498 / 1199 | 366 / 514 / 5333 / 946 | 482 / 702 / 6850 / 1460 |
| helper | 534 / 756 / 6776 / 1469 | 424 / 620 / 5706 / 1232 | 346 / 497 / 4471 / 981 | |
| ORT | 316 / 442 / 3418 / 717 | 216 / 307 / 2540 / 515 | 264 / 364 / 3212 / 688 | 306 / 419 / 3330 / 708 |
| engine / ORT | 1.61 / 1.68 / 1.97 / 1.98 | 1.86 / 1.93 / 2.16 / 2.33 | 1.39 / 1.41 / 1.66 / 1.38 | 1.58 / 1.68 / 2.06 / 2.06 |

bge-m3 (≤16 / 17–64 / 65–511 / 512; engine: median of the 2 rounds): c-2 engine 3938 / 2670 / 42290 / 12246, ORT
1612 / 1187 / 17428 / 4636; vhf engine 3166 / 2330 / 36444 / 10925, ORT 1996 / 1427 / 21606 / 5633; nibble engine
4450 / 3252 / 48938 / 13600.

Notes:
- The portable kernel is 8 to 10× slower than AVX2 (e5 7.8–8.6×, bge 9.9–12.6×). It is the bit-exact
  reference, not a usable fallback for indexing on x86.
- Vultr HF is the fastest engine host and the closest to ORT (1.4–1.6× e5, 1.58× bge); its engine rounds drift
  (6.2 → 7.4 s with 0 steal; the helper's rounds, run after them, are steady at 6.3 s) [cause not measured:
  frequency or neighbour cache pressure]. c-2 (dedicated, Platinum 8168) is where ORT is relatively strongest
  (2.15–2.43×): ORT gains more from that CPU than the engine.
- Cold first bge round: +1.7 s (nibble), +1.2 s (c-2), +9.1 s (Vultr) against the warm round; 567 major faults in
  each run (the ~340 MiB of the file that the 76 inputs touch).

## Small memory: bge-m3, engine vs ORT (measured)

| | nibble-1024 (961 MiB, no swap) | vhf-1c-1gb (955 MiB, 3 GiB swap) | c-2 (3.9 GiB) |
|---|---|---|---|
| engine `speed_probe` avx2: runs? | yes, both rounds, vectors identical | yes, identical | yes, identical |
| engine peak RSS / of it anonymous (dirty) | 354 MiB / 25.5 MiB | 354 / 25.5 | 354 / 25.5 |
| engine major faults (cold run) | 567 | 567 | 567 |
| MemAvailable minimum during engine run | 665 MiB | 638 MiB | 3534 MiB |
| `mem_probe` bge: anonymous = dirty after 76 inputs / after release | 26 168 / 976 KiB; weight mapping 336 MiB clean | 26 172 / 980 KiB | 26 172 / 980 KiB |
| **ORT bge-m3** | **OOM-killed after 3 s** in session creation: `Out of memory: Killed process (python) anon-rss:776560kB`; global OOM, nothing else killed, machine stayed usable | **ran**, peak anonymous 709 MiB + 23 MiB in swap, MemAvailable down to 25 MiB, 38 278 pages swapped out (≈150 MiB of other processes), 6 392 major faults; round 30.66 s | ran, peak anonymous 729 MiB, maxrss 846 MiB |
| ORT e5 (for scale) | maxrss 256 MiB, anonymous 213 MiB | 256 / 216 MiB | 257 / 213 MiB |
| engine e5 helper | dirty 9.7 MiB after the 116 texts, RSS ≈ 56 MiB | same | same |

So on the 1 GB target: **the engine runs bge-m3 with 26 MiB of dirty memory and 665 MiB still available; ORT
needs ≈ 730–780 MiB of anonymous memory for the same model and is OOM-killed without swap**. With swap (Vultr's image
ships a 3 GiB swap file) ORT completes, by pushing ≈150 MiB of everything else to swap and leaving 25 MiB available.
This is the product claim, measured: "the engine fits where ORT does not".

Side effect seen on nibble: even "warm", the page cache could not keep the whole of a weight file under the
machine's other use — `verify` of bge-m3 (reads the whole 602 MB file) re-read 268 MiB from disk on every warm
run, and the warm start-up found only 95 MiB of e5 / 298 MiB of bge in the cache. Engine inference itself only
needs the touched pages (≈340 MiB for bge), which stayed resident.

## Start-up and `verify` (measured)

`e6c/startup.py` (ready line; first vector of an 8-token query); cold = `posix_fadvise(DONTNEED)` before each run
(as E6c); e5 5 runs, bge 3 runs, medians.

| | nibble-1024 | c-2 | vhf-1c-1gb | this host (E6c) |
|---|---|---|---|---|
| e5 ready warm / cold | 2.9 / 7.4 ms | 2.5 / 8.7 ms | 2.0 / 5.2 ms | 3.3 / 11–12 ms |
| e5 first vector warm / cold | 28 / 115 ms | 25 / 161 ms | 20 / 83 ms | |
| bge ready warm / cold | 4.5 / 7.8 ms | 3.6 / 10.7 ms | 2.6 / 6.7 ms | 3.5–4.4 / 10–12 ms |
| bge first vector warm / cold | 230 / 710 ms | 178 / 1044 ms | 140 / 651 ms | |
| `verify` e5, CPU s (warm / cold) | 0.73 / 0.79 | 0.64 / 0.69 | 0.64 / 0.67 | |
| `verify` bge, CPU s (warm / cold) | 3.64 / 3.88 | 3.03 / 3.27 | 2.75 / 2.88 | |

`verify` wall time: the sampler's 0.5 s poll quantised it (1.0 s e5, 3.0–4.5 s bge on every machine), so the CPU time
(user + sys from `wait4`) is given; wall is CPU time plus at most 0.5 s. Cold `verify` read the whole file
(`inblock` = 1 176 968 sectors for bge) on every machine.

## Idle (measured)

Helper after the 664 synthetic texts (one round: 47.7 s nibble, 39.2 s c-2, 32.5 s Vultr), then 120 s idle:
**0 voluntary and 0 involuntary context switches** on every machine; dirty (Private_Dirty) 4.0 MiB before and after
idle (unchanged), RSS 66–67 MiB; the query after the idle took 16 / 12 / 15 ms.

## Surprises

- Linode is not enabled on the account (`availableHosts["2"] = false`), although the catalog lists its plans.
- Billing: $0.524 charged for $0.124 of pro-rata use (charged per started hour, apparently also at the clock-hour
  boundary) [inferred from three balance readings; within the cap, but runs of a few minutes cost a full hour per
  server].
- Vultr HF (cheapest after nibble, $0.024/h) is the fastest engine host and has the best engine/ORT ratio, with AVX2
  only. The dedicated DO c-2 at 9× the price is slower than Vultr for the engine.
- Cloud images: DO/BitLaunch cloud-init turns password SSH on; Vultr ships a 3 GiB swap file, which is what lets ORT
  survive on 1 GB there.
- ORT on the 1 GB machine without swap died in session creation, before a single inference.

## Skipped / not verified

- `g6-dedicated-2` (Linode, AMD EPYC expected): host not available on the account in the first run; measured
  later the same day once Linode was enabled — see the addendum (AMD EPYC 7713).
- No AVX-512 VNNI on any machine; no AVX-512 kernel exists to measure (flags recorded only).
- `golden_int8` was not run on the machines (needs cargo); cosines are implied by byte-identical vectors.
- glibc variants were not run remotely (static musl only).
- Helper speed on bge-m3 and ORT idle were not measured; bge portable is 1 round; ORT bge 1 timed round.
- This host's numbers in the tables are from the E7k/E6c sessions, not re-measured today (the host is shared).
  Today on this host only the reference vectors were re-made (under `nice`, with load from the other agent): e5 and
  bge both byte-identical to `kit/ref/` (e5 one round 10.3 s user, bge 74.4 s user — not timings).
- `verify` wall time only to 0.5 s (see above).

## Addendum: Linode `g6-dedicated-2` (AMD EPYC 7713), run after Linode was enabled

**Teardown: `enc-bench-g6-dedicated-2` (id `<server-id>`) destroyed (HTTP 200, then absent); `servers` has 0
entries, no `enc-bench-` server; `costPerHr` 0; the run's own ephemeral key `enc-bench-e10r-g6` deleted from the
account (only the pre-existing key remains), private key removed locally. Balance 19.120 → 18.794 $ = $0.326
= exactly two hourly charges (at creation 08:39 and at the 09:00 boundary, as predicted); pro-rata
08:39:28 → 09:03:17 = 0.397 h × $0.163 = $0.065. Cap for this run $1.00.** Waiting for 09:00 would have meant
21 min (> the 15 min allowed), so it started at once. Whole E10r: $0.850 charged, $0.189 pro-rata.

Machine: Linode Dedicated 4 GB, nl-ams, Ubuntu 24.04, kernel 6.8.0-149, KVM. **AMD EPYC 7713 64-Core (Zen 3,
Milan)**, 2 vCPU (no SMT siblings), lscpu: L1d 128 KiB, L2 1 MiB, L3 32 MiB, each "2 instances" (guest view), 2.0 GHz nominal in
cpuinfo; 3915 MiB RAM, 496 MiB swap partition (image default). Flags: avx2, fma yes; **no AVX-512, no VNNI**
(Zen 3 has neither); sha_ni and vaes yes. Password SSH was already off in this image; only port 22 listening.
Steal 0.00 %. Run took 21 min (08:42:29 → 09:03:06). Same bundle (sha256 checked), same driver, ORT 1.28.0 / numpy
2.5.5, ONNX sha256 OK.

**Bit identity (measured): 7 of 7 byte-identical** (e5 avx2, portable, helper 116, helper 664; bge avx2, portable,
`mem_probe`). So the engine's vectors are the same on AMD Zen 3 as on the Intel parts.

Speed (measured, same protocol as above):

| | g6-dedicated-2 (EPYC 7713) | nibble | c-2 | Vultr HF | host E7k |
|---|---|---|---|---|---|
| e5 engine avx2 | **5.83** | 9.42 | 7.68 | 7.18 | 8.54 |
| e5 engine portable | 59.86 | 75.66 | 66.15 | 60.02 | – |
| e5 helper | **5.85** | 9.56 | 7.98 | 6.31 | 9.25 |
| e5 ORT 1.28.0 | 3.66 | 4.88 | 3.58 | 4.51 | 4.77 |
| **e5 engine / ORT (helper / ORT)** | **1.59 (1.60)** | 1.93 (1.96) | 2.15 (2.23) | 1.59 (1.40) | 1.79 (1.94) |
| bge engine avx2, cold / warm | **47.99 / 47.13** | 71.09 / 69.39 | 61.76 / 60.52 | 57.41 / 48.32 | 70.19 |
| bge engine portable | 547.0 | 701.3 | 609.8 | 570.3 | – |
| bge ORT | 25.80 | OOM-killed | 24.86 | 30.66 | 32.12 |
| **bge engine (warm) / ORT** | **1.83** | – | 2.43 | 1.58 | 2.19 |

e5 per length (≤16 / 17–64 / 65–192 / 512, ms): engine 317 / 460 / 4146 / 891; helper 327 / 473 / 4163 / 893; ORT
198 / 294 / 2630 / 547; ratio **1.60 / 1.56 / 1.58 / 1.63** — flat across lengths, unlike the Intel machines, where
short inputs are relatively better and long ones worse (c-2 1.86 → 2.33). bge per length: engine 3442 / 2248 / 32549 /
9325 (median of both rounds), ORT 1447 / 1146 / 18298 / 4913.

Memory (measured): engine bge peak RSS 354 MiB, anonymous = dirty 25.5 MiB, 26 172 → 980 KiB after release (identical
to the others); ORT bge peak anonymous 730 MiB (status RssAnon up to 783 MiB), maxrss 847 MiB, no swap used (4 GB).
ORT e5 maxrss 257 MiB.

Start-up (measured, medians): e5 ready 2.4 ms warm / 7.6 ms cold, first vector 25 / 136 ms; bge ready 3.7 / 8.3 ms,
first vector 175 / 816 ms. `verify` CPU time: e5 0.11 s warm / 0.17 s cold, bge 0.51 / 0.78 s — **6× faster than on
the Intel machines** (0.64–0.79 s e5, 2.75–3.88 s bge). [Inferred: the content digest is SHA-256 and the EPYC has
SHA-NI (`sha_ni` flag), none of the three Intel Skylake parts has it.] Idle 120 s after the 664 texts (one round
29.4 s, the fastest): 0 voluntary / 0 involuntary context switches, dirty 4.0 MiB unchanged; query after idle 12 ms.

What differs on this CPU: fastest engine of all five (e5 5.83 s, bge 47 s per round, 1.5× this host); the e5
engine/ORT ratio 1.59 equals Vultr's and is flat over lengths; the cold bge round costs nothing extra (+0.9 s, vs
+9 s on Vultr); `verify` is 6× faster. Still AVX2 only: no AVX-512 or VNNI kernel could be exercised here either.

## Kit

`kit/` (903 MB, models and golden dirs hard-linked): `models/` (2 `.uiw`), `inputs/e5-probe.json`
(= `e4/inputs.json`), `inputs/bge-probe.json` (= `bge/inputs-ids-60.json`), `ref/e5-116.f32`, `ref/bge-76.f32`
(E7k final musl AVX2 vectors, verified today against a fresh `speed_probe-fin-musl … avx2 1 out` run, both
models, byte for byte), `golden/e5/` (= `golden/e5-small`), `golden/bge/` (= `golden/bge-m3`),
`texts/synthetic-664.jsonl`, `texts/synthetic-664.f32` (E7k helper vectors, musl = gnu),
`texts/synthetic-664.drive.py` (the helper driver), `README.md`, `SHA256SUMS` (650 files). Checked: synthetic texts
and public models only, no absolute paths or secrets in README or scripts.
