# e16: the encoder stack rebased onto main as one chain

Date 2026-11-26. Clone `ulei/`, work in the new worktree `ulei-rebase-wt/` (local branches `rb/n/*` = pushed heads, `rb/o/*` = the stack after the first renumbering, before the rebase). Other agents' worktrees untouched.

## Result

- Pushed (force-with-lease against the fetched heads, bottom-up): the ten branches below. The chain is linear on `main` c99086f: `main` ← #215 ← #216 ← #223 ← #244 ← #245 ← #251 ← #249 ← #254 ← #248; #214 on `main` alone. PR bases re-pointed: #249 → `spike/infer-review-fixes`, #248 → `spike/garden-review-fixes-2` (REST `PATCH pulls/N`; `gh pr edit` fails on a missing `read:org` scope of the token). Titles and bodies updated (numbers, stale "architecture is red" notes removed, a "Rebased 2026-11-26" paragraph appended). All still drafts; nothing merged, closed or reopened.
- **main has since moved to 676fd3e** (#258, engine only: set_model tool, an edit to ADR-0016). `git merge-tree` of it with the top is clean, no ADR/migration/contract overlap; per instructions not re-pushed.

| branch (PR) | old head | new head | commits in PR |
|---|---|---|---|
| `adr/0070-hardware-profiles` (#214) | edcfa90 | 99e8a4d | 3 |
| `adr/0071-encoder-engine` (#215) | c092115 | ac89007 | 3 |
| `spike/encoder-e5-small` (#216) | a83b827 | ae6947f | 42 |
| `spike/garden-model-verify` (#223) | fce1c1e | 6e4a276 | 5 |
| `spike/garden-query-lane` (#244) | 2d00205 | 3630e54 | 4 |
| `spike/assurance` (#245) | e63952f | a28901f | 45 |
| `spike/infer-review-fixes` (#251) | 1fcbfae | df24196 | 11 |
| `spike/garden-review-fixes` (#249) | 94ae740 | 2cfb1fa | 9 |
| `spike/garden-review-fixes-2` (#254) | b248926 | c1a779d | 13 |
| `spike/garden-index-starvation` (#248) | 62e7c6d | 602b059 | 11 |

Backup tags (local only, not pushed): `backup/20261126/<branch>` for all ten branches plus `backup/20261126/main` (7c6e645).

## Numbers taken

- ADRs: library crate class keeps **0072** (main's ADR-0073 text confirms 0070 to 0072 were held for #214 to #216). Main had grown 0082 and 0083 since the scout; then open PR #259 (hotfix, `0084-owner-images-reach-the-model.md`) claimed **0084**. Final: hardware profiles **0085** (#214), encoder engine **0086** (#215), fuzz crate **0087** (#245). (The first push-ready pass used 0084 to 0086; it was renumbered once more before the push when #259 appeared.)
- Garden store migration: **16** (main's places bed is 15).
- Contracts: **C9 0.11.0** (main 0.10.0; additive `garden.schedule.verify_interval`), **C7 0.12.0** (main 0.11.0; additive Health fields). Open PR #256 bumps C7 to 0.11.1 (patch): no clash, but whichever lands second needs its CHANGELOG entry ordered.

## How the renumbering was done

1. `git filter-branch` over the original stack (all ten refs, range above the merge-base 3d9e71e, where no `ADR-007x` existed at all): file renames plus `ADR-0070/0071/0073` and the file slugs in every tree and commit message. Verified: the old and new diffs differ only in those substitutions. The same filter replaced the sign-off `q <vladiclav.me@gmail.com>` of the six owner commits (#214, #215) by the full name; the author stays `q`.
2. Rebase onto main of that renamed stack, so main's lines were never touched by a substitution.
3. After the rebase, two more filter passes restricted to our files: `C9 0.8.0`→`0.11.0`, `C7 0.8.0`→`0.12.0`, `migration 15`→`16` in ADR-0086/ADR-0047's added lines and in commit messages; then 0084/0085/0086 → 0085/0086/0087 (main has no `ADR-008[4-7]` strings; checked).
4. Check on the final top: `git diff gh/main...top` adds no line with `ADR-0070/0071/0073`; every removed main line is either the same as in the original stack or one of the resolutions listed below.

## Conflicts that needed judgement

- `Cargo.toml`, `AGENTS.md` crates table: union; class-2 row keeps main's `hive-mcp,priv` and gets our "and on library crates that list it in their `users`"; lib row renamed `crates/infer` at the rename commit.
- `Cargo.lock` (rename commit): took main's, `cargo metadata --offline` re-resolved (only ulei-encoder→ulei-infer changed). `module-map.md` and `crates/contracts/src/generated/*`: always regenerated (`xtask module-map`, `xtask gen-contracts`), never merged.
- `ci.yml` / `ci/budgets.sh` (E6): our native musl helper build kept; budgets step name and the argument list extended after main's hive-mcp and priv; our `embed_native` became positional **`${13}`**. Note: budgets.sh now emits 12 `::notice`s (main already had 11; GitHub keeps 10 per step), so the native helper's notice is not visible as an annotation (the log line and the size/static checks still run).
- `store.rs`: our migration appended after main's places bed, as the 16th. Tests: 10 `schema_version() == 15` → 16; our test of an "older store" renamed `version_15_store_keeps…` and downgrades to 15 (bed kept); main's `version_14_store_gains_the_places_bed…` now also drops our column/table (else migration 16 fails on re-run).
- `crates/garden/src/main.rs`: main's `serve(&Settings)`; our `lexical_only()` and later `hold_after_a_failed_check()` kept, corrupted-start logic unchanged inside the new signature; imports merged (`serde_json::Value`, `places_import`, `StartError`, `StoreError`).
- `serve.rs` imports (`KeyError` from main + `ENGINE_FILE, ONNX_FILE`), `worker.rs` imports (`FileId, Look` from #251 + `lower_this_thread` from #248), `crates/garden/README.md` (main's release/places sections + our "replace the weight file by rename" paragraph): both intents kept.
- `tests/serve.rs`: union of main's journal/forget tests and ours; the union dropped one closing brace (fixed in the commit that caused it).
- **ADR gate fix**: `Affects:` of ADR-0072 now lists `dep:ulei-infer, dep:serde_json, dep:rustix` (folded into the rename commit of #216).
- **Clippy `too_many_lines`** in `Server::dispatch` (main's three places methods + our Health fields = 105 lines): the Health arm moved into `Server::health()` in the #254 commit that first crossed the limit; the three later commits that touch Health were re-applied onto it.
- `assurance.yml`: `GARDEN_BASE` dc33d0d → **7c6e645** (main the stack was first rebased on; its garden is identical to c99086f's). Otherwise the garden mutants would have mutated all of main's new garden code, and the upgrade fixture would have been schema 14. `ci/garden_e2e.py` upgrade check is now "schema 15 -> 16". The historical "lines changed since dc33d0d" sentence in ADR-0086's measurements was left as a record.
- Siblings into a chain (#251 → #249 → #254 → #248): only the README and the `worker.rs` imports conflicted; CHANGELOG C7 entries re-resolved to 0.12.0 at each step.

## Semantic interactions with main's new features

Checked by reading main's garden diff since the merge-base and by the test suites. Main's garden changes (places bed, places import, history weight in search, night gardener's C7 methods, forget queue) do not touch embedding, vectors or the helper. The night gardener writes facts through C7 and the worker embeds them like any fact. Memory import and the forest live in `ulei-memory` (no garden embedder). Not changed by the stack: main's release (ADR-0075) still ships the glibc ONNX helper, and the native musl helper is built and budgeted in CI but not released (E7 open). Doubtful only in an operational sense: an existing places-bed store (schema 15) gets migration 16 (`computed_at` = 0 for its vectors, i.e. trusted): intended.

## Local verification (all on this host)

- Every PR head (and #214): `Cargo.lock` matches manifests (`cargo metadata --locked`), `cargo fmt --check`, `xtask arch`, `module-map --check`, `xtask adr --base <its PR base>`, `xtask contracts --base <its PR base>`: all ok after the final renumbering. `cargo clippy --workspace --all-targets --all-features --locked -D warnings` ok on every head (run before the last renumbering, which changed only docs, comments and xtask strings; `xtask` clippy and tests re-run after it: ok).
- Top: `cargo test --workspace --all-features --locked`: 128 suites, all ok (including the real hive tests and `ulei-garden --features native`). Garden tests with `native` also ran at #223, #244 and #254 heads. `fuzz/Cargo.lock` and `fuzz/replay/Cargo.lock` resolve `--locked`.
- DCO: every commit carries `Signed-off-by: Vladislav Meshkorudnyj <vladiclav.me@gmail.com>`. No AI attribution in commits or PR bodies; no absolute home paths added.
- Intermediate commits: not compiled one by one (one known: an intermediate commit of #254 has a rustfmt diff in `embed/pipe.rs` that the original stack fixed later; heads are clean).

## CI

**Not yet run on the final heads; to be rerun by the lead.** The push triggered CI/Encoder/DCO/CodeQL on all ten PRs, plus Assurance (push trigger on `spike/assurance`: fuzz + garden mutants) and an Assurance e2e dispatch I started on the top. The coordinator cancelled all of them (runners blocked the organisation), including at the end the kept CI 45882637425 and Encoder 45882637328 on the top. Per-PR green on intermediate branches is **waived** (the top contains everything). Before the cancellations, jobs finished as:
- #214, #215: all 23 checks passed (architecture included).
- Top (#248, run 45882637425): fmt, clippy, deny, contracts, kill-scope, aarch64: success; Encoder: model success, goldens cancelled.
- Genuine failures across all runs (cancellations excluded, checked job by job via the API): one, `test` on #254 (run 45882634643): `crates/channels` `an_answer_with_three_media_tags_…` panicked in `fake_bot_api.rs:231`. This is the known flaky fake-bot timeout; the stack does not touch `crates/channels`.
- Earlier partial results showed architecture passing on #216, #223, #244, #245 and #251 (the numbering gate is fixed). #245's encoder goldens (x86_64, arm64, macOS) passed on a28901f, so the bit-exact reference vectors are unchanged.
- Assurance e2e: not run (dispatch cancelled; the coordinator will schedule it). Known pre-existing failure to expect: `index_query` "helper dirty memory while embedding".

To do by the lead: rerun CI 45882637425 and Encoder 45882637328 on the top (`gh run rerun <id>`), then e2e when the runners are quiet.

## Proposal: narrow the triggers (not pushed)

1. `assurance.yml`: delete the TEMPORARY `push:` trigger (branches `spike/assurance`, path `ci/assurance.trigger`). A force-push of a rebased `spike/assurance` fires it (it did here: fuzz + mutants). `workflow_dispatch --ref <branch>` already works on branches (used earlier today), so the trigger is not needed. Its header comment already says "Remove before merge".
2. `encoder.yml`: run on pull requests only when they target `main`, and keep the costly macOS golden off PRs:
   ```yaml
   pull_request:
     branches: [main]
     paths: [...]
   ```
   and on the `golden` matrix entry `macos-15`: `if: github.event_name != 'pull_request'` (main pushes and dispatch still cover it).
3. Optional, for stacked drafts in `ci.yml`: skip the heavy jobs (budgets, systemd-units, kill-*, release, garden-*) when `github.event.pull_request.draft && github.base_ref != 'main'`, keeping the cheap checks (fmt, clippy, architecture, contracts, dco). `concurrency` per ref already exists and does not help here (ten different refs), so the draft/base condition is what saves runners.

## Recommendation for the merge

Main's history mixes merge commits ("Merge pull request #N", pipeline PRs) and squash commits ("Title (#N)", single-commit PRs). For a 143-commit stack, use **merge commits** (`gh pr merge N --merge`): squashing would break the stack (each later PR would replay its parent's commits) and lose the per-step history the ADR cites.
Order and steps:
1. Optionally rebase the chain onto current main again (676fd3e, clean) so CI runs once on the exact merge base; then rerun CI + Encoder on the top only.
2. #214 any time (one ADR, independent).
3. Mark #215 ready, merge with a merge commit. GitHub retargets #216 to `main` when `adr/0071-encoder-engine` is deleted (or `PATCH base=main`). Repeat bottom-up: #216, #223, #244, #245, #251, #249, #254, #248, each ready → merge commit. The heads are already in the chain, so each merge is a fast diff with no new conflicts. Alternative with one CI run: retarget #248 to `main`, merge it with one merge commit; GitHub then marks the lower PRs merged as their heads become reachable. This is faster, but the history gets one merge for nine PRs.
4. Before #245 merges: remove the temporary push trigger from `assurance.yml` (item 1 above). After merging: run the assurance e2e from `main` (dispatch then works normally).
5. Watch for #259 (ADR-0084, C6) and #256 (C7 0.11.1): whichever lands after the stack needs only a CHANGELOG order fix, no renumbering.

## Addendum: one PR into main (owner's new plan, later on 2026-11-26)

- Backup: `backup/20261126b/spike/garden-index-starvation` (602b059).
- Main moved twice during the work (#256 C7 0.11.1, #260 ADR-0084, then #259 ADR-0085). Final base **df6ccd7**. Final head of `spike/garden-index-starvation`: **ac25276** (147 commits: #214's three, the 143 of the chain, one new commit narrowing the workflow triggers). Only this branch was pushed (lease against 602b059). PR #248 is retargeted to `main`, its title and body describe the whole work, and it is still a draft. After the push only CI, Encoder, DCO, CodeQL and Dependency review started; no Assurance.
- **Numbers (final):** ADR-0072 library crate class, **ADR-0086** hardware profiles, **ADR-0087** encoder engine, **ADR-0090** fuzz crate. Main holds 0084 and 0085; open #261 holds 0088 and 0089. Migration 16; C9 0.11.0; C7 0.12.0, with its changelog entry above main's 0.11.1. The renumbering was again a filter over the stack's own commits only, checked as pure substitution.
- **Workflow commit** a3fdafba→(rebased) "Narrow the assurance and encoder workflow triggers": `assurance.yml` loses the push trigger, `ci/assurance.trigger` and the `[only:]` job conditions; `workflow_dispatch` and the existing weekly schedule stay. `encoder.yml` runs on pull requests into `main` only, and its macOS golden runs only on main pushes and dispatch (matrix chosen by event). `ci.yml` is unchanged.
- **Local, on the top before the last main move** (df6ccd7 only added channels/C6 code; the new top differs from the verified one by exactly main's diff): fmt, xtask arch, module-map --check, xtask adr --base main (all four ADRs added), xtask contracts --base main, workspace clippy, `cargo test --workspace --all-features --locked` (129 suites): all ok. Re-checked on the final top: gates and workspace clippy ok.
- **Containment:** for each of #214, #215, #216, #223, #244, #245, #251, #249 and #254, the rebased equivalent of its head is an ancestor of ac25276, and the head's patch against its old base equals the equivalent's patch against main line for line, after the number substitutions. The only exception is #254, whose two C7 generated-version lines show the base version main moved from 0.11.0 to 0.11.1.
- **CI of #248 at ac25276 (run 45891488271 and siblings):** every check passed except **budgets**: `ulei-garden binary size 2712320 > 2621440` (ADR-0001's 2.5 MiB daemon row). `kill-full` is skipped by design. Cause: the package profile `[profile.release.package.ulei-garden] opt-level = 3` (ADR-0087 open question 14, the owner's decision, made so the helper runs the engine at full speed) also builds the daemon at 3. The daemon measured 2,274,048 B on main at "s", 2,564,864 B with the stack on 7c6e645 (passed), and 2,712,320 B now that main added places search (#256). Not fixed: it needs an owner decision. Options:
  1. An ADR exception for `ulei-garden` (like ADR-0053's 4 MiB for `ulei-engine`), e.g. 3 MiB, recorded in ADR-0087 and `ci/budgets.sh`. Simplest; the headroom keeps shrinking as main grows the daemon.
  2. Keep the daemon at "s" and build only the helper at 3: move `ulei-garden-embed` into its own package (a new crate needs its own ADR and module-map entry), or set the garden package back to "s" and pass `--config 'profile.release.package.ulei-garden.opt-level=3'` on every helper build (ci.yml, encoder.yml, assurance.yml, release later).

## Addendum 2: the budgets decision (option 1) and the final state

- Commit **30f34ea** on top of ac25276, "Hold the garden daemon to 3 MiB static while it shares the helper's opt-level". It follows the ADR-0053 pattern:
  - `ci/budgets.sh` default `ULEI_GARDEN_MAX_BINARY_BYTES` 3,145,728 B, with its comment.
  - `Amended by: ADR-0087 (section 6.1 …)` in ADR-0001's header (the table stays, as ADR-0053 left it), plus the same note in ADR-0047's `Amended by:` line.
  - ADR-0087 gets a new section 6.1 (reason, sizes 2,274,048 B at "s" on main and 2,712,320 B now, temporary), its `Amends:` line, and open question 19: move `ulei-garden-embed` into its own package before the native helper is released, then the daemon returns to "s" and the 2.5 MiB row and the exception is withdrawn.
- Locally, all ok: xtask arch, module-map --check, adr --base main, contracts --base main, fmt, `bash -n`. Pushed as a fast-forward of the top branch only. Runs started: CI, Encoder, DCO, Dependency review and CodeQL; no Assurance.
- **CI of #248 at 30f34ea: all checks pass** (kill-full skipped by design). That covers aarch64, architecture, budgets (ulei-garden 2,712,320 B of 3,145,728 B), clippy, CodeQL and the three Analyze jobs, contracts, dco, deny, fmt, garden-encoder, garden-eval, garden-onnx, gitleaks, golden on x86_64 and arm64, hive-py, kill-reduced, kill-scope, model, msrv, qb-contract, release, review, systemd-units and test. Dependency review passed too. #248 stays a draft against main df6ccd7; not merged.

## Addendum 3: landed in main

- Main took ADR-0086 for the hive's read-only snapshots (#262, main 20e95ebd). The hardware profiles ADR became **ADR-0091** in one new commit on the branch, 8c310e1 "Renumber the hardware profiles ADR to 0091". It changed 17 lines, all of them lines the stack adds against the merge-base df6ccd7, and was checked to be pure substitution; no `0086` is left in the stack's additions. Nothing else main changed collides: #262 touches only C2, its ADR and the generated module map, which merges cleanly. So main was not merged into the branch.
- Gates on the trial merge with 20e95ebd: xtask adr --base main, module-map --check, contracts --base main, arch and fmt, all ok. The branch alone fails `contracts --base main` only because it lacks main's newer C2; CI checks the merged tree, where contracts passes.
- After the push no Assurance run started. architecture, fmt, contracts, gitleaks and dco passed, then all 12 required checks of the ruleset passed. Main had not moved and no open PR claimed 0072, 0087, 0090 or 0091. #248 was marked ready and merged with a merge commit.
- **Merge commit 516a6d6** "Merge pull request #248 from pasekahq/spike/garden-index-starvation", parents 20e95ebd and 8c310e1. Its tree is identical to the local trial merge. The branch was not deleted.
- **Main CI at 516a6d6: success.** architecture, test, budgets, release, clippy, fmt, msrv, deny, gitleaks, contracts, qb-contract, kill-reduced, systemd-units, garden-eval, garden-onnx, garden-encoder, hive-py and aarch64 all pass; kill-scope and kill-full are skipped on push. **Encoder: success**, including the macOS golden, as well as x86_64 and arm64. No Assurance run.
- Closed with the comment "Landed in main via #248 (merge 516a6d6).": #214, #215, #216, #223, #244, #245, #249, #251 and #254. Their branches are kept.
- **Final numbers:** ADR-0072 library crate class, ADR-0087 encoder engine, ADR-0090 fuzz crate, ADR-0091 hardware profiles; garden store migration 16; C9 0.11.0; C7 0.12.0; `ulei-garden` static limit 3 MiB, temporary (ADR-0087 section 6.1, open question 19).
- **Left undone:** the Assurance e2e (and mutants, fuzzing, sanitizers) on main, for the lead to schedule; it is dispatchable from main now. Open question 19, moving `ulei-garden-embed` into its own package, must happen before the native helper is released. The local `rb/*` branches, the `backup/*` tags and the `ulei-rebase-wt` worktree remain in the clone.
