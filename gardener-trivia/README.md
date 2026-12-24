# What the night keeps of an old chat

Question (Hive card h_25bd568a, 2026-12-24): the night gardener wrote one-off trifles from old chats into the
garden (a taxi offered one evening, what someone fancied that day). Does its choice, stage c, leave the trifles out
and still keep what matters: documents, ties to people, moves, work, health, money, decisions, steady tastes?

**No owner data here.** Every chat is invented: people, places, events.

| Path | What |
|---|---|
| `data/dev.txt`, `data/dev-hard.txt` | The tuning set, 38 chats (28 ru, 10 en) written by hand, 43 important things and 150 trifles labelled. `dev-hard` holds what a real night let through: work items of a day, plans long past, one choice that looks like a taste |
| `data/held.txt` | The held-out set, 32 chats (31 important things, 287 trifles) written by `gen.py` with route `claude-large`, never used to choose a prompt |
| `chats.py` | The text form of a chat, and its reader into the sessions of `gardener-schema/night.py` |
| `gen.py` | Writes a new labelled set through the qb gateway |
| `score.py` | `judge` matches each fact to the labelled items; `table` counts both errors |
| `records.py` | The `paseka-metric` records of a run |
| `results/` | [The run of 2026-12-24](results/2026-12-24.md) |

In a chat, `+ KIND: ...` labels the message above it as a thing the garden must keep, `- KIND: ...` as a trifle.
Important things are said in passing, in the middle of errands. Some chats hold none.

## Run

```sh
cat gardener-trivia/data/dev.txt gardener-trivia/data/dev-hard.txt > /tmp/dev.txt
python3 -I gardener-trivia/chats.py /tmp/dev.txt > dev.jsonl
export PSTACK_RUN=/run/user/$(id -u)/gt    # a short path for the sockets, one per run in parallel
python3 -I gardener-schema/night.py run --bin <dir of the paseka binaries> --work W/base-0 --sessions dev.jsonl
python3 -I gardener-schema/night.py run --bin <dir> --work W/new-0 --sessions dev.jsonl --system new-prompt.txt
python3 -I gardener-trivia/score.py judge --sessions dev.jsonl --verdicts verdicts.jsonl W/base-0 W/new-0
python3 -I gardener-trivia/score.py table --sessions dev.jsonl --verdicts verdicts.jsonl --least 1,2 --least 2,2 --list \
  W/base-0 W/new-0
```

`--system FILE` tries a stage c prompt the build does not have: the recording proxy puts it in place of the
engine's. `--least` recounts the same answers at another floor of `matters`, with no new call.

## Figures

- **trivial facts** (`gardener.trivial_share`): kept facts that state a trifle, or that the judge calls not lasting,
  and state nothing important. Lower is better.
- **lost** (`gardener.lost_share`): important things no kept fact states. Lower is better.

Always read them together: a stricter floor lowers the first at the price of the second.

## Limits

- A fact counts as kept when it passes the engine's screen. The night holds a fact about a person without a card until
  enough facts about them gathered; with one chat a person, that ledger is not measured here.
- The judge is a model (`claude-large`). It sees neither the labels nor the run, and gives one verdict to one text. Most
  of what it still calls trivial after the change of 2026-12-24 is a thin tie ("a neighbour who lent a ladder").
- The chats are short (7 to 16 messages), 2 to a call. Real units are longer.
