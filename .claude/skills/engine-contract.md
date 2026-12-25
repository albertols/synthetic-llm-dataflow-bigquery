---
name: engine-contract
description: Recipe for implementing a `GenerationEngine` subclass and the `ModelClient` Protocol that backs the B.1 (RAG), B.2 (library-wrapper), B.3 (tabular diffusion) and b5 (NeMo Safe Synthesizer) engines. Load when adding or modifying any engine implementation in `sdfb_core/engines/`.
---

# Skill — implementing a `GenerationEngine`

Every engine satisfies `sdfb_core.engines.base.GenerationEngine`. This ABC is the only seam between the Beam pipeline and the synthesis logic: a change to it changes every engine. Treat it as a contract.

> **Synthesis spine ([ADR 0013](../../docs/adr/0013-distribution-estimator-spine.md))**: `b1_rag` and `b2_library` use the **LLM as a distribution estimator**, not as a row writer. They model the distribution **once** in `setup()`, and `generate_batch(n)` samples the bulk **vectorized** in NumPy. The guided-JSON LLM writes only free-text columns. Per-row LLM generation does **not** scale to 1M+ rows. `b3_diffusion` also fits once and samples in bulk, but its values come from its own model of whole rows ([ADR 0052](../../docs/adr/0052-b3-tabular-diffusion-engine.md)). The opt-in `b5_nemo_safe_synthesizer` is the exception: a fine-tuned model writes the rows ([ADR 0054](../../docs/adr/0054-b5-nemo-safe-synthesizer.md)).

## Required surface

```python
class GenerationEngine(ABC):
    name: str

    def setup(self, model_client: ModelClient, ctx: GenerationContext) -> None: ...
    def generate_batch(self, n: int, cfg: GenerationConfig) -> Iterator[GeneratedRecord]: ...
    def teardown(self) -> None: ...
```

- `setup()` runs **once per SDK process**, from `DoFn.setup()`. Build the vector index (B.1), fit the tabular library (B.2) or fit the row model (B.3) here. It is expensive and must NOT run per record. Fine-tuning a model is not setup work: it is a stage of the DAG (ADR 0054).
- `generate_batch(n)` returns *up to* n records. The caller requests more if it needs them.
- `teardown()` releases worker resources (vector index, fitted model, GPU memory references), from `DoFn.teardown()`.

Three members have a default. Override them when the engine can do more:

| Member | Override it when |
|---|---|
| `generate_for_keys(keys, cfg, …)` | the engine can generate the children of landed parent keys (ADR 0036). All four engines do. The pipeline passes `matches=` and `spans=` by name |
| `plan_columns(ctx)` | the engine can say, before the job, how it generates each column (ADR 0051) |
| `constrained_columns` | the engine generates columns from a declared clause, so identity synthesis must not overwrite them (ADR 0028) |

## The `ModelClient` Protocol

Never import `vllm` from inside an engine. Always go through:

```python
class ModelClient(Protocol):
    def generate_json(self, prompt: str, json_schema: dict, *, max_tokens, temperature, n, seed, top_p, top_k) -> list[dict]: ...
```

An engine that continues a raw prompt through an adapter narrows to the second Protocol, `TextCompletionClient` (`complete_text`), with `isinstance`.

Real implementation: `sdfb_beam.handlers.vllm_client.VLLMModelClient` — owns a vLLM OpenAI-compatible server on the worker (ADR 0014; not `RunInference`). Test implementation: `sdfb_beam.handlers.fake_client.FakeModelClient`, which returns deterministic JSON. Engines never know which one is in use.

## Tests every engine must pass

In `packages/sdfb-tests/tests/unit/engines/`:

1. `test_setup_idempotent` — calling `setup()` twice doesn't double-fit / double-embed.
2. `test_batch_size_respected` — `generate_batch(n)` yields ≤ n records.
3. `test_schema_conformance` — yielded records pass `GeneratedRecord.model_validate(...)`.
4. `test_seed_reproducibility` — same `seed` + same `ctx` ⇒ same output stream.
5. `test_teardown_releases_state` — `teardown()` drops fitted state; `generate_batch` errors after.

These tests run on the laptop with `FakeModelClient`. No GPU, no GCP.

## When to write a new engine

- The new engine genuinely produces records by a different mechanism (e.g., GAN-only).
- A flag on an existing engine is sufficient ⇒ do NOT add a new engine, add the flag to `GenerationConfig.engine_specific`.

## Current implementation

| Concern | File |
|---|---|
| ABC + types + Protocols | `packages/sdfb-core/src/sdfb_core/engines/base.py` |
| `ENGINE_REGISTRY` / `register_engine` / `get_engine` | `packages/sdfb-core/src/sdfb_core/engines/__init__.py` |
| Contract tests (5 + protocol sanity) | `packages/sdfb-tests/tests/unit/engines/test_abc_contract.py` |
| `MinimalEngine` test driver | `packages/sdfb-tests/src/sdfb_tests/fakes.py` |
| `B2LibraryEngine` (B.2) | `packages/sdfb-core/src/sdfb_core/engines/b2_library/` |
| `B1RagEngine` (B.1) | `packages/sdfb-core/src/sdfb_core/engines/b1_rag/` |
| `B3DiffusionEngine` (B.3); its contract tests carry the opt-in `torch` marker | `packages/sdfb-core/src/sdfb_core/engines/b3_diffusion/` |
| b5 engine (see `nemo-engine.md`) | `packages/sdfb-core/src/sdfb_core/engines/b5_nemo_safe_synthesizer/` |

ADR: [`docs/adr/0006-generation-engine-abc.md`](../../docs/adr/0006-generation-engine-abc.md).

## References

- Beam RunInference (not used here, see `model-handler.md`): https://beam.apache.org/releases/pydoc/current/apache_beam.ml.inference.base.html
- Beam LLM guide: https://beam.apache.org/documentation/ml/large-language-modeling/
- Beam ML overview: https://beam.apache.org/documentation/ml/about-ml/