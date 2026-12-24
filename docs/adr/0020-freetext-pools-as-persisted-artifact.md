# ADR 0020 — Free-text pools are a persisted artifact, not per-worker work

**Status:** ACCEPTED (2026-07-26). **Amends:** [ADR 0018](0018-parallel-batched-freetext-pools.md).
**Amended by:** [ADR 0023](0023-source-domain-pool-rejection.md) (a stored pool must prove it is clean).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0020-freetext-pools-as-persisted-artifact.md)

## Context

The pool cache of ADR 0018 lives in one process, so each new worker rebuilt every pool. Measured on a run of 1M rows on 4 L4 workers (2026-07-26, 68 minutes):

| Signal | Value |
| :-- | :-- |
| Pools built | 108 (36 rebuilds of 3 columns) |
| LLM service time | 68,805 s, about 19.1 GPU-hours |
| Last pool finished | Minute 64 of 68 |

## Decision

1. **Pools are rows in BigQuery**, in `synthetic_rag.freetext_pools`. A branch of the DAG writes them once, and `Generate.setup()` reads them. The launcher skips the branch when the pools exist.
2. **Pools have their own table.** Their key holds the model, and the key of `rag_chunks` holds the embedder.
3. **Order: store, process cache, build.** The store is optional. If it is missing, fails or holds an empty pool, the engine builds.
4. **A stalled column is recorded.** `stagnated` and `attempts` tell the next worker not to try again.
5. **The build branch never reads its own output.** It would skip itself.
6. **The fixed-prompt rule of ADR 0018 is weaker.** One seed strategy gives it up on purpose.

**Generation waits for the pools.** The step `AwaitFreeTextPools` holds the row requests until the branch has written its rows. Without it, a cold run builds each pool twice.

The key is the reference digest, model, column and target. The model part also carries a hash of the settings that shape a pool ([ADR 0043](0043-generator-config.md)).

## Seed strategies

`free_text.pool_seed_strategy` chooses the example values in the prompt:

| Value | Examples | Prompt between rounds |
| :-- | :-- | :-- |
| `centroid` (default) | Closest to the centre: typical values | Same |
| `kcenter` | Spread over the column's values | Same |
| `kcenter_rotate` | Spread, and changed at each round | Different: the prefix cache is lost |

## Consequences

- A run with stored pools makes no LLM call, so the vLLM server never starts.
- Measured on 2026-08-03 on a table with 13 free-text columns. With stored pools, 1M rows took 12.6 minutes. 10M rows took 26.4 minutes on 32 workers.
- A new sample, model or pool setting gives a new pool.
- The table must exist before the launch. The pipeline never creates it.
- Not built: a branch that spreads the columns over several workers. One worker builds every pool.

## Alternatives

- **A shared cache on the worker:** each worker VM would still build its pools.
- **Pools built in the launcher:** it has no GPU.
- **A new kind of row in `rag_chunks`:** see decision 2.

## Related

- Figures: [cost and seed strategies](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-07-26-ws5-generation-throughput.md), [run timelines](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-07-27-ws6-pipeline-shape.md).
