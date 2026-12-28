# Turn speed: the stand

One command starts a throwaway Paseka of a given build, sends it one message as an invented owner, waits for the end of
the turn and writes one row: how long the whole turn took and where the time went.

```sh
python3 -I turn-speed/stand.py smoke --build DIR (--qb FILE | --gateway SOCK) --out DIR [--work DIR] [--keep]
```

- `--build`: a directory with an unpacked release tarball of paseka.
- `--qb`: the static qb binary. The stand runs its own qbd and qb gateway in front of a scripted model
  (`scripted_model.py`), which answers the turn's requests in order, each a text or tool calls with a fixed delay and
  usage. A request past the script or an unused step fails the run.
- `--gateway`: the socket of a running qb gateway instead. The stand starts no qb, and the turn runs on that gateway's
  model.
- `--out`: where `row.json` goes. A row of an earlier run there is removed first.
- `--work`: where the root is made, by default the temporary directory. A socket path holds 107 bytes, so it is short.
- `--keep`: keeps the root with its configs, logs and trace.

The root holds `HOME`, every config, state, log and socket. The daemons get a fresh environment, without the caller's
`PASEKA_*` variables. The processes and the root are gone after any end, SIGTERM included.

The exit status is 0 only for a completed turn that followed its script. Otherwise stderr names the step that failed and
has the last lines of each daemon's log.

The sandbox of qb's gateway connects to port 443 only, so the scripted model listens there on a free address of
`127.0.0.0/8`. An account other than root needs `sysctl -w net.ipv4.ip_unprivileged_port_start=443`.

## The row

Times named `_s` are seconds; `start_s` and `end_s` count from the submit.

| Field | Meaning |
|---|---|
| `version` | the build identity the engine reports |
| `case` | the case id, `smoke` for this command |
| `outcome` | how the turn ended, as C6 names it: `completed`, `failed`, `interrupted`, ... A turn that does not end in 120 s, or that a signal stops, is `interrupted` |
| `answer` | the final text, or null |
| `error` | null for a good row, else why the turn failed, what left the script, or why the trace could not be read |
| `submitted_at` | Unix time of the submit |
| `wall_s` | from the submit to the turn's last event |
| `requests` | every model request: `start_s`, `end_s`, `input_tokens` (outside the cache), `cache_read_tokens`, `cache_write_tokens`, `output_tokens`, `stop`, `error`; the tokens are null when the request failed before the model counted |
| `tools` | every tool call: `name`, `start_s`, `end_s`, `error` (true or false) |
| `covered_s` | the time covered by `requests`, by `tools` and by `neither`, overlapping intervals counted once |

A turn that was submitted always leaves a row. A stand that fails before that leaves none.

## Differences from a default install

`default/` holds paseka's `deploy/paseka.toml.in` and `deploy/SOUL.md.in` unchanged. `stand_config.py` renders them as
the installer does for profile `full` on Claude, with the programs of `--build`, and applies its list `DIFFERENCES`:

| Key | On the stand | Why |
|---|---|---|
| `engine.detach_after` | 0 | a long turn stays in the foreground, so its end is the end of the work |
| `engine.trace_file` | set | the row is read from it |
| `qb.socket` | the stand's gateway or `--gateway` | |
| `garden.owner` | an invented name | the garden knows its owner |
| `engine.mcp_servers`, `engine.mcp`, `plugins` | absent | the stand runs no plugin host |

The embedder, the hive and the dashboard's qbd bearer, which the installer adds once it has set them up, are left out:
the garden searches by words only. Of paseka's daemons only the garden and the engine run, so a tool that needs the
inbox, the archive or the connectors answers that it cannot reach them. The own qb pins its models, so it reads no list
of models.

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
  `cases` (the planned ids), `epochs` (their number; epochs count from 1), `models` (role to model id) and
  `turn_timeout_s`.
- `turns.jsonl`: a line per finished turn, `{"side", "case", "epoch", "row"}`. `row` is the row above with `model` in each
  request, `checks` (a list of `{"name", "kind", "ok"}`, the kind one of `fact`, `record`, `false_done`, `extra_action`)
  and `passed`. `ok` is true, false or null; null means that the check was not judged, because the turn left no answer to
  judge. A retried turn may have several lines, of which one is a result.
- `judge.jsonl`: a line per judged pair, `{"case", "epoch", "winner", "reason", "usage", "model"}`. `winner` is `a`, `b`,
  `tie`, or null for a call that failed; `usage` has the four token fields of a request, or is null.

`--noise` is the directory of an `aa` run of the same cases and models.

### What counts

| A turn is | When | In the figures |
|---|---|---|
| a result | it completed, or the build gave up: step limit, a policy, a full context | yes |
| a result | it ran into the turn timeout | yes: not passed, not under 40 s, its time the timeout, a lower bound |
| a failed model call | its last request failed, or the quota was out | no, counted per side and case |
| a failure of the stand | anything else: a signal, an engine that does not answer, an unreadable trace | no, counted per side and case |

### The figures

- Per side: the share of turns under 40 s, the median and p90, each the time of the turn at that rank.
- The time of B against A: the ratio of the times in each pair (the same case and epoch), averaged as logarithms within
  a case and then over the cases, each with the same weight. `×0.70` is 30 % faster. The same over the pairs where both
  turns passed shows a build that is fast because it gives up.
- Model requests, output tokens and the time in requests, in tools and in neither, per side and as a difference.
- Accuracy: the share of passed turns, the judged checks of each kind, and the judge's wins minus losses. A turn without
  an answer counts as lost in the passed turns only.
- Cost: tokens by kind and their API list price (`token_prices.py`), for the turns that count and for the judge. A model
  without a price there has tokens only, and so has the total.

Every difference has a 95 % interval from drawing the epochs of each case again. The cases are fixed: the interval says
what more epochs of these cases would show, nothing about other cases. The noise of a figure is the farthest end of its
interval in the A/A run.

### The rule

A difference counts only when it is larger than the noise and its own interval leaves out zero. Any other is "within the
noise", whichever way it points. The first line that fits is the verdict:

1. `not enough data`: a side has results for less than 90 % of its planned turns, a case has none on a side or no epoch
   with both, or the run has one epoch.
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
