# Fast-path retrieval under 750 ms: pool ceiling, entity cards, rerankers, threshold, tools

Which no-LLM components of the pre-turn garden search raise quality inside a 750 ms budget on a
3-core / 8 GB host (paseka main da7f328 + `../long-messages/garden-batch-experiment.patch`)?
No owner data is stored here: the code, a synthetic empty-topic fixture, the synthetic
"forgotten person" scenario and aggregated numbers (`results/`). The owner's sets, labels, raw
retrieval, reranker scores and the garden snapshot stay on the owner's host, off git.

## Pipeline

| Stage | Script | Where | What |
|---|---|---|---|
| 1 | `retrieve.py` | eval server | per message: the daemon's hybrid top 50 (`search_x`, wall time, top cosine), the e5 dense top 50 over the snapshot, rule chunks' top 10 (pool only), alias matches and person cards, the query vector |
| 1b | `lexical.py` | eval server | FTS-only top 50 from a daemon with the embedder off (offline fusion weights) |
| 2 | `label.py pool` / `label.py label` | owner host | pools (hybrid 50 + dense 20 + chunk top 3 + card top 5, minus facts observed after the message) and LLM labels (`lmeval.slow.LABEL_PROMPT`, `claude -p` on a subscription token) |
| 3 | `rerank_run.py` | eval server | cross-encoder logits of the hybrid top 50 (or given candidates) and wall times at depths 10/20/30/50, ONNX Runtime pinned to 3 cores |
| 4 | `score.py` | anywhere | variants and metrics (`lmeval.metrics` definitions), pool ceiling, threshold sweeps, sign tests |
| - | `select_people.py` | eval server | the people subset: owner messages naming a known person (alias dictionary) |
| - | `translate.py` | owner host | English versions of Russian garden messages, same labels |
| - | `seedbed.py` | eval server | were critical facts in the garden, the seedbed or nowhere yet when the message was sent |
| - | `tools_eval.py` | eval server | tool retrieval (#670) from the engine's tool catalogue; gold = non-core tools the turn called |
| - | `forgotten.py` | eval server | #648 scenario on a store copy (synthetic records through `/v1/propose`) |
| - | `alias_latency.py` | eval server | latency of alias match + card |
| - | `qcap.py` | eval server | e5 query embed time and dense top 50 with the query cut to N characters |
| 5 | `ladder.py` | anywhere | step 2: components added one at a time, quality and measured / projected latency |

Results: [`results/README.md`](results/README.md) (aggregated numbers only).

`fp/`: `embed.py` (client of `paseka-garden-embed`'s pipe), `store.py` (read-only snapshot view),
`aliases.py` (#650 alias dictionary: a given-name diminutive list from a file (`FP_NAMES`; the repo
ships a one-name example), pymorphy3 lemmas,
transliteration, logins and e-mails from facts; cards by cosine or recency), `rerank.py`
(torch.onnx export, dynamic int8, ORT scoring).

## Time-honest gold

A fact can only be needed for a message if it existed then: pools drop facts whose `observed_at`
is at or after the message, and `score.py --snap` drops them from every ranking. Without this, a
fifth of "needed" and a third of "critical" labels on a 40-message check were facts written down
later, often from the message itself.

## Fixtures

- `fixtures/empty_synthetic.jsonl`: 30 invented general-knowledge messages (ru/en), candidates for
  empty topics; the labeller decides (most turned out to touch something in a broad garden).
- `forgotten.py`: invented people and logins only.
