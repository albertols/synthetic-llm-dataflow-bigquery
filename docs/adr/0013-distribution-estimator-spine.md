# ADR 0013 — Synthesis engines use an LLM-as-distribution-estimator spine, not per-row LLM generation

**Status:** ACCEPTED (2026-05-21). Notes on the `sdgx` fit were added on 2026-11-13, 2026-11-16 and 2026-12-06.
**Amended by:** [ADR 0049](0049-b2-sdgx-joint-model.md). A fitted model of `b2_library` decides only how the columns of a row go together.
**Exception:** `b5_nemo_safe_synthesizer` is opt-in and writes each row with a fine-tuned model ([ADR 0054](0054-b5-nemo-safe-synthesizer.md)).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0013-distribution-estimator-spine.md)

## Context

The engines must produce about 1M rows per table at low cost, within the ranges seen in the reference data. The first plan for `b1_rag` was the obvious reading of "RAG engine": one prompt per row. Two separate literature reviews found that this fails on both points:

- **Cost:** per-row generation (GReaT, REaLTabFormer) is about 9,500 times slower than statistical sampling ([arXiv 2507.19334](https://arxiv.org/html/2507.19334v1)). Our estimate for 1M rows was 200M output tokens, or hundreds of GPU-hours on an L4.
- **Fidelity:** the LLM follows token frequency, not data frequency, so distributions drift toward uniform ([arXiv 2505.02659](https://arxiv.org/html/2505.02659v2)). Even a constant column may not stay constant.

## Decision

**The number of LLM calls does not grow with the number of rows** (the approach of FASTGEN, [arXiv 2507.15839](https://arxiv.org/pdf/2507.15839)).

1. `setup()` learns the distribution of each column once, from the reference sample.
2. `generate_batch(n)` samples the rows with NumPy on the CPU.
3. The LLM writes only free text. It fills a bounded pool of unique values per column, and rows draw from the pool.

| Engine | Distribution model |
| :-- | :-- |
| `b1_rag` | Column profiles, with example values retrieved by embedding similarity (FAISS over `bge-small`) |
| `b2_library` | Column profiles. A backend links the columns: its own copula, or `sdgx` ([ADR 0049](0049-b2-sdgx-joint-model.md)) |

![Each column takes one route: constants, numbers, dates, categories, identifiers and keys need no model, and only free text calls it](../assets/diagrams/column-routes.svg)

*The routes of `b1_rag` today. Later ADRs added the identifier, key and copula routes, and the rule stayed the same.*

**The library.** `sdgx` was chosen for its Apache 2.0 licence. SDV's `GaussianCopula` is stronger, but its BSL licence needs a legal review first. The [library choice](../../packages/sdfb-core/src/sdfb_core/engines/b2_library/SPIKE_LIBRARY_CHOICE.md) compares them.

## Consequences

- The GPU works only on the free-text pools. The estimate was 1M rows in minutes on one L4 and its CPU.
- Constants, ranges and category frequencies hold by construction.
- The engines need more code than prompting: profiles, samplers and pools.
- Do not send the bulk of the rows through the LLM in `b1_rag` or `b2_library`.

![The launcher plans, the GPU works only before the first row, and the CPU generates, checks and loads](../assets/diagrams/run-sequence.svg)

**Not built: sampling on the GPU.** The L4 is idle while rows are sampled. cuDF and CuPy (Apache 2.0) could use it, as a way to billions of rows. NumPy stays, because its draws are the ones the reproducibility tests pin.

**The `sdgx` fit did not run before 2026-12-03 (found 2026-11-13).** The locked 0.2.0 lacked a connector that the fit needs, and 0.2.1 to 0.2.4 require `numpy<2`. Every run used the NumPy backend. The engine checks once per process and logs `b2_backend_fallback reason=sdgx_incompatible`. The decision holds without the library: learn once, sample in bulk, use the LLM for text. The [backend assessment](../designs/2026-11-16-b2-library-backend-assessment.md) (2026-11-16) lists the options and decides none.

**What came of it.** [ADR 0049](0049-b2-sdgx-joint-model.md) made the fit run (2026-12-03), and then made the project's own Gaussian copula the default (2026-12-06). `sdgx`'s CTGAN stays as an option.

## Related

- [ADR 0017](0017-custom-rag-layer-over-beam-ml-rag.md): the retrieval layer of `b1_rag`. Figures: [RAG layer design](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-07-07-rag-layer-design.md) and [retrieval geometry](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-07-25-rag-retrieval-geometry-roadmap.md).
- [ADR 0022](0022-stats-driven-generation.md) and [ADR 0025](0025-marginal-fidelity-by-construction.md): the samplers. Figures, with the rejected per-row design: [source statistics design](../designs/2026-08-05-source-table-stats.md).
- [ADR 0048](0048-row-coherent-sampling.md): columns that depend on each other.
