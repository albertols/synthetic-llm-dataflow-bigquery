# ADR 0012 — Enterprise-network constraints for the GPU image build + Dataflow run

**Status:** WITHDRAWN (2026-09-14). Replaced by public base images and Artifact Registry ([ADR 0015](0015-worker-image-via-artifact-registry.md), [ADR 0040](0040-dsg-donation-golden-source-sync.md)).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0012-enterprise-image-build.md)

This ADR adapted the image build to a network that reached only private mirrors. The open-source build uses public registries and PyPI.

## Still in force

The code cites two of its decisions:

- **Workers pull weights with the `google-cloud-storage` Python client, not `gsutil`** (`sdfb_beam/gcs.py`, `handlers/vllm_client.py`). It comes with `apache-beam[gcp]` and uses the worker's credentials, so the image needs no Cloud SDK.
- **Dataflow installs the NVIDIA driver on the worker VM** (`worker_accelerator=…;install-nvidia-driver`) and mounts it at `/usr/local/nvidia/`. The image never contains the driver.
