# E13r: independent review of the garden daemon and embedding helper (branch spike/assurance)

Worktree: `<work dir>/ulei-assure-wt`, HEAD `e63952f`. I reviewed `git diff origin/main...HEAD` for `crates/garden`, the C9 key and the ADR-0047 and ADR-0071 §8–10 text. I did not review `crates/infer`. Line numbers refer to HEAD.

Probe crate (outside the worktree): `<work dir>/e13r/garden/` (`tests/probe.rs`, which takes `ulei-garden` as a path dependency).
Command: `cd <work dir>/e13r/garden && CARGO_TARGET_DIR=<work dir>/ulei-assure-wt/target nice -n 19 cargo test -j2 --test probe -- --nocapture --test-threads=1`.
Each probe asserts that the defect is present, so a passing probe confirms the defect.

## Findings

### 1. MAJOR: single-lane (ONNX) helper hands a timed-out call's late answer to the next caller, and the worker stores it as another fact's vector
- **Where:** `crates/garden/src/embed/pipe.rs:653-661` together with `:682-695`, `:806-819` and `:779-788`.
- **Defect:** a call that misses its deadline gives the `Wire` back to the lane at :659 and wakes waiters. It kills the helper only later, at :694, after `exited_within(EXIT_GRACE)` has polled for up to 200 ms.
  - In that window another caller can take the wire. `polled(true)` still finds the helper alive and unbroken, so its `Ask` is accepted into the empty `sync_channel(1)` buffer.
  - Meanwhile the pipe thread is still inside the first call's `round_trip`. When the late answer arrives, the pipe thread reads it against the *first* ask's count and dim and sends it on the shared `answers` channel.
  - The second caller receives that answer as its own. Nothing ties an answer to its request in single-lane mode (no id).
- **Scenario:** with the ONNX backend, a long bge-m3 query takes more than 5 s. That is the already-known slow regime; this finding is not about the slowness but about what it causes.
  1. The worker's passage is waiting in `take()`.
  2. The query times out. The worker's passage takes the pipe.
  3. The helper finishes the query a moment later. The worker gets `Ok([query vector])`.
  4. `put_vector` stores it under the fact (`worker.rs:494-495`).
  - Result: a permanently wrong vector, under the current model id, that is never recomputed.
  - The reverse direction (a passage timing out at 5 s while a query waits) gives a search the wrong query vector.
- **Status: CONFIRMED.** Test `single_lane_timed_out_answer_goes_to_the_next_caller` uses a 200 ms deadline and a script that answers the "slow" text after 300 ms and every other text at once with `[-1.0]`:
  ```
  A (query) = Err(Run("helper pipe: no answer within 200ms"))
  B (passage 'fact text', its own answer would be [-1.0]) = Ok([[1.0]]) after 311.548514ms
  test single_lane_timed_out_answer_goes_to_the_next_caller ... ok
  ```
- **Fix:** mark the helper broken (`lock(&self.broken)`) before returning the wire, and kill after the grace. Alternatively, have `run_pipe` stop after a timed-out ask: tag asks with a sequence number and drop answers whose sequence is not the caller's.
- **Lanes mode:** the same shape exists, with stale `Ok` left in `answers[0]` after a timeout. It is not reachable today because the request path is single-threaded and kills the helper before its next query, but it becomes live as soon as queries are concurrent.

### 2. MAJOR: dropping "vectors computed since the last passed check" leaves the reconciliation decisions made from those vectors
- **Where:** `crates/garden/src/store.rs:2049-2070` (`model_check_failed`); `edge.rs:583-597` and `:608-` (`unreconciled`, `reconcile_similar`).
- **Defect:** the worker reconciles a new fact as soon as it has a vector of the model. `reconcile_similar` deletes the fact's `reconcile_queue` row and may write a `contradiction` digest item from the cosines. A failed check later deletes those vectors as untrustworthy, but:
  - it does not re-queue the facts reconciled from them;
  - it does not withdraw the digest items they produced.
- **Scenario:** the weight file is corrupted on disk at T. Facts written after T are embedded with the broken model and reconciled against each other: they produce bogus `contradiction` items, or miss real ones.
  1. The next check, up to 24 h later, finds the corruption and drops the vectors.
  2. After recovery the facts are re-embedded but never reconciled again.
  3. The owner keeps the bogus items, and the missed contradictions are never raised.
  - ADR-0071 §8 claims the drop leaves "the rest of the index" correct. It is silent on derived state.
- **Status: PLAUSIBLE.** This follows directly from the code: `model_check_failed` touches only `fact_vectors` and `model_checks`.
- **Fix:** in the same unit of work, re-queue into `reconcile_queue` every fact whose vector is dropped, and mark or withdraw the open contradiction items whose new fact or rival lost its vector. At minimum, state the gap in ADR-0071 §8.

### 3. MAJOR: a transient bad verdict holds dense down for a whole `verify_interval` (24 h), and a failed check postpones the next one by 24 h
- **Where:** `crates/garden/src/worker.rs:343`, `:394-402`; `supervisor.rs:117-126`.
- **Defect:**
  - `Corrupted` and `Unusable` put the supervisor into `State::Corrupted` (`Due::Off`, no restarts). The only way out is a passed check, and the next one is scheduled `now + verify_interval`. There is no shorter re-check while held.
  - `Failed` (no verdict: the verify child was OOM-killed, missed its 300 s deadline, or the helper binary was being replaced) also schedules the next check 24 h out. Health shows nothing, so the residual window of §8 silently doubles.
  - `take_suspect` gives one immediate re-check. If that one is also `Failed` or `Corrupted`, the 24 h wait applies again.
- **Scenario:** the operator replaces the model with `cp` (no runbook says not to; only a doc comment in `native.rs:50-52` does).
  1. `cp` truncates and rewrites the same inode. While it copies, the helper's mapping can SIGBUS, or a restart is refused as corrupted.
  2. The immediate check sees a partial file: `Corrupted`. Every vector since the last passed check is dropped, and dense goes down.
  3. `cp` finishes a second later, but dense stays down for 24 h unless someone restarts the daemon.
  - A transiently missing file during a deploy gives the same 24 h outage via `Unusable`.
- **Status: PLAUSIBLE.** Certain from the code paths named above.
- **Fix:** while held, or after `Failed`, re-check on a short backoff (for example 1, 2, 4 … up to `verify_interval` minutes). Add a runbook line: replace the model only by rename (as `convert` does).

### 4. MINOR: a crash the query lane causes is charged to the innocent passage in flight; three such crashes skip the fact for good
- **Where:** `crates/garden/src/embed/pipe.rs:682-696`; `worker.rs:476-482`; `store.rs` `PASSAGE_TRIES = 3`.
- **Defect:** with lanes, the helper's own death (any signal but 9, or any exit code) during a passage is classified `Run` and counted by `passage_failed`, whichever lane caused it. The F3 fix covers only SIGKILL.
- **Scenario:** a query text that makes the helper abort or panic arrives three times while the same passage is in flight. That passage reaches `PASSAGE_TRIES` and is skipped permanently under this model (only one stderr line; see finding 7).
  - The same applies when the OOM killer's victim takes more than 200 ms to become a zombie: `exited_within` returns `None`, and the passage is counted.
- **Status: CONFIRMED.** Test `a_query_that_crashes_the_helper_is_counted_against_the_passage_in_flight` uses a lanes script that never answers the passage and SIGABRTs itself on a query:
  ```
  query = Err(Run("helper pipe: the helper closed it"))
  passage = Err(Run("helper pipe: the helper closed it"))
  test ... ok      (asserts the passage got EmbedError::Run, i.e. counted)
  ```
- **Fix:** when a fault ends the pipe while a call is in flight on the other lane, return `Down` (uncounted) for a passage unless the passage is the only call in flight. Equivalently, count a passage failure only when the query lane was idle.

### 5. MINOR: a SIGKILL-ed helper is never charged, so a passage that reliably gets the helper OOM-killed blocks all indexing forever
- **Where:** `crates/garden/src/embed/pipe.rs:408-413`, `:687-692`; `worker.rs:478`; `store.rs` `missing()` ordering.
- **Defect:** the F3 fix makes any SIGKILL `Down` and never counts it. `missing()` orders by fewest failures, then `seq`, so the same passage comes first after every restart.
  - If that passage deterministically pushes the helper over a cgroup `MemoryMax`, the helper is restarted every ≤ 60 s forever.
  - No later fact is indexed. Health stays "ready" most of the time.
- **Status: PLAUSIBLE.** Inputs are capped at 512 tokens, so memory per passage is bounded. The case needs a tight limit, but the e2e scenarios show limits as low as 96 MB.
- **Fix:** count consecutive uncounted kills on the same passage, and after N kills either count one failure or put the passage behind the others.

### 6. MINOR: the content check verifies the path, not the file the helper has mapped
- **Where:** `crates/garden/src/embed/check.rs:50-56`; `worker.rs:353-366`.
- **Defect:** after a rename-replace with the *same* digest (for example a redeploy of the same model), `verify` passes on the new inode. The running helper still maps the old, unlinked inode, so the digest comparison sees no change and does not renew.
  - From then on the check says nothing about the bytes the helper actually serves, until the helper restarts for some other reason.
  - The opposite case is harmless (a corrupted new file drops vectors that were good, which is conservative).
- **Status: PLAUSIBLE.**
- **Fix:** record the (dev, ino) the helper opened, from its ready line or `/proc/<pid>/map_files`. Renew the helper when the path's (dev, ino) differs, or verify `/proc/<helper pid>/map_files/...` instead of the path.

### 7. MINOR: `health` reports `dense: ready` while dense covers only part of the store
- **Where:** `crates/garden/src/serve.rs:765-775`; `api.rs:96-104`.
- **Defect:** health exposes only up/down. It does not show:
  - facts without a vector of the current model (after a model swap, or after a corrupted-check drop, re-embedding takes hours on the 1 GB host);
  - passages skipped for good (`PASSAGE_TRIES`), visible only as one stderr line;
  - the last check's verdict or time (a `Failed` check is invisible).
  
  `search` answers `lexical_only: false` in all of these states, so callers cannot tell a partial dense side from a full one.
- **Status: PLAUSIBLE.**
- **Fix:** add counts to `health`: `vectors_missing`, `passages_skipped`, and `last_check {at, verdict}`. This is a C7 additive change.

### 8. MINOR: helper-declared `dim` is unbounded
- **Where:** `crates/garden/src/embed/pipe.rs:109-113`, `:859`.
- **Defect:** `Identity::parse` accepts any `dim > 0`, and `read_vectors` allocates `count * dim * 4` unchecked.
  - A garbage ready line with `dim` near `usize::MAX / 4` panics in debug builds (overflow) and wraps in release, which returns fewer vectors than asked. In lanes mode the panic kills the reader thread silently; callers then hit their deadlines (300 s for passages).
  - A `dim` of 10^8 makes the daemon try to allocate 400 MB per call, which is fatal on 1 GB.
  - The helper is our own binary, so this matters only for "garbage from the helper", which was in the review scope.
- **Status: PLAUSIBLE.**
- **Fix:** cap `dim` (for example at 8192) in `Identity::parse`, and use `checked_mul` in `read_vectors`.

### 9. MINOR: whether the content check exists is decided once, at start
- **Where:** `crates/garden/src/serve.rs:126-130`; `main.rs:62`.
- **Defect:** `check()` looks for `model.ulei-infer` only at daemon start.
  - A daemon started on an ONNX directory whose helper later restarts on a weight file put there (auto backend) runs `native` with no content check until the daemon restarts.
  - Conversely, after `Unusable` because the operator switched to ONNX, dense stays down until a check passes, and none ever will. Only a daemon restart helps.
- **Status: PLAUSIBLE.**
- **Fix:** decide per helper start, from the ready line (for example `"check": true` for native), not from the directory at daemon start.

## Checked and found sound
- Lanes framing: ids are unique; an answer with an unknown id or the wrong shape ends the pipe; refusals keep the pipe in step; the writer and reader threads cannot deadlock against the helper; at most one request per lane, so no unbounded queues; lines are bounded at 64 KiB; reaping on drop and on start failure is correct.
- Migration 15: the `ADD COLUMN` with a constant default is O(1) on a large store; it runs in the one migration transaction with `user_version`, so it is idempotent; an older binary refuses a newer schema. That refusal is a rollback cost, but it is existing policy.
- `computed_at` against clock steps: in all sequences I traced, `computed_at >= checked_from >= stored passed_at`, including across restarts and a backward step; `>=` in the delete makes the same-second case conservative.
- Model identity: name plus content digest in the model id; `Matrix::nearest` and `stored_nearest` filter by model; `drop_other_vectors` on a change. I found no mixing of two models in one index. The exception is an in-place write over the mapped file, which is unsupported and covered by finding 3.
- Degradation: every helper-down path in `Hybrid::retrieve` falls back to lexical with `lexical_only: true`, and `dense_error` carries the reason.
- `setpriority` only raises the thread's own nice value; the helper's stdin and stdout carry no input from outside the daemon.

## Coverage
- **Read fully:** `embed/pipe.rs`, `embed/supervisor.rs`, `embed/check.rs`, `embed/digest.rs`, `embed/native.rs`, `worker.rs`, `bin/ulei-garden-embed.rs`; the `store.rs` diff (migration 15, `put_vector`, `model_checks`, `model_check_passed`/`model_check_failed`, `copy_vectors`) plus `missing`, `passage_failed`, `drop_other_vectors`, `migrate`; the `main.rs`, `serve.rs`, `search.rs` and `embed/mod.rs` diffs; `api.rs` 80-150 (retrieve, dense_state); ADR-0071 §8–§10; the ADR-0047 diff; the C9 schema entry; `tests/scripted/mod.rs`.
- **Skimmed:** `embed/onnx.rs` diff; `edge.rs` `unreconciled` and `reconcile_similar`; `matrix.rs` (`is_of`, `nearest` filter); `serve.rs` health and schedule parsing; the test names in `tests/worker.rs`, `embed_pipe.rs`, `serve.rs`, `embed_verify.rs`; `garden-eval.rs` use of `index_missing_where`.
- **Not looked at:** `crates/infer`; the bodies of `tests/embed_native.rs`, `embed_convert.rs`, `embed_backends.rs`, `tiny_bert`; fuzz targets and CI scripts (`ci/garden_e2e*.py`, `assurance.yml`); `xtask` changes; `docs/runbooks/hive-cutover.md` (I only grepped it for model-install instructions and found none); the C7 contract; ADR-0072 and ADR-0073.
- **Test gaps** (no existing test would catch these):
  - finding 1: no test calls a single-lane helper from two threads across a timeout;
  - finding 4: the cross-lane crash test exists only as my probe;
  - findings 2 and 3: none;
  - `read_vectors` with a hostile `dim`: none.

## Resolution (branch `spike/garden-review-fixes`, draft PR pasekahq/ulei#249, base `spike/assurance`)

Worktree: `<work dir>/ulei-fix-wt`. Each fix has a failing test commit first, then the fix commit.

### Finding 1: resolved
- **Fix** (`b0d13c6`): `Helper::mark_broken` runs right after the exchange returns. On `Broken`, `Shared` or `Undelivered` it sets `broken`, and this happens before the single pipe is given back (`lock(lane).wire = Some(wire)`) and before the lanes' `busy`/`end` guard is released.
  - So it also comes before `exited_within(EXIT_GRACE)`.
  - The next caller's `polled(true)` sees the fault and gets `Down`. It never sends on the stale pipe.
  - No sequence numbers.
  - A SIGKILL from outside still overwrites the reason with "the helper was killed (...)".
- **Tests** (`320841f`): `a_late_answer_of_a_timed_out_call_never_reaches_the_next_caller` is the probe inverted: the passage gets an error or `[-1.0]`, never `[1.0]`. `with_lanes_a_late_answer_of_a_timed_out_query_never_reaches_the_next_query` covers lanes: a stale `Ok` was left on the query lane, and a second query 320 ms in took it. Both failed before the fix and pass after.

### Finding 2: resolved, with one residual case documented
- **Traceability with the existing schema.** Reconciliation writes its contradiction rows with `status='queued'`, `reason='contradiction'`, `fact_id` = the reconciled fact, `conflicts_with` = the rival, and `created_at`.
  - The edge's own contradictions leave `fact_id` NULL while queued, so the two kinds can be told apart.
  - The window is `created_at >= passed_at`.
  - Which facts went through the queue can be read from an `accepted` proposal row with `reason IS NULL`, for a fact with no attribute and not secret.
  - The original candidate is gone once a fact is reconciled: `reconcile_queue` deletes its row and `close` nulls `edge_proposal.candidate`. A withdrawn item's fact keeps the item's own candidate. Other facts get a candidate rebuilt from the fact: text, entity id, source, times, TTL, confidence, domain and privacy. The rebuilt candidate only appears on a digest item, and `settle` only parses it.
- **Fix** (`078b550`): `withdraw_reconciled`, called in the unit of work of `model_check_failed` before the `DELETE`, does three things:
  1. It withdraws matching open items: status `withdrawn`, `resolved_at`, candidate cleared. They leave the digest, and `resolve` answers them `not_open`.
  2. It re-queues their facts, while current.
  3. It re-queues every current reconciled-queue fact whose vector is dropped.
  - It uses two linear scans plus hash sets, with no per-row scan of `fact_vectors`.
  - No migration. `withdrawn` is a new value in a column without a CHECK.
  - Recorded in ADR-0071 §8 and `crates/garden/AGENTS.md`.
- **Test** (`acf9a62`): `tests/edge.rs::a_failed_model_check_withdraws_the_reconciliation_made_from_the_dropped_vectors` covers:
  - an item from before the window that stays;
  - an item whose fact's vector is dropped;
  - an item whose rival's vector is dropped (its fact's vector is kept);
  - a fact with no rival;
  - the queue contents and candidates after the drop, and `not_open` on resolve;
  - after recovery, each contradiction raised again exactly once.
- **Not covered (needs schema).**
  - A fact reconciled in the window from a kept vector against a rival with a dropped vector, where the weighing wrote no item (a missed contradiction) and the rival is not itself a queued fact. Nothing records when a fact was reconciled. Needed: the time of each reconciliation, for example `reconcile_queue.done_at` with rows kept and the queue reading only `done_at IS NULL`. The drop would then re-queue every fact with `done_at >= passed_at`.
  - The reverse: a fact reconciled under an earlier model whose current-model vector was computed in the window is reconciled again. This can duplicate an item still open from that earlier reconciliation.

### Finding 4: resolved
- **Fix** (`8dea82a`): new `Fault::Shared`.
  - `Pending::end(why, answered)` counts the calls in flight when the fault came, including a lane whose garbled answer was already taken. With two in flight, both calls fail as `Shared`.
  - `Helper::broke(why, ambiguous)` keeps the outside-SIGKILL exemption. A `Shared` fault on a passage is `Down`, not counted. On a query it is `Run`, as before.
  - Faults with only the passage in flight stay `Run`.
  - One conservative race: a query that arrives just after a passage-only crash, before the reader sees EOF, makes that crash ambiguous, so it is not counted.
- **Test** (`df78bd6`): `with_lanes_a_crash_while_a_query_is_in_flight_too_is_not_charged_to_the_passage` is the probe inverted (the passage is `Down`), plus a lanes passage-alone SIGABRT that stays `Run`.

### Finding 8: resolved
- **Fix** (`46ac241`): `pipe::MAX_DIM = 4096`. `Identity::parse` accepts only `1..=MAX_DIM`; any other value is `StartError::Malformed`. `read_vectors` computes `count * dim * 4` with `checked_mul`.
- **Tests** (`50b80b4`):
  - `a_ready_line_with_a_vector_length_out_of_bounds_is_malformed` checks 0, 4097, 10^8 and 2^62 (each refused, helper reaped), and that 4096 is accepted.
  - `embed::pipe::tests::an_answer_whose_size_overflows_is_refused` is a unit test that used to panic with an overflow.

ADR-0071 §10 has a summary bullet (`94ae740`).

## Resolution, second part (branch `spike/garden-review-fixes-2`, draft PR pasekahq/ulei#254, base `spike/garden-review-fixes`)

Worktree: `<work dir>/ulei-fix2-wt`. Each fix has a failing test commit first, then the fix commit. No migration. Contract: C7 0.8.0, additive (four optional `Health` fields). ADR-0071 now affects `contract:C7`. Its §10 gets a bullet list, and §8 states the short retry.

### Finding 3: resolved
- **Fix** (`19a9c81`): after a check that does not pass (corrupted, unusable, or no result), the next check comes after `worker::CHECK_RETRY` (60 s).
  - The wait doubles with each further such check, up to `worker::CHECK_RETRY_MAX` (1 h), and is never longer than `verify_interval`.
  - A passed check resets the backoff and goes back to the interval.
  - Every check is recorded for `health` (`model_check`, so `no_result` is visible).
  - A corrupted verdict while dense is already held prints the count line only when it drops a vector.
  - The operator line "replace a model file only by renaming a complete file into place, never by copying over it" is in `docs/runbooks/garden-gold.md` §8. That keeps it out of the README, which `spike/infer-review-fixes` changes.
- **Tests** (`313f01f`):
  - `a_held_down_dense_side_is_checked_again_after_1_2_4_minutes_up_to_an_hour` checks the backoff 60, 120, ... 1920 s, then 3600 s twice.
  - `a_check_without_a_result_is_tried_again_after_a_minute_doubling_and_a_passed_one_resets_it`.
  - Four existing tests change only their expected due times: the first-tick test, the corrupted test, the restart-refused test and the unusable test.

### Finding 5: resolved (never skipped, deferred)
- **Fix** (`1a029c7`):
  - `Helper::embed_passages_traced` returns whether the failure was an outside SIGKILL that met this call in flight. A call that never reached a helper already down does not count.
  - The worker counts such kills in a row on one passage. The third (`DEFER_KILLS`) puts the passage behind the others for 300 s (`DEFER_FIRST`).
  - A kill on a later try doubles the wait, up to 6 h (`DEFER_MAX`). One stderr line, without the text.
  - A vector or a counted failure ends both the count and the deferral. A new helper model forgets them all.
  - `Store::missing_vector_skipping` picks the first passage that is not waiting. The earliest deferral end is a worker deadline.
  - The state is in memory. `health.passages_deferred` shows it.
- **Test** (`d127a24`): `a_passage_the_helper_is_killed_on_three_times_running_waits_behind_the_others` uses a script that runs `kill -KILL $$` on the poison passage. It checks the order of passages sent, the deadlines 300 s and then 600 s, the health counts, and that the passage is never skipped.

### Finding 6: resolved
- **Fix** (`38869f6`): files are compared by `check::FileId` (device, inode, length).
  - `EmbedderSettings::start` records the file the helper maps (`Helper::with_file`), if it is the same file at the path before the start and after the ready line.
  - The worker looks at the path before and after each check (`Worker::with_check_file`). A change during the check gives `no_result`.
  - A passed check first records the verified file in the supervisor (`Supervisor::verified`), then restarts a ready helper that maps another file.
  - `Supervisor::restart` stops and holds a helper that maps a file other than the verified one (held like a corrupted file, checked at once). Such a helper never serves from an unverified file after a swap.
  - Corrupted, unusable and not-applicable verdicts forget the verified file.
  - With no file verified yet, a restart onto a file other than the previous helper's is checked at once but not held.
- **Tests** (`6d233da`):
  - `a_file_of_the_same_content_renamed_over_the_model_restarts_the_helper_on_it`.
  - `a_helper_restarted_onto_a_file_changed_since_its_last_check_serves_nothing_until_it_verifies`: no passage reaches the new helper before the check passes, and a corrupted verdict holds dense down.
  - `a_file_replaced_while_it_is_checked_gives_the_check_no_result`.

### Finding 7: resolved
- **Fix** (`945cb29`, plus the deferred count in `1a029c7`): C7 0.8.0 adds optional `Health` fields.
  - `vectors_missing` and `passages_skipped` come from `Store::vector_gaps`. The model is the ready helper's, or the resident matrix's while the helper is down. Both fields are absent while dense is off.
  - `passages_deferred`.
  - `model_check`: `at`, `result`, `detail`.
  - `dense`, `dense_error` and `lexical_only` keep their meaning. The contract text, CHANGELOG, fixtures (one valid, one invalid) and the generated code are updated.
- **Test** (`bdc09c1`): `health_counts_the_versions_without_a_vector_the_skipped_passages_and_the_last_check`. The `serve.rs` health literal with dense off now asserts the new fields are absent.
- **Not changed:** `lexical_only` stays false while dense is up but partial. That matches C7 ("true when the dense side is down"), and callers that need coverage now have it in `health`. Also, with the embedder disabled (`dense: off`) searches answer without `lexical_only` although they are lexical. That is consistent with the contract text but arguably misleading; I did not change it.

### Finding 9: resolved
- **Fix** (`ee86130`): `EmbedderSettings::check` always gives the worker a check that decides at each run.
  - With only the ONNX model in the directory, the check returns `Verdict::NotApplicable`. The worker then ends a hold left by an earlier verdict and restarts the helper. `health` shows no check, and the next check is due after the interval.
  - With the engine's file, the check runs verify.
  - With neither file, verify finds the directory unusable, as for F5.
  - At start, `EmbedderSettings::runs_engine` still decides whether a corrupted refusal or a failed check on record starts the daemon lexical-only. `main.rs` moved that block into `hold_after_a_failed_check`.
- **Tests** (`ebca71b`):
  - `embed_verify::the_daemons_check_follows_the_model_directory_at_every_run`: ONNX, then the engine file, then neither, with the real helper.
  - `a_dense_side_held_for_an_unusable_file_comes_back_when_the_directory_needs_no_check`.
  - `serve::a_helper_lost_after_the_start_...` now gives its scripted helper an ONNX directory. A directory with no model at all is now checked, which would add a `check:` line to the stderr it compares.

### Helper request size (engine review F6(b)): resolved
- **Fix** (`4a35663`): `pipe::MAX_REQUEST` = 8 MiB. `read_request` reads at most that much of a line and skips the rest up to the newline without keeping it.
  - `serve` (no lanes) answers `{"error": "request: a line longer than 8388608 bytes"}` and stays in step.
  - `serve_lanes` cannot answer without the line's id, and an answer without an id ends the daemon's pipe anyway. So it returns an error after the passages already read, and the helper prints `ulei-garden-embed: pipe: a request line longer than 8388608 bytes` and exits 1.
  - No protocol change.
- **Daemon side, worst case:** one text per request.
  - A query comes from a search body of at most 1 MiB.
  - A passage is `"<entity name>: <fact text>"`. The name and the text can come from two different bodies, so at most about 2 MiB.
  - serde_json writes each character in its shortest JSON form, never longer than the body's own encoding (control characters are `\u00XX` or a two-byte escape in both; non-ASCII is raw UTF-8), so the expansion factor relative to the bodies is at most 1.
  - The longest daemon line is about 2 MiB plus 60 bytes, a quarter of the bound. `index_missing` (garden-eval) batches several texts per request; it is not the daemon, but a batch of many maximal texts could exceed 8 MiB.
- **Tests** (`c3b6556`): `serve_refuses_a_request_line_over_the_bound_and_answers_the_next_one` and `serve_lanes_ends_on_a_request_line_over_the_bound` (unit tests in `embed::pipe`).

### Docs
- `b248926`: ADR-0071 §10 bullet list and the §8 schedule sentence.
- The garden `AGENTS.md` describes the retry, `health` fields, deferral, file identity and per-run decision. It was updated in the fix commits, away from the paragraph PR #248 edits.
