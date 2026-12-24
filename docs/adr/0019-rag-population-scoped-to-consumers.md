# ADR 0019 — RAG population scoped to consumers; CUDA embed with VRAM demote

**Status:** ACCEPTED (2026-07-25).
**Amended by:** [ADR 0034](0034-generation-throughput-single-barrier-shared-engines.md) (embedder lifecycle).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0019-rag-population-scoped-to-consumers.md)

## Context

In the 2026-07-25 run, the branch that writes RAG chunks took 1,506.7 s, 60.8 % of the job. It embedded 33,610 chunks on the CPU, and about 90 % were duplicates or could never be read.

## Decision

1. **Write only what is read.** The branch writes row chunks for the first `rag.rag_row_docs_limit` rows of the sample (default 1024), the same rows that the engine reads. It writes one chunk per distinct value, up to `rag.max_free_text_values_per_column` (1024) per column.
2. **Remove duplicates in the launcher, embed in Beam.** A `Reshuffle` spreads the embedding over the workers.
3. **Value chunks have a stable identity.** The hash comes from the column and the value, so a second run writes the same `chunk_id`.
4. **Embed on the GPU, then leave it.** The embedder moves to the CPU before vLLM starts, because vLLM sizes its KV cache from the free memory.
5. **The branch stays in the generation job.** A separate job makes sense only for a much larger sample (more than 50,000 rows) or for workers without a GPU.

## Where the embedder runs

`embedder_device: auto` uses CUDA only when enough memory is free (`rag.embedder_min_free_vram`, 512 MiB). If not, it logs `embedder_cuda_no_room` and uses the CPU. An out-of-memory error also falls back to the CPU (`embedder_cuda_oom_fallback`).

## Consequences

- Embedding is no longer the longest stage. `b1_embed_done` logs the device that ran.
- Older stores still work. When a store holds fewer rows than the limit, `--build_rag_layer` adds the missing ones.
- A run never reads the chunks that it writes itself.

## Related

- [ADR 0017](0017-custom-rag-layer-over-beam-ml-rag.md): the layer and its table.
