# E8g: the garden and a corrupted weight file (ADR-0071 open question 15)

Branch `spike/garden-model-verify` in worktree `ulei-garden-wt`, on c57435b; not pushed.
All commits: author and sign-off Vladislav Meshkorudnyj <vladiclav.me@gmail.com>, no AI attribution.

| Commit | What |
|---|---|
| 1d9bf3e | Tell a corrupted weight file apart by exit code and refusal class (helper + `embed::check`) |
| 389f6fe | Record when each vector was computed and the model file's checks (migration 15) |
| 99c0af2 | Check the engine's weight file from the worker and act on the verdict (+ C9 0.8.0 key) |
| 9846a20 | Start the garden lexical-only on a corrupted weight file |
| 069418b | ADR-0071: resolve open question 15, amend ADR-0047 and C9 |

29 files, +1683 / −113. No new dependency. `crates/infer` untouched.

## Design decisions

- **Who hashes: the helper's `verify`, run by the daemon as a child process** (`embed::check`,
  300 s deadline, then kill). Reasons: the daemon stays free of the weight format (the module
  rule "the model runs only in the helper"), its dirty memory and binary size do not grow with
  the file, and `verify` already existed. In-process hashing via `embed::digest` would have
  pulled `WeightFile` parsing and its mmap into the daemon. Cost: one process spawn per check.
- **How "corrupted" is told apart:** exit code 3 from `verify` (1 = older format or unreadable,
  2 = usage); the start refusal line carries `"class": "corrupted"` and the helper exits 3;
  `pipe::Helper::start` returns `StartError::Corrupt`. No string matching for classification
  (the daemon only rewrites the message to "model file corrupted: FILE: detail" for display).
- **Schedule:** at the worker's first tick after start (after ready line + bind), then every
  `garden.schedule.verify_interval` (new C9 key, default 86400), and at once when a helper restart
  is refused as corrupted. It is one more deadline folded into the worker's sleep; no timer.
  Literal reading of "once shortly after start": every start runs one check (0.9 s e5, 4.1 s
  bge-m3, in background). Native backend only (model dir holds `model.ulei-infer`); ONNX: no check.
- **State machine** (supervisor state + `model_checks` row): ok → corrupted (verdict corrupted,
  or restart refused as corrupted, or at start: refusal as corrupted / failure on record) →
  recovering (passed check: helper restarted at once, first pause) → ok. In `corrupted` the
  supervisor is `State::Corrupted`, `due()` = `Due::Off`: no restarts, no passages.
- **In-flight embeddings:** the check runs on the worker thread, so no passage is in flight when a
  verdict is applied; the vector store write and the drop are serialized. A query already holding
  the old helper `Arc` finishes with it (not stored). The cutoff is the check's *start*; a vector
  computed in the same second as a passed check's start is dropped with later ones (conservative).
- **Identity interplay:** passed with the same digest → same model id, only dropped facts
  re-embedded; passed with another digest after corruption → restart gives a new model id →
  existing `drop_other_vectors` path; passed with a digest different from the *running* helper's
  identity (file renamed over the mapped one) → helper restarted at once on the new file (new
  behaviour; before, a replaced file took effect only at the next fall or start).

## Schema change (migration 15, ADR-0044 convention: new last entry)

```sql
ALTER TABLE fact_vectors ADD COLUMN computed_at INTEGER NOT NULL DEFAULT 0;  -- 0 = before any check, trusted
CREATE TABLE model_checks (id INTEGER PRIMARY KEY CHECK (id = 1),
    passed_at INTEGER, digest TEXT, failed_at INTEGER, failure TEXT, ...) STRICT;
```
`Store::put_vector` gains `computed_at`; `copy_vectors` keeps the time; `model_check_failed`
records the failure and deletes `computed_at >= passed_at` (or `>= 1` when nothing ever passed)
in one unit of work; `model_check_passed` clears the failure.

## Behaviour (situation → what the user sees)

| Situation | Result |
|---|---|
| Native, file sound | as before; one check after start, then daily; `model_checks` updated |
| Blob byte corrupted while running | at the next check: `health.dense = down`, `dense_error` "model file corrupted: FILE: content SHA-256 is X, the preamble says Y"; search/pointers `lexical_only: true`; helper killed, not restarted; post-check vectors dropped; 2 stderr lines |
| File fixed (same digest) | next check passes → helper back, only dropped facts re-embedded |
| File replaced by another model | new model id → every fact re-embedded (existing path) |
| File renamed over the running helper's | helper restarted on the new file at the next check |
| Daemon start, header-level corruption (truncated etc.) | starts lexical-only, `dense: down` with the helper's reason, loud stderr line; background check records it |
| Daemon start, failure on record | starts lexical-only before bind, `dense_error` = recorded reason; check at first tick looks for recovery |
| Daemon start, missing file / older format / bad config / ONNX failure | refuses to start, one line, exit 1 (unchanged) |
| Check without verdict (unreadable, helper missing, deadline) | one stderr line `garden: embedder: check: ...`, nothing else |
| ONNX backend | no check, unchanged |

## Tests (all synthetic; tiny_bert or scripted helpers)

- store: v14 store with a vector migrates at 0; failed check without a passed one drops only
  post-migration vectors; passed clears failure; next failure drops only vectors from its start,
  any model. Downgrade fixtures of the older migration tests adjusted.
- embed_native: class + exit 3 for every corrupted start; older format exit 1, not corrupted.
- embed_verify: verify exit 3; daemon-side check: good / flipped blob / older format / missing / hanging helper killed at deadline.
- worker (injected clock and check): first check at first tick, interval as deadline, no-verdict changes nothing; corruption drops only post-check vectors, kills helper, holds without restarts for minutes, lexical-only; recovery same digest re-embeds only dropped facts (helper log proves f-door never re-sent); corrupted → another model; file replaced under running helper; restart refused as corrupted → checked at once, no restart loop.
- serve (real daemon + real native helper): blob corrupted → found after start, down, recovers when file restored (verify_interval=1); restart while corrupted starts lexical-only, fixed file verifies at next start; truncated file starts lexical-only; older format and missing file still refuse.
- `cargo test -p ulei-garden --all-features`: 315 passed, 0 failed. Default features also green.

Gates: fmt, clippy pedantic `-D warnings` (default, native, all features), MSRV 1.89 check
(native, all targets), `xtask arch`, `module-map` (C9 0.8.0 row), `gen-contracts`, `contracts`
(also `--base c57435b`): ok. `xtask adr`/`check`: only the known red "expected 0070, found 0071".

## Measurements

Host: KVM, 3 vCPU Intel Xeon (Skylake, IBRS), 7.9 GiB, kernel 6.8.0-149-generic. QUIET.lock
absent; another agent's embedding job ran on about one vCPU throughout (load average 2.0–3.3,
steal 0–1 %, vmstat). Page-cache state of the weight files not controlled. Release gnu builds,
opt-level 3. Script and raw JSON: `e8g/meas/run.py`, `e8g/meas/e5.json`, `e8g/meas/bge.json`.

| | e5-small (127.3 MB) | bge-m3 (602.6 MB) |
|---|---|---|
| ready line after start | 19 ms | 19 ms |
| check wall time (spawn → exit, 5 ms sampling) | 0.90 s | 4.08 s (one run) |
| daemon dirty memory before → peak during check | 828 → 912 KiB | 764 → 912 KiB |
| verify child dirty peak / RSS | 1.5 MiB / 4.1 MiB | 1.8 MiB / 4.3 MiB |
| idle 300 s after the check: ctx switches daemon / helper | 0 / 0 | not run |

Wake-ups: the check is a worker deadline; one wake per period for the check itself, none
otherwise (0 switches in 300 s idle). The whole file passes through the page cache once per
check as clean, evictable pages (not dirty memory of any process).

Binary size (gnu, both built in the same target dir, same session): daemon `ulei-garden`
2 325 304 → 2 275 640 B (−49 664 B; text −49.7 KB — not analysed, likely LTO inlining shifts;
reproduced twice); helper 735 360 → 735 728 B (+368). musl daemon: not linkable here, CI measures.

## ADR-0047 / C9 amendment (text in short)

ADR-0071 gains section 8 and `Amends: ADR-0047 section 2`, `Affects: ... contract:C9`; ADR-0047
gets an "Amended by: ADR-0071" header line, a parenthetical on "never starts lexical-only" and
the `verify_interval` key row. Wording: with the encoder engine's weight file, a helper that
refuses it as corrupted, or a store whose last content check failed, starts the daemon
lexical-only with `dense: down` until a check passes; every other refusal still stops the start.
C9 0.8.0: new key `garden.schedule.verify_interval` and that exception in the description of
`garden.embedder.enabled`; ONNX-specific wording untouched (OQ 13).

## Deviations / for the owner

- Amendment convention: the repo marks amendments with an "Amended by:" header line in the
  amended ADR plus text in the amending one; I did that, inside ADR-0071 (no new number).
- `verify` exit code for a corrupted file changed 1 → 3 (CI's `garden_encoder.py` only checks
  non-zero; unaffected). Recorded in ADR-0071 E6c text.
- A file renamed over the running helper's file now restarts the helper at the next check.
- Vectors stored before migration 15 are trusted (as asked); a file corrupted before the
  upgrade is not covered retroactively.
- Every start runs a check (literal reading of "once shortly after start"); this reads the whole
  file through the page cache at each start. Alternative if unwanted: due at last check +
  period unless never checked / failed / digest changed.
- In-flight: a check that hangs on I/O blocks the worker up to 300 s (deadline), not longer.

## Not run / unverified

- bge-m3 idle wake-up count (only e5-small idle measured); bge-m3 check run once, under load.
- Cold-cache check timing; musl daemon size; the CI jobs themselves (`garden-encoder` with the
  new daemon behaviour) were not run.
- Daemon size shrink cause not analysed.
