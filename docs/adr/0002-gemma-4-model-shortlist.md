# ADR 0002 — Gemma 4 family as the M1 model shortlist

**Status:** ACCEPTED (2026-05-18). It replaced an earlier shortlist of Gemma 2, Phi-3 and Qwen 2.5.
**See also:** [ADR 0055](0055-serving-compatibility-registry.md): which GPU, dtype and context can serve each model.

## Context

Google released Gemma 4 on 2026-04-02 under Apache 2.0. It is trained for JSON-schema function calling, and its larger variants have a 256K context. The 26B A4B variant is a mixture of experts that fits one 24 GB L4 at Q4-AWQ. The earlier test with Gemma 2 2B gave incomplete fields, broken timestamps and repeated rows.

## Decision

| Role | Model |
| :-- | :-- |
| M1 production target | Gemma 4 26B A4B, Q4-AWQ |
| Development and lowest cost | Gemma 4 E4B, `-it` variant (the base model has no chat template) |
| Optional check with another family | Qwen 2.5 7B Instruct (Apache 2.0) |

- Weights are staged once to `gs://{bucket}/synthetic/models/{family}/{model}/{version}/`. The first source is Kaggle.
- No Hugging Face Hub at run time (`HF_HUB_OFFLINE=1`).
- Not on the list: Gemma 2, Phi-3 Mini, and models too large for one L4 (Gemma 4 31B, Llama 70B).

## Consequences

- Rows that match the schema need less prompt work.
- The user must accept the Gemma licence once per model.
- A new model gets an entry in [`config/models.yml`](../../config/models.yml) with its GCS URI, licence and download source. The catalogue now also lists Qwen3 4B Instruct, which a T4 can serve, and SmolLM3 3B, the base model of `b5_nemo_safe_synthesizer` ([ADR 0054](0054-b5-nemo-safe-synthesizer.md)).

## Related

- [`MODEL_LAYOUT.md`](../MODEL_LAYOUT.md): storage layout and download steps.
