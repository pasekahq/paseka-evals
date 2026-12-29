# Garden soak harness

A long-running load test of `paseka-garden serve` with its encoder helper `paseka-garden-embed`:
24 hours on a small machine (1 GB RAM, 1 vCPU), with queries, new facts, the night's seedbed,
kill -9s of the helper, content checks of the model file and a scripted night judge. It measures
latency over time, real helper recovery, daemon and helper memory, and checks that every stored
vector is still byte-exact at the end.

Everything is stdlib Python 3.10+. The harness uses the product repository's own e2e helpers
(`ci/garden_e2e.py`, `ci/garden_e2e_lib.py`, `ci/garden_run.py`, `ci/inbox_load.py`) at the
commit under test. That commit must have paseka `11f8e9c9` (2026-12-22), which gave them the `judge`
the harness calls. For a commit before the rename to paseka (`ad841564`, 2026-11-29) take this
directory at `e72737c4`; the commits between the two are not supported. Pass the helpers' directory
with `--ci` (or `PASEKA_CI`). Nothing here reads a host name, an IP or a fixed path. All data is
synthetic: the corpus is built from the kit's `synthetic-664.jsonl`.

## Files

| File | What it does |
|---|---|
| `soak.py` | The driver: `run` runs a soak, `summarize` recomputes the summary from a run's files |
| `soakstats.py` | The summary and every check, computed only from the files a run writes |
| `run.sh` | Starts the driver on the soak machine (fixed layout under `SOAK_ROOT`) |
| `bitlaunch/bl.py`, `bitlaunch/bl.sh` | BitLaunch API: an ephemeral ssh key, create, ip, list, teardown, balance. Only servers named `$BL_PREFIX*` (default `enc-bench-soak-`) whose ids are in the local ledger |
| `bitlaunch/go.sh` | Prepares and drives the rented machine over ssh/rsync: prep, bin, start, status, stop, pull |

Local state (ssh key, ledgers) goes to `$SOAK_STATE` (default `bitlaunch/state/`) and pulled
results go to `$SOAK_RESULTS` (default `results/`). Neither is under version control (see `.gitignore`).

## What a run does

1. It records the machine in `OUT/hw/`: `lscpu`, `machine.txt` (kernel without the host name, nproc,
   virtualisation, `free`, os-release, cgroup controllers), plus `meminfo`, `/proc/stat`, `vmstat`,
   `loadavg` and `uptime` at the start and at the end.
2. It seeds `--initial-facts` passages through `propose` and runs the night (`seedbed_take` / `seedbed_done`),
   then waits until every fact has a vector and lets them all through the night's judge without a
   verdict. Since paseka `11f8e9c9` (2026-12-22) a fact that waits for the judge is hidden from every
   search and has no row in the resident matrix.
3. It runs the load for `--duration`:
   - one query every `--query-every`, `search` and `pointers` in turn, with short, medium and long texts;
   - one new fact every `--fact-every`, except inside `--no-facts A:B`;
   - the night every `--night-every`;
   - kill -9 of the helper every `--kill-every` (±1/3 jitter), only from `--kills-from` × duration.
     The first half of the run has no kills by default: that is the helper's longevity phase;
   - the daemon's content check of the weight file every `--verify-every` (`garden.schedule.verify_interval`);
   - a round of the scripted judge every `--judge-every`;
   - a sample every `--sample-every`.
4. When the load ends, it runs the night again, waits for the index, stops the daemon with
   SIGTERM, checks every vector against an independent helper process byte for byte, and runs
   `PRAGMA integrity_check`. Then it writes the summary.

### Measurements

- **Latency over time.** `OUT/queries.csv` gets one row per query as it happens. Each row has the wall time,
  `t_rel` (monotonic seconds since the load started), the kind, the length bucket (short, medium, long),
  ms, ok, `lexical_only`, the phase and any error. Rows are flushed at once and fsynced every minute.
  The summary gives p50/p95/p99 per `--bucket` (default 1 h) per kind, counted over dense answers only.
  It also runs a drift check: p95 of the last third of the load against the first third (`--drift-limit`, default 1.5).
- **Helper recovery.** `kill -9`, then a probe `search` every 0.1 s until one is answered
  *without* `lexical_only` after the killed process is gone. `lexical_only` is C7
  `SearchResponse`'s flag for an answer from the lexical side alone because the dense side is
  down. That time is `dense_answer_s`. Each kill also records when `health` first said `down`
  and when it said `ready` again, when the new helper process appeared, how many lexical-only
  answers came before the dense one, and `health_first`, the `health.dense` right after the kill.
  `OUT/kills.jsonl` has one row per kill.
- **Memory.** Every sample has, for the daemon and the helper: Rss, Private_Dirty, RssAnon, RssFile,
  RssShmem, VmData, the `[heap]` mapping's Rss and the Rss of unnamed anonymous mappings, VmHWM,
  fds and threads. The same row has the store's counts (fact versions, current facts, vectors,
  judge audit rows), `health`, MemAvailable and the CPU busy/steal/iowait shares since the last
  sample. The summary reports:
  - the daemon's slopes (kB/h) after `--warmup`;
  - the growth explained by the resident matrix, which is its new rows × dim × 4 bytes. The rows are
    the vectors of current facts that do not wait for the judge (`matrix_rows` of a sample);
  - the residual, and kB per vector added;
  - the slope inside the no-facts phase;
  - the helper's slopes over the phase without kills, and its number of lives there.

  The limit is the first soak's 2 MiB over 22 h, kept as a rate (`--mem-kb-per-h`, default 93.1 kB/h) and
  multiplied by the window the run really had.
- **Judge (ADR-0096, C7 0.14.0).** A scripted judge calls `reconcile_take` with `--judge-batch`. It answers
  a fixed mix (`--judge-mix`, default `compatible=4,duplicate=2,supersedes=2,contradiction=2`, cycled
  over items) on the first hint and calls `reconcile_done` with `stats`. Then it checks:
  - every outcome is allowed for its verdict;
  - every applied change is listed by `reconcile_review`;
  - re-sending an item answers the same outcomes;
  - there is one `reconcile_judgement` audit row per verdict sent;
  - every `--judge-undo-every`-th applied change is undone at the next round. The undo must give state
    `undone`, and for a merge or supersede the restored version must be current. A second undo of the
    same change must be refused with `invalid_request`.

  The other facts that wait then are let in without a verdict (`let_in`), so that searches see the new
  facts too. With `--judge-every 0` this happens after each night.

  This drives the garden's side of night stage d directly over C7. `paseka-engine` and a fake C4G gateway are
  not involved. The engine's stage d is tested in the product's `ci/night_run.py`.

### Stopping early

SIGTERM, SIGINT or touching `--stop-file` ends the load at once. The end-of-run checks still run,
and the summary is written from the data so far. A second signal skips what is left of the
end-of-run checks. Durations come from the monotonic clock, so a clock step does not change them.
`soak.json` gives `duration.load_s`, `duration.stopped_by` and `duration.full_run`.

Some checks depend on the duration. Each of them carries a `scaled` note saying how its limit
follows the real duration:
- content-check passes needed = floor(load / `--verify-every`) − 1;
- memory limits = rate × the real window;
- the expected counts of queries, kills and facts;
- the drift thirds.

A check that cannot be judged on the data a shortened run has, such as a phase with fewer than 10
samples, is marked informational (`INFO`) and does not fail the run.

After a SIGKILL of the driver or a reboot, the files are still there:
`python3 soak.py summarize --out OUT` rebuilds `soak.json`. The end-of-run checks are then
reported as absent, and the run fails. So does one whose second stop signal skipped them; `--no-reference` leaves the
byte check out on purpose and does not fail the run.

### Seeding and the secret screen (F9)

A few synthetic texts look like credentials. The garden screened them out (`status: rejected`,
`reason: secret_value`, ADR-0055) until paseka ADR-0156; current builds screen no text, and the count is 0.
The seeding check counts such refusals apart as `secret_screen` and fails only on another status or
reason (`other`) or a transport error (`errors`). It reports the corpus indices of the refused rows. The facts added during the load
are classified the same way.

## Local smoke (a few minutes, compressed schedule)

```sh
export PASEKA_CI=/path/to/paseka/ci      # product checkout at the commit under test
BIN=/path/to/bin                         # paseka-garden + paseka-garden-embed of that commit
KIT=/path/to/kit                         # models/paseka-garden-e5-small.paseka-infer (an asset of the release),
                                         # texts/synthetic-664.jsonl (paseka ci/encoder-ref/)
nice -n 19 python3 -B soak.py run --bin "$BIN" \
  --e5 "$KIT/models/paseka-garden-e5-small.paseka-infer" --texts "$KIT/texts/synthetic-664.jsonl" \
  --work /tmp/soak-smoke/work --out /tmp/soak-smoke/out \
  --duration 10m --initial-facts 600 --query-every 1s --fact-every 4s --night-every 20s \
  --no-facts 0.2:0.4 --kill-every 45s --kills-from 0.5 --verify-every 60s \
  --judge-every 45s --judge-batch 10 --sample-every 5s --warmup 30s --settle 10s --bucket 60s \
  --index-timeout 600 --final-timeout 180
```

`-B` keeps Python from writing `__pycache__` into the product checkout. `--initial-facts 600` is
the smallest corpus where every entity has 3 facts, so the judge gets hinted items. The corpus
spreads passages over 200 synthetic people. Add `--stop-file /tmp/soak-smoke/STOP` to test the
stop file, or end the run with `timeout -s TERM`. The daemon runs under `setsid`, so a signal to
the driver's process group does not reach it.

A smoke shows that the harness works with the commit, not that the daemon's memory is flat: the limits
are a rate per hour, so a few minutes leave 5 to 15 kB for a process that is still settling. On
v0.1.6-nightly.20261229 a 10-minute smoke on a 3-core host ended as FAIL for the daemon's memory growth
(68 kB RSS and 33 kB dirty against 15 kB) and its open files (13, in one sample 16, against a spread of
2). Every other check passed.

## Full 24 h run on a rented machine (BitLaunch, 1 GB / 1 vCPU)

The binaries must be the static musl release of the commit under test: `paseka-garden` and
`paseka-garden-embed` built with `--features native`. A release has both in
`paseka-x86_64-unknown-linux-musl.tar.gz`. Another source is the `garden-musl` artifact of
that commit's `assurance` workflow. A third is a release build:
`cargo build --release --locked -p paseka-garden --bin paseka-garden --target x86_64-unknown-linux-musl`
and `cargo build --release --locked -p paseka-garden-embed --features native --target x86_64-unknown-linux-musl`.
A debug build or an older helper skews latency and memory.

```sh
cd soak/bitlaunch
export BITLAUNCH_TOKEN_CMD='...'   # prints the API token; or BITLAUNCH_API_KEY in the environment
export PASEKA_REPO=/path/to/paseka SOAK_KIT=/path/to/kit
python3 bl.py key-create
python3 bl.py create soak nibble-1024 4 IMAGE_ID ams3    # Ubuntu 24.04 image id of host 4; prints the id
python3 bl.py ip SERVER_ID                              # prints the IP
./go.sh prep IP
./go.sh bin IP /path/to/musl-bin
./go.sh start IP 24h
./go.sh status IP                                       # any time
./go.sh pull IP                                         # any time; again at the end (RUN_DONE)
python3 bl.py teardown SERVER_ID && python3 bl.py list
python3 bl.py key-delete
```

`go.sh start IP 24h` runs `run.sh 24h` with the defaults:
- 3,000 seeded facts;
- a query every 5 s and a fact every 60 s;
- the night every 10 min;
- no kills in the first 12 h, then a kill every 30 ± 10 min;
- a content check and a judge round of 10 items every hour;
- samples every minute and a 2 h warm-up.

To add a no-facts phase in the no-kill half, append options:
`./go.sh start IP 24h --no-facts 0.25:0.45`.

Plan on about 24.5 h of load plus about 1 h for seeding and indexing at the start and the end-of-run
checks at the end, so about 26 to 27 clock hours of machine time. Stop early with `./go.sh stop IP`,
then `./go.sh pull IP` once `RUN_DONE` exists.

## Outputs (OUT)

`soak.json` holds the summary:
- `pass` and `checks` (each check has its value and limit, with `scaled` and `informational` where they apply);
- `duration`, `latency` (overall, by length bucket, per hour, drift), `recovery`, `memory`, `judge`, `cpu`
  (steal), `counts` (got/expected), `fill`, `final`.

The raw files are `queries.csv`, `samples.jsonl`, `kills.jsonl`, `judge.jsonl`, `fill.json`,
`stop.json`, `final.json`, `run.json` (configuration and binary/model digests), `daemon-stderr.log`,
`hw/` and `driver.log` (from `run.sh`).

## Findings that shaped the harness

- **Recovery measured 0.0 s in the first soak.** The old check polled `health` right after the
  kill until it said `dense: ready`. The daemon only notices a dead helper when something next
  touches it: a query, or the worker's next look. Then `try_wait` sees the exit and the state turns
  `down`. Right after `kill -9`, `health` still says `ready`, so the old wait returned after
  about 0.003 to 0.09 s (rounded to 0.0). The smoke shows this: `health_first` is `ready` in 4 of 5
  kills, while the real time to a dense answer is 1.1 s or more.
- **Undo of a supersede in the same second as its judgement.** `reconcile_undo` names the
  restored copy `<hint>~<now>`. It then closes the retraction's slices by id
  (`<hint>~<at>`, `<hint>~<at>.N`). When `now == at`, the copy is among them and is closed by
  itself: `superseded_by` = its own id, so it is not current. The worker still embeds it, and the
  reference check counts its vector as "without its fact". The harness therefore undoes sampled
  changes one judge round later, as a person or an agent would. The edge case belongs to the product.
