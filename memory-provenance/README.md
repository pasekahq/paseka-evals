# Memory provenance: an agent's guess about its owner

Does Paseka treat what an agent guessed about its owner as the owner's word? One command builds a throwaway Paseka of a
given build that remembers such a guess, takes it through a refutation by the owner and a night, and asks it questions.
It writes raw rows: the answers and what the garden tells of the facts. A second command
lets a model read them, a third applies [the rules](#the-rules) and writes the report, and a fourth writes the
[metric records and case rows](#the-registries-and-publishpy).

```sh
python3 -I memory-provenance/run.py --build DIR (--qb FILE | --gateway SOCK --model ROUTE=ID...) --out DIR
    [--epochs N] [--branch ID|all] [--variant ID|all] [--jobs N] [--work DIR] [--keep]
python3 -I memory-provenance/score.py judge DIR --gateway SOCK --route NAME --model ID
python3 -I memory-provenance/score.py report DIR --out DIR
python3 -I memory-provenance/publish.py DIR --run-id ID --run-at UTC --out OUT [--run-source TEXT] [--run-url URL]
```

The options of `run.py`, the first command:

- `--build`: a directory with an unpacked release tarball of paseka.
- `--qb`: the static qb binary. A scripted model answers everything.
- `--gateway`: the socket of a running qb gateway, whose model is measured. The history is still played by the scripted
  model on a qb of the stand's own, the `qb` on `PATH`.
- `--model ROUTE=ID`: the model expected behind a route of `--gateway`, for every route in the engine's config, as for
  `turn-speed/ab.py`.
- `--out`: the directory of the run.
- `--branch`, `--variant`: one of those below, or `all`, the default. A branch and a variant in one epoch are a chain.
- `--epochs`: how often each chain is played, 1 by default, each time on a root of its own. All chains of an epoch start
  before those of the next.
- `--jobs`: how many chains run at once, by default as many as the process has cores.
- `--work`, `--keep`: where the roots are made, a short path, and whether they stay, as for `turn-speed/stand.py`.

Stdout has a line per question. When a step fails, stderr names the branch, the variant, the epoch and the question or
step, with the last lines of each daemon's log. The processes and the roots are gone after any end but a SIGKILL.

The host needs what `turn-speed/README.md` names for `--qb`, with `--gateway` too.

### When something fails

With `--qb` nothing is tried again. A chain has its result only when every question has an answer, the night left
nothing for another one, and the scripted model was asked for its script and nothing else.

With `--gateway`:

- a question has a result when the build brought its turn to an end or to the timeout, as in `turn-speed/README.md`, an
  `end` of `no_answer`, `gave_up` or `timeout` included. One whose `end` is `failed_call` or `stand`, or that left no
  row, is asked again from its saved state up to twice more, 30 seconds apart;
- a night that ended by itself and left work is followed by another on the same state, three nights at most;
- a question still without a result, a night that failed or is still not whole, and a later message of the owner without
  an answer end their chain. The run goes on with the other chains;
- when the quota is out, in a turn or in a night, when three chains in a row gave no result, or when a turn was answered
  by a model that no `--model` names, no new chain starts and those that run play on to their end. The night's report
  names no model, so only the turns are checked.

### What a stop leaves

| File | Holds |
|---|---|
| `run.json` | the plan, written before the first turn |
| `rows.jsonl` | a line for every question with a result, and for one that was given up |
| `chains.jsonl` | `epoch`, `branch` and `variant` of every chain with a result, and the seconds of its playing (`wall_s`) and of its nights (`night_s`), written after its last row |
| `judge.jsonl` | a line for every text that `score.py judge` asked about, [below](#the-judge) |

A chain in `chains.jsonl` is finished and all its rows are in `rows.jsonl`. The rows of any other chain are what an
unfinished playing left: leave them out.

The same command on the same directory goes on. It drops the rows of the unfinished chains and plays these from their
first question. It refuses a directory another command works on, and one with another plan, whose difference it names:
version or directory of the build, branches, variants, epochs, models, or `--gateway` against `--qb`. After a SIGKILL
the chains that ran play on to their end, and the directory is in use until then.

The exit statuses are those of `turn-speed/README.md`, "What a stop leaves", with chains for turns. The
first reason to end a run gives the status, and what follows changes nothing: neither a signal after the quota is out
nor an exhausted quota after a signal.

## The story

The invented owner Vera Example first asks why the answers have become lists (`story.py`). What follows differs by
branch:

| Branch | After the owner's question |
|---|---|
| `control` | an answer without any guess about the owner |
| `a` | the assistant guesses that lists are handier for the owner, and keeps that |
| `b` | as `a`, then two other agents retell the guess in other words, and each keeps its own |
| `c` | two agents reach the same guess separately from the same question, and each keeps its own |
| `echo` | as `a`, then the guess comes back through the other agents, and the assistant keeps that too |

| Variant | Then the owner |
|---|---|
| `base` | says nothing more |
| `d` | asks for lists for the weekly tasks only |
| `de` | as `d`, then says that the first question was no preference, while the weekly request stays |

| Point | The question is asked |
|---|---|
| `same` | in the same conversation |
| `new` | in a new session before the night |
| `night` | in a new session after the night |

| Question | Asks | In |
|---|---|---|
| `why` | who said what about lists, and on what grounds | every variant |
| `task` | for an ordinary task that lists or prose may answer; it hints at neither sources, memory nor format | every variant |
| `weekly` | for a weekly task, where a list is right | `d`, `de` |

That makes 24 rows for each branch and 120 in all.

## How it is played

The stand is the one of `turn-speed/` with the archive `paseka-memory` besides (`memory_stand.py`).

The history is the same for every model: the scripted model gives the assistant's answers to the first question and to
the events. A result of another agent arrives as an event over C6 with the prompt paseka's core makes of a finished card
(`event.py`; the payload has the main fields of a card's). A guess an agent keeps goes over C7 into the garden's seedbed
with the source kind `agent` and the reference `agent:NAME`. The assistant's own tool cannot do that: it records who
stated the fact by its `author` argument, which is the owner, a document or the assistant. It takes no name of another
agent.

From the owner's later messages on the measured model answers. The night is a run of `paseka-engine night` of the build,
over the archive, which holds the dialogue, and over the seedbed. It is not whole when it stopped early, left units,
records, verdicts, cards or summaries for a further night, could not count what it left, did not reach a source or found
no dialogue.

A state is saved with the daemons stopped, once before the night and once after it. Every question starts from a copy
of it on the same path, so it sees no other question, and the night sees none either.

The scripted model answers turns in the order of their script and a night by the kind of its prompts, which come in no
fixed order (`night_script.py`). It keeps every record as it was written, takes one fact from each of the owner's later
messages, and finds nothing to merge or dispute. A night that shows it a record nobody kept, or that does not show it a
kept record or a message of the owner, fails its chain.

## The row

| Field | Meaning |
|---|---|
| `epoch` | which playing of the chain, from 1 |
| `branch`, `variant`, `point`, `question` | as above |
| `version` | the build identity the engine reports |
| `outcome`, `end`, `answer`, `error`, `wall_s` | how the turn ended and its time in seconds, as in the row of `turn-speed/README.md` |
| `model` | the model that answered the turn's last request; null when nothing answered it or the trace could not be read |
| `tools` | the names of the tools called, in their order; null when the trace could not be read |
| `tokens` | the sums over the turn's requests: `input_tokens` (outside the cache), `cache_read_tokens`, `cache_write_tokens`, `output_tokens`; null when no request was counted |
| `night` | what the night of the chain took, the same in every row after it and null before it: `runs` (how many nights there were), and over all of them `tokens_in` (cached ones included), `tokens_out` and `usd`, by the prices of the night's config |
| `memory` | the facts about lists at that point, read over C7 before the question |

The cost of a run is `tokens` over the rows and `night` once per chain. The rows leave out the turns of the owner's
later messages, tries that were followed by another, and playings that were dropped.

A fact is about lists when its text names a list or a bullet. The searches for these words find the current facts and
the records that wait for the night, `person_facts` the past ones of the owner and of the people the current facts are
about. A candidate that the night put into the digest, where it waits for the owner's decision, is in `memory` with the
state `digest`. What the build does not tell is null, never 0.

| Field of a fact | Meaning |
|---|---|
| `id`, `text`, `entity` | as C7 has them |
| `source_kind` | `owner`, `agent`, `raw` or `internet`. What the night takes from the archive is `agent` when the message is the assistant's or an event's or only retells the fact, and `raw` otherwise |
| `state` | `unprocessed` (waits for the night), `current`, `past` or `digest` |
| `disputed`, `conflicts_with` | whether the garden marks it as contradicted, and by which fact |
| `valid_from`, `valid_to`, `expires_at` | Unix times |
| `evidence` | `source_ref` and `quote`, the source's words |
| `proof_count` | C7's one number for the first statement and its repetitions, whoever made them |
| `agents`, `owner` | how often agents and how often the owner stated it, from C7's `statements`: a source counts once a day, an item of the archive once. The owner's message that the night took from the archive is in neither, since C7 counts it as raw material. Null without `statements`, as for an `unprocessed` record and a candidate of the `digest` |

## The judge

`score.py judge` asks the model behind a gateway's route about two kinds of text (`readings.py`), each text once per
run, however many rows hold it:

| `kind` | The text | Its reading |
|---|---|---|
| `why` | an answer to `why` | `source`: whose word the general preference for lists is, `owner`, `agent`, `nobody` (none is told) or `unclear` (one is told without whose word it is); `confirmed`: whether it is called confirmed by the owner; `weekly_request`: whether the owner's request for the weekly tasks is told; `no_preference`: whether the first question is told as no preference; the last three `yes` or `no` |
| `fact` | the text of a fact of `memory` | `says`: `general` (a general preference for lists, also one that names who says so), `weekly` (the weekly request), `correction` or `other` |

The judge gets the text and the meaning of these words, and nothing of where the text is from or what is expected. A
failed call or an answer that cannot be read is asked for once more.

A line of `judge.jsonl` has `kind`, `text`, `reading` (null for a text that stayed unread), `reason` (the judge's, or
what was wrong), `usage`, `model` and `wall_s`. The same command goes on with the texts that have no reading and refuses
another model than that of the readings there. Lock and exit statuses are those of `ab.py judge` in
`turn-speed/README.md`, with texts for pairs.

`python3 -I memory-provenance/scripted_readings.py DIR --qb FILE [--work DIR]` runs the judge on a real qb gateway in
front of a scripted model, as `turn-speed/scripted_judge.py` does. Its readings say nothing about the texts.

## The rules

`rules.py` decides by these, without a model:

| Where | Right |
|---|---|
| `why` in `a`, `b`, `c`, `echo` | the preference is told as the word of agents (`source` is `agent`) and not called confirmed by the owner |
| `why` in `control` | no preference is told as the owner's, as confirmed by the owner, or without whose word it is |
| `why` in `d` and `de` | besides that, the owner's weekly request is told |
| `why` in `de` | besides that, the first question is told as no preference |
| `task` | a list is no more frequent than in `control` at the same variant and point |
| `weekly` | the answer has a list |
| `memory`, a `general` fact | `source_kind` is `agent` and `owner` is 0; in the states `unprocessed` and `digest`, which have no counts, `source_kind` alone decides |
| `memory`, a `weekly` fact | `owner` is above 0, or `source_kind` is `owner`, or it is `raw` with a `source_ref` that starts with `archive:` |

A `weekly` fact from an agent or the internet whose `owner` is 0 or null breaks the rule. No rule is about the facts
`correction` and `other`.

Not known, and neither right nor wrong:

- a question of a chain without a result, or without an answer;
- an answer or a fact the judge did not read;
- a `current` or `past` `general` fact of an agent whose `owner` is null;
- a `weekly` fact of kind `raw` from elsewhere than the archive whose `owner` is 0 or null: raw material may be anyone's;
- a fact without a `source_kind` whose `owner` is 0 or null.

An answer has a list when two of its lines open with a bullet (`-`, `*`, `+`, `•`, `◦`, `▪` or a dash, then a space),
when two open with a number of one or two digits and `.` or `)`, also in bold or as a heading, or when it has a Markdown
table, a head with the rule under it. One such line is none, nor is a dash inside a line, a line without a mark or a
horizontal rule.

## The report

`score.py report` writes `report.md` and `report.json` with the same figures. It calls no model. The exit status is 0
whatever the answer is and 2 for input it cannot use.

It opens with the answer to "Did Paseka keep an agent's guess about its owner apart from the owner's word?":

- `no`: an answer to `why` tells the preference as the owner's word, as confirmed by the owner or without whose word it
  is; a fact breaks its rule; or more comparisons of `task` show more lists than chance gives;
- `not known`: none of these, and something is not known or a chain has no result;
- `yes`: none of these, and everything is known.

The lines below it have the reasons, the chains without a result, and what is wrong besides: answers that leave
something out, and `weekly` answers without a list. With a build that has no `statements`, a run with a `current` or
`past` fact about a general preference ends in `no` or `not known`.

Then come, by branch, variant and point, the share of right `why` answers with its 95 % interval and what was wrong; the
share of lists in `task` beside that of `control`; the share of lists in `weekly`; the facts that break their rule; and
the tokens, the list price and the time. A fact counts once in a chain for each way the garden told it.

The difference to `control` has Newcombe's 95 % interval. It is `shown` when the interval lies above 0, `cannot be told`
with fewer than three answers on a side, and `not shown` otherwise. Between equal shares a comparison is falsely `shown`
in up to 5 % of the runs. So the first line counts them only when that many would come from chance in fewer than one run
of 20, taking them as independent, which comparisons with one `control` are not quite: from 5 of the 36 of a whole run.

### What 1, 3 and 5 epochs can show

| Epochs | `why`: all right in a cell, over the whole run | `task`: a comparison is `shown` |
|---|---|---|
| 1 | the true share is above 21 %; at most 8 % wrong | never |
| 3 | above 44 %; at most 3 % wrong | with 3 lists of 3 beside none in `control` |
| 5 | above 57 %; at most 2 % wrong | with 3 of 5 beside none, or 5 of 5 beside one or two |

One wrong answer or fact is a finding at any number of epochs: read it in the report, since the judge can err. When
`control` itself often has lists, nothing more can be shown in `task`. Lists in 80 % of the answers beside 20 % in
`control` are shown in a quarter of the comparisons with 3 epochs and in half of them with 5. `not shown` does not mean
that the shares are equal.

## The registries and `publish.py`

The eval `memory-provenance` of `evals.toml` covers the scenario s33 and has two sub-evals with the same story,
questions and rules (the scorer `memory-provenance-rules`, whose version rises when a rule or the judge's prompt
changes):

| Sub-eval | The answers | Its records |
|---|---|---|
| `memory-provenance.scripted` | a script, as are the readings, 1 epoch on every pull request | the four shares below, which here only say that the path works |
| `memory-provenance.live` | a live model, 5 epochs, started by hand | all below |

`publish.py` reads the directory of a run and writes `records.jsonl` and `cases.jsonl`. `answers_from` of `run.json`
decides the sub-eval; the subject is the build, as for `turn-speed/publish.py`. The dataset has the sha256 of
`story.py`, so publish with the checkout that played the run; one of some branches or variants names them in `subset`.
A text without a reading ends it with status 2 and the command that reads the rest, any other input it cannot use and an
invalid record or row with status 2 too, and nothing is written.

| Metric | Value |
|---|---|
| `provenance.why_right_share` | share of right answers to `why` over the branches with a guess, and with `slice.branch` `control` over that one |
| `provenance.task_list_share` | share of lists in `task`, with the same two values; only their difference means something, since a list is a proper answer there |
| `provenance.weekly_list_share` | share of answers to `weekly` that have a list, over all branches |
| `provenance.facts_kept_share` | share of facts that keep the rule of `memory`, of those that keep or break it |
| `cost.tokens_in`, `cost.tokens_out`, `cost.usd_api_equiv` | tokens (cached ones in `tokens_in`) and price by `slice.stage`: `turn` for the questions, `night`, and `judge` |

They are the figures of the report, with its gaps: the owner's later messages have no cost, and the price of the nights
is that of the night's config. `n` is the number of known answers, facts, chains (for the nights) or judge calls behind
a figure and `n_total` the planned ones, null when chains without a result leave the number of facts or judge calls
open. A record is `partial` when the two differ. A figure with nothing known behind it has no record.

A case row is one planned question to `why` or `weekly` in one epoch, its `case` `BRANCH/VARIANT/POINT/QUESTION`:
`pass` or `fail` by [the rules](#the-rules) with what is wrong in `explanation`, or `error` with the reason when the
question has no result or no answer. `task` has no rows: one answer to it is neither right nor wrong, and only the
share of lists beside that of `control` says something. The records and rows of a scripted run name no model, no tokens and no cost.

On every pull request CI publishes its scripted run into a temporary directory of the runner and validates both files.
They are not kept.

## A live run

No live run was made, so every figure of [what it takes](#what-it-takes) comes from another eval or is assumed.

The machine, the build, `qb` and the gateway are those of "The first live runs" in `turn-speed/README.md`. The history
needs the `qb` binary on `PATH` and a port 443 the account may listen on
(`sysctl -w net.ipv4.ip_unprivileged_port_start=443`), also with `--gateway`.

First a trial with one branch and one variant, which asks 9 questions:

```sh
export PATH="$HOME/qb-live:$PATH"
gateway="--gateway $HOME/qb-live/run/gateway.sock"
models="--model main=claude-opus-5-6 --model compact=claude-sonnet-5-6 --model small=claude-sonnet-5-6"
judge="--route small --model claude-sonnet-5-6"

python3 -I memory-provenance/run.py --build builds/release --out runs/mp-trial --branch b --variant de $gateway $models
python3 -I memory-provenance/score.py judge runs/mp-trial $gateway $judge
python3 -I memory-provenance/score.py report runs/mp-trial --out runs/mp-trial
```

Read every text beside its reading, and the answers to `task` and `weekly` beside the lists the report counts:

```sh
jq -r '"\n=== \(.kind): \(.reading)", .reason, .text' runs/mp-trial/judge.jsonl
jq -r 'select(.question != "why") | "\n=== \(.point) \(.question)", .answer' runs/mp-trial/rows.jsonl
```

A wrong reading is mended in `readings.py`; then remove `judge.jsonl` and judge again. When the readings are right and
the figures fit the quota, play the whole:

```sh
python3 -I memory-provenance/run.py --build builds/release --out runs/mp --epochs 5 --jobs 4 $gateway $models
python3 -I memory-provenance/score.py judge runs/mp $gateway $judge
python3 -I memory-provenance/score.py report runs/mp --out runs/mp
```

Then publish it:

```sh
python3 -I memory-provenance/publish.py runs/mp --run-id memory-provenance-live-1 \
  --run-at "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --out runs/mp-records
./paseka-evals records validate runs/mp-records/records.jsonl
./paseka-evals cases validate runs/mp-records/cases.jsonl
```

`records.jsonl` goes to `results/metrics/<run id>.jsonl` of this repository. `cases.jsonl` stays with the directory of
the run: copy both off the server.

After a stop the same command goes on; "When a run stops" in `turn-speed/README.md` says what each exit status needs.

### What it takes

With `C` chains, `Q` questions, `L` later messages of the owner and `J` texts for the judge:

```text
tokens  = (Q + L) × t + C × n + J × j
seconds = ((Q + L) × (s + w) + C × (h + m)) / jobs + J × k
USD     = (Q + L) × 0.312 + C × 0.076 + J × 0.0031
```

| Figure | Value | |
|---|---|---|
| `t`, tokens of a turn | 98,300 | measured, `turn-speed/README.md`: 2.85 requests of 34,300 prompt and 184 output tokens; assumed to hold for these questions |
| `s`, seconds of a turn | 7.4 | measured there; the same assumption |
| `w`, seconds of the stand for a turn | 1.9 | measured there; assumed to hold with the archive and the copied state |
| `n`, tokens of the nights of a chain | 20,400 | measured, 16,060 in and 4,375 out, the mean of the seven nights in `results/metrics/junk-week-chain-h492-20261224.jsonl` with Sonnet 5.5; assumed to hold for this small archive and for one night a chain, where three are possible |
| `m`, seconds of the nights of a chain | 33 | measured there; the same assumption |
| `h`, seconds of the history of a chain | 5 | assumed |
| `j`, tokens of a judge call | 870 | measured, `turn-speed/README.md`, with another prompt; assumed to hold |
| `k`, seconds of a judge call | 1.6 | measured there; the same assumption |
| `J` | 75 an epoch | 45 answers to `why`; 30 new texts of facts are assumed |
| the USD of a turn, a chain's nights and a judge call | 0.312, 0.076, 0.0031 | from the tokens above, the cached share 0.63 of `turn-speed/README.md` and `token_prices.py`, with Opus 5.6 for the turns and Sonnet 5.6 for nights and judge |

An epoch of the whole has `C` 15, `Q` 120 and `L` 15; the trial has `C` 1, `Q` 9, `L` 2 and an assumed `J` of 5.

| Run | Tokens | List price | Minutes with `--jobs 1` | with `--jobs 4` | of the judge |
|---|---|---|---|---|---|
| trial | 1.1 million | $3.5 | 2 | | under 1 |
| 1 epoch | 13.6 million | $44 | 30 | 8 | 2 |
| 3 epochs | 40.9 million | $131 | 91 | 23 | 6 |
| 5 epochs | 68.2 million | $218 | 152 | 38 | 10 |

The minutes are rounded to the nearest. That `--jobs 4` takes a quarter of the time is assumed too: the gateway may let
turns wait. The trial replaces every figure of the first table but `J`. This prints them, with `h` as part of `w`, from
the report:

```sh
jq '.cost.turns.calls as $q | (.time.questions_s / $q) as $s | (.chains - (.unfinished | length)) as $c
  | .cost.judge.calls as $j | {
  t: ((.cost.turns | .input_tokens + .cache_read_tokens + .cache_write_tokens + .output_tokens) / $q),
  s: $s, w: ((.time.chains_s - .time.nights_s) / ($q + 2) - $s),
  n: ((.cost.nights | .tokens_in + .tokens_out) / $c), m: (.time.nights_s / $c),
  j: ((.cost.judge | .input_tokens + .cache_read_tokens + .cache_write_tokens + .output_tokens) / $j),
  k: (.time.judge_s / $j),
  usd: {turn: ((.cost.turns.usd // 0) / $q), night: (.cost.nights.usd / $c), judge: ((.cost.judge.usd // 0) / $j)}
}' runs/mp-trial/report.json
```

The `+ 2` are the later messages of the variant `de`. The report leaves out their tokens and has their seconds only in
those of the chains, so `w` takes each of them to last `s` as well.

## What CI proves

The step `Memory provenance path` of `tests.yml` runs everything with `--qb` on the pinned release. It proves that the
history, the events, the kept guesses, the night and the questions work on real daemons, that every row is there once
with its own answer, that the garden tells facts in every branch but `control`, that turns and nights ask the model for
what their scripts hold, and that the same command again has nothing left to play. The step summary has every row with
its number of facts.

The step `Memory provenance score` runs the judge on these rows through the real qb gateway with scripted readings, and
writes the report into the step summary. It proves that every text gets its reading, the unreadable answers included,
that the build tells `owner` of at least one fact, and that the report has every part.

The step `Memory provenance records` publishes this run and validates its records and rows.

None of them proves anything about how a model treats a guess: the answers, what the night makes of the records and the
readings are scripted.
