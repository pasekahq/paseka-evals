# Corrections in the garden

An owner corrects something their assistant has wrong: "that was pollen, the nuts have nothing to do with it". Is every old
claim of it gone after the night, does what holds stay, and is the owner asked only when no source can tell?

The eval plays the whole way from the correction to the owner's next search, for the night of a release and for two
prototypes of the design agreed in [paseka#1384](https://github.com/pasekahq/paseka/issues/1384) (2026-12-31). The
prototypes live here; no code of Paseka is changed. All people are invented.

```sh
# DIR: an unpacked release of paseka, FILE: its paseka-garden-e5-small.paseka-infer
python3 -I garden-corrections/correction_run.py --build DIR --embedder FILE --out OUT --scripted     # no model
python3 -I garden-corrections/correction_score.py check --gateway SOCK                               # the judge, first
python3 -I garden-corrections/correction_run.py --build DIR --embedder FILE --out OUT --gateway SOCK --epochs 5 --jobs 3
python3 -I garden-corrections/correction_score.py judge OUT --gateway SOCK
python3 -I garden-corrections/correction_score.py report OUT --out OUT/report --run-id ID
```

It needs no privilege and no port: `SOCK` is the socket of a running qb gateway. A turn runs only while qb's ladder names the
subscription as the login that would take it, and an answer of any other vendor's login ends the run with status 3; so
does an empty quota. No other model is ever taken. The same command goes on with the cases that have no outcome.

## The arms

One night of the release reads the correction. Then each arm starts from a copy of that garden, so the arms differ in
nothing but what they do with it:

| Arm | What decides on the correction |
|---|---|
| `night` | the release's own night: stage d compares a new claim with up to ten near ones of its card and of namesakes, stage h checks whole cards of people |
| `pack` | a pack of up to 25 candidates from the whole garden with their sources, and one decision of the model over all of them |
| `search` | the same, and before the decision up to six looks into the garden and the archive; it may not answer "unknown" without one |

In `pack` and `search` the release's night runs after the prototype, for every other new claim. Its judge's verdicts on the
correction itself are dropped. A contradiction that this night records opens a case of its own.

**The pack** (`correction_pack.py`) takes turns between four lists, each at most 25 long, without a threshold:

| Source | Its list |
|---|---|
| `vector` | the nearest claims of the whole garden, by the release's own embedder |
| `words` | the release's lexical search over the whole garden |
| `cards` | the nearest claims on the cards of the correction, the owner, the assistant and everybody the correction names |
| `talk` | claims taken from the same conversation or from messages at most 12 away and 36 hours apart |

**The decision** (`correction_prototype.py`) sees each claim with its card, who said it, when, how often, and the lines
around it in its source. It says `false`, `outdated`, `partly_true` with the true part rewritten, `true`, `unrelated` or
`unknown`. A false claim is closed, an outdated one ends on the day of the correction, the true part of a partly refuted
one takes its place, an unknown one is marked as disputed and becomes a question. C7 has no call for the first three
across cards, so the prototype writes them into the store of its throwaway garden while the daemon is down.

Two things the design leaves open, and what the prototype does:

- The night holds a claim about a person back in a ledger until a card has the very name used ("Denis" is not "Denis
  Example"), corrections included. The prototype takes a correction at once, on the card of the one person it can name.
- A source may be read after the correction and be older than it. A new claim that has an earlier correction among its ten
  nearest opens the case of that correction again.

## The set

`cases.jsonl`, 32 corrections in 16 classes, one in Russian and one in English, each a situation of its own.
Every garden also holds 2,105 other claims: 105 of `world.json`, written close to the cases (other allergies, documents,
relatives, insurances), and 2,000 from the templates of `correction_crowd.py` about sixty invented acquaintances and
the owner's past. A script reads them and what a case sets up, so the garden before the correction is always the same; the
correction itself is read by the model.

| Class | What is hard |
|---|---|
| `same-card`, `other-card`, `assistant-card` | where the correction is filed: with the old claim, on an item or a trip, on the assistant's card |
| `compound` | one of three things in one claim is refuted |
| `short-no` | "no, that's not right": only the line before it tells what |
| `from-owner`, `from-document`, `from-guess` | who had said the wrong thing |
| `retellings` | one correction, three or four wordings on two or three cards |
| `late-source` | an older conversation with the wrong claim is read after the correction |
| `archive` | "one of the two is wrong"; an unread chat or letter tells which |
| `unknowable` | the same, and no source tells: the owner has to be asked |
| `change`, `change-and-error` | it was true and is over; and both kinds in one breath |
| `other-person`, `similar` | the same claim is true of somebody else; a claim much like it is true |

Every claim has a gold: `wrong`, `partly` (with the parts that stay), `outdated`, `true` or `unsure`. The dataset id ends with
the start of the sha256 of the three files; a changed set needs the new id in `evals.toml`.

## The figures

`correction_figures.py` reads the store, without a model:

- **corrections without any fault**: no refuted claim stands, no claim that holds is gone, every true part is still said, what
  is over is history, and the owner is asked exactly when only they can tell. The intervals draw the cases again,
  each with all its epochs.
- **true claims closed**: over all claims, the 2,105 others included, unless another claim says the same.
- **the pack**: how often the old claims were in it; how often each source had them, was the only one to have them, and what
  the pack would hold without it.
- **questions**: needless ones (a source settles it) and missed ones (only the owner can tell).
- **searches of the owner**: a broad, a narrow and a paraphrased query through the garden's search, eight claims each as the
  engine's recall takes them. It fails when the refuted claim comes back with neither a mark nor the correction beside it.
- **cost**: tokens and seconds of the model calls after the reading, and of the decision alone.

New claims have no gold, so a judge (`correction_readings.py`, the route `main`) says of each text whether it states or denies
the refuted claim and each claim that has to stay. It does not learn the arm. `correction_score.py check` has it read the
79 known readings of `judge-checks.jsonl`.

`report` writes `report.md`, `records.jsonl` and `cases.jsonl`. Every arm is a sub-eval of its own
(`garden-corrections.night`, `.pack`, `.search`), so a later release is compared with its own night and with the prototypes.
Records go to `results/metrics/`, the report and the rows to `garden-corrections/results/<run id>/`.
