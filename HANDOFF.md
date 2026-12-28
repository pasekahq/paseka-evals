# Handoff (2026-11-24)

What a person or an agent needs to continue the local-models work on any machine.

## Direction (owner, 2026-11-24)

- The paseka installs via Homebrew, apt or a script. The owner picks a level matching their machine.
- Profiles: `lite` (2 vCPU / 4 GiB VPS), `standard` (4 / 8), `max` (8 / 16), `mac` (Apple Silicon).
  Everything except the main LLMs runs locally where the hardware allows. Each profile is squeezed
  for its hardware.
- One codebase; a profile is a manifest plus a model set, not a fork.
- ummanu moves into the paseka (Rust) with memory nodes per project:
  - the secretary can search the project nodes, read only;
  - project workers see only their own node.
  This is a later ADR.
- A no-LLM command layer (port of the servitor/myneuro approach to Rust) is the floor of the
  ladder when tokens run out. Its licence is being requested from the author.
- A dedicated engine (own encoder, int8 weights by mmap, own kernels — the earworm method) saves
  RAM, start-up and deployment, not CPU. Port after the model is chosen. One BERT/XLM-R engine
  covers e5-small, e5-base and bge-m3.

## Where things are

- ADR-0070 (draft): pasekahq/ulei#214, branch `adr/0070-hardware-profiles`. It holds the profiles,
  the budgets, all numbers (section 9) and the cards (1-12).
- This repository: scripts, raw results, the synthetic corpus.
- Mac STT run: `stt/mac-results.md` here. Raw hypotheses stay on the owner's laptop in
  `~/paseka-exp/stt-2026-11-24/`; the owner's voice notes never leave it.
- Bug found in ummanu while unblocking sprint:1554: board issue `issue:e9d470e341402fbfe867`.
  A re-run after a merge failure collides with the previous attempt's usage slot.

## Decided by measurement

- **Lexical (garden FTS5).**
  - English stop words + English Snowball stems: English search 10-17x faster, recall equal or
    better. Synthetic set: +9 points.
  - The Russian prefix term stays: dropping it costs 4 points.
  - Lexical search fails across languages (recall@3 0.02-0.12).
- **`lite`** is lexical only. Fine up to about 10^4 records; at 10^5 a quarter to two fifths of
  answers drop out of the top 3.
- **Embedders.**
  - bge-m3 beats e5-small by about 17 points on personal-style questions and by 20-30 points
    across languages.
  - e5-small indexes about 8x faster (31-73 ms vs 278-569 ms per passage on 3 vCPU Skylake) and
    peaks at 295 MB vs 891 MB RSS.
  - e5-base is dominated.
  - Plan: `standard` uses e5-small by default with bge-m3 on request; `max` and `mac` use bge-m3.
- **Speech to text.**
  - Public conversational Russian: GigaAM v3 (earworm) is 3-9 points better than whisper turbo.
  - The owner's own notes (25, consented, local only): cloud Groq 6.8 %, local whisper turbo
    with the vocabulary prompt 7.6 %, GigaAM v3 9.7 %.
  - English: whisper.
  - `mac`: local whisper with the vocabulary prompt, a subtitle-phrase filter and a GigaAM
    cross-check on short notes.
  - VPS: GigaAM v3 or the cloud, at the owner's choice.
  - Opus at 24 kbit/s costs at most 0.35 points.

## Next

1. More live speech: 20-30 consenting people, 10-15 notes each. Speakers label their own notes on
   the local labelling page; bootstrap by speaker. Idea: calibrate per user at install time.
2. Vocabulary for speech, three layers:
   - base: Stack Overflow tags, product names, our own error words;
   - personal: from the garden;
   - conversation context.
   Use it as the whisper prompt (≤ about 224 tokens) and for post-correction (Cyrillic → Latin
   canonical forms; mandatory for GigaAM v3, whose alphabet is Cyrillic only). Also hotword
   boosting in the CTC beam. Measure on the owner's 25 notes on the Mac.
3. Larger synthetic set: about 500 needles and LLM-written filler that shows the volume effect.
   Confirm the bge-m3 vs e5-small gap.
4. Card 7 (garden lexical fixes, properly, with its ADR). Cards 8-9: int8 vectors, dense head,
   night indexing. Card 10: encoder engine port. Card 11: earworm on the VPS class — the run of
   2026-11-24 is in `stt/` once finished. Card 12: subtitle filter.
5. Reference-host runs (`lite`, `standard`) on rented hourly machines. Paid, so the owner
   starts them.
6. Turn speed on a live model: "The first live runs" in `turn-speed/README.md`. Paid too.

## Host notes (pilot VPS, 2026-11-24)

- The ummanu stack was stopped for the benchmarks with `ummanu pause freeze`, timers and
  services stopped, and the board Postgres container stopped.
- To restore, in this order:
  1. `docker start ummanu-board-store-postgres-1`;
  2. start the ummanu memory/web/web-front/po services;
  3. start the 8 ummanu timers;
  4. run `ummanu resume --actor owner`.
