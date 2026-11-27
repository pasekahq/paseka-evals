# Open items after the encoder port and the reconcile judge

State of 2026-11-27, after #248, #280, #292, #295 and #301 in `pasekahq/ulei`. Each item names
the report that holds its numbers. "Owner" marks an item that needs the owner's decision.

## Judge (ADR-0096)

1. **Candidate selection loses true pairs before the judge sees them.** The selection recall at 5
   hints is 0.886 for e5-small (`reports/e15-contradiction-hints.md`, confirmed in CI by #280).
   So about 11 % of true pairs never reach the judge: 34 of the 419 eval cases have the gold fact
   outside the hints. In the E19 rerun, Sonnet's five dropped verdicts (c177, c344, c392, c442,
   c448) all named the correct gold fact. It sat outside the new fact's own five hints and was
   visible through another fact of the same entity in the batch (`reports/e19-judge-eval.md` §9.5).
   Two options to measure on the same 419-case set:
   - widen the hints from 5 to 10 (E15: e5-small recall 0.957 at k = 10);
   - accept a verdict on any fact of the same entity that is present in the batch.
2. **Parser nicety.** Sometimes Sonnet writes an object, then a "correction" line, then a second
   full object. The reply is rejected as "not JSON" and retried, and the retry succeeded both
   times seen (E19 §9.5, calls 7 and 9). The parser could take the last object.
3. **Provisional gate thresholds.** The judge eval gate was set from the first three-model run:
   - silent damage ≤ 0.5 %;
   - duplicate precision ≥ 0.98;
   - contradiction precision ≥ 0.80;
   - supersedes recall ≥ 0.75;
   - contradiction recall ≥ 0.60;
   - failed + dropped ≤ 5 %.

   Haiku passes on point estimates only. The lower Wilson bounds of its supersedes recall (69 %)
   and contradiction recall (58–59 %) are below the recall thresholds. So is the lower bound of
   its duplicate precision (97.2 % against 0.98). A larger eval set is needed to tighten the gate
   (E19 §9.1). Three labels are ambiguous: c027, c460 and c180. Each describes the same event at a
   different date and is labelled `none`, while the models call it a contradiction. They await an
   owner decision on the labelling policy.
4. **The judge eval CI workflow (#295) runs on paths that cannot change its score.** The eval
   set's hints are frozen, and `ci/judge_eval.py` has its own copy of the parser. The trigger
   path list could be narrowed.
5. **ADR-0096 text is behind the code.** It still describes the strict batch parse and the
   prompt `judge-v1`. After #292 the parser is tolerant and the prompt is `judge-v2`. A small
   amendment is needed.

## Garden daemon and helper

6. **Move `ulei-garden-embed` into its own package before the native helper ships.** The release
   still ships the ONNX helper. The package profile at opt-level 3 builds the daemon at 3 too, so
   the daemon's size budget runs on a temporary 3 MiB exception (ADR-0087 §6.1, open question 19;
   `reports/e16-rebase.md`). With its own package the daemon goes back to `"s"` and 2.5 MiB.
7. **`ulei-garden serve` has no SIGTERM handler.**
8. **Soak follow-ups** (`soak/README.md`, `reports/e12a-soak.md`, `reports/e18-*.md`):
   - Rerun the 24 h soak on the final build with the new harness: judge scenario, no-kill phase,
     latency per query. The first soak stopped at 19.2 h with the old driver.
   - Make the harness's memory check use the measured per-row cost of the resident matrix, about
     1.3 kB per fact after #301, instead of dim × 4 bytes.
   - Helper recovery after `kill -9` takes from 1.1 s up to the restart pause's 60 s cap. The
     pause doubles with each restart (1, 2, 4 … 60 s). The harness smoke measured 1.1–16 s over 5
     kills 45 s apart. The E18 kill phase measured 1.1, 2.2, 4.2, 8.1, 16.2, 32.2, then 60 s three
     times (`memory-diagnosis/results/base.driver.log`). Search answers lexically meanwhile.
     Decide whether the cap or the reset of the pause fits a helper that dies repeatedly.
9. **Unexplained or not reviewed:**
   - The e2e check "helper dirty memory while embedding" reads 63 MB (base) and 67.5 MB (branch)
     on a GitHub runner, against a 60 MB limit. On a rented 1 GB VM it reads 7.3 MB, and at most
     6.4 MB in the soak (`reports/e13f-index-starvation.md`, `reports/e12a-soak.md`).
   - The old Miri result in `reports/e12a-assurance.md` is still open: 7 `weights::` tests are
     unsupported (`mprotect`), 6 kernel fuzz tests time out at 15 min, and the pass with
     deterministic floats was pending.
   - The mutant survivors of the strong second pass have not been reviewed (E12a, "Mutants").
   - The heavy Assurance set (mutants, fuzzing, sanitizers, Miri, e2e) has not run on `main`
     since the merges.
10. **Search p95 during long indexing on one core.** It is about 95 ms against the 75 ms target:
    94.7 ms at 9 000 passages with the indexing side at nice +10, and 61.6 ms at 4 500 passages
    (`reports/e13f-index-starvation.md`). Owner decision: accept it, or lower the indexing
    priority further. ADR-0087 §9 rejected `SCHED_IDLE` for the lane because of starvation next
    to other load.

## Later

11. Long bge-m3 queries exceed the 5 s call deadline. A 512-token input takes 5.6 s on an M3 Pro
    with NEON and about 7.5 s on the pilot host (`mac/results.md`, `reports/e9q-query-lane.md`).
12. With the embedder off (`dense: off`), searches answer without the `lexical_only` flag,
    although they are lexical (`reports/e13r-review-garden.md`).
13. `Edge::reconcile_similar` holds one `BEGIN IMMEDIATE` transaction for its whole pass
    (`reports/e13f-index-starvation.md`).
14. Apple Silicon backlog (`mac/results.md`, open questions):
    - NEON attention;
    - an `i8mm` linear kernel;
    - `aarch64` without `dotprod`, and Linux `aarch64` hosts;
    - the bge-m3 per-case bound on real text, stated as a percentile.
15. Licence notices for the engine's third-party code and the models.
16. Model distribution and onboarding (download, check, convert).
17. Removing ONNX Runtime once the native helper ships.
18. How anonymous statistics leave user machines: an opt-in export with its own ADR. Owner
    decision.
