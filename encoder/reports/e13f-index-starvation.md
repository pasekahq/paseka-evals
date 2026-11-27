# E13f: indexing starvation under a steady query load (F7)

Date 2026-11-26. Worktree `ulei-f7-wt/`, branch `spike/garden-index-starvation` (base `spike/assurance`
e63952f), draft PR #248. Raw data: `e13f/gha-45847084995/` (Actions), `e13f/nibble-run1/` (1 GB machine:
driver.log, searches JSON, host.txt with lscpu/free/uname, vmstat). BitLaunch ledger: `e13f/bitlaunch/`.

## Root cause

`worker::embed` returned early while `now < last_query + QUIET` (2 s), for every helper. With a search
every second that condition never ends, so the worker never sent a passage or ran a reconciliation.
The helper's lanes (E9q) already keep queries fast during a passage, so the wait no longer had a
reason for a helper with lanes.

## Change (lead's decision, implemented as given)

| Commit | What |
|---|---|
| a363b58 | tests first (both fail): `indexing_progresses_under_a_query_every_second` (no longer ignored, scripted helper with lanes), `without_lanes_a_query_every_second_defers_a_passage_at_most_the_cap` (scripted helper without lanes, fake clock) |
| 1159e5f | `worker.rs`: no quiet wait when `helper.has_lanes()`; without lanes, `QUIET_CAP = 10` s from the tick that first held the work back (reset after the work runs, when nothing is ready, or while the helper is down); closed-versions test updated (the fake helper has lanes); `crates/garden/AGENTS.md` |
| 8549ca6, 11bb9f4, 83efe4e | e2e scenario `index_query_1s` (12 000 passages, one short search a second, daemon and helper `taskset` to one CPU, CPU model and per-CPU shares recorded) in the `e2e` matrix; `Ctx` creates the output dir (pre-existing `FileNotFoundError` at the end of `index_query`) |
| 852bc96 | ADR-0071 section 10.1 |

## Measurements (all measured unless marked)

e5-small (content digest a06d503f…), static musl daemon and helper of this branch, one short `search`
per second (plus its own latency) throughout the indexing.

| Machine | Facts | Index time | Facts/s | Short search n | p50 | p95 | p99 | max |
|---|---|---|---|---|---|---|---|---|
| GitHub ubuntu-24.04, Intel Xeon 6975P-C, 4 vCPU; daemon and helper on vCPU 3, driver on 0 to 2; pinned CPU: user 40 %, nice 53 %, system 7 %, idle 0 %, steal 0 % (run 45847084995) | 11 955 | 584 s | 20.5 | 570 | 21.9 | 57.0 | 72.4 | 104 |
| BitLaunch nibble-1024, Intel Xeon Gold 6150 @ 2.70 GHz (KVM, AVX-512F/BW/DQ/VL, no VNNI), 1 vCPU, 961 MiB, no swap, Ubuntu 24.04, kernel 6.8.0-117; driver on the same vCPU; vmstat steal 0 (451 samples × 10 s) | 11 955 | 1 259 s | 9.5 | 1 189 | 50.7 | **131.7** | 171 | 269 |

- First Actions run (6 000 passages): 5 977 facts in 254 s (23.5/s); only 250 short searches, p95 36.7 ms,
  max 47 ms. That's why the corpus was raised to 12 000.
- Before the fix: 0 facts indexed under this load (the scripted test shows it; F7).
- Reference: E12a truth run (nibble, one query every 4 s, with the quiet wait): 7.6 facts/s, p95 49.9 ms, n=26.
- Every one of the 11 955 vectors of the Actions run equals the independent helper's bytes; store integrity ok.
  The nibble run's reference check was stopped (it re-embeds 12 000 passages) to free the machine.
- **Against the 75 ms target**: the Actions run is under it (57 ms); the 1 GB machine is not (132 ms;
  max 269 ms > 150 ms). So point 1 does not meet the ADR target on the 1 GB machine.
- [inferred] p50 doubles against a query alone (about 20 ms, E9q). The likely cause is the daemon's
  own per-fact work at nice 0 (vector write, matrix sync, `reconcile_similar` scanning the resident
  matrix), now running back to back on the one CPU, rather than the helper's nice +10 indexing thread.
  This was not profiled.

## Not done

- The variant "lanes + bounded deferral (cap 2 s)" was **not measured**. Its gnu daemon was built
  here (the static musl daemon does not link on this host), but the session hit the usage limit
  before the run. The machine was then destroyed without a rerun, as the coordinator instructed.
  [inferred] Under one search a second it runs one piece of work per 2 to 3 s, so about 0.3 to 0.5 facts/s.
- The pre-existing `index_query` check "helper dirty memory while embedding" fails on GitHub runners
  on the base too (63 MB on e63952f, 67.5 MB here, limit 60 MB; 7.3 MB on the nibble). Not touched.

## Spend

One `enc-bench-e13f-nibble` (id <server-id>), created 15:39:47Z, destroyed 17:01:5xZ (DELETE 200, then
absent from `GET servers`; only `enc-bench-e12a-soak` remains, untouched). Balance 18.674 → 18.594 =
**$0.080** (hourly charges at create and at each clock hour). That is within the $0.10 cap, but alive
about 82 min, over the one-hour limit, because the session was cut off by the usage limit. The ephemeral SSH key
`enc-bench-e13f` was deleted from the account (DELETE 200, no longer listed) and locally.

## Follow-up: the worker at the indexing priority (lead's decision 2026-11-26)

No quiet wait comes back with lanes. Instead, the daemon's worker thread runs at nice +10, like
the helper's indexing lane.

| Commit | What |
|---|---|
| 6e0c78c | tests first (red at nice 0 when run on the test binary; under a run already at nice 19 they cannot see it): `the_worker_thread_runs_at_the_indexing_priority`, `a_restart_from_a_lowered_thread_starts_the_helper_at_the_daemons_priority` |
| b485c26 | `worker::spawn` calls `pipe::lower_this_thread` (a refusal is one stderr line). `embed::supervisor` runs every helper start on its own thread `garden-start`, made at the daemon's priority, because a process and threads inherit the creating thread's nice value, and the worker restarts the helper. Docs: `pipe.rs`, `crates/garden/AGENTS.md` |
| 2624447, 9f86a42 | `index_query_1s` records the CPU share and nice value of the driver and of every daemon and helper thread; `--passages-1s`, `--no-reference` |
| 62e7c6d | ADR-0071 section 10.1 extended |

### Locks (checked before the change)

- Matrix `RwLock`: `sync` reads the store before it takes the write lock; the lock is held only
  to drop and append rows. `rebuild` holds it only to swap the rows in. Not a problem.
- Supervisor slot: held only to hand out the helper; the start runs outside it.
- Helper lanes: the query lane has its own lock. The profile lock is taken by the request path
  only on `resolve` and `seedbed_done`.
- SQLite is in WAL mode, so a reading search never waits for the worker.
- **Found:** `Edge::reconcile_similar` holds one `BEGIN IMMEDIATE` unit of work for the whole
  reconciliation (lexical and per-entity vector reads included). A request that writes
  (`propose`, a `search` that queues a miss) waits for it up to `busy_timeout`, so a lowered
  worker can stretch that wait. Not shortened: splitting the unit changes its consistency, and
  the change is not small. The measured searches use `no_miss` and do not hit it.
- **Found and fixed with the change:** a helper restart from the lowered worker would have
  started the helper process (query lane included) and the daemon's pipe threads at nice +10.
  Hence `garden-start`. Measured on the machine during B: `garden-start` 0, `garden-worker` 10,
  helper main 0, helper `garden-embed-in` 10.

### Measurements (nibble-1024 `enc-bench-e13f-nibble2`; measured unless marked)

Hardware: Intel Xeon Gold 6150 @ 2.70 GHz (KVM, AVX-512 without VNNI), 1 vCPU, 961 MiB, no swap,
Ubuntu 24.04, kernel 6.8.0-117. Steal 0 in vmstat (10 s samples) during every run; `/proc/stat`
steal 29 jiffies during A. A uses the binaries of run 45847084995 (sha256 5832…, c06f…), B those of
run 45866497944 (b485c26; daemon c1b3…, helper identical). The scenario is `index_query_1s`
with 9 000 passages (8 967 accepted) and `--no-reference`. Raw data: `e13f/nibble2/{A,B,A2,B2}`
(driver.log, results JSON, searches, vmstat, host.txt, sched.txt), `e13f/schedsum.py`.

| Run | Worker nice | Index time | Facts/s | n | p50 | p95 | p99 | max | driver CPU share |
|---|---|---|---|---|---|---|---|---|---|
| A | 0 | 866 s | 10.3 | 825 | 43.2 | 106.7 | 129.4 | 211 | 1.3 % |
| A' | 0 | 856 s | 10.5 | 815 | 43.5 | 102.5 | 134.1 | 170 | 1.2 % |
| B | 10 | 956 s | 9.4 | 917 | 35.2 | 94.7 | 114.2 | 187 | 1.3 % |
| B' (4 500 passages) | 10 | 384 s | 11.7 | 371 | 32.1 | 61.6 | 74.0 | 83 | 0.7 % |

- CPU share of the vCPU during A / B: helper indexing lane 56 / 51 %, worker 38 / 44 %, query lane
  1.7 / 1.7 %, daemon request thread 1.9 / 1.9 %, measuring client 1.3 / 1.3 %.
- Per search (schedstat; A' over 480 s, B' over 300 s), CPU / run-queue wait in ms: query lane
  18.2 / 5.4 and 17.9 / 4.6; daemon request thread 18.6 / 6.8 and 13.5 / 2.5; client 12.3 / 4.3
  and 7.0 / 1.9; daemon pipe reader and writer 1.0 / 7.6 and 1.2 / 5.2.
- Reading: A to A' spread is 4 ms in p95. B lowers p95 by 8 to 12 ms and p50 by 8 ms against A
  and A', and indexing loses about 10 %. On 9 000 passages B stays above 75 ms. B' is under it,
  but it is a shorter run on a smaller store, not a repeat of B.
- The search's own CPU is about 31 to 37 ms on this vCPU (forward pass 18 ms, daemon 13 to
  19 ms, growing with the store). The rest of the tail is run-queue wait behind the two lowered
  threads, which keep their CFS share. [inferred] Getting under 75 ms during a long indexing
  needs less daemon CPU per search, or nice 19 / `SCHED_IDLE` for the indexing side. ADR-0071
  section 9 rejected the latter for the lane because of starvation next to other load.
- Actions (B, b485c26, run 45866497944, one pinned vCPU of a Xeon 6975P-C): 11 955 facts in 739 s,
  p95 71.7 ms, max 114 ms, n 718, every vector byte-equal. That is noisier than the 1 GB
  machine; the earlier A run there was 57.0 ms.
- (C) The driver measured itself rather than being moved: 0.7 to 1.3 % of the vCPU, 7 to 12 ms
  of CPU per search including its progress copies of the store.

### Spend, second round

`enc-bench-e13f-nibble2` (id <server-id>), created 17:19:18Z and destroyed at 18:18:5xZ (DELETE
200, then absent; only `enc-bench-e12a-soak` remains, untouched). Balance 18.594 → 18.534 =
**$0.060**. Both rounds together: **$0.140**. Ephemeral key `enc-bench-e13f` deleted (HTTP 200,
not listed) and removed locally.
