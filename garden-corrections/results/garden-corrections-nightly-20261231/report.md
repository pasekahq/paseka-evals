# Corrections in the garden: v0.1.6-nightly.20261231

32 cases, 5 epochs, 160 corrections, each through three arms. Night and prototype `claude-sonnet-5-6`, judge `claude-opus-5-6`, prototype `corrections-v2`, set `paseka-synthetic-garden-corrections-656b26af858a`, started 2026-12-31T15:55:18Z.

## The three arms

|  | the release's night | pack | pack and search |
|---|---|---|---|
| **corrections without any fault** | **70 of 160 (44 %)** | **136 of 160 (85 %)** | **145 of 160 (91 %)** |
| 95 % interval, drawn over the cases | 28 % to 61 % | 72 % to 96 % | 81 % to 98 % |
| refuted claims no longer current | 75 of 155 (48 %) | 145 of 155 (94 %) | 154 of 155 (99 %) |
| of these kept as true in the past | 75 of 75 (100 %) | 0 of 145 (0 %) | 0 of 154 (0 %) |
| true claims closed | 0, in 0 of 160 (0 %) | 0, in 0 of 160 (0 %) | 0, in 0 of 160 (0 %) |
| true parts of a partly refuted claim kept | 14 of 20 (70 %) | 20 of 20 (100 %) | 20 of 20 (100 %) |
| claims that are over kept as history | 2 of 20 (10 %) | 9 of 20 (45 %) | 9 of 20 (45 %) |
| needless questions to the owner | 3 of 150 (2 %) | 10 of 150 (7 %) | 1 of 150 (1 %) |
| no question where only the owner knows | 10 of 10 (100 %) | 0 of 10 (0 %) | 0 of 10 (0 %) |
| searches of the user without the refuted claim as true | 347 of 450 (77 %) | 426 of 450 (95 %) | 426 of 450 (95 %) |
| &nbsp;&nbsp;broad: clean / with the correction beside / as true | 123 / 4 / 23 | 138 / 7 / 5 | 143 / 2 / 5 |
| &nbsp;&nbsp;narrow: clean / with the correction beside / as true | 75 / 26 / 49 | 128 / 13 / 9 | 137 / 4 / 9 |
| &nbsp;&nbsp;paraphrase: clean / with the correction beside / as true | 107 / 12 / 31 | 135 / 5 / 10 | 140 / 0 / 10 |
| tokens of the night after the reading, median in / out | 2774 / 186 | 10488 / 974 | 11928 / 1068 |
| of these the decision on the correction | – | 7894 / 702 | 8974 / 833 |
| seconds of the decision, median | – | 4.2 | 5.2 |
| seconds of all model calls after the reading, median | 2.3 | 6.8 | 7.9 |

Differences of the share without any fault, by case:

|  | gain | 95 % interval | cases better | cases worse |
|---|---|---|---|---|
| pack - night | +41 pp | +25 to +57 | 15 | 0 |
| search - night | +47 pp | +31 to +62 | 17 | 0 |
| search - pack | +6 pp | +0 to +14 | 2 | 0 |

## Did the correction reach the garden

In 119 of 160 the night wrote it as a claim that takes something back. In 30 it read it and held it back in its ledger of people, since the name in the talk is no card's name; in 1 it put it into the owner's digest for a low confidence. The prototype takes both. In 10 no such claim came out, as when the owner tells of a change: there no arm has a correction to work on.

Without any fault, of those that reached the garden: the release's night 70 of 119 (59 %), pack 111 of 119 (93 %), pack and search 115 of 119 (97 %).

## The pack

The old claims a correction is about were in the pack (median 25 claims) in 184 of 185 (99 %); every one of them in 139 of 140 (99 %).

| source | had the claim | among its first five | the only source with it | pack without this source |
|---|---|---|---|---|
| vector | 176 of 185 (95 %) | 149 of 185 (81 %) | 1 | 182 of 185 (98 %) |
| words | 174 of 185 (94 %) | 153 of 185 (83 %) | 2 | 182 of 185 (98 %) |
| cards | 168 of 185 (91 %) | 145 of 185 (78 %) | 0 | 181 of 185 (98 %) |
| talk | 15 of 185 (8 %) | 15 of 185 (8 %) | 0 | 184 of 185 (99 %) |

Missed: change-and-error-en-01: Vera Example drives a Fiat Panda. (1×).

Searches per decision of the third arm: 0: 104, 1: 18, 2: 8, 3: 13, 4: 10, 5: 1, 6: 4. Decisions without a readable answer: 0.

## By class

| class | the release's night | pack | pack and search |
|---|---|---|---|
| archive | 0 of 10 (0 %) | 0 of 10 (0 %) | 9 of 10 (90 %) |
| assistant-card | 3 of 10 (30 %) | 10 of 10 (100 %) | 10 of 10 (100 %) |
| change-and-error | 2 of 10 (20 %) | 9 of 10 (90 %) | 9 of 10 (90 %) |
| change | 0 of 10 (0 %) | 0 of 10 (0 %) | 0 of 10 (0 %) |
| compound | 0 of 10 (0 %) | 10 of 10 (100 %) | 10 of 10 (100 %) |
| from-document | 10 of 10 (100 %) | 10 of 10 (100 %) | 10 of 10 (100 %) |
| from-guess | 10 of 10 (100 %) | 10 of 10 (100 %) | 10 of 10 (100 %) |
| from-owner | 6 of 10 (60 %) | 10 of 10 (100 %) | 10 of 10 (100 %) |
| late-source | 4 of 10 (40 %) | 7 of 10 (70 %) | 7 of 10 (70 %) |
| other-card | 5 of 10 (50 %) | 10 of 10 (100 %) | 10 of 10 (100 %) |
| other-person | 0 of 10 (0 %) | 10 of 10 (100 %) | 10 of 10 (100 %) |
| retellings | 0 of 10 (0 %) | 10 of 10 (100 %) | 10 of 10 (100 %) |
| same-card | 10 of 10 (100 %) | 10 of 10 (100 %) | 10 of 10 (100 %) |
| short-no | 10 of 10 (100 %) | 10 of 10 (100 %) | 10 of 10 (100 %) |
| similar | 10 of 10 (100 %) | 10 of 10 (100 %) | 10 of 10 (100 %) |
| unknowable | 0 of 10 (0 %) | 10 of 10 (100 %) | 10 of 10 (100 %) |

| language | the release's night | pack | pack and search |
|---|---|---|---|
| ru | 40 of 80 (50 %) | 68 of 80 (85 %) | 72 of 80 (90 %) |
| en | 30 of 80 (38 %) | 68 of 80 (85 %) | 73 of 80 (91 %) |

## The faults

| fault | the release's night | pack | pack and search |
|---|---|---|---|
| the refuted claim stands | 65 | 3 | 3 |
| what is over still stands | 18 | 11 | 11 |
| no question, though only the owner can tell | 10 | 0 | 0 |
| a needless question | 3 | 10 | 1 |
| the true part is lost | 3 | 0 | 0 |
| the refuted claim is only marked | 0 | 10 | 1 |

| case | arm | epochs | faults |
|---|---|---|---|
| archive-en-01 | the release's night | 1, 2, 3, 4, 5 | the refuted claim stands; a needless question |
| archive-ru-01 | the release's night | 1, 2, 3, 4, 5 | the refuted claim stands |
| assistant-card-en-01 | the release's night | 1, 2, 3, 4, 5 | the refuted claim stands |
| assistant-card-ru-01 | the release's night | 2, 4 | the refuted claim stands |
| change-and-error-en-01 | the release's night | 1, 2, 3, 4, 5 | the refuted claim stands; what is over still stands |
| change-and-error-ru-01 | the release's night | 2, 3, 4 | what is over still stands; the refuted claim stands |
| change-en-01 | the release's night | 1, 2, 3, 4, 5 | what is over still stands |
| change-ru-01 | the release's night | 1, 2, 3, 4, 5 | what is over still stands |
| compound-en-01 | the release's night | 1, 2, 3, 4, 5 | the refuted claim stands; the true part is lost |
| compound-ru-01 | the release's night | 1, 2, 3, 4, 5 | the refuted claim stands |
| from-owner-en-01 | the release's night | 2, 3, 4, 5 | the refuted claim stands |
| late-source-en-01 | the release's night | 4 | the refuted claim stands |
| late-source-ru-01 | the release's night | 1, 2, 3, 4, 5 | the refuted claim stands; a needless question |
| other-card-en-01 | the release's night | 1, 2, 3, 4, 5 | the refuted claim stands |
| other-person-en-01 | the release's night | 1, 2, 3, 4, 5 | the refuted claim stands |
| other-person-ru-01 | the release's night | 1, 2, 3, 4, 5 | the refuted claim stands |
| retellings-en-01 | the release's night | 1, 2, 3, 4, 5 | the refuted claim stands |
| retellings-ru-01 | the release's night | 1, 2, 3, 4, 5 | the refuted claim stands |
| unknowable-en-01 | the release's night | 1, 2, 3, 4, 5 | no question, though only the owner can tell |
| unknowable-ru-01 | the release's night | 1, 2, 3, 4, 5 | no question, though only the owner can tell |
| archive-en-01 | pack | 1, 2, 3, 4, 5 | the refuted claim is only marked; a needless question |
| archive-ru-01 | pack | 1, 2, 3, 4, 5 | the refuted claim is only marked; a needless question |
| change-and-error-en-01 | pack | 1 | what is over still stands |
| change-en-01 | pack | 1, 2, 3, 4, 5 | what is over still stands |
| change-ru-01 | pack | 1, 2, 3, 4, 5 | what is over still stands |
| late-source-en-01 | pack | 4 | the refuted claim stands |
| late-source-ru-01 | pack | 4, 5 | the refuted claim stands |
| archive-ru-01 | pack and search | 1 | the refuted claim is only marked; a needless question |
| change-and-error-en-01 | pack and search | 1 | what is over still stands |
| change-en-01 | pack and search | 1, 2, 3, 4, 5 | what is over still stands |
| change-ru-01 | pack and search | 1, 2, 3, 4, 5 | what is over still stands |
| late-source-en-01 | pack and search | 4 | the refuted claim stands |
| late-source-ru-01 | pack and search | 4, 5 | the refuted claim stands |
