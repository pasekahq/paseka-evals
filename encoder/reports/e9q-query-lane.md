# E9q: a query lane in the helper (ADR-0071 section 9, open question 16)

Date 2026-11-26. Scratch, scripts, raw JSON: `e9q/` (`build.sh`, `sess*.sh`, `all.sh`, `locked.sh`,
`summ.py`, driver source `e9q/exp/e9q_drive.rs` (uncommitted example linking the daemon's own
`pipe::Helper`), `raw/*.json`, `raw/summary.txt`, `raw/quiet.log`, `raw/host.txt`). Nothing pushed.

## Commits (all `-s`, author Vladislav Meshkorudnyj, no AI attribution)

Main tree `ulei/`, `spike/encoder-e5-small`:

| Commit | What |
|---|---|
| f6aa697 | ADR-0071: park the 1.5× line (owner, 2026-11-26), ordered speed backlog in §5.3, open question 16 |
| (750a79b) | other agent: E10r / E11m ADR record |
| a83b827 | Select the NEON kernel by default on aarch64 (`Kernel::best()`, docs, new test `best_is_avx2_on_x86_64_and_neon_on_aarch64`) |

Worktree `ulei-garden-wt/`: `spike/garden-model-verify` rebased twice (onto f6aa697, then a83b827):
0cd3c19, 25c7410, 8bdd522, 96fc7eb, fce1c1e (content of #223 unchanged; ADR conflict resolved keeping
both). `spike/garden-query-lane` on top:

| Commit | What |
|---|---|
| e56c41a | Give the native embedder a workspace for queries and one for passages (`QUERY_KEEP_BYTES` 2 MiB) |
| 5dd75d0 | Answer a query while a passage is in flight: two lanes in the helper (pipe protocol, helper threads, daemon writer/reader, priority, deadlines, tests, both AGENTS.md) |
| 3df33eb | ADR-0071 §9, §3/§6 rows, OQ 16 resolved, OQ 18 (call deadline) new; ADR-0047 amended |

No new dependency (only `rustix` `process` API already enabled). `crates/infer` code untouched on the
lane branch (only a doc sentence in its AGENTS.md: `Encoder` is `Sync`, a workspace per thread).
No C9 change (no new config key; C9 does not specify the pipe).

## Design (ADR-0071 section 9) A query lane in the helper (open question 16; amends ADR-0047 section 2)

**Before (facts, garden at section 8).**

- The daemon serves C7 connections one at a time on its main thread (`serve::Server::run`); the
  worker is the one other thread (ADR-0047 section 6). Both use one `embed::pipe::Helper`
  through the supervisor, whose slot lock is held only to hand out the helper's `Arc`.
- `search` and `pointers` embed one query each (`embed_query`, one text). The worker sends one
  passage per tick, one text per call, and none within `worker::QUIET` (2 s) of the last `search`
  or `pointers`, so a burst of queries does not alternate with passages.
- `Helper` held one pipe: a `Mutex` around the channel pair to one thread that owned the
  helper's stdin and stdout. A call took that pair out of the mutex for its whole exchange (the
  lock itself is not held while the call waits); a query counted itself as waiting, and a
  passage did not take the pipe while any query waited (a condition variable). The helper read
  one line, embedded it on its one thread and answered: strict request and reply.
- So a query waited for at most one passage in flight (the remainder of it, up to the whole
  passage) and then for its own forward pass, never for a second passage; a second query could
  not be waiting at the same time, since the request path is one thread. The 5 s deadline
  (`pipe::CALL_DEADLINE`) counted from the send of each call, not from the wait for the pipe.
- Measured below: a 16-token e5-small query waited 409 ms (median) behind a stream of 512-token
  passages, against 16 to 18 ms alone; ADR-0047 section 3b gives `pointers` 150 ms.

**Design (approved by the owner; details here).** Two threads in the one helper process over
the one mapped `Encoder` (`Sync`; the engine's API is unchanged): a query lane and an indexing
lane, each with its own `bert::Workspace`. The engine stays single-threaded per forward pass.
The operating system does the preemption: the indexing thread runs at a lower priority, so on a
single core (or with the other cores busy) a query gets nearly the whole CPU and the passage
resumes afterwards.

- **Protocol: lanes on the existing pipe, chosen over a second channel.** A second pipe needs a
  third inherited descriptor, which `std::process::Command` cannot pass without `pre_exec`
  (`unsafe`) or clearing `FD_CLOEXEC` on a descriptor that every concurrently spawned child (the
  `verify` check of section 8) would then inherit too. On the one pipe:
  - The ready line gains `"lanes": 2` (`pipe::LANES`). Old daemons ignore the key.
  - With lanes, the daemon puts `"id": <u64>` into every request; `"kind": "query"` runs on the
    query lane (the helper's main thread, which also reads stdin), `"kind": "passage"` on the
    indexing lane (a thread of its own, `garden-embed-index`). Every answer header repeats its
    request's `id`; each lane answers its requests in order, the two lanes' answers interleave,
    each written whole under one lock.
  - A request without an `id` is answered in place as before, so a lanes helper still serves an
    old daemon (the pipe test of the native backend sends exactly that).
  - The daemon uses lanes only with a helper that announces them, and then sends at most one
    request per lane at a time; a writer thread owns the helper's stdin and a reader thread its
    stdout and hands each answer to the call whose `id` it carries. With any other helper (the
    ONNX backend, which keeps `pipe::serve` unchanged, or an older helper binary) the daemon keeps
    the single exchange above.
  - `native` and `fake` announce lanes; `onnx` does not (its embedder is not shared across
    threads and was not restructured).
- **Faults.** An answer for no call in flight, an answer of another shape than its call, a closed
  or failed pipe, or a missed deadline ends the pipe: the call that met it kills and reaps the
  helper, every call in flight on either lane fails (`EmbedError::Run`), and every later call
  fails as down; the supervisor's restart, backoff, `health` and the corrupted-file states of
  section 8 are unchanged (they act on the `Helper` as a whole). A refusal (`{"id", "error"}`)
  fails only its own call and the pipe stays in step.
- **Deadlines.** The query lane keeps `pipe::CALL_DEADLINE` (5 s). The indexing lane gets
  `pipe::PASSAGE_DEADLINE` (300 s, as the check of section 8): at the lowest priority a passage
  may wait for the CPU while other work runs, and a hung helper is still found within 5 s by the
  next query. Without lanes every call keeps 5 s.
- **Priority: the indexing thread raises its own nice value by 10** (`pipe::INDEX_NICE`, at most
  to 19), with `rustix::process::getpriority_process` / `setpriority_process(None, ...)`: safe
  API of a dependency the crate already has (feature `process`), no privilege (raising one's own
  nice value is always allowed), no `unsafe`, the `linux_raw` backend in the static musl build
  too. On Linux the nice value of `PRIO_PROCESS` with pid 0 is the calling thread's own, so the
  query lane keeps the helper's (a test reads both threads' values from `/proc`). Elsewhere it
  would be the whole process's, so nothing is done there. `SCHED_IDLE` and `SCHED_BATCH` have no
  safe call in `rustix` 1.1 (no `sched_setscheduler`); they were measured by setting them from
  outside with `chrt` on the thread. Why 10 and not 19 (measured below): on one core a query
  gets 18.4 ms at 19 and 20.2 ms at 10 (35 ms at equal priority), but next to one busy process at
  nice 0 on the same core a 512-token e5-small passage takes about 60 s at 19 (0.017 passages/s)
  against 8.5 s at 10 (0.117/s) and 1.5 s at 0: at 19 a 512-token bge-m3 passage (7.5 s alone)
  would take about 7.5 min and miss `PASSAGE_DEADLINE`, be counted as failed and after three
  falls skipped. `SCHED_IDLE` starves the same way; `SCHED_BATCH` buys nothing for queries.
- **Memory (section 6).** Two workspaces over the one mapping: the indexing lane keeps its
  buffers up to `native::KEEP_BYTES` (16 MiB) as before; the query lane releases its buffers
  after a call that left them above `native::QUERY_KEEP_BYTES` (2 MiB). The buffers grow
  linearly, 18.9 KB per token for e5-small and 50.2 KB for bge-m3 (a fresh workspace after one
  input: 0.32 MB / 0.84 MB at 16 tokens, 1.22 / 3.25 MB at 64, 9.69 / 25.7 MB at 512), so every
  query up to about 110 tokens (e5-small) or 41 tokens (bge-m3) keeps them and a longer one
  allocates them again and gives them back; 16 MiB + 2 MiB plus the helper's own memory stays
  under the 20 MB idle row in the worst kept state, measured below.
- **Idle.** Two threads blocked in `read` and `recv` (the helper), a writer and a reader thread
  blocked in `recv` and `read` (the daemon): no timer, no polling.
- **Outputs.** The engine and its arithmetic are unchanged; the vectors are the bytes of the
  single-lane helper (below).

**Measured** (2026-11-26, pilot host: KVM, 3 vCPU Intel Xeon Skylake (IBRS), AVX2 and AVX-512
without VNNI, 7.8 GiB, kernel 6.8.0-149-generic). Helper builds: release as committed (fat LTO,
`ulei-garden` and `ulei-infer` at opt-level 3, no `-C` flags), static musl (the shipped build)
and gnu as control; "before" is the branch of section 8 rebased on E7k (the same engine), "after"
this section. Driver: an uncommitted example linking the daemon's own `pipe::Helper` (so the old
helper gets the daemon's single exchange with a waiting query first, the new one its lanes),
pinned to the third vCPU when the helper is pinned to one or two; the helper pinned with
`taskset`. A continuous stream of 512-token synthetic passages runs on the indexing side; a query
goes out 100 to 500 ms after the previous answer ("uniform phase": 100 to 900 ms for e5-small,
100 to 7 700 ms for bge-m3, longer than a passage). The driver does not pause passages after a
query as the worker does (`worker::QUIET`): in the daemon a query within 2 s of the previous one
meets no passage at all, so the rows are the wait of the first query of a burst. Quiet host
before every run (other load 0.12 to 0.43 vCPU over 10 s); during a run 1.1 to 1.3 busy vCPU
(our process and the rest), up to 1.6 when the two lanes compute at once, steal ≤ 0.75 %. The
"nice +19", "equal", `SCHED_IDLE` and `SCHED_BATCH` rows are an experiment build of the same code
whose increment came from the environment, `SCHED_*` set with `chrt` on the thread.

e5-small, 16-token query (`query: ` and specials included), 200 queries per row, ms:

| Helper cores | before: median / p95 / max | after (nice +10): median / p95 / max | nice +19 | equal priority |
|---|---|---|---|---|
| 1 | 409 / 620 / 753 | 21.3 / 33.2 / 37.8 | 18.4 / 30.0 / 111 | 35.1 / 51.2 / 62.3 |
| 1, uniform phase | 411 / 721 / 832 | 20.5 / 30.7 / 123 | | |
| 2 | 422 / 684 / 816 | 23.2 / 43.6 / 80.3 | 19.7 / 35.4 / 78.9 | 20.8 / 33.3 / 43.3 |
| 3 | 428 / 648 / 769 | 20.0 / 31.3 / 48.2 | 19.4 / 30.1 / 75.2 | 20.0 / 32.1 / 46.8 |
| 1, gnu | 454 / 688 / 813 | 21.4 / 32.4 / 35.1 | 20.4 / 31.1 / 35.6 | |

- One core, other priorities (16-token query, experiment build): nice +5 23.5 / 35.6 / 42.6;
  `SCHED_IDLE` 18.4 / 28.6 / 35.2; `SCHED_BATCH` 34.9 / 55.6 / 61.9 (no better than equal).
- A query alone takes 16 to 18 ms (E7k): with lanes a query on one core costs about 3 ms more
  than alone, at equal priority twice as much.

e5-small, 512-token query (200 queries per row; 100 for the priority variants), ms:

| Helper cores | before | after (nice +10) | nice +19 | equal priority |
|---|---|---|---|---|
| 1 | 1 183 / 1 441 / 2 125 | 811 / 984 / 1 369 | 734 / 838 / 1 255 | 1 152 / 1 470 / 1 754 |
| 2 | 1 105 / 1 351 / 1 690 | | 730 / 877 / 1 128 | 733 / 892 / 1 317 |
| 3 | 1 124 / 1 478 / 1 909 | | 800 / 1 003 / 1 219 | 745 / 900 / 1 196 |
| 1, gnu | 1 165 / 1 496 / 1 944 | | 789 / 908 / 1 039 | |

- One core, `SCHED_IDLE`: 724 / 836 / 1 019. With two or three cores the two forward passes run
  side by side and slow each other (a passage 1.06 to 1.13 s instead of 0.73 s, shared caches
  and memory bandwidth [inferred]); the priority then changes nothing.

bge-m3 (one core unless named; 16-token query = 13 tokens, bge-m3 has no prefix), ms:

| Row | before | after (nice +10) | nice +19 | equal priority |
|---|---|---|---|---|
| 13-token query, 60 queries | 7 429 / 8 688 / 8 870 | 192 / 289 / 344 | 189 / 227 / 294 | 381 / 471 / 530 |
| same, uniform phase, 40 queries | 4 007 / 7 758 / 9 039 | (taken under load, discarded) | | |
| same, 3 cores | 7 094 / 8 429 / 8 883 | | 196 / 260 / 274 | |
| 512-token query, 12 queries | 13 868 / 15 877 / 15 877 | 7 836 / 9 373 / 9 373 | 7 030 / 8 043 / 8 043 | |

- A 512-token bge-m3 passage takes 7.2 to 7.7 s alone on this host, a 512-token query 7.0 s:
  both above `CALL_DEADLINE` (5 s). Before this section the daemon therefore killed the helper on
  every bge-m3 passage of about 350 tokens or more [inferred from about 14.6 ms per token]; with lanes
  a passage has 300 s. A bge-m3 query that long still misses 5 s (open question 17).

Indexing throughput (512-token passages per second; e5-small 60 s per row, bge-m3 120 s, so a
bge-m3 row is ±1 passage = ±7 %), queries of 16 (13) tokens at a fixed rate:

| Row | before | after, nice +19 build |
|---|---|---|
| e5-small, 1 core, no queries | 1.283 | 1.367 |
| e5-small, 1 core, 1 query/s | 1.300 (+1 %) | 1.333 (−2 %) |
| e5-small, 1 core, 10 queries/s | 1.217 (−5 %; only 356 of 600 queries served, each waits for a passage) | 1.100 (−20 %; 600 served, 17.9 ms median) |
| e5-small, 3 cores, no queries | 1.367 | 1.350 |
| e5-small, 3 cores, 1 query/s | 1.317 (−4 %) | 1.383 (+2 %) |
| e5-small, 3 cores, 10 queries/s | 1.083 (−21 %) | 1.417 (+5 %) |
| bge-m3, 1 core, no queries | 0.133 | 0.142 |
| bge-m3, 1 core, 1 query/s | 0.125 (−6 %) | 0.108 (−24 %) |

- On one core the loss is the CPU the queries take (10 × 18 ms = 18 % of the core; bge-m3
  1 × 190 ms = 19 %); with a free core it is none. The same rows of the final build (nice +10)
  were taken under the owner's load (2.9 to 3.0 busy vCPU) and are not used.
- Next to a busy process at nice 0 on the same core (e5-small, 60 s, quiet otherwise): nice +19
  0.017 passages/s, +10 0.117/s, equal 0.650/s.

Memory (static musl helper, `Private_Dirty` = anonymous, KiB; sampled every 5 ms; taken while
the owner's other load ran, which does not change these figures):

| | e5-small | bge-m3 |
|---|---|---|
| after start | 184 | 260 |
| peak: three times a 512-token passage and a 512-token query at once | 19 340 (18.9 MiB) | 50 752 (49.6 MiB) |
| after them (the query lane's buffers released, the passages' kept or released) | 9 764 | 344 |
| then a 16-token query | 10 112 | 1 068 |
| most kept: a passage just under `KEEP_BYTES` (e5-small: 510 tokens; bge-m3: 330), then a query just under `QUERY_KEEP_BYTES` (110; 41 tokens) | 11 848 (11.6 MiB) | 18 720 (18.3 MiB = 19.2 MB) |
| idle after that, 600 s (e5-small) / 300 s (bge-m3) | 11 848, 0 context switches of either thread | 12 596, 0 context switches; the drop is pages swapped out under the owner's load (the host's swap was 2.7 GiB in use), not a release |
| before this section, same sequence: peak / most kept | 9 748 / 9 708 | 25 504 / 16 556 |

Bit identity and stress (e5-small, the 664 synthetic texts, each sent as its own kind):
- sequential and with both kinds at once (a thread per lane), static musl and gnu, before and
  after: all byte-identical to E7k's helper vectors (MD5 `a6fb130c…`);
- stress: 1 500 rounds of a random passage and a random query at once with a random offset of up
  to 3 ms, twice (musl, gnu), every vector compared with the sequential one: 6 000 vectors, 0
  differ.

Size (release, same target directory): helper static musl 836 344 → 918 376 B (+82 032), gnu
741 520 → 809 920 B (+68 400), budget 2 MiB; daemon gnu 2 275 640 → 2 309 432 B (+33 792). The
static musl daemon does not link on the pilot host; CI's budgets job measures it.

## Measurement conditions and load

- `lscpu`, kernel, memory: `raw/host.txt` (KVM, 3 vCPU Xeon Skylake IBRS, 7.8 GiB, 6.8.0-149).
- Every timing run had a quiet check (`e6b/quiet.sh`) right before it (`raw/quiet.log`); busy vCPU,
  steal and load average during each run are in each JSON and in `python3 e9q/summ.py lat|tput`.
- The owner's workloads started around 10:25 UTC. Taken under load and **discarded**: bge-m3 uniform
  phase after-row, the final-build hog check (0.100/s) and the final-build throughput rows (e5 1.300 /
  1.183 / 0.917, bge 0.125 / 0.083 passages/s; 2.9–3.0 busy vCPU, steal up to 2.8 %). The throughput
  table therefore uses the nice +19 build (same code otherwise) from the quiet window; nice +10
  throughput on a quiet host was not measured.
- Memory rows (mem-*) ran under load: figures are fine (own process), but the bge-m3 idle figure
  dropped by swap-out; idle context switches (0 in 600 s e5-small, 0 in 300 s bge-m3, both threads)
  are counts of our own threads and stay valid. The two "before" memory runs ran without the quiet
  check (killed the 15-min quiet waits).
- Builds: "before" = rebased #223 HEAD 1307f72 (same E7k engine); "after" = 1307f72 plus `raw/final.diff` (`e9q/bin/rev-final`;
  the diff is the committed lane code but for one doc comment; the later rebase onto a83b827 touched only aarch64 code).

## Not run / unverified / deviations

- `cargo check` of `ulei-garden` for aarch64: not possible here (bundled SQLite needs an aarch64 C
  compiler); `ulei-infer` aarch64 check and clippy ran. aarch64 tests of the NEON default not run (no
  host); x86 `best()` is still AVX2 (test).
- macOS: `lower_this_thread` does nothing off Linux (`setpriority` there is per process); the helper
  on a Mac would run both lanes at the same priority. Not verified on a Mac.
- SCHED_IDLE / SCHED_BATCH: no safe `rustix` call; measured via `chrt` only. Nice +10 chosen over +19
  (starvation next to other load; see table) — a judgement for the owner to confirm.
- `PASSAGE_DEADLINE` 300 s is new; `CALL_DEADLINE` 5 s unchanged although a bge-m3 512-token query
  takes 7–7.8 s (pre-existing; also every long bge-m3 passage was killed before the lanes) — open
  question 18 for the owner.
- `worker::QUIET` (2 s pause of passages after a query) kept as is.
- The 16-token bge-m3 query is the same text, 13 tokens (no prefix).
- `ci/budgets.sh`, `cargo deny`, `python3 -m ci.broad_check` as a whole, CI jobs `garden-encoder` /
  `garden-onnx` not run; musl daemon size not measured (CI). Helper size delta +82 KB musl not analysed.
- `xtask adr` red only with the known "expected 0070, found 0071".

## Gates (lane branch after the final rebase, `nice -n 19 -j2`)

fmt ok; clippy pedantic `-D warnings` ulei-garden default / `native` / all features ok; tests
ulei-garden all features 322 passed (315 on `spike/garden-model-verify`), default features green;
`cargo +1.89 check -p ulei-garden --all-targets --features native` ok; `ulei-infer` aarch64 check ok;
`xtask arch`, `module-map --check`, `contracts` ok. NEON commit: fmt, clippy ulei-infer x86 and
`--target aarch64-unknown-linux-gnu` (all / no features), `cargo test -p ulei-infer --all-features`
77 passed, MSRV 1.89 check ok.

## CI follow-up (PR #244, run 45818504057 red, fixed by 2d00205)

- Symptom: `embed_pipe` tests `with_lanes_a_query_is_answered_while_a_long_passage_is_in_flight` and
  `a_helper_with_lanes_that_dies_mid_flight_fails_both_callers_and_starts_again` failed with
  `helper pipe: malformed answer header` in `cargo test --workspace --all-features`.
- Root cause (test artefact, not a product bug): `xtask` enables `serde_json/preserve_order`; with
  `--workspace` cargo unifies features, so the daemon's request JSON keeps insertion order and the
  `id` comes last (`{"kind":..,"texts":[..],"id":5}`). The scripted sh helper cut the id at the next
  comma, wrote `{"id":5},"count":1,...}`, and the daemon correctly refused it. Daemon and native
  helper parse JSON and do not depend on key order. Not dash, buffering, interleaving or cores.
- Reproduced locally: `cargo test -p ulei-garden --all-features --features serde_json/preserve_order
  --test embed_pipe` failed the same two tests at the same lines. Fix: the id ends at `,` or `}`.
  After: whole garden suite 322 passed with and without `preserve_order`; the lane tests 100× on one
  core and 100× on three cores (host loaded): 0 failures.
- CI after push (run 45821623688): `test` passed, re-run passed (job 139921006840); everything else
  green except `architecture` (known `xtask adr` "expected 0070, found 0071").
