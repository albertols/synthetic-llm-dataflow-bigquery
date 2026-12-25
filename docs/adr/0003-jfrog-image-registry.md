# ADR 0003 — Corporate JFrog as the container registry

**Status:** WITHDRAWN (2026-09-14). Replaced by public base images and Artifact Registry ([ADR 0015](0015-worker-image-via-artifact-registry.md), [ADR 0040](0040-dsg-donation-golden-source-sync.md)).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0003-jfrog-image-registry.md)

This ADR sent the worker image through a private Docker registry. The open-source build pushes to Artifact Registry and needs no registry password.
