# ADR 0002 — Gemma 4 family as the M1 model shortlist

**Status:** ACCEPTED (2026-05-18). It replaced an earlier shortlist of Gemma 2, Phi-3 and Qwen 2.5.
**See also:** [ADR 0055](0055-serving-compatibility-registry.md): which GPU, dtype and context can serve each model.

## Context

A test with raw prompts on Gemma 2 2B gave incomplete fields, broken timestamps and repeated rows. JSON decoding against a schema and native function calling target exactly those defects.

Google released Gemma 4 on 2026-04-02 under Apache 2.0. Four properties made it the better choice for structured rows:

- Function calling with a JSON schema is part of its training, not added later.
- The larger variants have a 256K context.
- The 26B A4B variant is a mixture of experts. It activates about 3.8B parameters per token, and fits one 24 GB L4 at Q4-AWQ.
- Speculative decoding (Multi-Token Prediction) is built in.

## Decision

| Role | Model |
| :-- | :-- |
| M1 production target | Gemma 4 26B A4B, Q4-AWQ |
| Development and lowest cost | Gemma 4 E4B, `-it` variant (the base model has no chat template) |
| Optional check with another family | Qwen 2.5 7B Instruct (Apache 2.0) |

- Weights are staged once to `gs://{bucket}/synthetic/models/{family}/{model}/{version}/`. The first source is Kaggle.
- No Hugging Face Hub at run time (`HF_HUB_OFFLINE=1`).
- Dropped: Gemma 2 (replaced by Gemma 4) and Phi-3 Mini (replaced by Gemma 4 E4B). Gemma 4 31B Dense and Llama 70B leave no headroom on one L4. They would need an A100, which is M3 work or later.

**Amendment (2026-05-21):** the first layout was one bucket per project, `gs://{project}-models/…`. The path above replaced it, to match the deploy workflows. The same day fixed the `-it` variant for development. The selection did not change.

## Consequences

- Rows that match the schema need less prompt work. The long context leaves room for many examples in the `b1_rag` prompt.
- At first, Kaggle was the only download path for Gemma 4. The catalogue now also names a Hugging Face repository, for staging only.
- The user must accept the Gemma licence once per model.
- No silent move to a model that exists only on a hub. A new model gets an entry in [`config/models.yml`](../../config/models.yml) with its GCS URI, licence and download source. The catalogue now also lists Qwen3 4B Instruct, which a T4 can serve, and SmolLM3 3B, the base model of `b5_nemo_safe_synthesizer` ([ADR 0054](0054-b5-nemo-safe-synthesizer.md)).

## Related

- [`MODEL_LAYOUT.md`](../MODEL_LAYOUT.md): storage layout and download steps.
