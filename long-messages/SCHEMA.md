# Set schema

A set is a JSONL file, one message per line. The harness accepts any set in this schema: the
owner's real set (kept off git), the synthetic example here, or a generated one.

| Field | Type | Meaning |
|---|---|---|
| `id` | string | Unique within the set |
| `lang` | `"ru"` \| `"en"` | Main language of `text` |
| `kind` | `"garden"` \| `"empty"` | `garden`: the store holds facts the answer needs; `empty`: it holds nothing on the topic |
| `text` | string | The user's own words, without the quoted message and without channel wrappers |
| `quote` | string \| null | The message it replies to, as the channel quotes it (the engine sees `[Replying to: "<quote>"]` before `text`) |
| `needed` | [fact id] | Facts an assistant should have in context to answer well; empty for `empty` |
| `critical` | [fact id] | 1 or 2 of `needed` without which the answer is wrong or misses the point |
| `self` | [fact id] | Facts written down from this very message; dropped from every result before scoring |
| `at` | number, optional | Unix time the message was sent |
| `sent_answer` | string, optional | The reply that was actually sent; the correction judge reads it |
| `topic` | string, optional | A few English words |

Fact ids are the garden's (`fact_id` of `/v1/search`), so a set is tied to one frozen store. A
set for the in-process fake comes with a `facts.jsonl` (`fact_id`, `text`), see `example/`.

A set file may be accompanied by `set.meta.json`: the store's SHA-256, its fact count, the
labeller model, the date. The harness does not read it.

## Labelling (how the owner's set was made)

1. Pool: for every message, the top 10 of every fast variant and the candidates of the slow
   path (`run.py pool`).
2. Label: one LLM call per message sees the message and its pooled candidates and returns
   `needed`, `critical`, `self` and `topic` (`run.py label`, prompt in `lmeval/slow.py`).
3. `garden` messages are those with at least one needed fact; `empty` ones are those where the
   labeller found none.

Facts outside the pool are unlabelled and count as not needed. The labeller is an LLM, not a
person; its prompt is in the code.
