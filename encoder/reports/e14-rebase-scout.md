# e14: rebase scout, encoder stack onto current main

Date 2026-11-26. gh/main = 8baf5f1. Merge-base of the whole stack = 3d9e71e (all nine branches share it).
Nothing pushed, no existing branch or worktree touched. The throwaway worktree `../ulei-rebase-scout` and its `scout/*` branches are removed (7 worktrees remain, as before).
"RAN" = executed git commands; "INFERRED" = read from the diff, not compiled or tested (no cargo).

## 1. How far main has moved (RAN)

- 40 commits on main since 3d9e71e (merge commits included). 304 files changed, +32223/-642.
- Landed: ulei-priv (ADR-0073), ulei-hive-mcp (ADR-0071), memory import/archive-in-parts/forest (0070, 0074, 0076, 0079), garden release unit (0075), night gardener (0078), "engine sees garden" (0077), places bed (0080, C7 0.9/0.10, store migration 15), garden provenance weight (0081), hive-py fixes, cutover runbook, systemd units.
- By area: contracts/ (index, c2, c7, c9, c10, CHANGELOG, fixtures, generated c2/c7/c9/c10/mod.rs); crates/garden (store.rs +~100 lines of migration, main.rs, search.rs, serve.rs, tests); crates/memory, hive-mcp, priv, core, engine; .github/workflows/ci.yml; Cargo.toml and Cargo.lock; xtask/src/adr.rs; docs/architecture (10 new ADRs, module-map); deploy/; ci/budgets.sh.
- Stack size over the merge-base: assurance = 99 commits, no merges (linear). Siblings: review-fixes +9, infer-review-fixes +11, index-starvation +6 on top of assurance. #214 and #215 are 3 commits each, each only adds one ADR file.
- All of #214, #215, #216, #223, #244, #245, #248, #249, #251 are open drafts; base chain matches the stack as given. Only other open PR is dependabot #193.

## 2. Trial rebase (RAN)

`git rebase gh/main` of spike/assurance (99 commits): finished with all 99 replayed, stopping at 10 commits. I resolved with a blunt rule (union both sides; Cargo.lock = main's) just to see later stops, so the result is NOT correct, only a map.

Stops (commit, files, nature):

1. 7bf099b "ulei-encoder naive fp32 (E1)": Cargo.toml. Both add workspace members (main: hive-mcp, priv; us: encoder). Mechanical, union.
2. 77ea52f "library crate class (ADR-0072)": AGENTS.md. Main added hive-mcp/priv to the class-2 module list in the crates table; we reword the contracts row ("modules may depend on besides library crates") and add a lib row. Mechanical (hand merge of one table).
3. 9bf9385 "Rename ulei-encoder to ulei-infer": Cargo.lock, Cargo.toml, docs/architecture/module-map.md (2 hunks). Members again; the lock and the generated map. Cargo.lock and module-map are to be regenerated, not merged.
4. 53e4f43 "Map int8 weight file": module-map.md again (generated). Regenerate.
5. 417fe8c "Run garden's embedder helper on the encoder engine (E6)": .github/workflows/ci.yml (2 hunks), AGENTS.md, ci/budgets.sh (2 hunks). Main added build/budget/artifact lines for ulei-hive-mcp and ulei-priv in the release job and the budgets script (large hive-mcp and priv budget blocks, one positional-arg chain extended to $12); we add the native `ulei-garden-embed` build, a second budget row and one more artifact. Both sides append to the same lists: textually mechanical but the budgets.sh positional args (`${11}`, `${12}`, our extra embed-native arg) must be renumbered by hand. Semi-mechanical, needs care.
6. 25c7410 "Record when each vector was computed ...": crates/garden/src/store.rs. Main appended migration 15 (places bed: attr_policy, bed_entity, bed_attr, bed_attr_history) at the end of `MIGRATIONS`; we append our own 15th (ALTER fact_vectors ADD computed_at, CREATE model_checks). Resolution: ours goes after main's, becomes the 16th. Mechanical for the SQL, but see "silent" below.
7. 8bdd522 "Check the engine's weight file from worker": contracts/CHANGELOG.md, contracts/index.json, generated/c9.rs, generated/mod.rs, garden/tests/serve.rs (2 hunks), module-map.md. Contracts: main is at C9 0.9.1, we write 0.8.0 (two C9 0.8.0 entries now exist: main's hive_mcp section and ours). Regenerate the generated files after fixing the version and changelog; version needs a decision (below). tests/serve.rs: main added helper fns (`journal_fact`, `three_journal_facts`), we add our own test helpers at the same spot: union, mechanical.
8. 96fc7eb "Start the garden lexical-only on a corrupted weight file": crates/garden/src/main.rs. Main changed `serve(flag)` to `serve(settings: &Settings)` (settings read by the caller); our commit adds `lexical_only()` and keeps settings reading inside `serve(flag)` plus the corrupted-helper logic. NOT mechanical: take main's signature, keep our logic body, and check the caller. Moderate (about 30 lines, needs a compile).

Siblings, rebased with `--onto <rebased assurance> gh/spike/assurance gh/spike/X`:
- garden-review-fixes (9 commits): clean. garden-index-starvation (6): clean. (Both on top of my union-resolved assurance, so "clean" holds only relative to that.)
- infer-review-fixes (11): 1 conflict, crates/garden/README.md. Main rewrote the "Release and unit" section right after the embedder paragraph; we add a paragraph about replacing `model.ulei-infer` by rename. Mechanical, keep both.

`git merge-tree --write-tree gh/main gh/spike/assurance` (RAN, whole stack at once) lists 13 conflicting files: .github/workflows/ci.yml, AGENTS.md, Cargo.lock, Cargo.toml, ci/budgets.sh, contracts/CHANGELOG.md, contracts/index.json, crates/contracts/src/generated/c9.rs, crates/contracts/src/generated/mod.rs, crates/garden/src/main.rs, crates/garden/src/store.rs, crates/garden/tests/serve.rs, docs/architecture/module-map.md. Auto-merged without conflict but touched by both sides: THIRD_PARTY_NOTICES.md, c9 schema, c9 fixture root.full.toml, docs/ulei.example.toml, crates/garden/{AGENTS.md,search.rs,serve.rs,tests/store.rs}.

Silent semantic conflicts found in the rebased tree (git reported nothing):
- `crates/garden/tests/store.rs`: both sides changed the `schema_version()` assertions 14 to 15 identically, so git merged them cleanly. After the rebase there are 16 MIGRATIONS entries (counted: 16) and 10 assertions still say 15. They must become 16. Also any `user_version = N` fixtures that build "an older store" should be checked against the new number. (RAN count, INFERRED effect.)
- Duplicate ADR numbers on disk (below): ADR files themselves never conflict (different slugs), but the numbers do.
- `contracts/index.json` C9 `source` list and the c9 schema descriptions now carry both main's "ADR-0071" (hive-mcp) and ours.

## 3. Numbering collisions

### ADRs (RAN)
- Main has 0001-0071, 0073-0081 (14 files from 0067 on: 0067, 0068, 0069, 0070, 0071, 0073 ... 0081). Gap at 0072 only. Nothing else on any gh branch uses 0072 or 0082+.
- Main's 0070 = memory-release-unit-and-import, 0071 = hive-mcp-typed-hive-tools, 0073 = privileged-helper-ulei-priv. Main has no ADR-0072 anywhere (no references to it either).
- Our stack adds: 0070-hardware-profiles (#214), 0071-encoder-engine (#215, grows along the stack), 0072-library-crate-class (from #216/assurance), 0073-encoder-assurance-fuzz-crate (assurance).
- Collisions: 0070, 0071, 0073. 0072 is free (it is the gap), 0082+ free. Needed: 4 numbers. Natural plan: keep 0072 for library-crate-class if the owner agrees it is not reserved, and take 0082, 0083, 0084 for hardware-profiles, encoder-engine, fuzz-crate (or 0082 to 0085 with all four renumbered in the order 0070 to 0073 for readability; owner decides).

References to our numbers by number, on the top of the stack (spike/infer-review-fixes, `git grep`, includes the ADR files themselves):
- ADR-0071: 218 lines in 84 files. Heaviest (xtask/src/arch.rs's 18 hits are ADR-0072, see below): crates/infer/AGENTS.md 14, crates/infer/src/kernels/mod.rs 12, crates/infer/Cargo.toml 10, crates/garden/src/embed/pipe.rs 8, crates/garden/AGENTS.md 8, crates/infer/src/weights/file.rs 7, crates/infer/src/bert/convert.rs 7, crates/garden/tests/worker.rs 7, crates/garden/src/embed/native.rs 7, AGENTS.md 7, crates/infer/tests/golden_int8.rs 6, ulei-garden-embed.rs 6, .github/workflows/assurance.yml 4, ADR-0047 4, worker.rs 4, check.rs 4, ci/encoder_model.py 4, workflows encoder.yml 3, ci.yml 3, and about 55 more files with 1 to 3 each (infer crate sources, garden tests, ci scripts, fuzz, THIRD_PARTY_NOTICES.md, contracts/CHANGELOG.md, c9 schema 2, Cargo.toml 2, module-map 2, ADRs 0001/0002).
- ADR-0072: 34 lines in 12 files: xtask/src/arch.rs 18, AGENTS.md 2, crates/garden/AGENTS.md 2, infer/Cargo.toml 2, ADR-0071 doc 3, and 1 each in garden/Cargo.toml, infer/AGENTS.md, ADR-0001, ADR-0002, 0072 doc itself, module-map.md, xtask/src/map.rs (the module-map generator hard-codes `[ADR-0072](adr/0072-library-crate-class.md)` in a string, so the generated map follows it).
- ADR-0073: 2 lines in 2 files (AGENTS.md, the 0073 doc).
- ADR-0070: 16 lines in 1 file (inside the 0071 doc, referring to hardware profiles); #214 itself holds 2 self-references.
- All stack references predate any ADR above 0069 on the merge-base, so every `ADR-007[0-3]` hit in stack-owned lines is ours. On merged main the same strings also mean main's ADRs: main already has ADR-0071/0073/0070 hits in 40+ files (e.g. 4 in AGENTS.md, 4 in README.md, ci.yml 2, budgets.sh 2, C9 index, crates/hive-mcp, priv, memory, deploy/). So the rename must be done on the stack side BEFORE merging, only on lines the stack adds, and never by a global sed on the merged tree.
- No bare "0071" without the ADR prefix outside ADR files (RAN, none). Link forms to watch: `adr/0071-encoder-engine.md` in docs and generated module-map. Commit messages contain the old numbers too ("ADR-0071 E7k" in ~40 subjects); renumbering them needs a message rewrite (rebase -r reword) or they stay as history noise. Owner decision.
- Renumber cost: about 330 lines in about 90 files if done as one scripted pass over the stack-added lines, plus renaming 3 or 4 ADR files, plus the module-map regeneration. Because xtask/src/arch.rs and map.rs are code, the rename touches Rust sources (comments and one generated string), so it needs a cargo check eventually.

### Migrations (RAN)
- Main's garden store has 15 entries (`PRAGMA user_version` 15, places bed). The stack adds its own as the 15th on a 14-entry base. So yes: main already has 15; ours becomes 16. After rebase `MIGRATIONS` has 16 entries. Also bump the 10 test assertions, and re-read `store.rs` comments that mention "version 15". If any real store was ever opened with the spike's version 15, it would be treated as the places bed's 15 and never get computed_at/model_checks (INFERRED: probably only test/e2e stores, none in production since the spike is unmerged; confirm).
- Memory/archive crates have their own versioning (C10 0.3.0 on base, 0.6.0 on main, we do not touch it).

### Contracts (RAN)
- Main on C9: 0.9.1 (0.8.0 = hive_mcp section, 0.9.0 = night, 0.9.1 = night.seed_batch default). C7 0.10.0, C10 0.6.0, C2 0.2.0. Our stack changes only C9: base 0.7.0 -> 0.8.0 (additive: `garden.schedule.verify_interval` plus a changed description of `garden.embedder.enabled`).
- Needs: re-version as C9 0.10.0 (additive key = minor bump), rewrite the CHANGELOG heading and move our entry above main's, fix the "ADR-0071" references in the entry and the schema descriptions, update C9 `source` in index.json, update `docs/ulei.example.toml` if a key is documented there (it auto-merged; check), regenerate `crates/contracts/src/generated/c9.rs` and `mod.rs`. `xtask contracts` compares to a base ref and wants a changelog entry; run it against main.

### Generated files and locks (INFERRED from xtask sources)
- `cargo xtask module-map` regenerates docs/architecture/module-map.md (conflicted 3 times). Also run after renaming ADRs because map.rs embeds ADR-0072.
- `cargo xtask gen-contracts` for crates/contracts/src/generated/*.
- Cargo.lock: conflicts on rename step 3; take main's, then `cargo metadata`/`cargo update -w` or a first build to re-add ulei-infer and its deps (and the garden `native` feature deps), then `--locked` in CI must pass. Needs disk, i.e. a later job.
- `ecosystem.lock` / `hive-py` locks not touched by the stack (INFERRED, no conflicts).
- THIRD_PARTY_NOTICES.md auto-merged: recheck.

## 4. `xtask adr` gate on main (RAN, read gh/main:xtask/src/adr.rs)
- main changed it (the comment cites ADR-0073): numbers must start at 0001 and be unique; a gap is explicitly allowed ("numbers held by open pull requests are skipped (ADR-0073)"). The old contiguity check is gone.
- So main has a gap at 0072 and the gate tolerates it. Duplicates are fatal: after the assurance rebase 0071 and 0073 each appear twice (RAN: `ls | uniq -d`); 0070 would too once #214 is added. The gate reports the first duplicate it finds.
- Consequence: the gap at 0072 is likely a deliberate reservation by main's author for one of our open PRs (INFERRED; nothing in the repo says so, and no 0072 reference exists on main). The owner should confirm this before using 0072 for library-crate-class.

## 5. Recommended procedure

Decisions needed first (owner):
1. Final numbers. Proposal: 0072 stays library-crate-class (the gap), and 0070->0082 hardware-profiles, 0071->0083 encoder-engine, 0073->0084 encoder-assurance-fuzz-crate. Alternative: all four above 0081 in their current order (0082 to 0085). Either way #214 and #215 (the owner's drafts) have to be edited: rename the file and fix the self-references (0071 doc has 21 self-hits, 16 of them ADR-0070).
2. C9 version for the stack: 0.10.0.
3. Whether to rewrite commit messages with the old numbers (about 40 subjects) or leave them.
4. Whether to land #214 and #215 on main first (they are ADR-only, near conflict-free), or keep the chain based on #215.

Order of operations:
1. Rebase #214 and #215 onto main with the new numbers (file rename plus self-references). No conflicts expected (new files only). Run `cargo xtask adr` (cheap, but it is a cargo run: check that it fits the disk) to see duplicates go away.
2. Rebase #216 (and the middle PRs, 223, 244, base chain) with `git rebase --onto` step by step instead of replaying 99 commits at once: the conflicts above belong to the commits at positions 4 to 20, so they fall in #216/#223 and are paid once per branch if you rebase the stack as one range from the merge-base and then re-point the PR branches at the right commits (git branch -f on the intermediate tips, in a scratch worktree).
3. In the same pass apply the scripted ADR renumbering on stack-added lines (a list of files from `git diff gh/main...` and sed only on the stack's own lines), then regenerate: `xtask module-map`, `xtask gen-contracts`, Cargo.lock.
4. Fix by hand: store.rs (order of the two migrations, ours last = 16, tests 15->16), garden/src/main.rs (`serve(settings)` signature with our lexical-only logic), ci.yml and budgets.sh (arg numbering), AGENTS.md table, C9 version and changelog.
5. Check: `cargo xtask check`, `adr`, `contracts`, `cargo test -p ulei-garden --test store`, `--locked` builds on both x86_64 and the aarch64 job, then the assurance workflow.
6. Rebase the three siblings (#249, #251, #248) on top of the final assurance tip with `--onto`. Only the garden README conflict (#251) is expected. #248 is 6 commits and rebased clean here, "may be incomplete" was not examined for content.

Risk points:
- High: garden `main.rs` serve() refactor; budgets.sh/CI (shared positional args and artifact lists; a mistake only shows in CI); the migration number (silent test failure and an ordering trap for stores).
- Medium: Cargo.lock and `--locked` (needs a build and disk), C9 re-versioning plus fixtures/generated code, hard-coded ADR strings in xtask code.
- Low: ADR renames, module-map, README/AGENTS tables.
- Process: 99 commits replayed at once means each intermediate commit must compile for bisect and for the stacked PRs to be reviewable; I did not compile anything, so intermediate states may be broken (the union resolutions above are not valid code).
- Force-pushes of nine branches including the owner's drafts #214/#215; every PR base chain has to be re-pointed.

## What I ran vs inferred
Ran: fetch, rev-list/diff/ls-tree/grep on refs, `git merge-tree --write-tree`, a full trial rebase of assurance (blunt union resolution) and `--onto` rebases of the three siblings in a throwaway worktree, `sudo -n -u dev gh pr view/list` read-only, line counts of MIGRATIONS and test asserts. One mistaken `--onto` run on the wrong branch during the work was aborted immediately; scratch branches deleted.
Inferred: semantic effects (tests failing, Cargo.lock regeneration needs, the 0072 reservation), the content of xtask map/arch generated strings, budgets.sh arg numbering.
