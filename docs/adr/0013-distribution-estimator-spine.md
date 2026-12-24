# ADR 0013 — Synthesis engines use an LLM-as-distribution-estimator spine, not per-row LLM generation

**Status:** ACCEPTED (2026-05-21).
**Exception:** `b5_nemo_safe_synthesizer` is opt-in and writes each row with a fine-tuned model ([ADR 0054](0054-b5-nemo-safe-synthesizer.md)).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0013-distribution-estimator-spine.md)

## Context

The engines must produce about 1M rows per table at low cost, within the ranges seen in the reference data. One LLM call per row fails on both points:

- **Cost:** per-row generation (GReaT, REaLTabFormer) is about 9,500 times slower than statistical sampling ([arXiv 2507.19334](https://arxiv.org/html/2507.19334v1)).
- **Fidelity:** the LLM follows token frequency, not data frequency, so distributions drift toward uniform ([arXiv 2505.02659](https://arxiv.org/html/2505.02659v2)).

## Decision

**The number of LLM calls does not grow with the number of rows** (the approach of FASTGEN, [arXiv 2507.15839](https://arxiv.org/pdf/2507.15839)).

1. `setup()` learns the distribution of each column once, from the reference sample.
2. `generate_batch(n)` samples the rows with NumPy on the CPU.
3. The LLM writes only free text. It fills a bounded pool of unique values per column, and rows draw from the pool.

| Engine | Distribution model |
| :-- | :-- |
| `b1_rag` | Column profiles, with example values retrieved by embedding similarity |
| `b2_library` | A fitted library (`sdgx`), or the NumPy empirical backend |

## Consequences

- The GPU works only on the free-text pools.
- Constants, ranges and category frequencies hold by construction.
- The engines need more code than prompting: profiles, samplers and pools.
- Do not send the bulk of the rows through the LLM in `b1_rag` or `b2_library`.
- **The `sdgx` fit has never run.** The locked 0.2.0 lacks a connector that the fit needs, and 0.2.1 to 0.2.4 require `numpy<2`. Every run used the NumPy backend and logged `b2_backend_fallback reason=sdgx_incompatible`. The options are in the [backend assessment](../designs/2026-11-16-b2-library-backend-assessment.md).

## Related

- [ADR 0017](0017-custom-rag-layer-over-beam-ml-rag.md): the retrieval layer of `b1_rag`. Figures: [RAG layer design](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-07-07-rag-layer-design.md) and [retrieval geometry](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-07-25-rag-retrieval-geometry-roadmap.md).
- [ADR 0022](0022-stats-driven-generation.md) and [ADR 0025](0025-marginal-fidelity-by-construction.md): the samplers. Figures: [source statistics design](../designs/2026-08-05-source-table-stats.md).
- [ADR 0048](0048-row-coherent-sampling.md): columns that depend on each other.
- [Library choice for B.2](../../packages/sdfb-core/src/sdfb_core/engines/b2_library/SPIKE_LIBRARY_CHOICE.md).
