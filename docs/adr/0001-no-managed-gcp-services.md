# ADR 0001 — No managed GCP services in the serving path

**Status:** ACCEPTED (2026-05-18).
**Amended by:** [ADR 0014](0014-vllm-model-client-owns-server.md) (2026-05-21), where a `ModelClient` that owns the vLLM server replaces `RunInference` with a custom `ModelHandler`. [ADR 0042](0042-self-hosted-platform-gui.md) (2026-09-27) allows a self-hosted app to show the project's tables. Managed dashboards stay forbidden.

## Context

This project is an open-source reference that any team on Dataflow and BigQuery can adopt. The usual choices are Vertex AI for an LLM, Dataplex for data quality scans and Looker Studio for the results. Many teams do not have these services, because of policy (common in regulated industries such as banking) or cost. A pipeline built on them would shut those teams out.

## Decision

- The LLM runs **inside Apache Beam DoFns** on Dataflow GPU workers.
- No external LLM API (GPT, Claude, Grok, Deepseek) is called at run time.
- Validation results go only to BigQuery tables and GCS artifacts. There are no Dataplex scans and no managed dashboards, such as Looker or Looker Studio.

## Consequences

- The pipeline runs in GCP projects that have no managed AI or data quality service.
- We own the whole serving stack, so we control quantization, batch size and structured output.
- We must maintain the GPU container ([ADR 0015](0015-worker-image-via-artifact-registry.md)), stage the weights ([`MODEL_LAYOUT.md`](../MODEL_LAYOUT.md)) and define our own validation tables (`synthetic_data_quality.*`).
- A design that needs Vertex AI, Dataplex or a managed dashboard must first replace this ADR.

## Related

- [ADR 0006](0006-generation-engine-abc.md): the `ModelClient` Protocol that isolates the LLM.
