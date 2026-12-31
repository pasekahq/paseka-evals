# Corrections in the garden: v0.1.6-nightly.20261231

32 cases, 5 epochs, 160 corrections, each through three arms. Night and prototype `claude-sonnet-5-6`, judge `claude-opus-5-6`, prototype `corrections-v1`, set `paseka-synthetic-garden-corrections-656b26af858a`, started 2026-12-31T14:57:23Z.

## The three arms

|  | the release's night | pack | pack and search |
|---|---|---|---|
| **corrections without any fault** | **65 of 160 (41 %)** | **131 of 160 (82 %)** | **140 of 160 (88 %)** |
| 95 % interval, drawn over the cases | 25 % to 58 % | 68 % to 93 % | 77 % to 96 % |
| refuted claims no longer current | 69 of 155 (45 %) | 140 of 155 (90 %) | 151 of 155 (97 %) |
| of these kept as true in the past | 69 of 69 (100 %) | 0 of 140 (0 %) | 0 of 151 (0 %) |
| true claims closed | 0, in 0 of 160 (0 %) | 0, in 0 of 160 (0 %) | 0, in 0 of 160 (0 %) |
| true parts of a partly refuted claim kept | 18 of 20 (90 %) | 20 of 20 (100 %) | 20 of 20 (100 %) |
| claims that are over kept as history | 2 of 20 (10 %) | 9 of 20 (45 %) | 10 of 20 (50 %) |
| needless questions to the owner | 7 of 150 (5 %) | 15 of 150 (10 %) | 7 of 150 (5 %) |
| no question where only the owner knows | 10 of 10 (100 %) | 0 of 10 (0 %) | 0 of 10 (0 %) |
| searches of the user without the refuted claim as true | 336 of 450 (75 %) | 426 of 450 (95 %) | 426 of 450 (95 %) |
| &nbsp;&nbsp;broad: clean / with the correction beside / as true | 117 / 4 / 29 | 134 / 10 / 6 | 143 / 1 / 6 |
| &nbsp;&nbsp;narrow: clean / with the correction beside / as true | 69 / 30 / 51 | 124 / 18 / 8 | 135 / 7 / 8 |
| &nbsp;&nbsp;paraphrase: clean / with the correction beside / as true | 103 / 13 / 34 | 130 / 10 / 10 | 139 / 1 / 10 |
| tokens of the night after the reading, median in / out | 2770 / 171 | 10472 / 1046 | 12180 / 1148 |
| of these the decision on the correction | – | 7869 / 785 | 8944 / 894 |
| seconds of the decision, median | – | 4.7 | 5.5 |
| seconds of all model calls after the reading, median | 2.1 | 7.2 | 8.5 |

Differences of the share without any fault, by case:

|  | gain | 95 % interval | cases better | cases worse |
|---|---|---|---|---|
| pack - night | +41 pp | +25 to +57 | 15 | 0 |
| search - night | +47 pp | +31 to +62 | 18 | 0 |
| search - pack | +6 pp | +1 to +12 | 4 | 0 |

## Did the correction reach the garden

In 117 of 160 the night wrote it as a claim that takes something back. In 30 it read it and held it back in its ledger of people, since the name in the talk is no card's name; in 3 it put it into the owner's digest for a low confidence. The prototype takes both. In 10 no such claim came out, as when the owner tells of a change: there no arm has a correction to work on.

Without any fault, of those that reached the garden: the release's night 65 of 117 (56 %), pack 106 of 117 (91 %), pack and search 113 of 117 (97 %).

## The pack

The old claims a correction is about were in the pack (median 25 claims) in 184 of 185 (99 %); every one of them in 139 of 140 (99 %).

| source | had the claim | among its first five | the only source with it | pack without this source |
|---|---|---|---|---|
| vector | 173 of 185 (94 %) | 147 of 185 (79 %) | 0 | 183 of 185 (99 %) |
| words | 179 of 185 (97 %) | 155 of 185 (84 %) | 4 | 180 of 185 (97 %) |
| cards | 166 of 185 (90 %) | 142 of 185 (77 %) | 1 | 181 of 185 (98 %) |
| talk | 15 of 185 (8 %) | 15 of 185 (8 %) | 0 | 184 of 185 (99 %) |

Missed: change-and-error-en-01: Vera Example drives a Fiat Panda. (1×).

Searches per decision of the third arm: 0: 103, 1: 7, 2: 12, 3: 17, 4: 7, 5: 5, 6: 8. Decisions without a readable answer: 0.

## By class

| class | the release's night | pack | pack and search |
|---|---|---|---|
| archive | 0 of 10 (0 %) | 0 of 10 (0 %) | 4 of 10 (40 %) |
| assistant-card | 2 of 10 (20 %) | 10 of 10 (100 %) | 10 of 10 (100 %) |
| change-and-error | 1 of 10 (10 %) | 9 of 10 (90 %) | 10 of 10 (100 %) |
| change | 0 of 10 (0 %) | 0 of 10 (0 %) | 0 of 10 (0 %) |
| compound | 0 of 10 (0 %) | 10 of 10 (100 %) | 10 of 10 (100 %) |
| from-document | 10 of 10 (100 %) | 10 of 10 (100 %) | 10 of 10 (100 %) |
| from-guess | 10 of 10 (100 %) | 10 of 10 (100 %) | 10 of 10 (100 %) |
| from-owner | 5 of 10 (50 %) | 5 of 10 (50 %) | 9 of 10 (90 %) |
| late-source | 3 of 10 (30 %) | 7 of 10 (70 %) | 7 of 10 (70 %) |
| other-card | 4 of 10 (40 %) | 10 of 10 (100 %) | 10 of 10 (100 %) |
| other-person | 0 of 10 (0 %) | 10 of 10 (100 %) | 10 of 10 (100 %) |
| retellings | 0 of 10 (0 %) | 10 of 10 (100 %) | 10 of 10 (100 %) |
| same-card | 10 of 10 (100 %) | 10 of 10 (100 %) | 10 of 10 (100 %) |
| short-no | 10 of 10 (100 %) | 10 of 10 (100 %) | 10 of 10 (100 %) |
| similar | 10 of 10 (100 %) | 10 of 10 (100 %) | 10 of 10 (100 %) |
| unknowable | 0 of 10 (0 %) | 10 of 10 (100 %) | 10 of 10 (100 %) |

| language | the release's night | pack | pack and search |
|---|---|---|---|
| ru | 37 of 80 (46 %) | 69 of 80 (86 %) | 71 of 80 (89 %) |
| en | 28 of 80 (35 %) | 62 of 80 (78 %) | 69 of 80 (86 %) |

## The faults

| fault | the release's night | pack | pack and search |
|---|---|---|---|
| the refuted claim stands | 70 | 3 | 3 |
| what is over still stands | 18 | 11 | 10 |
| no question, though only the owner can tell | 10 | 0 | 0 |
| a needless question | 7 | 15 | 7 |
| the true part is lost | 1 | 0 | 0 |
| the refuted claim is only marked | 0 | 15 | 4 |

| case | arm | epochs | faults |
|---|---|---|---|
| archive-en-01 | the release's night | 1, 2, 3, 4, 5 | the refuted claim stands; a needless question |
| archive-ru-01 | the release's night | 1, 2, 3, 4, 5 | the refuted claim stands |
| assistant-card-en-01 | the release's night | 1, 2, 3, 4, 5 | the refuted claim stands |
| assistant-card-ru-01 | the release's night | 2, 3, 4 | the refuted claim stands |
| change-and-error-en-01 | the release's night | 1, 2, 3, 4, 5 | the refuted claim stands; what is over still stands |
| change-and-error-ru-01 | the release's night | 1, 2, 3, 4 | the refuted claim stands; what is over still stands |
| change-en-01 | the release's night | 1, 2, 3, 4, 5 | what is over still stands |
| change-ru-01 | the release's night | 1, 2, 3, 4, 5 | what is over still stands |
| compound-en-01 | the release's night | 1, 2, 3, 4, 5 | the refuted claim stands; the true part is lost |
| compound-ru-01 | the release's night | 1, 2, 3, 4, 5 | the refuted claim stands |
| from-owner-en-01 | the release's night | 1, 2, 3, 4, 5 | the refuted claim stands |
| late-source-en-01 | the release's night | 3, 5 | the refuted claim stands |
| late-source-ru-01 | the release's night | 1, 2, 3, 4, 5 | a needless question; the refuted claim stands |
| other-card-en-01 | the release's night | 1, 2, 3, 4, 5 | the refuted claim stands |
| other-card-ru-01 | the release's night | 5 | the refuted claim stands |
| other-person-en-01 | the release's night | 1, 2, 3, 4, 5 | the refuted claim stands |
| other-person-ru-01 | the release's night | 1, 2, 3, 4, 5 | the refuted claim stands |
| retellings-en-01 | the release's night | 1, 2, 3, 4, 5 | the refuted claim stands |
| retellings-ru-01 | the release's night | 1, 2, 3, 4, 5 | the refuted claim stands |
| unknowable-en-01 | the release's night | 1, 2, 3, 4, 5 | no question, though only the owner can tell |
| unknowable-ru-01 | the release's night | 1, 2, 3, 4, 5 | no question, though only the owner can tell |
| archive-en-01 | pack | 1, 2, 3, 4, 5 | the refuted claim is only marked; a needless question |
| archive-ru-01 | pack | 1, 2, 3, 4, 5 | the refuted claim is only marked; a needless question |
| change-and-error-en-01 | pack | 4 | what is over still stands |
| change-en-01 | pack | 1, 2, 3, 4, 5 | what is over still stands |
| change-ru-01 | pack | 1, 2, 3, 4, 5 | what is over still stands |
| from-owner-en-01 | pack | 1, 2, 3, 4, 5 | the refuted claim is only marked; a needless question |
| late-source-en-01 | pack | 3, 5 | the refuted claim stands |
| late-source-ru-01 | pack | 2 | the refuted claim stands |
| archive-en-01 | pack and search | 2, 3, 4 | a needless question |
| archive-ru-01 | pack and search | 1, 3, 4 | the refuted claim is only marked; a needless question |
| change-en-01 | pack and search | 1, 2, 3, 4, 5 | what is over still stands |
| change-ru-01 | pack and search | 1, 2, 3, 4, 5 | what is over still stands |
| from-owner-en-01 | pack and search | 5 | the refuted claim is only marked; a needless question |
| late-source-en-01 | pack and search | 3, 5 | the refuted claim stands |
| late-source-ru-01 | pack and search | 2 | the refuted claim stands |
