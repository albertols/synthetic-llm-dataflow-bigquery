# ADR 0019 — RAG population scoped to consumers; CUDA embed with VRAM demote

**Status:** ACCEPTED (2026-07-25).
**Amended by:** [ADR 0034](0034-generation-throughput-single-barrier-shared-engines.md) (embedder lifecycle).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0019-rag-population-scoped-to-consumers.md)

## Context

In the 2026-07-25 run, the branch that writes RAG chunks took 1,506.7 s, 60.8 % of the job's 2,479 s. It embedded 33,610 chunks on the CPU, while both T4s were idle. About 90 % of that work was useless:

| Chunks | Written | Used |
| :-- | --: | :-- |
| Rows | 10,000 | Only the first 1,024 can be read back |
| Free-text values | 23,610, one per occurrence | A few thousand distinct values, of which a prompt shows 8 per column |

![The population stage embeds, the pool stage retrieves 8 examples and calls vLLM, and generation uses no model](../assets/diagrams/rag-branches.svg)

*The stages today. The cold part runs only when the store has nothing for the sample.*

## Decision

1. **Write only what is read.** The branch writes row chunks for the first `rag.rag_row_docs_limit` rows of the sample (default 1024), the same rows that the engine reads. One setting now drives both sides, so they cannot drift apart. It writes one chunk per distinct value, up to `rag.max_free_text_values_per_column` (1024) per column.
2. **Remove duplicates in the launcher, embed in Beam.** The launcher already holds the sample in memory, so the scan is cheap there. The first version spread the embedding over all workers with a `Reshuffle`. ADR 0034 D8 replaced it with at most `rag_embed_shards` groups (2), because each SDK process had opened its own CUDA context.
3. **Value chunks have a stable identity.** The hash comes from the column and the value, so a second run writes the same `chunk_id`.
4. **Embed on the GPU, then leave it.** The embedder moves to the CPU before vLLM starts, because vLLM sizes its KV cache from the free memory. The embedder holds about 150 MB plus its activations. The few embeddings after that run on the CPU.
5. **The branch stays in the generation job.** After the cut it ends well inside the setup of generation, about 16 minutes at the time, so it adds no wall time. A separate job makes sense only for a much larger sample (more than 50,000 rows) or for workers without a GPU.

## Where the embedder runs

`embedder_device: auto` uses CUDA only when enough memory is free (`rag.embedder_min_free_vram`, 512 MiB). If not, it logs `embedder_cuda_no_room` and uses the CPU. An out-of-memory error also falls back to the CPU (`embedder_cuda_oom_fallback`).

## Consequences

- Embedding is no longer the longest stage. The estimate fell from 3,100–3,500 CPU-seconds to 350–450 on the CPU, or seconds on a T4.
- The engine's own embedding of a new sample took 267 s on the CPU in each such run. On a GPU it takes seconds. `b1_embed_done` logs the device that ran.
- Older stores still work, because nothing ever read the extra chunks. When a store holds fewer rows than the limit, `--build_rag_layer` adds the missing ones.
- A run never reads the chunks that it writes itself. The engine checks the store in `setup()`, before they land.

## Related

- [ADR 0017](0017-custom-rag-layer-over-beam-ml-rag.md): the layer and its table. [ADR 0018](0018-parallel-batched-freetext-pools.md): the pool half of the same performance work.
