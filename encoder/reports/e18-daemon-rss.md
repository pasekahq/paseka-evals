# E18: why `ulei-garden` RSS grows under the soak load

Date 2026-11-27. Code: `pasekahq/ulei` `main` at `0beed354` (contains `516a6d6` and `05c50524`).
Worktree `<work dir>/ulei-mem-wt`, local branch `e18/daemon-rss` (not pushed).
"measured" = read from a run's files; "inferred" = computed or reasoned from measured numbers or the code.
The work was stopped early at the coordinator's request (usage limit). The fixed build was compiled and
unit-tested but **never run under load**; see §7.

## Verdict

**Neither a leak nor a cache nor fragmentation: memory per resident fact is twice what the soak's check assumed.**
The growth follows the number of facts in the resident dense matrix and stays proportional to it.
A row of the matrix holds its vector twice: once copied into the f32 block, and once as the emptied but still
allocated `Vec<f32>` that `Vec::append` leaves behind in the row's metadata.
- RSS per added fact: **3.32 kB** (measured, accelerated run, 500 proposes); soak 3.30 kB/vector (measured).
- Of that, the duplicate buffer is **1536 B requested per fact** (measured: +1 live allocation of size class 1521-1536 B
  per accepted fact, 584 of 584). The soak's "unexplained 105 kB/h" is this duplicate (~1.6 kB in a musl slot) plus
  the row metadata (inferred: 60 facts/h × ~1.75 kB = ~105 kB/h).
- Queries, nights without facts, helper kills and the content check: **0 growth per operation** (measured, §3).
- Not fragmentation: live heap rises by the same allocations that explain the RSS rise. All growth is in anonymous
  mappings. SQLite's page cache is capped at 256 KiB per connection with mmap off, and the wal-index stayed at 32 kB.

## 1. What the soak samples already say (no new runs)

Source: `e12a/results/soak/soak.samples.jsonl` (raw data kept off-repo) (1154 one-minute samples).
- **Linear, not flattening (measured).** Anonymous memory by segment: hours 0-6 +216 kB/h, 6-12 +178 kB/h,
  12-19.3 +204 kB/h. File-backed (clean) RSS is flat at 2.12 MB, so all growth is anonymous.
- **Stepwise at the night, about zero between nights (measured).** Mean change of anon kB per one-minute interval, by minute of the
  10-minute night cycle: minute 9 (night + embedding + matrix sync) **+63.9**, minute 0 −25.3, minutes 1-8 together
  **−5.6**. Queries (every 5 s) and proposes (every minute) are spread evenly over minutes 1-8, and those minutes show no growth.
- **Per stored vector: 3.30 kB (measured: +3776 kB anon, +1145 vectors)**; per segment 2.97-3.62 kB.
- Helper-restart intervals: mean −14 kB (n=36). Hourly content check: +19 kB mean (n=19). Both are noise (one-minute deltas spread ±80 kB).
- **What these data cannot separate:** facts, nights, queries and time grow together in the soak, so a per-night
  or per-hour leak fits the same line. RSS also cannot tell live heap from allocator retention. §3/§4 separate them.

## 2. Code reading (current `main`)

- **Cause, `crates/garden/src/matrix.rs:43-44` (`Rows::push`)**:
  `self.values.append(&mut row.vector); self.meta.push(row);`. `Vec::append` moves the elements and leaves
  `row.vector` empty, but it keeps its capacity (384 × 4 = 1536 B for e5-small). The row is then stored in `meta`, so each resident row
  keeps a dead 1536 B buffer (a 1632 B slot in musl mallocng, inferred from its size classes) until the row is removed by
  `swap_remove` or `rebuild`. Rows come from `Store::resident_vectors` (`store.rs:2234`, `decode_vector`
  `store.rs:3278`, an exact-capacity `Vec<f32>`). The same path runs at start (`Matrix::rebuild`), so the 2991-fact
  store already carried ~4.6 MB of dead buffers at start (inferred).
- Per-row cost with the bug (inferred): values 1536 + dead buffer ~1632 + `ResidentVector` in `meta` 128 B
  (×1-2 for Vec doubling) + fact-id string (1-16 B class) ≈ **3.3-3.4 kB**, which matches the measured 3.30-3.32 kB.
  Without it: ≈ 1.7 kB.
- Other candidates checked and ruled out:
  - SQLite: `MEMORY_BOUND` (`store.rs:43`) is `cache_size=-256`, `mmap_size=0`, two connections, so the cache is capped at 512 KiB in total and fills within minutes. No `prepare_cached`.
  - Misses: kept in SQLite, `MAX_UNPUBLISHED` 1000.
  - Worker `deferred` map: only for passages whose helper was killed repeatedly, and cleared.
  - Supervisor/helper restart: threads 4 and fds 10-12 stay flat in the soak.
  - No in-memory logs or histograms.

## 3. Accelerated reproduction, phases isolated (measured)

Base daemon = `main` + a throwaway counting allocator. One daemon on a 2991-fact store (fill + index), e5-small, then 10-minute phases with 30 s gaps between them.
Driver `../memory-diagnosis/phases.py`, analysis `an_phases.py`, raw data in `../memory-diagnosis/results/base/` (phase marks only; samples and smaps dumps kept off-repo).
"Endpoint" = mean of the 20 s before the phase starts vs before it ends (proposes phases: ends after indexing).

| phase | ops | Δ anon (endpoint) | per op | Δ live heap | live per op |
|---|---|---|---|---|---|
| idle | 600 s | 0 kB | 0 kB/h | 0 | – |
| queries, 1/s (q1) | 573 | +329 kB (slope fit +28) | one-time warm-up, see below | +1 kB | ~0 |
| queries, 4/s (q5) | 2406 | −20 kB | **≈ 0 B/query** | −1 kB | 0 |
| nights, no new facts | 60 | 0 | **0 B/night** | 0 | 0 |
| propose + night, 10 per night | 100 | +100 kB | 1.0 kB (partly reused warm-up slack) | +143 kB | 1464 B, 2 allocs |
| propose + night, 50 per night | 500 | **+1620 kB** | **3318 B/fact** | +706 kB | **1445 B, 2 allocs** |
| helper kill -9 + restart | 9 | −9 kB | **≈ 0 B/restart** | −2 kB | 0 |
| content check every 30 s (after restart, ~19 checks) | 559 s | 0 kB (12 712 → 12 712) | **0 B/check** | – | – |

- **Per operation vs per unit of time.** Queries at 1/s and 4/s: no per-query slope. The +329 kB in q1 is a one-time step:
  the first query load touches heap that musl then keeps, live heap stays flat, and it did not recur at 4× the rate.
  Proposes at 10 and 50 per night over the same 10 minutes: growth follows facts, not time or nights (60 empty nights: 0).
  In the 10-per-night phase RSS per fact is lower because new rows reused pages freed during the q1 warm-up.
- Machine (measured): BitLaunch nibble-1024, Intel Xeon Gold 6150 @ 2.7 GHz, 1 vCPU KVM, 961 MiB, swap off for the runs,
  Ubuntu 24.04. Steal over the whole session: 24 of 574 686 ticks (0.004%).

## 4. Live heap vs RSS (measured, counting allocator)

- Live heap rises by the same rows that RSS does. The size histogram of live allocations over the two proposes phases
  grew by exactly **+584 × (1521-1536 B)** and **+584 × (1-16 B)** for 584 accepted facts. Nothing else moved by more
  than 3. Those are the dead vector buffers and the fact-id strings. Live bytes per fact (1445-1464 B) do not include
  the matrix's own f32 block, because the block is one `Vec` whose reserved capacity was counted when it was allocated.
  Its pages turn into RSS as rows are written, which is the other ~1.5 kB/fact of RSS.
- After the fill (2991 facts) live heap was 11.2 MB in ~6100 allocations: about 2 per fact plus a few hundred.
- smaps (end of p10 → end of p50): anonymous mappings of 128 kB or more +1476 kB, smaller anonymous mappings +144 kB.
  `[heap]`, stack, the binary and the SQLite wal-index (32 kB) did not change. Threads stayed flat.
- Fragmentation: no sign of it beyond the one-time ~0.3 MB query warm-up. Live bytes are flat wherever RSS is flat.

## 5. Fix (patch exists, build tested, load not re-measured)

`e18-daemon-rss.patch`, the local commit `39bf2645` on branch `e18/daemon-rss`
(the next commit `2e375698` is the throwaway allocator, not for merge):

```rust
self.values.extend_from_slice(&std::mem::take(&mut row.vector));
self.meta.push(row);
```

The patch also adds the unit test `matrix::tests::a_pushed_row_keeps_no_buffer_of_its_vector`. It passes with the fix and fails
on `main` (both measured on the VM). The musl release build compiles. Expected effect (inferred, **not measured**):
- RSS per fact drops from 3.3 kB to ~1.7 kB.
- About 4.6-4.9 MB less at start for a 3000-fact store, because `rebuild` uses the same path.
- In the soak, the residual above the matrix would drop from ~105 kB/h to ~10 kB/h of row metadata.

Further options, not done:
- Keep the metadata without a `vector` field (saves 24 B/row).
- Stream `resident_vectors` in `rebuild` instead of collecting all rows first. This lowers VmHWM at start, which is relevant to the
  3 MiB daemon budget exception, OQ19.
- Fix the soak check's matrix term: it should count the real per-row cost, not only dim × 4.

## 6. 30-day projection (inferred)

Assumptions: personal use with about 20 new embedded facts a day from the night gardener (600 in 30 days), a few
hundred queries a day, about one helper restart a day, a content check every hour, a store of ~3000 facts.
- Growth depends only on facts: queries, nights, restarts and checks add ~0 (measured per operation).
- **Unfixed: +600 × 3.3 kB ≈ +2.0 MB in 30 days**, on top of ~10 MB for the existing 3000 facts.
- **Fixed: ≈ +1.0 MB**, and ~5 MB lower to begin with.
- It is bounded by the size of the store, not by uptime. A daemon that runs a month at a constant fact count does not grow.
  The soak rate of 1 fact a minute (1440/day) is ~70× this assumption. At that rate the 30-day growth would be ~140 MB
  unfixed or ~73 MB fixed, which is the matrix doing its job, not a leak.

## 7. Not verified / open

- **The fixed daemon was never run under load** (stopped before the planned "fix" phases). The 3.3 → ~1.7 kB/fact
  and the ~5 MB lower start are inferred from code and allocator counts. The next run is `phases.py --plan short` on `bin-fix`.
- Verification phase: ~19 checks are inferred from the 30 s interval. Passes print nothing to stderr, and the check
  count in the store was not read.
- Helper kills: only 9 in 10 minutes because the supervisor's restart backoff doubles (1, 2, 4 … 60 s). The soak's 38 kills also
  showed no growth.
- The reconcile judge / migration 17 code paths (`05c50524`) were not exercised: the driver does not run the judge.
- The q1 warm-up of +0.3 MB was seen once. Whether a different query mix touches more heap is not measured.

## Machine, cost, teardown

- `enc-bench-e18-mem` (id `<server-id>`, nibble-1024, host 4, ams3, Ubuntu 24.04), created 08:54Z,
  destroyed 10:40Z (HTTP 200). `bl.py list` afterwards shows no `enc-bench-*` server (`left: []`).
- Ephemeral SSH key `enc-bench-e18` deleted from the account (HTTP 200, no longer listed). Local private key removed.
- Balance 18 234 → 18 174 API units = **$0.06** (3 billed clock hours at $0.020/h).
- Files: tooling and raw data in `../memory-diagnosis/` (`results/base/`, `results/hw/`; `results/build.log` and the sample dumps kept off-repo).
