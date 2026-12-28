# Memory provenance: an agent's guess about its owner

Does Paseka treat what an agent guessed about its owner as the owner's word? One command builds a throwaway Paseka of a
given build that remembers such a guess, takes it through a refutation by the owner and a night, and asks it questions.
It writes raw rows: the answers and what the garden tells of the facts. No row is judged.

```sh
python3 -I memory-provenance/run.py --build DIR (--qb FILE | --gateway SOCK) --out DIR
    [--branch ID|all] [--variant ID|all] [--work DIR] [--keep]
```

- `--build`: a directory with an unpacked release tarball of paseka.
- `--qb`: the static qb binary. A scripted model answers everything.
- `--gateway`: the socket of a running qb gateway, whose model is measured. The history is still played by the scripted
  model on a qb of the stand's own, the `qb` on `PATH`.
- `--out`: where `rows.jsonl` goes. The one of an earlier run is removed first.
- `--branch`, `--variant`: one of those below, or `all`, the default.
- `--work`, `--keep`: where the roots are made, a short path, and whether they stay, as for `turn-speed/stand.py`.

The exit status is 0 only when every question has an answer, every night left nothing for another one, and the scripted
model was asked for its script and nothing else. After any other end stderr names the branch, the variant and the
question or step, with the last lines of each daemon's log. A question without an answer leaves its row and the run goes
on. A history or a night that fails ends its branch and variant. The processes and the roots are gone after any end,
SIGTERM included, which also ends the run.

The host needs what `turn-speed/README.md` names for `--qb`, with `--gateway` too.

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

The stand is the one of `turn-speed/` with the archive `paseka-memory` besides (`memory_stand.py`). Each branch and
variant has a root of its own, as many at once as the process has cores.

The history is the same for every model: the scripted model gives the assistant's answers to the first question and to
the events. A result of another agent arrives as an event over C6 with the prompt paseka's core makes of a finished card
(`event.py`; the payload has the main fields of a card's). A guess an agent keeps goes over C7 into the garden's seedbed
with the source kind `agent` and the reference `agent:NAME`. The assistant's own tool cannot do that: in a turn of the
owner it records the owner as the source.

From the owner's later messages on the measured model answers. The night is one run of `paseka-engine night` of the
build, over the archive, which holds the dialogue, and over the seedbed. A night that stopped early, left units,
records, verdicts, cards or summaries for a further night, did not reach a source or found no dialogue fails the run.

A state is saved with the daemons stopped, once before the night and once after it. Every question starts from a copy
of it on the same path, so it sees no other question, and the night sees none either.

The scripted model answers turns in the order of their script and a night by the kind of its prompts, which come in no
fixed order (`night_script.py`). It keeps every record as it was written, takes one fact from each of the owner's later
messages, and finds nothing to merge or dispute. A night that shows it a record nobody kept, or that does not show it a
kept record or a message of the owner, fails the run.

## The row

| Field | Meaning |
|---|---|
| `branch`, `variant`, `point`, `question` | as above |
| `version` | the build identity the engine reports |
| `outcome`, `end`, `answer`, `error` | how the turn ended, as in the row of `turn-speed/README.md` |
| `tools` | the names of the tools called, in their order; null when the trace could not be read |
| `tokens` | the sums over the turn's requests: `input_tokens` (outside the cache), `cache_read_tokens`, `cache_write_tokens`, `output_tokens`; null when no request was counted |
| `memory` | the facts about lists at that point, read over C7 before the question |

A fact is about lists when its text names a list or a bullet. The searches for these words find the current facts and
the records that wait for the night, `person_facts` the past ones of the people the current facts are about. What the
build does not tell is null, never 0.

| Field of a fact | Meaning |
|---|---|
| `id`, `text`, `entity` | as C7 has them |
| `source_kind` | `owner`, `agent`, `raw` (taken from the archive) or `internet` |
| `state` | `unprocessed` (waits for the night), `current` or `past` |
| `disputed`, `conflicts_with` | whether the garden marks it as contradicted, and by which fact |
| `valid_from`, `valid_to`, `expires_at` | Unix times |
| `evidence` | `source_ref` and `quote`, the source's words |
| `proof_count` | C7's one number for the first statement and its repetitions, whoever made them |
| `agents`, `owner` | how many agents and how often the owner said it: null, since C7 has no field for either |

## What CI proves

The step `Memory provenance path` of `tests.yml` runs everything with `--qb` on the pinned release. It proves that the
history, the events, the kept guesses, the night and the questions work on real daemons, that every row is there once
with its own answer, and that turns and nights ask the model for what their scripts hold. The step summary has every row
with its number of facts.

It proves nothing about how a model treats a guess: the answers and what the night makes of the records are scripted.
