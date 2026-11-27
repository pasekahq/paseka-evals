# E17 — Related-fact hints judged at night (implementation of E15)

Branch `feat/garden-reconcile-judge` on `main` `3779e958`, draft PR **pasekahq/ulei#280**. Not merged.
Worktree `encoder/ulei-judge-wt`. Labels: **[measured]** here on this host, **[CI]** from GitHub
Actions, **[estimate]** arithmetic stated next to it.

## 1. What was built (7 commits, in the plan's order)

| # | Commit | What |
|---|---|---|
| 1 | `dd434090` ADR-0096 + C7 0.13.0 + C9 0.13.0 | ADR (amends ADR-0046 §2, ADR-0047 §4/§6/§9/card 13, ADR-0078 §2/§5/§6, ADR-0087 §8). C7: `reconcile_take` (with `hint`), `reconcile_done` (+`JudgeStats`), `reconcile_review`, `reconcile_undo`, `Fact.conflict_note`, `DigestItem.note`, `Health.reconcile` (`ReconcileStats`). C9: `night.judge_max_usd` (0.5), `night.judge_batch` (25), `garden.edge.reconcile_min_cosine` "no longer read". Fixtures (19 valid/invalid), changelog, regenerated code. |
| 2 | `7113ac00` migration 17 | `reconcile_queue.state`, `reconcile_hint`, `reconcile_judged`, `reconcile_judgement` (audit), `reconcile_kept`, `reconcile_stats`; open cosine-made contradiction items → `withdrawn` (facts untouched, not re-judged). Test from a v16 store with a top-k item, an attribute item, a doubt and a decided item. |
| 3 | `6a45c722` hints | `search::nearest` (dense top-5 by stored vectors, ties by id, no threshold, no lexical fusion; lexical without a vector), `Edge::hint`, `edge::HINTS = 5`, `edge::HINT_WAIT = 3600 s`; worker dense hints; old key read + one stderr line; failed model check → facts hinted since back to `waiting`. Selection eval (frozen set + generator + test) and the `encoder.yml` step. |
| 4 | `2b94b569` garden judge side | `judge.rs`: take (lexical hints computed here, see §3 deviation 1), done (precedence contradiction > supersedes > first duplicate; supersede by source rank else contradiction; stale / not_applied; idempotent; per-item unit of work), review, undo (merge: copy of the new fact back + proof row `undone`; supersede: copy of the earlier fact back + kept slices closed; contradiction: item withdrawn; pair kept), counters; `search` conflict flags; digest note; daemon routes; health. |
| 5 | `953b9917` engine stage d | `night/judge.rs` + `judge.txt` (judge-v1): render by entity, batching, strict parse; separate budget; runs after a/c limits; split on max_tokens; retry once; stats to garden; report lines (counts only) and totals; dry run (take with `hint:false`); model id from the C4G route event; tool `garden_review`; `ci/night_run.py` stage d on real daemons. |
| 6 | `15ace4a2` docs | runbook §6, example config. |
| 7 | `d283c2ae` evals | `ci/reconcile_eval/judge-eval.jsonl` (419 cases), `ci/judge_eval.py` (qb gateway or OpenAI-compatible endpoint; `--self-test` in job `architecture`), golden prompt file shared with an engine test. |

88 files, +8,767 / −532.

## 2. Numbers taken

- **ADR-0096.** Drafted as 0093; `main` took 0093 (remote MCP, #267) within the hour, then 0095
  (hive_resolve, #275) while I verified; 0094 is held by open PRs #269 and #277. Renumbered twice
  (only my references; main's 0093/0095 untouched). Checked again right before the push.
- **Store migration 17** (main still at 16).
- **C7 0.13.0** (main 0.12.0), **C9 0.13.0** (main 0.12.0 since #266 merged). Additive minor bumps.

## 3. Deviations

1. **Lexical hints are computed by `reconcile_take`, not by the worker.** The first version hinted
   lexically in the worker (at once without an embedder). `ci/garden_run.py` (embedder off) then
   measured VmHWM **4,280–4,436 kB** (> 4,096 budget), `seedbed_done` p50 ×6 and one
   `sqlite_busy` on `propose` (the worker's write transactions starved the request path)
   [measured]. Batching in one transaction per second and `PRAGMA shrink_memory` did not bring
   RSS under the budget. Moving the lexical pass to the night's take keeps the daemon idle in
   lexical-only mode; the dense pass stays in the worker. `reconcile_take` therefore writes (hints
   only) unless `hint:false`, which the dry run sends — so a dry run's stage-d estimate covers only
   facts already hinted. Recorded in ADR-0096 §1 and the step-4 commit.
2. Failed content check of the weight file now only puts facts with dense hints computed since
   back to `waiting`; judged facts are not re-judged (ADR-0087 §8 re-queued cosine items; amended).
3. Contradiction precedence: all contradictions of one fact are recorded, then supersedes, then the
   first duplicate; a supersede the rank forbids becomes a contradiction. A merged hint that is
   itself merged in the same night makes the later verdict `stale` (not chased).
4. Judge stats (calls/failures/timeouts/tokens) travel to the garden in `reconcile_done.stats`
   (items may be empty), so all counters live in `health.reconcile`; per-run numbers are also in
   the night report.
5. A gateway timeout is counted (`judge_timeouts`) but still ends the run `failed`, as for the
   other stages.
6. `HINT_WAIT` and `HINTS` are constants, not C9 keys (owner: k = 5 as a named constant).
7. Review is exposed to agents as the engine tool `garden_review` (small step); **no undo tool**
   for agents (follow-up). The garden methods are not in `ulei-hive-mcp` (it serves hive tools).
8. Migration closes items as `withdrawn` (the existing internal status `digest`/`resolve` ignore),
   i.e. "deleted" from every surface, rows kept for history.

## 4. Tests and evals [measured]

- Local before push: `cargo fmt --check`, `xtask arch`, `module-map --check`, `adr --base`,
  `contracts --base`, `gen-contracts` (no diff), clippy `-D warnings` (whole workspace before the
  last garden change; garden/engine/contracts after), `cargo test --workspace --all-features`
  (all suites passed before the last change; garden/engine/contracts re-run after it and after the
  final rebase: pass), `cargo +1.89 check` (workspace, then garden/engine/contracts), `gen.py
  --check`, `judge_eval.py --self-test`, `ci/night_run.py` on debug binaries (all scenarios incl.
  stage d). The full workspace could not be re-run at the very end: the shared disk dropped to
  2.5 GB (other users' builds); I freed only my own target dirs.
- Selection eval (frozen E15 base set, 60 people, 1,785 earlier facts, 419 new, 299 related):
  recall@5 **fake embedder 0.599**, **lexical 0.629** (= E15's Python re-implementation),
  **e5-small 0.886** (kit int8 file, = E15) — floors 0.595 / 0.625, e5 ≥ 0.866 in `encoder.yml`.
- Judge stage unit tests: parse accept/reject (9 malformed shapes), render, batching; engine
  tests on the scripted gateway (by-entity call, verdicts + stats, malformed twice leaves facts,
  own budget, dry run, golden prompt); garden tests for every relation, precedence, idempotency,
  stale, refusals before any item, per-item rollback, undo of each kind, as_of, counters.

## 5. Binary sizes and budgets

Local musl builds use `gcc` for SQLite (no musl-gcc here), so absolute sizes differ from CI;
the delta is against `main` built the same way [measured], applied to CI's `main` [CI, run
45905528770].

| Binary | main local | branch local | delta | CI main | estimate | budget |
|---|---|---|---|---|---|---|
| ulei-garden | 2,708,224 | 2,843,392 | +135,168 | 2,732,800 | ≈2,868,000 | 3,145,728 (temp 3 MiB) |
| ulei-engine | 3,054,720 | 3,120,256 | +65,536 | 3,075,200 | ≈3,140,700 | 4,194,304 |

`ci/garden_run.py` on the branch binary [measured; main in brackets]: wchar per seed 46,476
[46,445], per processed 90,784 [90,813], control 92,027 [91,944], crowded 92,933 [92,867] (budget
131,072); VmHWM 3,724 / 3,756 kB [3,588–3,800] (budget 4,096; CI main 3,944 — the margin is thin
on CI); ready 7.3–7.7 ms [6.4–9.4 ms, host load 3–6] (budget 10 ms; CI main 1.9 ms); idle wake-ups 0.

CI [CI, budgets job of #280]: **ulei-garden 2,863,872 B** (budget 3,145,728; main 2,732,800),
**ulei-engine 3,144,832 B** (budget 4,194,304; main 3,075,200); garden wchar per seed 46,476, per
processed 90,784, control 92,027, crowded 92,933 (budget 131,072); **VmHWM 3,864 kB** (budget
4,096; main 3,944); ready 3.9 ms (budget 10 ms); pointers p50 3.1 ms, search p50 3.2 ms; idle
wake-ups 0; engine VmHWM 3,244 kB. All within budget.

## 6. CI status (head `d283c2ae`, one push)

Workflows started: CI, DCO, Encoder, Dependency review, plus code scanning (CodeQL). Assurance
was not triggered.

- **CI: success** — fmt, clippy, test (no flake, no rerun needed), msrv, deny, gitleaks,
  architecture (incl. `gen.py --check` and `judge_eval.py --self-test`), contracts, budgets,
  garden-eval, garden-onnx, garden-encoder, hive-py, aarch64, qb-contract, release (incl.
  `night_run.py` stage d), systemd-units, kill-scope, kill-reduced (kill-full skipped by design).
- **DCO: success. Dependency review: success.**
- **Encoder: success** — model, golden x86_64 and arm64; the new step reports
  `recall@5 e5-small 0.886` on both.
- **CodeQL: failure** — one alert `rust/hard-coded-cryptographic-value` at
  `crates/garden/tests/judge.rs:24`: the fake producer key `[0x5a; 32]` of the test garden. The
  same pattern in `tests/api.rs`, `tests/miss.rs`, `tests/eval_synthetic.rs` and `crates/core`
  tests was dismissed by the owner as "used in tests" (alerts #9–#21), and four more of that class
  are open on `main`. Not fixed, to avoid a second full CI run for a test-only false positive;
  the owner can dismiss it the same way (or I change the test in a later push if preferred).

Host note: the shared disk ran full twice during the work (other builds on the host). I removed
only my own build directories (`ulei-assure-wt/target`, a temporary `main` worktree); free space went
back to about 6–7 GB, then fell to 2.3 GB again from other processes by the end of the run.

## 7. Not verified

- **Judge accuracy** (needs a model). Command, with the owner's qb gateway:
  `python3 ci/judge_eval.py --gateway "$XDG_RUNTIME_DIR/qb.sock" --route small --out judge-eval.json`
  or with an OpenAI-compatible endpoint:
  `JUDGE_EVAL_API_KEY=… python3 ci/judge_eval.py --openai-url https://…/v1/chat/completions --model <name> --out judge-eval.json`
  (419 cases ≈ 60 calls; prints contradiction precision, silent-damage rate, recall per relation
  within the hints, supersedes/contradiction confusion, tokens).
- e5 recall on aarch64 / in the CI job itself until `encoder.yml` reports it.
- Real owner data (by rule); behaviour on entities with thousands of facts.
- Exact musl binary sizes (CI measures them).

## 8. Follow-ups

Day-time advisory hint to the proposing agent; an agent undo tool; removal of
`garden.edge.reconcile_min_cosine` from C9 next release; opt-in telemetry export (own ADR);
full re-judge (`--rejudge-since`); batching the worker's dense hints if a large backlog ever
starves request writes (the old cosine rule had the same one-per-tick pattern).
