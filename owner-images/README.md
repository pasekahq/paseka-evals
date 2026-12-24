# Owner images: how the model sees the owner's images

Question (Hive cards h_0e09c03d, h_8eb1e567): the secretary (paseka engine, route `claude-large` =
Opus 5.5) answers wrongly about screenshots and documents the owner sent. Which change helps:
the recall from the garden, keeping earlier images in the request, a `view_image` tool instead of
pixels in the context, or the wording of the prompt?

**No owner data here.** The 23 cases mirror real failures, but everything in them is invented:
the owner "Ника / Veronika Orlova" (ID 400123456), addresses at `example.org`/`example.com`,
screenshots rendered from HTML by headless Chrome, 132 noise garden facts about invented people.

## Layout

| Path | What |
|---|---|
| `make_assets.py` | Renders the screenshots (HTML in the script) to `assets/*.png` with headless Chrome |
| `build_cases.py` → `cases.jsonl` | 23 cases: history (earlier images only as `[Image attached at: …]` pointers, as the journal keeps them), the turn (caption, images, document text), the case's garden facts, a reference answer and the judge's criterion |
| `make_garden.py` → `garden_noise.jsonl` | 132 noise garden facts |
| `run_eval.py` | Round 1 (h_0e09c03d): the engine's request rebuilt outside the engine (main b747d93, after #823) with recall variants and re-attaching earlier images; one model reply, no tools |
| `run_tools.py` | Round 2 (h_8eb1e567): the same request plus a real tool loop over C4G `/v1/model/turn`, image labels with a `view_image` tool, prompt wordings; the judge also names the error class |
| `summary.py` | One table over several `run_tools.py` runs |
| `gw.py`, `embed.py` | Stdlib client of the qb gateway (unix socket); client of `paseka-garden-embed` (e5-small) for recall |
| `prompt_generic.txt` | The engine's generic system-prompt sections, copied from a session (no personal data) |
| `threshold.json` | Recall cosine threshold (p97 of noise) from `run_eval.py calibrate` |
| `results/h0e09-main/` | Round 1: 7 variants × 23 cases × 3 reps |
| `results/s1`, `s2`, `s3`, `summary.md` | Round 2: A, B, C, D (s1), E1–E4 (s2), E5 (s3), each 23 × 3 |

## Round 2 variants (`VARIANTS` in `run_tools.py`)

Every variant gets the same stub tools (`terminal`, `read_file`, `garden_search`,
`session_search`, which answer "not available"); the tool variants also get `view_image(id)`.
C4G `tool_result` carried text only then, so `view_image` answers with a text result and the
image block right after it in the same user message.

| Variant | Images in the request | Prompt |
|---|---|---|
| `A_base` | as main: pixels of this turn, earlier images as path pointers | main |
| `A_combined` | as main + pixels of the last 2 earlier owner turns again | round 1's best: soft recall wording, clean recall query, threshold, `RULE` |
| `B_label_tool` | pixels of this turn; every image labelled `[Image imgN …]`; earlier ones only through `view_image` | main |
| `C_tool_only` | no pixels at all, even this turn's: only labels; `view_image` for everything | main |
| `D_tool_verify` | as B | + `VERIFY`: check the detail with `view_image` before stating it as fact |
| `E1_confidence` | as B | + `CONF`: fact only what is clearly seen, say what is unsure |
| `E2_hypothesis` | as B | + `HYP`: a match is a hypothesis, name other explanations |
| `E3_caption` | as B | caption-less note says the image continues the conversation (`CAP_E3`) |
| `E4_all` | as B | `CONF` + `HYP` + `CAP_E3` + soft recall wording + clean recall query |
| `E5_no_conf` | as B | `HYP` + `CAP_E3` + soft recall wording + clean recall query |

Error classes (the judge names one per FAIL): `not_searched` (the needed image was not in pixels
and the model did not open it: "send it again", a guess), `not_found` (tried to open it and did not
get it), `model_ignored` (the image was there, misread or overridden by memory or its own earlier
answer), `overreach` (a guess, a match or "all is fine" stated as fact).

## Run again

Needs the qb gateway socket (`QB_GATEWAY_SOCKET`, default `/run/user/$UID/qb-gateway/gateway.sock`)
and, for recall, `~/.local/bin/paseka-garden-embed` with `~/.local/share/paseka/garden/e5-small`.
No live garden, journal or session is touched.

```sh
cd owner-images
python3 -I make_assets.py && python3 -I build_cases.py && python3 -I make_garden.py
python3 -I run_eval.py calibrate
export EVAL_E_BASE=B_label_tool          # the E variants sit on top of this one
python3 -I run_tools.py answer RUN --reps 3 --variants A_base,B_label_tool --workers 4
python3 -I run_tools.py judge RUN --workers 3
python3 -I summary.py RUN
python3 -I run_tools.py show G2-audience-after-wrong C_tool_only   # the rebuilt request, no image bytes
```

`answer` and `judge` resume and retry: a run cut by the gateway's rate limit (`overloaded`) is
finished by running the same command again. 69 turns take about 5 minutes at 4 workers.

## Limits

- 3 reps per case: two variants with identical requests on a case differ by up to 2 of 3 (T3/T3b
  between B and E3); differences of ±3 of 69 are noise.
- The judge is also Opus and sees only the reference, not the image; G1 and G2 classes
  (`model_ignored` vs `overreach`) are its call.
- Token counts are the gateway's `usage` with no prompt cache (the engine runs with `auto_1h`): the
  second request of a `view_image` loop is counted in full here, in production its prefix is
  mostly a cache read.
- Recall is rebuilt (dense e5 + BM25 + RRF, as `search.rs`), not taken from the garden daemon.
