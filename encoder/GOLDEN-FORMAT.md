# Golden dump format (E0 of ADR-0071) — contract between the Python dumper and the Rust tests

Directory: `$ENCODER_WORK_DIR/golden/<model>/` (first model: `e5-small`).

## `manifest.json`

```json
{
  "format": 1,
  "model": "multilingual-e5-small",
  "checkpoint_sha256": "<sha256 of model.safetensors>",
  "config": { ...verbatim config.json of the checkpoint... },
  "pooling": "mean",                 // "mean" | "cls"
  "torch": "<version>", "transformers": "<version>",
  "cases": [
    {
      "id": "ru-short-01",
      "kind": "query",               // "query" | "passage"
      "text": "<raw text, without prefix>",
      "prefixed_text": "query: <raw text>",
      "input_ids": [0, 123, ..., 2], // after truncation to 512, with <s> and </s>, no padding
      "tensors": {
        "emb":      {"file": "ru-short-01/emb.f32",      "shape": [T, H]},
        "layer_00": {"file": "ru-short-01/layer_00.f32", "shape": [T, H]},
        "...":      {},
        "layer_11": {"file": "ru-short-01/layer_11.f32", "shape": [T, H]},
        "pooled":   {"file": "ru-short-01/pooled.f32",   "shape": [H]}
      }
    }
  ]
}
```

## Tensors

- Raw little-endian float32, row-major, no header. `T` = number of tokens, `H` = hidden size.
- One text per forward pass: batch of 1, no padding, attention mask all ones.
- `emb`: output of the embedding block (word + position + token-type, after its LayerNorm).
- `layer_NN`: output of encoder layer NN (after the layer's output LayerNorm), 0-based.
- `pooled`: pooled vector after L2 normalisation (mean over all tokens for e5; token 0 for CLS models).
- Model in eval mode, fp32, `torch.set_num_threads(1)`, dropout off.

## Cases (about 16)

ru and en; query and passage kinds; one word; a short sentence; a paragraph; a text truncated at
512 tokens; mixed Cyrillic/Latin with digits and punctuation; emoji / rare characters; the empty
string (only prefix + specials). No personal data: texts come from the synthetic corpus
(`$SYNTH_DIR/`) or are written for the purpose.

## Acceptance used by the Rust side (E1)

Every `emb` / `layer_NN`: max abs diff ≤ 1e-4. `pooled`: cosine ≥ 0.99999.
