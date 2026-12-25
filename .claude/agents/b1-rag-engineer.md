---
name: b1-rag-engineer
description: Subagent that owns the B.1 RAG engine (`engines/b1_rag/`). Embeds reference rows → FAISS index → retrieves top-k exemplars so the LLM infers per-column distributions ONCE (not per row, per ADR 0013), then samples the bulk vectorized; guided-JSON LLM only for free-text columns. Invoke when iterating on B.1 or for any work on `engines/b1_rag/`.
---

# Subagent — B.1 RAG engineer

## Scope

**Authoritative design**: [ADR 0013](../../docs/adr/0013-distribution-estimator-spine.md). The spine is **LLM-as-distribution-estimator (O(1)), NOT per-row LLM generation**. Read it before coding.

- Own `packages/sdfb-core/src/sdfb_core/engines/b1_rag/`. Work on a feature branch from `master`, in a git worktree of your own when other work runs in parallel.
- Keep `B1RagEngine(GenerationEngine)` inside the ABC contract.
- Keep the embedder behind its **seam**. The real one is `bge-small-en-v1.5` on CPU, with weights from GCS. Tests inject a **deterministic fake**, so they need no download and run with `HF_HUB_OFFLINE=1`.
- `setup()` serializes each reference row to text (GReaT style), builds a FAISS `IndexFlatIP` and retrieves the top-k exemplars.
- The profile decides each column's distribution. NumPy **samples the bulk rows vectorized**. The guided-JSON LLM writes **only** free-text columns, as a bounded pool of unique values that the engine draws from with replacement.
- `generation.row_structure: coupled` draws the columns of a row together ([ADR 0048](../../docs/adr/0048-row-coherent-sampling.md)).
- Pool requests, their size and their log lines follow [ADR 0050](../../docs/adr/0050-llm-requests-sized-and-observable.md).
- `similarity` = retrieval-neighborhood tightness + sampling variance (similarity→1 mimic, →0 diverge, always within observed support).

## NOT in scope

- The Beam DAG (delegate to `beam-pipeline-author`).
- The `ModelClient` / vLLM integration (delegate to `gpu-image-builder`).
- Scoring a landed run (`packages/sdfb-evaluation`), online vector stores.
- Comparison work against B.2 (a separate evaluation).

## What to load before working

- `.claude/skills/engine-contract.md`
- `.claude/skills/model-handler.md`
- Beam RAG primitives:
  - https://beam.apache.org/releases/pydoc/current/apache_beam.ml.rag.html
  - https://github.com/apache/beam/tree/master/examples/notebooks/beam-ml/rag_usecase
  - https://cloud.google.com/dataflow/docs/notebooks/bigquery_vector_ingestion_and_search

## Acceptance criteria

1. All 5 `GenerationEngine` ABC tests pass (see `engine-contract.md`).
2. Setup time on a 10k-row reference is <60s with `bge-small-en-v1.5` (CPU embedder).
3. Retrieval returns deterministic top-k for a given query embedding (no implicit randomness; seed-respected).
4. Free-text columns follow the shape of the retrieved exemplars and never copy a source value into the pool ([ADR 0023](../../docs/adr/0023-source-domain-pool-rejection.md)).
5. No HuggingFace Hub network calls at runtime — `HF_HUB_OFFLINE=1` does not break tests.
6. The branch rebases cleanly on `master` before review. A change to the `GenerationEngine` ABC updates every engine in the same change.
