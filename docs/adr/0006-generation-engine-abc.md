# ADR 0006 — `GenerationEngine` ABC + `ModelClient` Protocol shape

**Status:** ACCEPTED (2026-05-18).

## Context

M1 has two different strategies: `b1_rag` prompts with retrieved examples, and `b2_library` fits a tabular model and uses the LLM for free text only. Both must run in one Beam DAG and share one DoFn. With the wrong seam, the DoFn would have to know the internals of each engine.

The LLM must also be replaceable: vLLM on Dataflow, a deterministic fake on a laptop. The DoFn must not know which engine or which client it uses.

## Decision

Two seams in `sdfb_core/engines/base.py`:

1. **`GenerationEngine` (ABC)**: `setup(model_client, ctx)`, `generate_batch(n, cfg)` and `teardown()`. An engine registers its name in `ENGINE_REGISTRY` at import. The DoFn carries the name and calls `get_engine(name)`.
2. **`ModelClient` (Protocol)**: one method, `generate_json(prompt, json_schema, *, max_tokens, temperature, n, seed, top_p, top_k)`, which returns `list[dict]`. `VLLMModelClient` is the real client and `FakeModelClient` is the test client.

Engines never import vLLM. The DoFn never names an engine class.

![The engines behind one interface](../assets/diagrams/engines-overview.svg)

## Consequences

- One DAG runs every engine, and every engine is testable without a GPU. `b1_rag` and `b2_library` could be built in parallel behind the contract.
- A new engine registers a name. `b5_nemo_safe_synthesizer` did so ([ADR 0054](0054-b5-nemo-safe-synthesizer.md)).
- The cost is one more level of indirection. Experimental engines must honour the whole contract too.
- No engine may go around the protocol with a direct vLLM import.
- Heavy state belongs in `setup()`, never in `generate_batch()`.
- Later ADRs added optional methods with a default, such as `plan_columns` and `generate_for_keys`. `b5` also uses a second protocol, `TextCompletionClient`.

## Related

- Contract tests: `packages/sdfb-tests/tests/unit/engines/test_abc_contract.py`.
- Recipe: `.claude/skills/engine-contract.md`.
