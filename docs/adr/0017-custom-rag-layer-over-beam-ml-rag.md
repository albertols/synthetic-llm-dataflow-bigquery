# ADR 0017 — Custom RAG layer instead of `apache_beam.ml.rag`

**Status:** ACCEPTED (2026-07-24).
**Amended by:** [ADR 0019](0019-rag-population-scoped-to-consumers.md) (what is embedded).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0017-custom-rag-layer-over-beam-ml-rag.md)

## Context

Beam ships a RAG toolkit, [`apache_beam.ml.rag`](https://beam.apache.org/releases/pydoc/current/apache_beam.ml.rag.html). It splits documents, embeds them and writes to a vector store. `b1_rag` needs something else: a few example values per column, read once per worker.

## Decision

Keep our own layer, in `sdfb_core/rag/` and `sdfb_beam/rag/`. Four reasons:

1. **Self-hosting.** Beam's embedding handlers use the Hugging Face Hub or Vertex AI, and [ADR 0001](0001-no-managed-gcp-services.md) forbids both.
2. **Our chunks are records, not split text.** A row must give the same text at write and at read, so that a stored vector is valid. Each chunk also carries its provenance.
3. **We read once.** The engine retrieves in `setup()`, not per element.
4. **Import direction.** Engines live in `sdfb-core`, which imports no Beam.

## The `rag_chunks` contract

One table holds the chunks of every source ([schema](../../config/bq_schema/synthetic_rag/rag_chunks.schema.json)). Outside readers use it too, so **changes are only additive**.

| Topic | Rule |
| :-- | :-- |
| Identity | `chunk_id` is a hash of the source table, `row_digest` and chunk index. `source_pk` and `row_digest` link a chunk to its row. |
| Vector space | `embedder_id` and `embedder_version` are pinned. A reader must use the same embedder. |
| Read | All or nothing. One missing row, or one vector of another size, and the engine embeds again. |
| Similarity in generation | Exact FAISS inner product over normalized vectors, which equals cosine |
| Similarity for outside readers | BigQuery `VECTOR_SEARCH` with an `IVF`, `COSINE` index |
| First run of a sample | Always embeds, because this run's chunks land after `setup()` |
| Clean-up | None. There is no TTL. |

## Which examples a prompt gets

For each free-text column, the first source that has values wins:

1. Stored value chunks.
2. The column's own values, embedded on the worker.
3. The rows closest to the centroid.
4. The examples in the column profile.

The default takes the values closest to the centroid, so the examples are typical, not varied. The index is exact and the result is the same at each run. [ADR 0020](0020-freetext-pools-as-persisted-artifact.md#seed-strategies) lists the other strategies.

## Consequences

- We maintain the chunk, embedding and index code and its tests.
- Only the reference sample is embedded, never the full table. This limits cost and exposed source data.
- Look again at Beam's toolkit for streaming ingestion, per-element retrieval or a managed vector store.
- **Not built:** column-profile chunks, hybrid search, reranking, an index of varied rows instead of the first ones, retrieval per batch and a separate population job.

## Related

- Figures: [retrieval geometry](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-07-25-rag-retrieval-geometry-roadmap.md). Article: [B.1 in depth](../articles/04-b1-rag-deep-dive.md).
