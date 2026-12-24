# ADR 0018 — Batched, parallel, cached free-text pool builds (B.1)

**Status:** ACCEPTED (2026-07-25).
**Amended by:** [ADR 0020](0020-freetext-pools-as-persisted-artifact.md) (pools are stored), [ADR 0033](0033-pool-ladder-integrity-at-scale.md) (pool size, failures) and [ADR 0050](0050-llm-requests-sized-and-observable.md) (request size).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0018-parallel-batched-freetext-pools.md)

## Context

Free-text pools grew from 32 values to as many as 512. That meant up to 32 times more model calls per column. They ran one after the other, at 20 to 48 s each on a T4 in float16.

Two runs of 2026-07-24 showed the cost:

- Three pools took 1,552 s, 49 % of the job.
- In the second run, the model only repeated the examples of one column. That column failed `setup()` twice, and each Dataflow retry rebuilt every other pool. Setup took three times as long, and `validation_runs` showed nothing.

## Decision

1. **Several answers per request.** A request asks for `n` independent answers (4), without a seed. The engine removes duplicates between them. ADR 0050 now sizes each request from what the pool still misses.
2. **Columns in parallel.** Up to `free_text.pool_build_max_workers` (4) columns build at once in a thread pool. vLLM's continuous batching absorbs the parallel requests. The embedder runs first and alone, because its tokenizer is not thread-safe.
3. **Fallback for hard columns.** When the model only copies its examples, the engine builds new values from the column's shapes, as `b2_library` already did. A retry would only repeat the copies. It also tops up a short pool this way (`freetext_pool_shape_topup`). One such column had landed only 31 distinct values.
4. **Cache per process.** Finished pools survive a retry. The key is the reference digest, model, column, target and a hash of the settings that shape a pool ([ADR 0043](0043-generator-config.md)). Every column finishes before an error is raised.
5. **Visible retries.** A repeated `setup()` logs `dofn_setup_retry` and adds to the `generation/setup_retries` counter.

**One rule for prompts:** every round of a column sends the same prompt text, and only the sampling values change. This lets vLLM reuse its [prefix cache](https://docs.vllm.ai/en/latest/features/automatic_prefix_caching.html).

## Consequences

- A build takes about as long as its slowest column. For three columns on a T4, the estimate was 3 to 7 minutes instead of 26. A retry pays only for the column that failed.
- Four columns with four answers each put up to 16 sequences on the server. vLLM queues what the KV cache cannot hold, so a small GPU gets slower and does not fail.
- **Embedding and index were left alone on purpose.** Stored chunks had already cut the embedding from 283 s to a read of 29 s (2026-07-24). The index of 1,024 vectors builds in 0.2 s.

## Compatibility with planned explorations

Neither is adopted.

- **LMCache** (a KV-cache layer for vLLM): a change on the server side only, in the image and the start flags. Prompts already share their prefix, so no engine code changes.
- **turbovec** (approximate index): it would replace `build_index()` in `sdfb_core/rag/index.py`, and nothing goes around that function. The exact FAISS index stays the default, because the same query must return the same neighbours. An approximate index pays only above about 50,000 vectors, and we hold at most 10,000.

## Related

- Figures: [cost of a pool build](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-07-26-ws5-generation-throughput.md) and [prompt parts](../designs/2026-08-05-source-table-stats.md).
