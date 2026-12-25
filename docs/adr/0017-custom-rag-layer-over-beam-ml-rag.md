# ADR 0017 — Custom RAG layer instead of `apache_beam.ml.rag`

**Status:** ACCEPTED (2026-07-24).
**Amended by:** [ADR 0019](0019-rag-population-scoped-to-consumers.md) (what is embedded).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0017-custom-rag-layer-over-beam-ml-rag.md)

## Context

Beam ships a RAG toolkit, [`apache_beam.ml.rag`](https://beam.apache.org/releases/pydoc/current/apache_beam.ml.rag.html). It splits documents, embeds them and writes to a vector store: BigQuery, AlloyDB, Spanner, Milvus or Qdrant. `b1_rag` needs something else: a few example values per column, read once per worker.

![Per column, the values are embedded, the index picks the 8 nearest to the centroid, and only those strings reach the prompt](../assets/diagrams/seed-retrieval.svg)

## Decision

Keep our own layer, in `sdfb_core/rag/` and `sdfb_beam/rag/`. Four reasons:

1. **Self-hosting.** `HuggingfaceTextEmbeddings` finds its model through the Hugging Face Hub, and `VertexAITextEmbeddings` calls Vertex AI. [ADR 0001](0001-no-managed-gcp-services.md) forbids both. We would have to write an offline `EmbeddingsManager`. Then the free part of the toolkit is gone, and `MLTransform` only wraps the embedder that we already have.
2. **Our chunks are records, not split text.** `LangChainChunker` splits documents. Our chunk is a whole row as text, and it must be the same byte for byte at write and at read. Only then can the engine use a stored vector instead of a new one. Each chunk also carries a provenance that Beam's `Chunk` has no fields for: row and sample digests, source key, embedder and its version. Our schema is checked before a launch, not owned by a writer.
3. **We read once.** Beam looks up a vector store for each element. The engine retrieves in `setup()`, from at most 1,024 row vectors in memory (`rag.rag_row_docs_limit`). No row triggers a retrieval ([ADR 0013](0013-distribution-estimator-spine.md)), so an enrichment step has nothing to attach to.
4. **Import direction.** Engines live in `sdfb-core`, which imports no Beam. Shared types from Beam's toolkit would break that, and the laptop tests with it.

The Beam part that we do need is small: one DoFn with an embedder, `BatchElements` and a BigQuery sink. It was about 150 lines, less than an adapter to the toolkit.

## The `rag_chunks` contract

One table holds the chunks of every source ([schema](../../config/bq_schema/synthetic_rag/rag_chunks.schema.json)). Outside readers use it too, so **changes are only additive**.

![The same sample gives the same digest and the same examples, so the stores and the prefix cache can reuse earlier work](../assets/diagrams/sample-digest-keys.svg)

| Topic | Rule |
| :-- | :-- |
| Identity | `chunk_id` is a hash of the source table, `row_digest` and chunk index. `source_pk` and `row_digest` link a chunk to its row. |
| Vector space | `embedder_id` and `embedder_version` are pinned. A reader must use the same embedder. |
| Read | All or nothing. One missing row, or one vector of another size, and the engine embeds again. A partial read could mix two vector spaces. |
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

## Why only the sample is embedded

The layer reads the reference sample (10,000 rows by default, [ADR 0005](0005-live-select-reference-data.md)), never the full table:

- **Provenance:** `reference_digest` describes exactly the rows that the launcher holds.
- **Purpose:** learning a distribution needs a representative set, not every row.
- **Cost:** embedding on the CPU was the slowest step on T4 workers.
- **Privacy:** each embedded row is one more copy of source data.

## Consequences

- We maintain the chunk, embedding and index code and its tests.
- **Look again at Beam's toolkit** for streaming ingestion, per-element retrieval or a managed vector store. Those are the cases it is built for. An offline `EmbeddingsManager` in Beam would remove the first reason.
- **Not built:** column-profile chunks, hybrid search, reranking, an index of varied rows instead of the first ones, retrieval per batch and a separate population job.

## Related

- Figures: [retrieval geometry](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-07-25-rag-retrieval-geometry-roadmap.md). Article: [B.1 in depth](../articles/04-b1-rag-deep-dive.md).
