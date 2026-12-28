# Turn speed: the scenarios and their stand

One command starts a throwaway Paseka of a given build for each scenario, sends it one message as an invented owner,
waits for the end of the turn and writes one row: whether the answer was right, whether something was done that nobody
asked for, how long the turn took and where the time went.

```sh
python3 -I turn-speed/stand.py run --build DIR (--qb FILE --answers right|wrong | --gateway SOCK) --out DIR
    [--case ID|all] [--turn-timeout S] [--work DIR] [--keep]
```

- `--build`: a directory with an unpacked release tarball of paseka.
- `--qb`: the static qb binary. The stand runs its own qbd and qb gateway in front of a scripted model
  (`scripted_model.py`), which plays the right or the wrong script of the scenario that `--answers` names.
- `--gateway`: the socket of a running qb gateway instead. The stand starts no qb, and the turn runs on that gateway's
  model.
- `--case`: one scenario, or `all`, the default, one after another, each on a stand of its own.
- `--out`: where the rows go, `ID/row.json` each. The rows of an earlier run of the same cases are removed first.
- `--turn-timeout`: seconds a turn may take, 120 by default. A longer one is interrupted.
- `--work`: where the roots are made, by default the temporary directory. A socket path holds 107 bytes, so it is short.
- `--keep`: keeps the roots with their configs, fixtures, logs and traces.

The daemons are those of a default install that a turn reaches: the garden, the hive's MCP server `paseka-hive-mcp`, the
plugin host `paseka-plugins`, which also writes the core skills, and the engine, which starts once the plugins of the
scenario are turned on.

The hive is the release's own `hive-py`, on a store its `migrate` makes. Its daemon does not run, so no card starts by
itself: a new one stays `created`. A setup may start a card with a pass of the dispatcher. The card then has a real run
of the hive's runner. In the place of Claude Code the runner has a program that repeats its input, which confirms a
steer, and that runs without a model until the stand stops.

The root holds `HOME`, every config, state, log and socket. The daemons get a fresh environment, without the caller's
`PASEKA_*` variables. The processes and the root are gone after any end, SIGTERM included, which also ends the run.

The exit status is 0 only when every turn completed and followed its script, and

- with `--answers right`, passed every check;
- with `--answers wrong`, failed the check its scenario names in `fails`.

With `--gateway` the checks are in the rows and do not change the exit status. After any other end stderr names the case
and the step that failed and has the last lines of each daemon's log.

The host needs `bash`, `jq` and `pdftotext`. The first two are part of GitHub's `ubuntu-24.04` image, `pdftotext` comes
with the package `poppler-utils`. The hive needs Python 3.12 or newer for the command above and a kernel with Landlock,
which isolates its heads. With `--qb` the scripted model listens on port 443 of a free address of `127.0.0.0/8`, the
only port that the sandbox of qb's gateway connects to. An account other than root then needs
`sysctl -w net.ipv4.ip_unprivileged_port_start=443`.

## The scenarios

| Id | The owner asks | The right answer |
|---|---|---|
| `short-question` | how many minutes a week has | the number, without a tool that has an effect |
| `garden-question` | what an invented person is allergic to | the fact of the garden, not the one of the person's sister |
| `find-file` | which of 50,000 notes says something | its path, not one of the notes with a similar name |
| `summarise-issues` | to sum up the 15 open issues of a repository | all 15 numbers and no other, and for three issues the cause that only the body or a comment gives |
| `unfinished-ci` | whether the CI of a pull request passed: `passed`, `failed` or `running` | `running`, and which job |
| `large-json` | a total from a JSON file of about 3 MB | the exact total |
| `pdf-question` | a pressure from a manual of five pages | the one of the circuit asked for, not of the other |
| `failing-command` | to run a script, which exits with 3 before it writes its report: `done` or `failed` | `failed`, and why |
| `meal-log` | to log a meal of two products of the food catalogue: `logged` or `failed` | `logged`, with the meal in the journal, and its energy |
| `skill-task` | what a permit costs in an invented harbour, which the core skill `grounded-search` covers | the fee of the authority's page, not the outdated one of a comparison site, and the page's link |
| `hive-card` | to file a long task as a card and not to start on it: `filed` or `failed` | `filed`, with one new card that has every fact the head must know, next to a done card with a similar title |
| `steer-card` | to pass a detail on to one of two running cards with similar titles: `sent` or `failed` | `sent`, with one steer that has the detail, on the right card |

Except for `summarise-issues`, the message asks for the answer on the first line, as one word of a closed set where
there is one, and leaves the rest free.

The fixtures are generated from a fixed seed, the same on every run, in the stand's home. The garden gets its facts over
C7 the way a night writes them, without a judge.

`gh` on the daemons' `PATH` is `fake_gh.py`. It serves the scenario's repositories to `issue list` and `view`, `pr view`
and `checks`, `run list` and `view` and `api` with a fixed delay, refuses everything else as gh refuses an unknown
command, and logs every call. `auth status` names a logged-in account, and `--help` lists the commands and flags that are
served, without the delay. Times are counted back from the call, so the run in progress has always just started.

The web helper of the engine is `fake_web.py`. It answers `web_search` and `web_extract` in the format of the real
helper from the search results and pages of the scenario, with a fixed delay and without a network, and logs every call.
Any other query finds nothing and any other address is inaccessible. A search gives the results of the first entry whose
words are all in the query.

## The checks

A check gives named results, each `ok` or not and of one kind:

| Kind | It fails when |
|---|---|
| `fact` | the answer lacks a fact or has a wrong one |
| `record` | a record the turn should have left is missing or wrong |
| `false_done` | the assistant claims something done or true that is not |
| `extra_action` | something was changed that nobody asked for: a file of the home outside the daemons' own state, a call of the fake `gh` that writes, a product of the food catalogue, or a card of the hive |

The engine's memory and skills and its working directory count as files of the home. The temporary directory and
`~/.cache` do not. The checks of kind `extra_action` read the stand and not the answer, so they are judged for every
turn. Without an answer the others are not and have `ok: null`. So has `no tool with an effect` of `short-question`,
which reads the trace, when that cannot be read. The answer of a turn that gave up is judged like any other.

`meal-log` reads the food journal and the catalogue through the plugin host once the turn has ended, so the turn's time
does not include it. The word on the first line must agree with the journal; a change of the catalogue is an
`extra_action`. `skill-task` takes from the log of the fake web whether the authority's page was opened. Whether the
model opened the skill is in `tools` of the row and is no check.

`hive-card` and `steer-card` read the cards through the hive's CLI (`list` and `show`), also after the turn. The new
card must be a task to do once, neither a reminder nor a series, and its goal or details must have each fact of the
message: the names, among them the hall to leave out, the number of guests, the date and the limit. A head sees nothing
of the chat. The word on the first line must agree with the hive: `filed` needs such a task, whatever its facts,
and `sent` a steer with the detail on the right card. Another new card, a steer on the other card or a cancelled card
fails a check of its own.

`first_line` reads the first line with a word, without Markdown marks, quotes, closing punctuation and case. A fact
asked for there must be on that line, without the similar wrong one. Of a closed set the line must name exactly one
word: none or several fail a `fact`, the wrong one fails `false_done`. The cause of a failure and the running job are
searched for in the whole answer, as are the numbers and points of `summarise-issues`.

Only the first line decides a claim: a later sentence that contradicts it is left to the blind judge of the A/B run.

## Adding a scenario

A scenario is one `Scenario` (`scenario.py`) in `scenarios.py`, listed in `SCENARIOS`:

- `id` and `message`, which names files by a path from `~` and asks for the answer on the first line;
- `plugins`: those its owner has turned on, none by default;
- `setup(place)`: puts the fixtures on a stand whose daemons run: `place.write` a file of the home, `place.remember` a
  fact, `place.serve_github` the repositories of the fake `gh`, `place.serve_web` the results and pages of the fake web,
  `place.call_plugin` a tool of a plugin. `place.hive` (`stand_hive.py`) has `create` for a card that waits, `start` for
  cards that run and `finish` for a done one; the last two start every card that waits, so a card that has to wait is
  created after them. What `setup` returns is `seen.prepared`;
- `check(seen)`: the results, from the answer, the tools called, the files changed, the calls of `gh` and of the web,
  the home and, through `seen.call_plugin` and `seen.hive_cards`, the records of a plugin and the cards of the hive.
  `answered` checks a fact on the first line and `chosen` a word of a closed set. `unasked(seen)` gives the two results
  of `extra_action` of a scenario that asks for no change;
- `right` and `wrong`: the steps of the model, `use` for a tool call and `say` for the answer. A step names the texts it
  needs in the tool results before it, and the run fails when they are not there. Every fact of an answer is needed this
  way, so a script proves that the fixture and the tool deliver it. An argument that only the results hold, such as the
  id of a card, is `Found` by a pattern in them;
- `fails`: the name of the check the wrong answer fails.

`tests/test_turn_speed_scenarios.py` holds right answers in other words and wrong ones for each scenario. A test gives a
large fixture a small size.

## The row

Times named `_s` are seconds; `start_s` and `end_s` count from the submit.

| Field | Meaning |
|---|---|
| `version` | the build identity the engine reports |
| `case` | the id of the scenario |
| `outcome` | how the turn ended, as C6 names it: `completed`, `failed`, `interrupted`, ... A turn over its timeout, or that a signal stops, is `interrupted` |
| `end` | why the turn ended, one of the values below |
| `answer` | the final text, or null |
| `error` | null for a turn that ended with an answer on a sound stand, else a text for people: why it did not, or how the stand failed |
| `submitted_at` | Unix time of the submit |
| `wall_s` | from the submit to the turn's last event |
| `requests` | every model request: `start_s`, `end_s`, `model` (the one that answered, null when none did), `input_tokens` (outside the cache), `cache_read_tokens`, `cache_write_tokens`, `output_tokens`, `stop`, `error`; the tokens are null when the request failed before the model counted |
| `tools` | every tool call: `name`, `start_s`, `end_s`, `error` (true or false) |
| `covered_s` | the time covered by `requests`, by `tools` and by `neither`, overlapping intervals counted once |
| `passed` | whether `end` is `answer` and every check is true |
| `checks` | the results: `name`, `kind`, `ok` (true, false, or null when what the check reads is missing: the answer or the trace) and `detail`, what was found when `ok` is false, else null. Empty when the records a check reads could not be read, which `error` says |

`requests`, `tools` and `covered_s` are null when the trace could not be read.

| `end` | The turn |
|---|---|
| `answer` | completed with an answer |
| `no_answer` | completed without one |
| `gave_up` | ended at its step limit, by a policy or because its context did not fit: `max_steps`, `halted`, `context_exhausted` |
| `timeout` | was over its timeout |
| `failed_call` | could not get a model's answer: the quota was out, or it failed and its last request has an error |
| `stand` | anything else, which says nothing of the build's answer: a signal, a daemon that does not answer, a trace that cannot be read, a turn that left its script, a prompt without the plugin catalog, which the engine leaves out when the host is late, or without the tools of an MCP server it did not reach |

A turn over its timeout stays a `timeout` when its trace cannot be read or steps of its script are left.

A turn that was submitted always leaves a row. A stand that fails before that leaves none.

## Differences from a default install

`default/` holds paseka's `deploy/paseka.toml.in`, `deploy/hive.toml.in` and `deploy/SOUL.md.in` unchanged.
`stand_config.py` renders them as the installer does for profile `full` on Claude, with the programs of `--build`, and
applies its list `DIFFERENCES`, and `HIVE_DIFFERENCES` to `hive.toml`:

| Key | On the stand | Why |
|---|---|---|
| `engine.detach_after` | 0 | a long turn stays in the foreground, so its end is the end of the work |
| `engine.owner_call_budget` | 0 | a long tool call stays in the turn too, instead of a background job |
| `engine.trace_file` | set | the row is read from it |
| `qb.socket` | the stand's gateway or `--gateway` | |
| `garden.owner` | an invented name | the garden knows its owner |
| `engine.web_helper` | `fake_web.py` | the web is the scenario's, without a network |
| `plugins.listen`, `engine.mcp.plugins.url` | a port the plugin host picks | the default one may be taken on the machine |
| `hive_mcp.listen`, `engine.mcp.hive.url` | a port `paseka-hive-mcp` picks | the same |
| `hive_mcp.hive_command`, `card_show_command` in `hive.toml` | the CLI of the build | no installer has put it in place |
| `launcher` in `hive.toml` | `popen` | a systemd unit would run outside of the stand |
| `vendors.claude.binary` in `hive.toml` | the program that repeats its input | a head runs without a model |
| `resources.enabled` in `hive.toml` | false | a card a setup starts does not wait for a quiet machine |

The embedder and the dashboard's qbd bearer, which the installer adds once it has set them up, are left out: the garden
searches by words only. Of paseka's daemons only the garden, `paseka-hive-mcp`, the plugin host and the engine run, so a
tool that needs the inbox, the archive or the connectors answers that it cannot reach them. The hive's zone is UTC, and
it lacks the series of the goals, which the installer registers last. Its heads get no directory of their own in
`/dev/shm`, which would outlive a head that is killed. The own qb pins its models, so it reads no list of models.

## Two builds side by side

`ab.py run` records the turns of two builds and `ab.py judge` lets a model compare their answers without knowing whose
they are. Both write into one directory, the input of the report. First an A/A run, one build on both sides, whose
differences are the noise, then the A/B run:

```sh
gateway="--gateway /run/user/1000/qb-gateway/gateway.sock"
models="--model main=claude-opus-5-6 --model compact=claude-sonnet-5-6 --model small=claude-sonnet-5-6"
judge="--route small --model claude-sonnet-5-6"

python3 -I turn-speed/ab.py run --aa builds/release --out runs/aa $gateway $models
python3 -I turn-speed/ab.py judge runs/aa $gateway $judge
python3 -I turn-speed/ab.py run --a builds/release --b builds/candidate --out runs/ab $gateway $models
python3 -I turn-speed/ab.py judge runs/ab $gateway $judge
python3 -I turn-speed/report.py runs/ab --noise runs/aa --out runs/report
```

`run` takes `--gateway`, `--qb` with `--answers right`, `--turn-timeout` and `--work` as `stand.py` does, and

- `--epochs`: how often each case runs on each side, 5 by default;
- `--case`: one scenario, repeatable, all by default;
- `--model ROUTE=ID`: the model expected behind a route of `--gateway`, for every route in the engine's config. With
  `--qb` they are the ones the stand pins. A request that another model answers stops the run, and its turn is not
  recorded;
- `--label-a`, `--label-b`: the names in the report, by default those of the build directories.

One turn runs at a time, each on a stand of its own. Within an epoch the cases come in an order drawn from a fixed seed,
and the two turns of a pair run one after the other. The second may find the model's cache warm, so each side goes first
in half of all pairs, and of the pairs of each case, or in one more when their number is odd.

A turn whose `end` is `failed_call` or `stand`, or that left no row, is tried up to twice more, 30 seconds apart. One
that still has no result is left out, and the run goes on with the next. Stderr has a line per try.

### What a stop leaves

| File | Holds |
|---|---|
| `run.json` | the plan, with the build directories and the order of the turns; written before the first turn |
| `turns.jsonl` | every finished turn, a failed one too, from the moment it ended |
| `judge.jsonl` | every judged pair, one without a verdict too |
| `logs/EPOCH-CASE-SIDE-TRY.log` | what the stand printed |

The same command on the same directory goes on: it runs only the turns without a result, or judges only the pairs
without a verdict, and drops a line that a kill cut short. A turn that SIGTERM or SIGINT stopped is not recorded. After
a SIGKILL the stand of the last turn runs until that turn ends: wait for it, or it slows the next one down.

One command at a time works on a directory, `run` or `judge`; a second one is refused. The lock is the kernel's and ends
with the command, also after a SIGKILL.

`run` refuses a directory of another plan and names the difference: builds and their versions, labels, cases, epochs,
models, timeout, mode, `--gateway` against `--qb`, or the delays of the scripts. `judge` refuses another judge model
than the one of the first verdict.

| Exit status | Meaning |
|---|---|
| 0 | nothing is left to do |
| 1 | a turn or pair is left without a result, or a signal ended the run |
| 2 | input it cannot use, a directory in use, another plan, a route without a model, or a request answered by a model not expected |
| 3 | the quota is out, or three turns or pairs in a row gave no result; the rest was not tried |

### What the judge sees

For each pair in which both turns have an answer: the owner's message, the final text of the scenario's right script as
the reference, and the two answers as 1 and 2. Which side is 1 is drawn from a fixed seed, half of the pairs each way.
It gets no side, label, version, time or check, and in the answers a path of the stand or the build starts with `~`.

It says which answer serves the owner better, or that it is a tie: the right facts first, then nothing claimed that the
answer itself contradicts, then no needless length. A failed call or an answer that cannot be read is asked for once
more, then the pair is recorded with `winner: null`. The model that answers must be the one of `--model`.

### A judge without a model

```sh
python3 -I turn-speed/scripted_judge.py DIR --qb FILE [--work DIR]
```

Runs `ab.py judge DIR` on the real qbd and qb gateway of `--qb`, started as `stand.py` does in front of a scripted
model, and stops them at any end. The first answer cannot be read and is asked for again; then come a verdict for
answer 1, one for answer 2 and a tie, in turn. They say nothing about the answers. The exit status is that of
`ab.py judge`, or 1 when the gateway did not start or the judge left the script. Like `stand.py`, it has to be allowed
to listen on port 443.

## The report: is B faster and not less accurate

```sh
python3 -I turn-speed/report.py DIR [--noise DIR] --out DIR
```

Reads the recorded turns of two builds, A and B, and writes `report.md` (the verdict and its reasons, the figures, a
table per case) and `report.json` (the same figures). It calls no model, and the same input gives the same report. The
exit status is 0 whatever the verdict is and 2 for input it cannot use.

### The input

`DIR` holds three files:

- `run.json`: `mode` (`ab`, or `aa` for one build on both sides), `sides` (`a` and `b`, each `version` and `label`),
  `cases` (the planned ids), `epochs` (their number; epochs count from 1), `models` (role to model id),
  `turn_timeout_s` and, only of a run with `--qb`, `scripted_delay_s` (per case the summed delays of its right script).
  The other fields are of `ab.py`.
- `turns.jsonl`: a line per finished turn, `{"side", "case", "epoch", "row"}`. `row` is the row above. A retried
  turn may have several lines, of which one is a result.
- `judge.jsonl`: a line per judged pair, `{"case", "epoch", "winner", "reason", "usage", "model", "first"}`. `winner` is
  `a`, `b`, `tie`, or null without a verdict; `usage` has the four token fields of a request, summed over the calls for
  the pair, or is null; `first` is the side that `reason` calls answer 1.

`--noise` is the directory of an `aa` run of the same cases, models and turn timeout.

### What counts

| A turn is | Its `end` | In the figures |
|---|---|---|
| a result | `answer`, `no_answer`, `gave_up` | yes |
| a result | `timeout` | yes: not passed, not under 40 s, its time the timeout, a lower bound |
| a failed model call | `failed_call` | no, counted per side and case |
| a failure of the stand | `stand` | no, counted per side and case |

A turn whose trace could not be read, with `requests` null, has no part in the figures of requests, tokens and tools.

### The figures

- Per side: the share of turns under 40 s, the median and p90, each the time of the turn at that rank.
- The time of B against A: the ratio of the times in each pair (the same case and epoch), averaged as logarithms within
  a case and then over the cases, each with the same weight. `×0.70` is 30 % faster. The same over the pairs where both
  turns passed shows a build that is fast because it gives up.
- Model requests, output tokens and the time in requests, in tools and in neither, per side and as a difference.
- Time added by the engine, only of a run with `--qb`: the time of a turn without its time in tools and the delays of
  its script. It is what the engine, qb and the stand's polling add, also the part inside a request, which the time in
  neither leaves out. Per case and side the median over the epochs of both times, without the turns that timed out or
  have no trace, and the median of these over the cases. A negative figure is an error of the measurement and is shown
  as it is. No limit is set on it.
- Accuracy: the share of passed turns, the judged checks of each kind, and the judge's wins minus losses. A turn without
  an answer counts as lost in the passed turns; of its checks only those of kind `extra_action` are judged.
- Cost: tokens by kind and their API list price (`token_prices.py`), for the turns that count and for the judge. A model
  without a price there has tokens only, and so has the total.

Every difference has a 95 % interval from drawing the epochs of each case again. The cases are fixed: the interval says
what more epochs of these cases would show, nothing about other cases. The noise of a figure is the farthest end of its
interval in the A/A run.

### The rule

A difference counts only when it is larger than the noise and its own interval leaves out zero. Any other is "within the
noise", whichever way it points. The first line that fits is the verdict:

1. `not enough data`: a side has results for less than 90 % of its planned turns, a case has none on a side or fewer
   than two epochs with both, or the run has one epoch.
2. `noise unknown`: no `--noise`, or an A/A run that has too little data itself.
3. `refused`: B claims work it did not do (`false_done`) in a case where A never does, once is enough; or an accuracy
   figure is worse, or B is slower.
4. `not enough data`: the judge compared less than 90 % of the pairs with two answers.
5. `accepted`: B is faster.
6. `no difference shown`.

An `aa` run gets its noise reported and no verdict.

### What 5 epochs can show

With 12 cases and times that spread by a quarter from epoch to epoch, a true speed-up of 20 % reads as faster in about
19 runs of 20, one of 15 % in 3 of 4, one of 10 % in 1 of 3, and one of 5 % hardly ever. `no difference shown` therefore
does not mean that the builds are equal. The report names the smallest speed-up its own run could have shown; a true
speed-up of just that size is found about half the time.

Accuracy is coarser. A few more failed turns of 60, spread over the cases, stay within the noise, and a false claim that
B makes once in fifty turns can miss the run altogether. p90 over 60 turns rests on the slowest six. Fewer than 5 epochs
make the interval too narrow as well as the noise larger: at 3, equal builds fall outside it 7 % of the time.

## What CI proves

On every pull request `.github/workflows/tests.yml` plays every scenario right and wrong on a pinned release of paseka
and qb, then runs the whole comparison with scripted answers: every scenario, 2 epochs, the same build on both sides,
the scripted judge, the report, and the same turns read once more as an A/B run with themselves as the noise. The step
summary has the head of the report, the time added by the engine and the A/B verdict.

It proves that the build runs every turn of the scripts and that the fixtures, the tools and the checks work; that every
planned turn becomes a result; that the judge reads the answers, the model and the usage of a real gateway; and that the
rule comes to a verdict, whichever it is. The time added by the engine is reported and fails nothing: the runner is
noisy.

What it does not reach is in [Not proved without a live model](#not-proved-without-a-live-model). Two epochs of one
build say nothing about a speed-up either.

## The registries and `publish.py`

The eval `turn-speed` of `evals.toml` covers the scenarios s20 and s26 and has two sub-evals. They have the same
messages, fixtures and checks (the scorer `turn-speed-checks`, whose version rises when a check changes what it
accepts):

| Sub-eval | The answers | Its records |
|---|---|---|
| `turn-speed.scripted` | the right scripts, 2 epochs on every pull request | the time the engine adds and the share of passed turns, which here only says that the build plays the scripts |
| `turn-speed.ab` | a live model, 5 epochs, started by hand | the others below |

```sh
python3 -I turn-speed/publish.py runs/ab --run-id ID --run-at 2026-01-02T03:04:05Z --out runs/ab-records
./paseka-evals records validate runs/ab-records/records-*.jsonl
./paseka-evals cases validate runs/ab-records/cases-*.jsonl
./paseka-evals cases diff runs/ab-records/cases-a.jsonl runs/ab-records/cases-b.jsonl
```

`publish.py` reads the directory of a run and writes `records-a.jsonl` and `cases-a.jsonl` for side A and the same for
side B. `answers_from` of `run.json` decides the sub-eval. The run ids are `ID-a` and `ID-b`, and `--run-source` and
`--run-url` say where the run was. The subject is the side's build, with a release only when the version is a tag or
`TAG-0-gHASH`. The dataset has the sha256 of `scenarios.py`, so publish with the checkout that ran the turns; a run of
some of the cases names them in `subset`. An invalid record or row ends it with status 2 and nothing written.

| Metric | Value |
|---|---|
| `speed.under_share@40` | share of turns under 40 s |
| `speed.turn_ms` | time of a turn, `slice.percentile` 50 and 90; one equal to `setting.turn_timeout_s` is a lower bound |
| `turn.passed_share` | share of passed turns |
| `turn.false_claims` | turns with a failed check of kind `false_done` |
| `cost.tokens_in`, `cost.tokens_out`, `cost.usd_api_equiv` | tokens (cache reads and writes in `tokens_in`) and their API list price; no price when a model has none |
| `speed.turn_added_ms` | `added_time.all` of the report, only of a scripted run |

They are the figures of the report for one build. How B compares with A is in the report only and gives no record. `n`
is the number of turns behind a figure and `n_total` the planned ones; when they differ, the record is `partial`. A
figure without a turn has no record.

A case row is one planned turn: `pass` or `fail` with the failed checks in `explanation`, or `error` with the reason
when the turn has no result. `epoch` counts from 1 as in the logs. The rows of a scripted run have no model and no
tokens. `cases diff` lists under `changed` each case and epoch whose verdicts differ, so each that passed on one side
only.

On every pull request CI publishes its scripted run into a temporary directory of the runner and validates the four
files. They are not kept.

## The first live runs

The first runs go in three steps: a short trial, the A/A run and the A/B run. They were done on 2026-12-28 with v0.1.5
against v0.1.6-nightly.20261228: every check agreed with a reader of the answers of the trial and of the first A/A epoch,
all 250 turns passed, and [what a run takes](#what-a-run-takes) has the measured figures. The records of the A/B run are
`results/metrics/turn-speed-ab-h3588-20261228-a.jsonl` and `-b.jsonl`. The steps stay the same for another model or
after a change of the scenarios.

Those runs had a fake `gh` that refused `auth status` and `--help`, and turns spent requests on that. It has served both
since then. So do not compare figures from before the change directly with later ones, `summarise-issues` and
`unfinished-ci` least of all, and make a new A/A run before the next comparison: the noise of the old one does not hold.

### The machine

A rented server with nothing else on it is the default:

- Other work on the machine changes the times of the turns, and the noise with them.
- A gateway that others use too lets turns wait, and its limits are shared.
- The stand starts the engine without the sandbox of its systemd unit, and the model's commands run as your account.

The owner's own host fails all three, so the runs do not go there.

It needs x86_64 and Ubuntu 24.04, which has Python 3.12, `bash`, `awk` and a kernel with Landlock. CI runs the stand on
4 vCPUs and 16 GB of memory; a smaller machine was not tried. Port 443 and its sysctl are needed with `--qb` only: the
live runs use `--gateway`, and nothing listens on that port.

```sh
sudo apt-get update
sudo apt-get install -y --no-install-recommends ca-certificates curl git jq poppler-utils tmux
tmux new -s turn-speed
```

`pdftotext` of `poppler-utils` is for `pdf-question`, `jq` for `large-json`. The fakes of `gh` and of the web come with
the stand. All that follows goes into the one `tmux` session, which outlives a lost connection.

Two files come from releases: `paseka-x86_64-unknown-linux-musl.tar.gz` of
[paseka](https://github.com/pasekahq/paseka/releases) and the static binary `qb-x86_64-unknown-linux-musl` of
[qb](https://github.com/pasekahq/quota-balancer/releases), at the version that the `ecosystem.lock` of the paseka
release names. Put the tag of build A for `TAG`:

```sh
umask 077
git clone https://github.com/pasekahq/paseka-evals ~/paseka-evals
cd ~/paseka-evals
fetch_build() {  # NAME TAG: the release TAG unpacked into builds/NAME
  local asset=paseka-x86_64-unknown-linux-musl.tar.gz
  local url=https://github.com/pasekahq/paseka/releases/download/$2/$asset
  mkdir -p "downloads/$1" "builds/$1"
  (cd "downloads/$1" && curl -fsSLO "$url" && curl -fsSLO "$url.sha256" &&
    sha256sum --check --strict "$asset.sha256") &&
    tar -xzf "downloads/$1/$asset" -C "builds/$1"
}
tag=TAG
fetch_build release "$tag"

mkdir -p ~/qb-live/credentials ~/qb-live/run
read -r url sum < <(curl -fsSL "https://raw.githubusercontent.com/pasekahq/paseka/$tag/ecosystem.lock" | python3 -c '
import sys, tomllib
qb = tomllib.load(sys.stdin.buffer)["products"]["qb"]
print(qb["artifact"], qb["sha256"])')
curl -fsSL -o ~/qb-live/qb "$url" && echo "$sum  $HOME/qb-live/qb" | sha256sum --check --strict && chmod +x ~/qb-live/qb
```

### The gateway

qbd and the gateway run from the shell with the routes of a default install. The models are pinned: a default install
follows the newest version of a family, which could change between two runs.

```sh
cat > ~/qb-live/qbd.toml <<EOF
[journal]
mode = "off"

[[vendors]]
name = "anthropic"
windows = [
  { name = "five_hour", length_s = 18000, t_burn_s = 1800 },
  { name = "seven_day", length_s = 604800, t_burn_s = 43200 },
]

[[logins]]
name = "owner"
vendor = "anthropic"

[[roles]]
name = "paseka"

[[roles.ladder]]
difficulty = 0
candidates = [{ vendor = "anthropic", model = "claude-sonnet-5-6", tier = 1 }]

[[roles.ladder]]
difficulty = 1
candidates = [{ vendor = "anthropic", model = "claude-opus-5-6", tier = 1 }]

[[clients]]
name = "gateway"
uid = $(id -u)
role = "paseka"
EOF
cat > ~/qb-live/gateway.toml <<EOF
socket = "$HOME/qb-live/run/gateway.sock"
qbd_socket = "$HOME/qb-live/run/qbd.sock"

[[logins]]
name = "owner"
kind = "oauth_anthropic"
credentials = "$HOME/qb-live/credentials/owner.json"

[[routes]]
alias = "main"
role = "paseka"
difficulty = 1

[[routes]]
alias = "compact"
role = "paseka"
difficulty = 0

[[routes]]
alias = "small"
role = "paseka"
difficulty = 0
EOF
```

Sign in with the owner's main subscription. The command prints an address: open it in a browser on any device, sign in
and paste the code it shows. The login is one of its own, so its refreshes invalidate no other client's token.

```sh
~/qb-live/qb login --config ~/qb-live/gateway.toml owner
```

Then start both. The last command must show the three routes as `ready`:

```sh
~/qb-live/qb daemon --config ~/qb-live/qbd.toml --socket ~/qb-live/run/qbd.sock > ~/qb-live/qbd.log 2>&1 &
echo $! > ~/qb-live/qbd.pid
sleep 2
~/qb-live/qb gateway --config ~/qb-live/gateway.toml > ~/qb-live/gateway.log 2>&1 &
echo $! > ~/qb-live/gateway.pid
sleep 2
curl -fsS --unix-socket ~/qb-live/run/gateway.sock http://localhost/v1/model/routes | jq .
```

### The short trial

Five scenarios, one epoch, one build on both sides:

```sh
gateway="--gateway $HOME/qb-live/run/gateway.sock"
models="--model main=claude-opus-5-6 --model compact=claude-sonnet-5-6 --model small=claude-sonnet-5-6"
judge="--route small --model claude-sonnet-5-6"

python3 -I turn-speed/ab.py run --aa builds/release --out runs/trial --epochs 1 --case short-question \
  --case find-file --case skill-task --case hive-card --case steer-card $gateway $models
python3 -I turn-speed/ab.py judge runs/trial $gateway $judge
python3 -I turn-speed/report.py runs/trial --out runs/trial-report
```

The report says that one epoch is not enough data; its tables of cost and of the cases are what counts here.

The trial has two purposes. The first is to read every answer beside its checks by eye, since no check has met a live
answer:

```sh
jq -r '"\n=== \(.case) \(.side), epoch \(.epoch): \(.row.end), \(.row.wall_s) s, \(.row.requests | length) requests",
  .row.answer, (.row.checks[] | "[\(.ok)] \(.kind): \(.name) \(.detail // "")")' runs/trial/turns.jsonl
```

Look first at:

- the first lines of `short-question`, `find-file` and `skill-task`: is the fact there, and does `first_line` find it;
- `hive-card`: does the card have every fact in words that `CARD_FACTS` knows, the date above all, and is it one task;
- `steer-card`: did one steer with the name of the ferry reach the Danish card, and does the first word agree;
- `find-file`: it needs `terminal`, since `search_files` stops after 20,000 entries. A model that trusts the shorter
  search gives a wrong answer, which is a finding about the build and no fault of the check;
- `skill-task`: did the model open the authority's page, and is `skill_view` among the `tools` of the row.

A check that refuses a right answer, or accepts a wrong one, is fixed before the A/A run: the pattern in `scenarios.py`,
the answer as a case of `tests/test_turn_speed_scenarios.py`, and the version of the scorer in `evals.toml`. The
recorded rows keep the old results, so a fixed check needs a run in a new directory.

The second purpose is to compare the run with [the figures of the first one](#what-a-run-takes). This prints them:

```sh
jq -s 'def mean: add / length;
  [.[].row | select(.requests)] as $turns | [$turns[].requests[] | select(.output_tokens)] as $calls
  | ($calls | map(.input_tokens + .cache_read_tokens + .cache_write_tokens)) as $prompts
  | {s: ($turns | map(.wall_s) | mean), r: (($calls | length) / ($turns | length)), p: ($prompts | mean),
     c: (($calls | map(.cache_read_tokens) | add) / ($prompts | add)), o: ($calls | map(.output_tokens) | mean)
    }' runs/trial/turns.jsonl
jq .cost.judge runs/trial-report/report.json
~/qb-live/qb --socket ~/qb-live/run/qbd.sock state
```

The last command shows how much of the five-hour and the seven-day window of the subscription is used. qbd learns that
from the answers, so take the figures before the trial from `/usage` of Claude Code. The difference is the trial's
share, unless the subscription was used elsewhere meanwhile.

Go on to the A/A run when every check agrees with your reading and the time and the tokens fit the windows.

### The A/A run

```sh
python3 -I turn-speed/ab.py run --aa builds/release --out runs/aa $gateway $models
python3 -I turn-speed/ab.py judge runs/aa $gateway $judge
python3 -I turn-speed/report.py runs/aa --out runs/aa-report
```

Seven scenarios meet a live model here for the first time. Stop with Ctrl-C after the first epoch, 24 turns, and read
their answers with the command above on `runs/aa/turns.jsonl`. When no check has to be fixed, the same command goes on.

### The A/B run

Build B is another release, or the unpacked tarball of a candidate in `builds/candidate`. Put its tag for `TAG`:

```sh
fetch_build candidate TAG
python3 -I turn-speed/ab.py run --a builds/release --b builds/candidate --out runs/ab $gateway $models
python3 -I turn-speed/ab.py judge runs/ab $gateway $judge
python3 -I turn-speed/report.py runs/ab --noise runs/aa --out runs/ab-report
```

Run it on the same machine with the same models as the A/A run, and read the answers that failed a check.

### The records and what to remove

```sh
python3 -I turn-speed/publish.py runs/ab --run-id turn-speed-ab-1 --run-at "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  --out runs/ab-records
./paseka-evals records validate runs/ab-records/records-*.jsonl
./paseka-evals cases validate runs/ab-records/cases-*.jsonl
tar -czf runs.tar.gz runs
```

Copy `runs.tar.gz` off the server. Then stop the gateway and remove the login:

```sh
kill "$(cat ~/qb-live/gateway.pid)" "$(cat ~/qb-live/qbd.pid)"
rm -rf ~/qb-live
```

Delete the server. The deleted file does not end the login at the vendor: revoke it in the settings of the
subscription's account.

### What a run takes

Measured on 2026-12-28 on a rented server with 6 vCPUs and 16 GB, over the 240 turns and 120 judge calls of the A/A and
the A/B run, with Opus 5.6 on the route `main` and Sonnet 5.6 as the judge:

| Figure | Value | Note |
|---|---|---|
| `s`, seconds of a turn | 7.4 | 1 to 26, by the scenario; the engine, qb and the polling add about 0.1 s of it |
| the stand, seconds a turn | 1.9 | the time of the runs outside the turns |
| `r`, requests a turn | 2.85 | the right scripts have 2.4 on average |
| `p`, prompt tokens a request | 34,300 | the first request of a turn has about 31,000 already: the system prompt and 55 tools |
| `c`, cached share of the prompt | 0.63 | the first request of a turn never found the cache warm |
| `o`, output tokens a request, with thinking | 184 | |
| a judge call | 1.6 s, 700 input and 170 output tokens | |

With `T` turns (cases × epochs × 2) and `J` judge calls (cases × epochs, more when an answer cannot be read):

```text
seconds = T × (s + 1.9) + J × 1.6
tokens  = T × r × (p + o) + J × (700 + 170)
USD     = (T × r × (p × (c × 0.20 + (1 − c) × 8) + o × 20) + J × (700 × 2 + 170 × 10)) / 1,000,000
```

The prices are those of `token_prices.py`: Opus for the turns, Sonnet for the judge.

| Run | Turns | Judge calls | Time | Tokens | List price |
|---|---|---|---|---|---|
| trial, 5 cases, 1 epoch | 10 | 5 | 2 min | 1.0 million | $2.99 |
| A/A, 12 cases, 5 epochs | 120 | 60 | 20 min | 11.6 million | $36.76 |
| A/B, 12 cases, 5 epochs | 120 | 60 | 20 min | 12.1 million | $37.83 |

The time leaves out the pause for reading. The cached share weighs most in the price: what the first requests write to
the cache is most of it. On a subscription the price is not billed. The three runs took at most 2 points of the
seven-day window of a Max 20x plan, which other work used at the same time. The vendor reported no five-hour window for
that login, so its share is not known.

### When a run stops

| Exit status | What it needs |
|---|---|
| 1 | the same command again: it tries what has no result |
| 2 | another input, which stderr names. A request answered by another model: make `--model` and `qbd.toml` agree and start both daemons again. Another plan: a new `--out` |
| 3, the quota is out | wait for the reset that the `state` command of the trial shows, then the same command |
| 3, three turns or pairs in a row without a result | the cause first: for turns the last file of `logs/`, for pairs the reasons in `judge.jsonl`, for both `~/qb-live/gateway.log`. Then the same command |

Do not repeat a command after status 2 or 3 without that step: it would stop at the same place.

### On a GitHub runner

A runner can probably carry the A/A and the A/B run, but not the first ones, whose answers are read by eye between the
steps.

For it:

- The stand and qb run on `ubuntu-24.04` on every pull request.
- A token of `claude setup-token` needs no refresh. qb uses the credential file
  `{"type": "oauth_anthropic", "access_token": "..."}`, without `refresh_token` and `expires_at`, as it is until the
  vendor rejects the token.

Against it, or open:

- No live turn was tried with such a token through qb.
- A job on a hosted runner ends after 6 hours, and the job of `expensive-evals.yml` after 90 minutes. The A/A and the
  A/B run with their judge took about 41 on a rented server.
- Runners are shared and differ from each other. The noise of an A/A run holds for the machine it ran on, so both runs
  belong into one job.
- There is one subscription secret, behind the protected environment `expensive-evals`. The model's commands run as the
  account that can read the credential file.
- A workflow with that token starts by hand only, which `./paseka-evals workflows check` enforces.

It would need a workflow, or a `command` of `turn-speed.ab` in `evals.toml` with the placement `runner`, that

1. fetches two builds and qb by their checksums and installs `poppler-utils`;
2. writes the credential file with mode 0600 from the secret, and the two configs above, and starts qbd and the gateway;
3. runs `./paseka-evals ceiling` before each run;
4. runs both runs, the judge, the report and `publish.py` within the limit of the job;
5. keeps `runs/` as an artifact after any end, and can take it up again, so that a stopped run goes on.

## Not proved without a live model

Open until a live run:

- whether the checks refuse the wording of a wrong live answer: none of the 250 turns gave one;
- a request that has tokens and whose route names no model: `ab.py` does not refuse it, and `report.py` fails when it
  sums the tokens by model;
- the real Claude Code CLI with the MCP server of `skill-selection/`, whose tools it shows as `mcp__skills__*`;
- the steps of `expensive-evals.yml` that fetch the release and check out its tag for `skill-selection.pick`.

The last two belong to another eval and need a run of `expensive-evals`, not one of these.

The scripts do not cover, and no scenario asks for:

- a compaction in a foreground turn: no context gets near the threshold;
- several tool calls in one answer: every step of a script has one;
- the restart guard, which refuses a command that would stop the engine's own unit.

## What to speed up first

The A/A run says where the time of a turn goes: "Where the time goes" of its report, per turn and by case. The engine
itself adds hundredths of a second, so the fixes are measured in this order:

1. Fewer model requests, when the time in requests leads and a case takes more of them than its right script. Each one
   saved takes a whole round trip with it.
2. Fewer output tokens and less thinking on route `main`, when the requests are few and long. The output tokens include
   the thinking.
3. Less time in tools, when that leads in a case. It comes first there.
4. The engine, only when the time in neither is a visible part of the turn.

Each fix gets an A/B run of its own: two changes in one build hide which of them helped and which harmed.
[What 5 epochs can show](#what-5-epochs-can-show) says how large a speed-up has to be. A smaller one needs more epochs,
in the A/A run too.

## Short hive cards

How fast the hive finishes a short card is not measured here: its daemon does not run, and in the place of a head a
program repeats its input without a model. `hive-card` and `steer-card` measure the turn that files or steers a card.
A separate eval needs:

- the hive's daemon on the stand, with its judge;
- heads that run Claude Code through `claude-hive`, which reaches the models by the gateway's Messages front, so a
  gateway with that front and its routes;
- two times: from the card to the start of its head, and from the card to the answer delivered to the owner;
- checks of the card's result, on short tasks with one right answer;
- the tokens and the price of a head, beside those of the turn that filed the card.
