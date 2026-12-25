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
| The same without one special column (binary characters) | 42,698 s in 72 rebuilds, about 11.9 GPU-hours |
| Cache hits | 21 of 129 attempts, all inside one process |
| Engine setups | 43, with 28,982 s in total and 965 s at most |
| Last pool finished | Minute 64 of 68 |

The workers spent almost the whole run getting ready. Dataflow added workers at minutes 37 and 55, and these reused nothing, because they were new processes.

The same run gave two more findings:

- **An out-of-memory error came from a retry.** The embedder loaded again while the vLLM server of the first attempt still held 13.80 of 14.56 GiB.
- **The index costs nothing.** All FAISS builds took 2 s together. The whole GPU embedder exists to choose 8 examples per column.

## Decision

1. **Pools are rows in BigQuery**, in `synthetic_rag.freetext_pools`. A branch of the DAG writes them once, and `Generate.setup()` reads them. The launcher skips the branch when the pools exist, as `rag_chunks` already did.
2. **Pools have their own table.** Their key holds the model that wrote the values. The key of `rag_chunks` holds the embedder, which names a vector space. One read function cannot answer both questions.
3. **Order: store, process cache, build.** The store works across processes, and the cache still serves a retry inside one. The store is optional. If it is missing, fails or holds an empty pool, the engine builds.
4. **A stalled column is recorded.** `stagnated` and `attempts` tell the next worker not to try again.
5. **The build branch never reads its own output.** It would skip itself.
6. **The fixed-prompt rule of ADR 0018 is weaker.** It made 36 rebuilds cheaper through the prefix cache. With one build per sample there is little left to save. One seed strategy gives the rule up on purpose.

**Generation waits for the pools.** The step `AwaitFreeTextPools` holds the row requests until the branch has written its rows. Without it, a cold run builds each pool twice, at the same time on the same GPU. One run lost about 2,000 s of model time that way (2026-07-29).

The key is the reference digest, model, column and target. The model part also carries a hash of the settings that shape a pool ([ADR 0043](0043-generator-config.md)).

## Seed strategies

`free_text.pool_seed_strategy` chooses the example values in the prompt:

| Value | Examples | Prompt between rounds |
| :-- | :-- | :-- |
| `centroid` (default) | Closest to the centre: typical values | Same |
| `kcenter` | Spread over the column's values | Same |
| `kcenter_rotate` | Spread, and changed at each round | Different: the prefix cache is lost |

## Consequences

![With stored pools, the next run never starts vLLM; b2_library builds its values in every process](../assets/diagrams/pool-reuse.svg)

- A run with stored pools makes no LLM call, so the vLLM server never starts. That also removes one side of the out-of-memory error, without any tuning of retries.
- Measured on 2026-08-03 on a table with 13 free-text columns. With stored pools, 1M rows took 12.6 minutes. 10M rows took 26.4 minutes on 32 workers.
- A new sample, model or pool setting gives a new pool.
- The table must exist before the launch. The pipeline creates only landing tables, to limit what a wrong setting can touch.
- Not built: a branch that spreads the columns over several workers. One worker builds every pool.

## Alternatives

- **A cache shared by the processes of one worker** (shared memory or a local file): four workers would still build four times. Nothing would survive the run.
- **Pools built in the launcher:** it has no GPU, and the build needs the served model.
- **A new kind of row in `rag_chunks`:** see decision 2.

## Related

- Figures: [cost and seed strategies](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-07-26-ws5-generation-throughput.md), [run timelines](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-07-27-ws6-pipeline-shape.md).
