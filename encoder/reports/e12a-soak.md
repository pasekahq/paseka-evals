# E12a soak (1 GB / 1 vCPU, BitLaunch nibble-1024): stopped early at 19.2 h

All numbers are aggregates. "measured" = read from the run's files; "inferred" = my reading.
Raw files: `e12a/results/soak/` (raw data kept off-repo) (soak.json, soak.samples.jsonl,
driver.log, hw/: lscpu, meminfo, /proc/stat, sar, daemon stderr). Copy verified by sha256 against the remote before teardown.

## Duration and how it was stopped
- Soak started 2026-11-26 12:53:30Z (fill + first index), load loop ran to 2026-11-27 ~08:10Z:
  **19.22 h of samples (1154 one-minute samples), measured**; 17.22 h in the post-warm-up window.
- The driver has no graceful stop (it summarises only when its 24 h timer ends, and keeps latency rows in memory only,
  so killing it would lose the summary and the latency data). To get the real summary I stepped the VM clock forward
  to 13:30Z (timesyncd stopped), so the loop ended on its own and ran its normal final steps
  (night, full indexing, reference check, integrity). Then I restored NTP (clock back to real time).
  Side effects, measured: `soak.json.seconds = 88822` is wrong (inflated by the clock step; real ~69 300 s); one sar
  sample at 13:30 is an artefact. No sample in soak.samples.jsonl is affected (last real sample 08:09:50Z).

## Hardware (measured)
Intel Xeon Gold 6150 @ 2.7 GHz, 1 vCPU (KVM/QEMU), 984 560 kB RAM, no swap, Ubuntu 24.04, kernel 6.8.0-117, AMS3. (hw/lscpu.txt)
CPU steal: /proc/stat since boot (19 h 40 m) 2786 ticks, ~0.04% of all ticks; sar (10-min samples, 118 rows):
mean %steal 0.003, max 0.02. Mean load: user ~1.1-1.35%, system ~0.3%, iowait 0.03%, idle ~98.5%.
During the short final reference check (CPU ~100% busy, ~4 min) steal was about 100 ticks, ~0.4% of that interval.
Inference: the host was not contended, so latency is not steal-distorted.

## Checks (soak.json, 17 checks: 15 pass, 2 fail)
| check | result | numbers |
|---|---|---|
| 3000 proposes seeded and accepted | **FAIL, explained (F9)** | accepted 2991, `not_seeded` 9 |
| initial index complete | pass | |
| daemon never exited or restarted | pass | alive, 1 start, 0 restarts |
| daemon RSS flat (slope x window minus matrix growth <= 2048 KiB) | pass, close | 1774 KiB |
| daemon Private_Dirty flat | pass, close | 1773 KiB |
| daemon fds max-min <= 2 | pass | 10..12 |
| daemon threads max-min <= 2 | pass | 3..4 |
| helper dirty <= 60 MB | pass | max 6412 kB |
| every query answered | pass | 0 errors in 13 714 queries |
| search p95 <= 150 ms | pass | 70.4 ms (whole run) |
| dense back <= 90 s after each helper kill | pass, see caveat | 38 kills, all recorded 0.0 s |
| content check passed hourly | **FAIL, time-dependent** | 20 passes, max gap 3600 s (limit 3900 s) |
| no check without a verdict | pass | 0 `embedder: check:` lines |
| every fact has a vector | pass | 0 missing |
| every vector equals reference bytes | pass | 0 wrong of 4139 |
| one model id in the store | pass | |
| no vector without its fact | pass | 0 |
| store integrity | pass | integrity_check ok, 0 FK violations, user_version 15 |

**F9 confirmed as the cause, not assumed.** The only failure in the seeding step is `not_seeded: 9` (every other
propose accepted: 2991 + 9 = 3000); it comes from the fill at start, before any soak load, and the daemon and store were
healthy throughout (the 9 are the synthetic texts that look like secrets, refused by design). I did not inspect which
texts they are; the link to the secret screen is by the count (9, matching F9) and by the timing, so it is inferred
from the count and the check logic, not from a log line naming the screen. The check does not measure the daemon.

**Time-dependent check.** "content check passed every hour" requires `len(passes) >= int(hours) - 1` = 23 passes for 24 h.
Over 19.2 h the run could only have ~19-20; it had 20, spaced exactly 3600 s (max gap 3600 <= 3900). Inference: that
check passes on its gap criterion and fails only because of the shortened run; it is not comparable to a full 24 h.
Also not comparable: the memory-slope window (17.22 h instead of 22 h; see below), `window_hours`, and the
kill/fact/query counts (38 kills, 1154 facts, 13 714 queries instead of ~48 / ~1440 / ~17 000).

## Memory (measured from 1-minute samples; first 10 / middle 10 / last 10 samples)
| | start | middle | end | growth |
|---|---|---|---|---|
| daemon RSS (kB) | 13 112-13 268 | 15 056-15 196 | 16 868-16 996 | +3.7 MB, +194 kB/h (least squares) |
| daemon Private_Dirty (kB) | 11 000-11 144 | 12 928-13 072 | 14 744-14 872 | +3.7 MB, +194 kB/h |
| daemon VmHWM (kB) | 16 348-16 680 | 18 416 | 19 260 | |
| daemon fds / threads | 11-12 / 4 | 11 / 4 | 11 / 4 | flat |
| helper RSS (kB) | 70 096-71 904 | 31 168-49 292 | 47 828-51 712 | sawtooth, see below |
| helper Private_Dirty (kB) | 4668-6412 | 544-3332 | 3292-5164 | max 6412 |
| MemAvailable (kB) | | | min 463 436 / max 663 112 over the run; 654 261 -> 506 025 (hourly mean) | -148 MB |

- **Daemon: yes, monotonic growth.** The hourly mean RSS rises in every one of the 20 hours (13 292 -> 16 922 kB,
  +180-245 kB each hour). Facts grew 3042 -> 4136 (+1 a minute) and the resident matrix costs 384 x 4 B = 1536 B/fact,
  about 90 kB/h. So the matrix explains roughly 45% of the slope; the remaining ~105 kB/h is **not** explained by the
  harness (post-warm-up: 192 kB/h x 17.22 h = 3.3 MB, minus 1.5 MB matrix = 1.77 MB, the reported 1774 KiB, 87% of the
  2048 KiB limit). Inference: residual ~100 kB/h is a slow leak, fragmentation or a growing cache (not diagnosed);
  extrapolated linearly to a full 22 h window it would be ~2.2 MB residual, i.e. just over the limit.
  The check therefore passes at 19 h with little margin and might not at 24 h; this is the main finding of the soak.
- Helper: the kill -9 every 20-40 min resets it, so each life is short; its RSS (~29-72 MB) is dominated by the
  mapped model (clean pages); dirty memory stays <= 6.4 MB. No growth across lives (slope after warm-up +20 kB/h, noise).
  It never lives long enough to show a slow leak inside one life (the 10-idle-minute criterion is not exercised here).
- System MemAvailable fell ~148 MB over the run (page cache, 984 MB host); inferred as cache filling, not process memory
  (the two processes grew by ~4 MB).

## Latency (partly not available)
- **measured:** search p95 over the whole run 70.37 ms (limit 150); 13 714 queries, 0 errors.
- **not available:** the per-query latency rows live only in the driver's memory and are written nowhere except the
  aggregate; with the clock-step stop the driver finished normally but its code writes only p95 to soak.json.
  So there are no percentiles over time and I cannot say whether latency drifted. The soak harness should write
  load.rows (t, op, ms) to disk; recommended for the next soak. No indirect drift signal either: `health` shows no errors
  and CPU use per sar was flat (~1.1% user in every 10-min row, first vs last hours).

## Errors, restarts, anomalies
- Daemon: 0 restarts, 0 query errors, `failed_proposes` 0, `unpublished_misses` 0 in all samples.
- Helper: 38 kill-9 (by design); stderr has exactly 38 "helper exited (signal: 9)" and 38 "embedder: back" lines (measured).
  Only 2 of 1154 samples caught `dense: down`.
- **Caveat on "dense back = 0.0 s" for all 38 kills:** a recovery time of exactly 0.0 s every time is implausible
  for a model reload; `wait_dense` probably saw the not-yet-updated `ready` state right after the kill. Inferred, not
  verified. The restart is real (38 "back" lines), but the 90 s criterion is probably not measuring what it claims.
- `soak.samples.jsonl`: 0 samples with an error field. No other anomalies in the daemon stderr (3.3 kB, only the 76 lines above).
- Final state: 4139 facts, 4139 vectors, all equal to the reference bytes; store integrity ok.

## Cost and teardown
- Server <server-id> (`enc-bench-e12a-soak`) destroyed 2026-11-27 08:15:10Z (HTTP 200); API list afterwards shows no
  `enc-bench-*` server (`left: []`). The ephemeral ssh key `enc-bench-e12a` was deleted through the API and its local private key removed
  (remaining account key (name withheld) is not ours and was not touched).
- Balance (API units, $0.020/h = 20): before 18 254 -> after 18 234 (last clock hour billed). Soak machine ~20 clock hours x 20 = ~$0.40
  (inferred from the rate and the created/destroyed times).
