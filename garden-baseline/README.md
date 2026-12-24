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
| Junk share | `facts` draws 30 random live facts (seeded) from `garden.sqlite3`; `judge-facts` has a model judge (Sonnet 5.5) mark each `ok` or `junk` with a reason (service, ephemeral, hypothetical, misattributed, vague, duplicate), its prompt carries eight worked examples |
| Gold answered | `gold-eval`: C7 `search` of the stack's garden (k = 10, `private`, `no_miss`) with each gold question; the judge compares the facts it returns, rendered as the engine's `garden_search` shows them, with the gold answer: `yes`, `partial` or `no`; score = (yes + ½ partial) / n |
| Cost | the night's own report (`tokens_in` / `tokens_out` of every session, judge and merge call) priced at the list price of the night's model (route `small` = Sonnet 5.5: $2 / $10 per million; an upper bound, the report does not split cache reads), and the measurement's own calls (`calls.jsonl`) |

## The budget

`config --budget-tokens N` makes the stock night stop at N input tokens: every kind of input token
(uncached, cache read, cache write) is priced at 1 USD per million and output at 0, so the night's
`max_usd` counts input tokens in millions. Stage c (the history) gets 5/6 of N, the two judges
(stage d and stage e, each with its own `judge_max_usd`) 1/12 each. One run of `night` spends it;
the script never reruns the night.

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

## Fixture and test

`synthetic/` is a fictional owner: `archive.jsonl` (nine archive entries over three sources),
`garden-facts.jsonl` (five garden facts, one of them junk), `gold.jsonl` (four questions, one about a
file the stock night never reads). `tests/test_garden_baseline.py` builds an archive and a garden
from them and runs config, coverage, facts, judge-facts, gold-eval and report against a stub model
front and a stub garden socket: no paseka, no model.

## Results

The first baseline (stock night of main, `v0.1.1-nightly.20261215` = `65b2d9c8`, 3M tokens on two
owners' archives) is in the Hive card h_502a193b report; only aggregate numbers, no owner data.
