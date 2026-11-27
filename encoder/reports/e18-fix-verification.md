# E18 fix verification: `fix/garden-matrix-row-buffer` (PR #301) measured under load

Date 2026-11-27. "measured" = read from the raw files in `../memory-diagnosis/fix/raw/` (per-run stats, phases and startup JSON in the repo; query and sample dumps kept off-repo); "inferred" = computed or reasoned from them.
Nothing was committed or pushed; the worktree `ulei-mem-wt` was only read (`git archive`) and is still on `fix/garden-matrix-row-buffer`.

## Verdict

The fix does what the diagnosis predicted. RSS per added fact fell from about 3.1 kB to about 1.3 kB, startup RSS on a 2991-fact store fell by
4.8 MB, search latency did not change, and all 300 queries return the same ordered top-10 ids on both builds, before and after 400 more facts.
One number is off the prediction: the fixed build grows by 1.3 kB per fact, not 1.7 kB (see "Unexpected").

## Code and binaries

- Baseline: `866e348c` (parent of the fix, main incl. PR #298). Fix: `89b1d241` (only `crates/garden/src/matrix.rs` differs, +40 -1 lines).
- Static musl release binaries, `cargo build --release --locked`, rustc 1.100.0, target `x86_64-unknown-linux-musl`:
  `ulei-garden` for each commit, and one `ulei-garden-embed --features native` (from the baseline tree) used by both builds, so the helper is identical.
- Plain builds, **no counting allocator** (the diagnosis used `2e375698`; it was not applied anywhere). So there is no live-heap number in this report.
- Built **on the VM, not on this host**: this host has no `musl-gcc` (needed for the bundled SQLite C code on the musl target) and installing it is outside
  the work directory. The VM build is the diagnosis' own procedure (`../memory-diagnosis/vm-build.sh`, `CARGO_BUILD_JOBS=1`); the host was not loaded by any build.
  Script: `../memory-diagnosis/fix/vm-build.sh`; logs `build.log`, `rebuild-fix.log` kept off-repo.
- sha256 of `ulei-garden`: base `93319c62...8240a3`, fix `532eb636...6f933`; helper `9861f7ac...6dd6148` for both.

## Hardware (measured)

BitLaunch nibble-1024 `enc-bench-e18-fix` (host 4, ams3, Ubuntu 24.04.4, kernel 6.8.0-117): Intel Xeon Gold 6150 @ 2.7 GHz, 1 vCPU (KVM), 961 MiB RAM,
swap off during the runs (`swapoff -a`, swapfile removed). Same type of machine as the diagnosis. Steal over the 81 min of runs: 34 of 485 505 ticks (0.007%).
Full `lscpu`, `free`, `meminfo`, `/proc/stat` before/after: `../memory-diagnosis/fix/raw/hw/`. `unattended-upgrade` was running right after boot and was stopped
(with the apt timers) before the runs; no other load on the VM.

## Method

Driver `../memory-diagnosis/fix/fixrun.py` reuses `../memory-diagnosis/phases.py` (Sampler every 5 s, marks with `S.counts`, the `propose`-plus-night loop of phase `p50`: 50 proposes then a night, once a minute)
and `ci/garden_e2e*.py` of the worktree. Same seed (20261127), same data (`synthetic-664`, e5-small), a fresh store per run. Order interleaved: base, fix, base, fix
(`../memory-diagnosis/fix/vm-run.sh`). Each run:
1. fill 2991 facts (9 of 3000 refused as secret), wait until indexed, 60 s settle;
2. three restarts of the daemon on that store; per restart: 20 s after `ready`, one search, 30 s later: RSS / anon (smaps) and VmHWM;
3. query set A: 300 fixed queries (`random.Random(11)` sample), `search` with k=10, one every 0.2 s; ids and latency recorded;
4. two repetitions `p50r1`, `p50r2` of the fact-adding phase, **240 s each instead of the diagnosis' 600 s** (to stay under two machine-hours): 200 and 194 facts each;
   RSS delta = mean of the 20 s before the end mark (after indexing) minus the mean of the 20 s before the start mark, divided by the *number of facts added*
   (store count, not proposes: 6 of 200 proposes in `p50r2` were refused);
5. query set B: the same 300 queries after +394 facts.

Deviation from "the same plan": the diagnosis' `short` plan is idle, p10, p50, q5 at 600 s each. This run drops idle and p10 and shortens p50, so the first
p50 is not preceded by p10's warm-up slack. Both builds got the identical plan, so the comparison holds; the absolute per-fact numbers are not directly comparable
with the 3318 B of the 600 s run.

## Results (measured)

### RSS per added fact (anon = RSS in every phase; all growth is anonymous)

| build | run | p50r1 (200 facts) | p50r2 (194 facts) |
|---|---|---|---|
| base | 1 | 2724 B | 3484 B |
| base | 2 | 2744 B | 3315 B |
| fix | 1 | 1085 B | 1520 B |
| fix | 2 | 1065 B | 1499 B |

| build | n | mean | min-max | sd |
|---|---|---|---|---|
| base `866e348c` | 4 | **3067 B/fact** | 2724-3484 | 390 |
| fix `89b1d241` | 4 | **1292 B/fact** | 1065-1520 | 251 |

Pair-wise (same repetition, same position, base minus fix): r1 1639 and 1679 B, r2 1964 and 1816 B; mean 1775 B/fact less, i.e. -58%.
Spread: the two runs of one build agree within 20 B (r1) and 170 B (r2); the difference between r1 and r2 (about 0.4-0.7 kB) is the same in both builds, so it is
a position effect (rep 2 starts from a larger matrix and a later Vec/page state), not noise between builds. The per-rep numbers rest on 200 facts (about 0.2-0.6 MB), at 4 kB page
granularity and 5 s sampling.

### Startup RSS, store of 2991 facts (3 restarts x 2 runs per build)

| build | RSS kB, after first query | anon kB | VmHWM kB | RSS before the first query |
|---|---|---|---|---|
| base | 13 607 (13 592-13 624) | 10 963 | 13 696 | 13 353 |
| fix | 8 795 (8 792-8 796) | 6 167 | 8 853 (8 832-8 960) | 8 540 |
| difference | **-4 812 kB (-35%)** | -4 796 | -4 843 | -4 813 |

Within a run the three restarts differ by at most 4 kB; between runs of one build by at most 32 kB. The diagnosis expected about 4.6 MB lower (inferred); measured 4.8 MB.
The matrix is already loaded before the first query. The processes that ran continuously after the fill had about the same RSS (base 13 516-13 604, fix 8 692-8 696).

### Search latency (300 queries, k=10, 0.2 s apart, single vCPU; no errors, no lexical-only answers)

| run | set A p50 / p95 / p99 ms | set B p50 / p95 / p99 ms |
|---|---|---|
| base-1 | 38.9 / 65.5 / 232 | 41.3 / 69.3 / 240 |
| base-2 | 39.5 / 64.7 / 245 | 40.7 / 74.6 / 227 |
| fix-1 | 40.4 / 67.9 / 238 | 40.5 / 77.7 / 232 |
| fix-2 | 41.4 / 74.2 / 260 | 41.2 / 68.1 / 239 |

p50 is 39-41 ms in base and 40-41 ms in fix; p95 65-75 vs 68-78 ms. The spread between the two runs of one build is as large as the difference between builds,
so no latency change is detectable at this size (n=300 per cell). Not measured: a change below roughly 5 ms at p50 or 10 ms at p95.

### Identical results

Ordered top-10 fact ids for 300 queries, compared to `base-1`: set A: base-2, fix-1, fix-2 all 300/300 identical. Set B (after +394 facts each, same proposes in the same order):
base-2, fix-1, fix-2 all 300/300 identical. So the fix did not change behaviour for these queries (the same, deterministic store and queries on both builds). Scores were not compared, only ids and order.

## Unexpected

- **Fixed growth is 1.3 kB per fact, not the inferred 1.7 kB.** The saving, 1.6-2.0 kB per fact, agrees with the removed 1632 B dead slot (measured +1 live allocation of 1521-1536 B per fact in the diagnosis).
  What is lower than inferred is what remains: the matrix block (1536 B) plus metadata. A likely reason (inferred, not tested): part of each new row lands in pages the allocator already
  had after earlier frees (the diagnosis saw the same reuse of warm-up slack in its p10 phase), and the 4 kB step sampling at 200 facts rounds. It is not a sign that the fix removed more than the duplicate.
- Base per-fact numbers at 240 s (2.7-3.5 kB) bracket the diagnosis' 3.32 kB at 600 s (mean 3.07).
- Build pitfall: the first fixed binary was byte-identical to the baseline. `git archive` stamps `matrix.rs` with the commit time, which is older than the
  baseline's build artifacts, so cargo did not rebuild. Fixed by `touch` (now in `vm-build.sh`) and a rebuild; the hash differs afterwards (above). A 961 MiB VM without swap also OOM-killed
  `rustc` twice during the rebuild (the LTO `ulei-garden` crate); a temporary 2 GiB swapfile was used for the build only and removed before the runs.
- The smoke run before the real runs used the baseline binary only and was discarded.

## Measured vs inferred

- Measured: all numbers in the three tables and the identity check; hardware and steal.
- Inferred: that the 1.8 kB saving is the dead `Vec` buffer (the diagnosis' allocator counts say so; this run has no allocator and no live-heap numbers);
  the reason for the 1.3 kB remainder; anything about long-run (soak) growth, which this 240 s phase does not cover (the diagnosis' 30-day projection of about -1 MB per 600 facts
  rests on 1.7 kB; with 1.3-1.8 kB measured the order of magnitude stands, but the exact figure was not re-derived).
- Not done: the helper-kill, nights-only and verification phases, a 600 s p50, the soak.

## Machine, cost, teardown

- `enc-bench-e18-fix` (id `<server-id>`, nibble-1024, host 4, ams3, image 10006 Ubuntu 24.04), created 13:22Z, destroyed 15:05Z (DELETE HTTP 200, then `gone`).
  `bl.py teardown` printed `left: []` and `bl.py list` shows no `enc-bench-*` server; the raw `GET servers` returned `[]`. About 1 h 43 min of machine time (81 min of runs).
- Ephemeral key `enc-bench-e18` deleted from the account (DELETE HTTP 200, no longer listed); the local private key is removed. (`bl.py key-delete`'s own verification
  crashed on a changed response shape of `GET ssh-keys`, `{"keys": [...]}`; the check was redone by hand.)
- Balance 18 174 -> 18 114 units = **$0.06** (three clock hours billed; budget $0.5).
- Files: `../memory-diagnosis/fix/{fixrun.py,vm-build.sh,vm-run.sh,analyse.py,analysis.md}`, raw data `../memory-diagnosis/fix/raw/` (`base-1`, `base-2`, `fix-1`, `fix-2`, `hw`, driver logs), sources `../memory-diagnosis/fix/src/` (commit ids only; the source tarballs kept off-repo).
