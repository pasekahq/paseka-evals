# garden-baseline: the night gardener on an owner's archive, measured

The same measurement for every version of the night gardener (the stock night of `main` now,
gardener v1 next) on a **copy** of one owner's archive: a fresh Paseka stack, one night under a fixed
budget of input tokens, and four figures of what it grew. The script runs on the owner's own host;
its personal files (archive copy, garden, gold questions, verdicts) stay in the stack directory
there and never enter this repository. Here are only the script, a fictional fixture and its test.

## The figures

| Figure | How |
|---|---|
| Processed / screened share, tokens | `coverage`: every entry of the night's sources (and with `--archive-total` of the whole archive) weighed with the engine's own estimate (`night/spend.rs`: 4 per ASCII char, 7 per other, / 14), split by what the night did: **sent** (messages of the sessions its report lists as done, cut to `message_chars`), **cut** (the rest of those messages), **screened** (walked past but left out: other roles such as `tool`, blank text, a failed session), **not reached** (after the night's cursor) |
| Junk share | `facts` draws 30 random live facts (seeded) from `garden.sqlite3`; `judge-facts` has a model judge (Sonnet 5.5) mark each `ok` or `junk` with a reason (service, ephemeral, hypothetical, misattributed, vague, duplicate), its prompt carries eight worked examples; share = junk / facts with a verdict, and the report shows how many got none |
| Gold answered | `gold-eval`: C7 `search` of the stack's garden (k = 10, `private`, `no_miss`) with each gold question; the judge compares the facts it returns, rendered as the engine's `garden_search` shows them, with the gold answer: `yes`, `partial` or `no`; score = (yes + ½ partial) / questions with a verdict, and the report shows how many got none |
| Cost | the night's own report (`tokens_in` / `tokens_out` of every session, judge and merge call) priced at the list price of the night's model (route `small` = Sonnet 5.5: $2 / $10 per million; an upper bound, the report does not split cache reads), and the measurement's own calls (`calls.jsonl`) |

## The budget

`config --budget-tokens N` makes the stock night stop at N input tokens: every kind of input token
(uncached, cache read, cache write) is priced at 1 USD per million and output at 0, so the night's
`max_usd` counts input tokens in millions. Stage c (the history) gets 5/6 of N, the two judges
(stage d and stage e, each with its own `judge_max_usd`) 1/12 each. One run of `night` spends it;
the script never reruns the night. `night` exits 1 when the engine failed (a limit reached is not a
failure), and the report shows the engine's exit code: such a garden is only partly built.

## Gold questions

`gold-gen` asks a model (Opus 5.5) for up to three questions per document of a pool of primary
sources (chats, mail, diaries, biography, the owner's own turns in the dialogue) with a short answer,
a verbatim quote (checked against the document mechanically), a category (milestone, people, place,
decision, preference, work) and the document's type; `gold-pick` chooses 30 balanced ones. The pool
is built per owner by a small script next to the stack (it knows the archive's layout), not here.
The owner confirms the set (`confirmed` in `gold.jsonl`) before it is used to compare versions.

## Run

```sh
B=garden-baseline/baseline.py; D=<stack dir on the owner's host>
sqlite3 <owner archive> ".backup '$D/memory.archive'"   # a copy, never the live file; a plain cp misses the rows still in -wal
python3 -I $B config --dir $D --archive $D/memory.archive --bin <dir of paseka-engine, -memory, -garden, -garden-embed> \
  --gateway <qb gateway socket> --sources <the night's sources, in order> --message-chars 1500 \
  --budget-tokens 3000000 --embed-model <paseka-garden-e5-small.paseka-infer>
python3 -I $B up --dir $D
python3 -I $B night --dir $D                    # hours for 3M tokens; run it detached
python3 -I $B coverage --dir $D --archive-total
python3 -I $B facts --dir $D && python3 -I $B judge-facts --dir $D
python3 -I $B gold-gen --dir $D --docs docs.jsonl --owner "<who the owner is>" && python3 -I $B gold-pick --dir $D
python3 -I $B gold-eval --dir $D
python3 -I $B report --dir $D --label <set>    # report.json, report.md
python3 -I $B down --dir $D
python3 -I $B table <set1>/report.json <set2>/report.json   # one table, a column per set
```

`--embed-model` is the release's embedder file, or a directory holding `model.paseka-infer`; `--ort` is
only for a directory with the old ONNX model.

A night since v0.1.4 writes `entries.tsv`, the fate of every entry of its sources, and `coverage` reads it
with `queue.json` (the `**screened**` and `**not reached**` above are the older nights' cursor): sent / partial / cut / screened (a
failed unit included) / not reached of every entry it took stock of, the share the stock covers,
the queue's groups labelled and touched.

Model calls of the measurement go to the qb gateway's loopback Messages front (`--api`, default
`http://127.0.0.1:18790/v1/messages`) with the bearer in `--token-file` (or `BASELINE_TOKEN_FILE`),
so they are billed to the login of the gateway on that host. The front may answer
an old model name with a newer model, and its reply repeats the name asked (issue #99), so `calls.jsonl` does not
prove which model judged. To compare two runs, give `--judge-model` a route of the gateway pinned to one model and
check that route once over the gateway's socket, where `stop.model` is the vendor's own name. The night's $ line
assumes Sonnet 5.5 on route `small`. For v1, rerun the same steps with the
v1 binaries in `--bin` on a fresh copy of the same archive and the same `gold.jsonl` (`gold-eval --gold`).

## First load

How much of what matters the gardener has reached after each budget, when a large archive is loaded for the first time
(`first_load.py`, on top of `baseline.py`'s stack). The other figures of this directory look at one night; these follow
one queue over many.

`firstload/build.py` builds the archive from `firstload/items.txt` and a seed: a fictional owner, 2016 to 2026, ru and en,
six sources, 17,103 entries, 18M tokens by the engine's estimate, 13.4M of them agents' working files under `life/work/`.
Its 98 important things (documents, people, work, health, money, moves, preferences; 21 of them `top`) each have a
known place, 20 only inside `life/work/`; `manifest.json` pins the build's sha256, and it was frozen before the first
measured run. `first_load.py` runs the real `paseka-engine night` again and again on one state and puts a gateway of its
own between the engine and the model, which logs every call with its tokens and the things its prompt holds.

Two layers:

- **order** (`first_load.py order`, workflow `first-load.yml`): no model. Labels of the groups come from
  `firstload/labels-*.json`, recorded once from the model; an extraction answers no facts. The whole queue drains in
  about two minutes per label set. It shows the order alone: share of the important sent, what the tokens went on, the
  budget for 50, 80 and 95%, and the order's quality between a random one (0) and the ideal one (1). A gardener change
  that alters the label prompt still takes the recorded labels; a change of the groups' names needs new ones
  (`run --mode labels`). It takes every answer as good: a pack of units whose real answer would hit `max_tokens` counts as sent.
- **full** (`run --mode full --until 3`, then `garden`): real extraction to a chosen budget, the garden kept after
  each night, and a judge that says which of the sent things the garden holds.

"Sent" is mechanical: the prompt holds the thing's anchor text. Spend is split per unit: `important` holds a thing,
`service` is a working file or a coding session without one, `trivia` anything else, `labels` the calls that rate
groups. "Same calls reordered" sorts the calls of the same run another way; it is a bound, not a run. "Each group's best
calls first" keeps the queue's turns of the groups and is what ranking the units inside a group could win at most;
"best groups first" sends whole groups, the richest first, and is what perfect labels without any quota would win.

```sh
B=garden-baseline/first_load.py
python3 -I $B order --bin <dir of paseka-engine, -memory, -garden> --out out --work /dev/shm   # the cheap layer
python3 garden-baseline/firstload/build.py --out /tmp/set                                           # the full one
python3 -I $B up --dir $D --set /tmp/set --bin <bin> --embed-model <paseka-garden-e5-small.paseka-infer>
python3 -I $B run --dir $D --mode full --until 3 && python3 -I $B garden --dir $D && python3 -I $B score --dir $D
python3 -I $B down --dir $D
```

`firstload/slice.py` cuts a slice of an owner's archive copy in the same format, with the gold questions as the
things of known place; it and all it writes stay on the owner's host.

### Orders of the queue

`firstload/priority.py` tries an order without the engine: it takes a drained cheap run (`run --mode order --texts T`), sends the
same units again in another order at the price of the same calls, and scores that as `first_load.py` does. "queue" is the
engine's own rule in small (quotas by the square of a group's score, the smallest share of its quota next); it lands
within a tenth or so of the engine's log. An arm sees a unit's text, key, time and size and learns whether it held a
known thing only after sending it.

- **marks**: what a unit is, by regular expressions alone: its kind, the owner's share, how long and how regularly a chat
  runs, sums, dates, numbers and addresses, words of papers, health, work, moves, money, close people and likes (ru, en),
  the size of its folder, the look of a machine's output. The weights were set by hand on the tuning set.
- **learning**: a group's quota follows what its read units gave against the archive's own rate so far.
- **chosen**: the engine's queue, a group's best units by the marks first, with learning. Picked on the tuning set over its
  three label sets and committed before the first look at the held-out one.

`firstload/heldout.py` is that other archive: another owner, words, folders, sources, export format and seed, its 98 things
and its trivia written by claude-opus-5-5 from a brief that names no mark and asks for trivia that looks important.

```sh
F=garden-baseline/firstload; B=garden-baseline/first_load.py
python3 $F/heldout.py --out /tmp/held    # or build.py, the tuning set
python3 -I $B up --dir $D --set /tmp/held --bin <bin>
python3 -I $B run --dir $D --mode order --labels $F/heldout-labels-1.json --nights 1 && cp $D/night/queue.json queue-1.json
python3 -I $B run --dir $D --mode order --labels $F/heldout-labels-1.json --texts texts.jsonl   # on a fresh stack
python3 $F/priority.py --set /tmp/held --calls $D/calls-first-load.jsonl --texts texts.jsonl --queue queue-1.json
```

`queue.json` must be the first night's: the last night fits its budget, asks for no label and scores without them.

### The dense archive

`firstload/dense.py` builds the archive to judge an order on. build.py's and heldout.py's promise a real owner gains he does not
get, because of where their important things are: most of them in units under 1,000 tokens, which any order that takes the
cheap ones first finds at once. In a slice of a real owner's archive a lasting fact stands in four units of five, agents'
working files included, and nearly all of them are long. The sizes of dense.py's chats and files and the number of things in
them follow one half of that slice (aggregate figures alone); its phrases, `dense.json`, are written by claude-opus-5-5 from a
brief that names no mark of priority.py, on each subject both what lasts and what is of no use in a year, and their levels are
checked by a second reader that does not see what the author meant.

`firstload/likeness.py` is the check: the same model labels 240 random units of the slice and of the archive, and the orders are
compared by those labels. On the slice it runs on the owner's host only.

```sh
F=garden-baseline/firstload
python3 $F/dense.py --out /tmp/dense      # then up and run --mode order --texts, as above, with $F/dense-labels-1.json
python3 $F/likeness.py label --set /tmp/dense --calls C --texts T --queue Q --out labels.jsonl
python3 $F/likeness.py table --set /tmp/dense --calls C --texts T --queue Q --labels labels.jsonl --level top
```

An order that gains on build.py's archive and not on this one is not a gain. The reverse does not hold for orders without the
engine's quotas: see the results.

## Fixture and test

`synthetic/` is a fictional owner: `archive.jsonl` (nine archive entries over three sources),
`garden-facts.jsonl` (five garden facts, one of them junk), `gold.jsonl` (four questions, one about a
file the stock night never reads). `tests/test_garden_baseline.py` builds an archive and a garden
from them and runs config, coverage, facts, judge-facts, gold-eval and report against a stub model
front and a stub garden socket: no paseka, no model. `tests/test_first_load.py` checks the pinned
synthetic archive, the meter and the score.

## Results

The first baseline (stock night of main, `v0.1.1-nightly.20261215` = `65b2d9c8`, 3M tokens on two
owners' archives) is in the Hive card h_502a193b report; only aggregate numbers, no owner data.

### First load, main `cbc69cdd`, 2026-12-25

Synthetic archive, 1.0M stage-c tokens a night, tokens in the count of claude-sonnet-5-6 (`VENDOR`). The
cheap layer over three label sets, the mean (the least to the most where they differ):

| Spent | Important sent | Top sent | On important | On service files | On trivia | On labels |
|---|---|---|---|---|---|---|
| 0.50M | 29% (29% to 30%) | 43% | 18% (17% to 19%) | 11% (9% to 13%) | 61% (59% to 63%) | 10% |
| 1.00M | 40% (40% to 42%) | 44% (43% to 48%) | 12% | 9% (7% to 11%) | 74% (72% to 76%) | 5% |
| 2.00M | 70% | 76% | 12% | 11% (10% to 13%) | 72% (70% to 73%) | 5% |
| 3.00M | 76% | 81% | 9% | 15% (14% to 16%) | 71% (70% to 73%) | 5% |
| 5.00M | 80% | 81% | 6% | 25% (24% to 27%) | 64% (63% to 66%) | 5% |
| 10.00M | 89% (89% to 90%) | 95% | 3% | 44% (44% to 45%) | 47% (47% to 48%) | 5% |
| 20.00M | 98% | 100% | 2% | 65% | 28% | 5% |
| whole queue | 100% | 100% | 1% | 79% | 15% | 5% |

| Sent by category | documents | health | money | moves | people | preferences | work |
|---|---|---|---|---|---|---|---|
| 0.50M | 8% | 39% (33% to 42%) | 8% | 33% | 47% | 15% | 42% |
| 1.00M | 8% | 58% | 26% (23% to 31%) | 67% | 53% | 18% (15% to 23%) | 54% |
| 2.00M | 62% | 67% | 62% | 100% | 82% | 46% | 79% |
| 3.00M | 62% | 67% | 69% | 100% | 94% | 54% | 83% |
| 5.00M | 62% | 75% | 77% | 100% | 100% | 54% | 88% |
| 10.00M | 92% | 83% | 92% | 100% | 100% | 67% (62% to 69%) | 92% |
| 20.00M | 100% | 100% | 100% | 100% | 100% | 85% | 100% |
| whole queue | 100% | 100% | 100% | 100% | 100% | 100% | 100% |

| Budget for | queue | queue, top | ideal order | random order |
|---|---|---|---|---|
| 50% of the important | 1.24M (1.23M to 1.25M) | 1.08M (1.06M to 1.09M) | 0.10M | 14.18M (14.07M to 14.26M) |
| 80% of the important | 5.54M (5.25M to 6.11M) | 2.17M (2.16M to 2.18M) | 0.17M | 26.33M (26.16M to 26.43M) |
| 95% of the important | 15.83M (15.09M to 16.37M) | 8.13M (7.17M to 8.99M) | 0.26M | 34.49M (34.40M to 34.54M) |

| Order quality (0 random, 1 ideal) | |
|---|---|
| whole | 0.80 (0.80 to 0.81) |
| first tenth | 0.56 |

| Same calls reordered | 0.50M | 1.00M | 2.00M | 3.00M | 5.00M | 10.00M | 20.00M | whole queue | 80% at |
|---|---|---|---|---|---|---|---|---|---|
| each group's best calls first | 45% (44% to 46%) | 63% (60% to 67%) | 83% | 86% | 93% (90% to 97%) | 100% | 100% | 100% | 1.77M (1.74M to 1.79M) |
| best groups first | 76% | 84% | 90% | 93% | 97% | 100% | 100% | 100% | 0.67M |
| service files last | 30% | 43% (40% to 47%) | 73% (72% to 73%) | 77% | 87% (85% to 89%) | 100% | 100% | 100% | 4.01M (3.82M to 4.34M) |
| labels free | 30% | 45% (44% to 47%) | 70% | 77% | 80% (80% to 81%) | 90% | 98% (98% to 99%) | 100% | 5.23M (4.95M to 5.77M) |
| smallest calls first | 24% (22% to 24%) | 52% | 74% | 84% | 90% | 92% | 100% | 100% | 2.41M |

The full layer, two runs to 3M tokens:

| Garden after | Important sent | Important in the garden | Top in the garden | Facts |
|---|---|---|---|---|
| 1.00M | 50% (49% to 51%) | 44% (44% to 45%) | 55% (52% to 57%) | 194 (192 to 197) |
| 2.05M (2.01M to 2.08M) | 70% | 62% | 74% (71% to 76%) | 308 (305 to 310) |
| 3.05M (3.01M to 3.09M) | 76% | 69% (68% to 69%) | 79% (76% to 81%) | 346 (340 to 351) |

- The loss is in the order: about nine in ten of the important things sent are in the garden (86 to 92%).
- 80% of the important takes 5.5M tokens where the ideal order takes 0.17M; from 1M on, over 80% of the spend holds
  nothing important.
- What comes last: preferences said in passing to the assistant or in coding sessions, documents, and papers inside
  `life/work/`.
- Service files last wins 1.4 times on the way to 80% (4.0M); ranking the units inside each group wins up to 3 times
  (1.8M), the right groups first up to 8 (0.7M). The last two know where the things are, so they are ceilings.
- The labels, asked again every night, cost 5 to 6%.
- The extraction prompt is about 2,300 tokens, sent whole with every call and never read from the cache: with 1.4 units a
  call it is about a third of the spend of the first 3M.

`v0.1.4-nightly.20261224`, the release the workflow takes on a pull request here, sends 58% after 0.5M and 64% after 1M
where main sends 29% and 40%, and 80% after 1.8M where main takes 5.5M. The likely cause is paseka `f9c131e5`: a pack of small units (mail, short dialogues) holds
2 at most, before it 16, so the prompt is paid for more often. The nightly's figure is a ceiling: its large packs hit
`max_tokens` in real nights and their units were left (paseka#1097), which this layer does not see.

### Orders of the queue, main `ae31582b`, 2026-12-25

Three label sets each, the mean (the least to the most where they differ); all arms and budgets in
`firstload/orders-2026-12-25.json`.

| Order | Tuning: 80% at | quality | first tenth | Held-out: 80% at | quality | first tenth |
|---|---|---|---|---|---|---|
| main as it is | 5.5M | 0.82 | 0.60 | 9.1M (8.9 to 9.3) | 0.75 | 0.43 |
| queue, packs of 16 | 1.9M | 0.87 | 0.73 | 4.9M (4.5 to 5.1) | 0.83 | 0.60 |
| queue, small folders first | 5.3M (5.3 to 5.4) | 0.80 | 0.54 | 8.3M (8.1 to 8.4) | 0.76 | 0.43 |
| queue, agents' folders last | 5.8M (5.7 to 5.8) | 0.81 | 0.54 | 6.7M | 0.79 | 0.42 |
| queue + learning | 2.3M | 0.83 | 0.64 | 7.5M (7.2 to 7.6) | 0.80 | 0.46 |
| queue + 10% random | 5.1M (4.8 to 5.2) | 0.79 | 0.53 | 8.9M (8.6 to 9.4) | 0.75 | 0.41 |
| queue, best units of a group first | 1.6M (1.5 to 1.7) | 0.93 | 0.76 | 2.2M (2.0 to 2.4) | 0.92 | 0.65 |
| **chosen** | 1.2M | 0.94 | 0.82 | 1.7M (1.6 to 1.9) | 0.94 | 0.70 |
| chosen + 10% random | 1.3M (1.3 to 1.4) | 0.94 | 0.80 | 2.0M (1.8 to 2.1) | 0.93 | 0.66 |
| chosen, packs of 4 | 0.8M (0.8 to 0.9) | 0.95 | 0.86 | 1.5M (1.1 to 1.8) | 0.95 | 0.76 |
| marks alone, no quotas | 1.0M | 0.96 | 0.83 | 1.2M | 0.96 | 0.80 |
| marks + learning, no quotas | 0.4M | 0.97 | 0.90 | 0.7M | 0.98 | 0.91 |

The full layer, one run each on the tuning set (the chosen order by marking all other units done; without the labels it
also needs, 5% more):

| | Spent | Important sent | Important in the garden | Top in the garden |
|---|---|---|---|---|
| main | 1.14M | 53% | 45% | 62% |
| main | 2.04M | 73% | 65% | 76% |
| chosen | 0.88M | 70% | 57% | 76% |
| chosen | 1.78M | 95% | 83% | 95% |

- **Not a change to port as it is.** On a slice of a real owner's archive the chosen order gains nothing like this over main;
  why, and an archive that shows it, is in "The dense archive" below.
- **Why main is slower than the nightly of 2026-12-24**: `f9c131e5`, confirmed. Main with packs of up to 16 (`max_tokens` 56,000)
  reaches 80% at 1.8M, as the nightly does; packs of 4 at 3.5M, of 9 at 2.2M, of 2 at 5.5M. With answers of the size ADR-0186
  measured (2,549 tokens a unit) the nightly never drains: over a third of its first 3M goes to cut answers.
- In the full runs here an answer took about 390 tokens for one unit and 650 for two, the longest 2,476, and none of 639 was
  cut, so for thin units a pack of 2 is stricter than it needs to be; main already splits a pack that is cut.
- Small folders first and agents' folders last change little by themselves; the labels already do most of it.
- A tenth of the calls at random costs 10 to 15% on the way to 80% and finds one to four things of 98 in the first 2M.
- What the gardener sees of a unit is clean on synthetic data: 82% of the units with a known thing gave a fact, 1% of the others.

### The dense archive, main `e381960c`, 2026-12-25

By the model's labels of 240 random units; `top` is what a new assistant should know first, `main` also what else lasts. The
orders on build.py's archive go by its own 98 things; asked about 210 of its units, the model found the thing in 55 of 56
and named one in two of the 154 others. dense.py's orders are the mean of three label sets, and a rerun moves a figure by up
to 0.07.

| | Slice | build.py | dense.py |
|---|---|---|---|
| Units with a thing of `main`, of `top` | 79%, 34% | 5%, 3% | 89%, 40% |
| Agents' files with a thing of `main` | 77% | 1% | 92% |
| Things in units under 1,000 tokens | 4% | 70% | 1% |
| The unit a thing stands in, median | 14,500 tokens | 260 | 13,400 |
| Said in passing | 31% | 43% | 28% |
| Lines with a telling word: things of `top`, of `main`, other lines | 68%, 48%, 9% (one half) | 32%, 32%, 13% | 71%, 50%, 6% |

| 80% of the important at, share of the queue; to main's queue | Slice, `main` | Slice, `top` | build.py | dense.py, `main` | dense.py, `top` |
|---|---|---|---|---|---|
| main's queue | 72% | 70% | 13% | 76% | 80% |
| packs of 16 | 0.99 | 0.99 | 0.37 | 0.99 | 0.99 |
| queue + learning | 0.96 | 0.87 | 0.45 | 0.99 | 0.98 |
| best units of a group first | 0.96 | 0.99 | 0.32 | 1.01 | 0.94 |
| chosen | 0.95 | 0.90 | 0.24 | 1.02 | 0.93 |
| marks alone, no quotas | 0.84 | 0.84 | 0.19 | 1.00 | 0.97 |
| marks + learning, no quotas | 0.90 | 0.74 | 0.08 | 1.04 | 0.97 |

- **What it reproduces**: no order that gains little on the slice gains on dense.py; main's queue is about as good as a
  random one on both. The rule of likeness was written before the build, dense.py was set by one half of the slice's groups
  and compared with the other half once.
- **What it does not**: the rule as written failed. Two orders missed where one was allowed: marks without the engine's
  quotas gain 17 to 45% on that other half and 3% at most here (10 to 23% if all its things count, not a sample), so this
  archive cannot be used to turn such an order down. The AUC inside groups missed too (0.36 against 0.59 on `top`), but two
  samples of 240 units of this one archive give 0.36 and 0.56: 240 units do not measure it.
- **What makes the gap**, by building dense.py with one property changed: with 119 things instead of thousands the chosen
  order still gains nothing (0.94 of the queue), nor without any idle line on the same subjects (1.03); with 81 things put
  in short units alone the old picture is back (the queue reaches 80% at 12% of itself, chosen 0.37, marks 0.19). With no
  life of the owner in the agents' files the queue gets there at 36% of itself and marks gain 26%: the second cause.
- Telling words do mark the lines that matter in a real archive. A unit has hundreds of lines, so nearly every long one has
  both.
