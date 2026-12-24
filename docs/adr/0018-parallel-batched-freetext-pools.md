# ADR 0018 — Batched, parallel, cached free-text pool builds (B.1)

**Status:** ACCEPTED (2026-07-25).
**Amended by:** [ADR 0020](0020-freetext-pools-as-persisted-artifact.md) (pools are stored), [ADR 0033](0033-pool-ladder-integrity-at-scale.md) (pool size, failures) and [ADR 0050](0050-llm-requests-sized-and-observable.md) (request size).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0018-parallel-batched-freetext-pools.md)

## Context

Free-text pools grew from 32 values to as many as 512. In the 2026-07-24 run, three pools took 1,552 s, 49 % of the job. In a second run one column failed `setup()` twice, and each Dataflow retry rebuilt every other pool.

## Decision

1. **Several answers per request.** A request asks for `n` independent answers, without a seed. The engine removes duplicates between them.
2. **Columns in parallel.** Up to `free_text.pool_build_max_workers` (4) columns build at once in a thread pool. The embedder runs first and alone, because its tokenizer is not thread-safe.
3. **Fallback for hard columns.** When the model only copies its examples, the engine builds values from the column's shapes. It also tops up a short pool this way (`freetext_pool_shape_topup`).
4. **Cache per process.** Finished pools survive a retry. The key is the reference digest, model, column, target and a hash of the settings that shape a pool ([ADR 0043](0043-generator-config.md)). Every column finishes before an error is raised.
5. **Visible retries.** A repeated `setup()` logs `dofn_setup_retry` and adds to the `generation/setup_retries` counter.

**One rule for prompts:** every round of a column sends the same prompt text, and only the sampling values change. This lets vLLM reuse its [prefix cache](https://docs.vllm.ai/en/latest/features/automatic_prefix_caching.html).

## Consequences

- A build takes about as long as its slowest column. A retry pays only for the column that failed.
- vLLM queues the requests that the KV cache cannot hold.

## Compatibility with planned explorations

Neither is adopted.

- **LMCache:** a change of server flags only, because prompts already share their prefix.
- **turbovec** (approximate index): it would replace `build_index()` in `sdfb_core/rag/index.py`. The exact index stays the default, because results must repeat. Look again above about 50,000 vectors.

## Related

- Figures: [cost of a pool build](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-07-26-ws5-generation-throughput.md) and [prompt parts](../designs/2026-08-05-source-table-stats.md).
