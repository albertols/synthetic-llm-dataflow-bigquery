---
name: gpu-dockerfile
description: Recipe for the L4 GPU Dataflow custom container — Beam SDK base + Flex Template launcher overlay + vLLM, with model warm-pull from GCS at worker startup (not container build). Load when working on `docker/Dockerfile` or the CI workflows that build it.
---

# Skill — GPU Dockerfile

> **Source of truth** for the actual image is **`docker/Dockerfile`** in this repo. The CI build/push pipeline is **`.github/workflows/1_build_python_beam.yaml`**; the personal-project Cloud Build path is **[`public_cloud/deploy/gcp/`](../../public_cloud/deploy/gcp/README.md)** ([ADR 0016](../../docs/adr/0016-personal-gcp-cloud-build.md)). This skill is a recipe for those files, not a copy of them.

## The two-contract trick

Dataflow runs the **same image ENTRYPOINT** in two ways. It *appends* arguments and does **not** override the entrypoint. So the ENTRYPOINT is a dispatch script (`docker/entrypoint.sh`) that picks the binary from the appended arguments:

- **Flex Template launch** → no FnAPI flags → execs `/opt/google/dataflow/python_template_launcher`. The launcher runs `FLEX_TEMPLATE_PYTHON_PY_FILE`, which is `docker/flex_entry.py`. That dispatcher calls `sdfb_beam.cli.run_pipeline.main`, or the evaluator when the launch passes `sdfb_job=evaluation` ([ADR 0041](../../docs/adr/0041-evaluation-standalone-package.md)). The Dockerfile takes the evaluator's source through a stage that tolerates its absence. Never `COPY packages/sdfb-evaluation/…` directly: a tree without that directory must still build.
- **Dataflow workers** → Dataflow appends the Beam FnAPI boot flags (`--id`, `--logging_endpoint`, `--control_endpoint`, `--artifact_endpoint`, `--provision_endpoint`) → the script execs `/opt/apache/beam/boot`. If the launcher binary receives these flags, `sdk-0-0` crash-loops with `flag provided but not defined: -logging_endpoint`.

Both binaries are copied into the final image via multi-stage `COPY --from`. See [ADR 0009](../../docs/adr/0009-single-flex-template-image.md) for the rationale.

## Launch flags

**Never write a machine type or a driver value anywhere but the compatibility registry** (ADR 0055). These are the L4 values:

```bash
# REF: https://docs.cloud.google.com/dataflow/docs/gpu/use-gpus
# The suffix after `install-nvidia-driver` is the `driver` field of the GPU
# profile in sdfb_core/compatibility/registry.yaml: none for l4, `:5xx` for t4.
--dataflow_service_options="worker_accelerator=type:nvidia-l4;count:1;install-nvidia-driver"
--worker_machine_type="g2-standard-8"
--experiments=use_runner_v2
--sdk_container_image="${REGION}-docker.pkg.dev/${PROJECT}/${AR_REPO}/sdfb-python:${VERSION}"
--worker_disk_type=pd-ssd
--worker_disk_size_gb=200
```

Workers pull the image from **Artifact Registry** with the worker service account (`roles/artifactregistry.reader`), without registry secrets ([ADR 0015](../../docs/adr/0015-worker-image-via-artifact-registry.md)).

`g2-standard-8` = 1×L4 (24 GB VRAM), 8 vCPU, 32 GB RAM. Upgrade to `g2-standard-24` if NVIDIA MPS is needed for multi-process GPU sharing.

## Base images

- **Both are public.** The Beam SDK is `apache/beam_python3.14_sdk:2.76.0`. The launcher binary comes from `gcr.io/dataflow-templates-base/python314-template-launcher-base`. Both are `ARG`s (`BEAM_SDK_IMAGE`, `LAUNCHER_IMAGE`), so `--build-arg` can select a mirror.
- **Bump the Beam image and the `apache-beam[gcp]==2.76.0` pin together.** Runner v2 needs the boot binary and the wheel at the same version.
- **No system CUDA base.** The vLLM and torch wheels bundle the CUDA runtime, and `install-nvidia-driver` mounts the driver at `/usr/local/nvidia/`.
- `uv sync --frozen` installs from `uv.lock`. uv itself comes from PyPI.
- Workers with private IPs need **Private Google Access** on the subnet (GCS, BigQuery, Artifact Registry).
- If `enable_secure_boot` blocks the unsigned driver module, drop Secure Boot for the GPU job.

## Model warm-pull

**The image holds no weights.** They live in `gs://{bucket}/synthetic/models/{family}/{model}/{version}/`, and `VLLMModelClient` pulls them once per worker to `/local-ssd/model` (`localize_gcs_prefix` in `sdfb_beam/gcs.py`).

Use the **`google-cloud-storage` Python client**, not `gsutil`. The CLI would add an apt install to the image, and `apache-beam[gcp]` already brings the client, which authenticates via ADC.

Worker cold-start budget: ≤ 3 min total, including this pull. See [`docs/MODEL_LAYOUT.md`](../../docs/MODEL_LAYOUT.md) for the GCS layout contract.

## NVIDIA MPS — when

Single-process per worker first. Move to MPS only if the Dataflow GPU metric `gpu_utilization` shows <60% at steady state.

REF: https://docs.cloud.google.com/dataflow/docs/gpu/use-nvidia-mps · https://docs.cloud.google.com/dataflow/docs/gpu/gpu-metrics

## Troubleshooting

If the job fails on driver install, check the satellite-images tutorial — it's the canonical working Python+GPU example:

REF: https://docs.cloud.google.com/dataflow/docs/tutorials/satellite-images-gpus

For other GPU job issues:

REF: https://docs.cloud.google.com/dataflow/docs/gpu/troubleshoot-gpus

## Current implementation

| Concern | File |
|---|---|
| Single image (launcher + workers) | `docker/Dockerfile` |
| Second worker image, for b5 (`FROM` the main one) | `docker/nemo/Dockerfile` |
| Build context exclusions | `docker/.dockerignore` |
| Flex Template parameter schema | `docker/flex_template_metadata.json` |
| CI build + push workflow | `.github/workflows/1_build_python_beam.yaml` (not tracked in git) |
| CI flex-template deploy | `.github/workflows/2_deploy_flex_template_python_beam.yaml` (not tracked in git) |
| Personal-project Cloud Build + E2E runs | [`public_cloud/deploy/gcp/`](../../public_cloud/deploy/gcp/README.md) |

Per [ADR 0008](../../docs/adr/0008-ci-driven-builds.md), developers do not build images locally.

ADRs: [`0004`](../../docs/adr/0004-europe-west3-region.md), [`0008`](../../docs/adr/0008-ci-driven-builds.md), [`0009`](../../docs/adr/0009-single-flex-template-image.md), [`0015`](../../docs/adr/0015-worker-image-via-artifact-registry.md), [`0016`](../../docs/adr/0016-personal-gcp-cloud-build.md).

## References

- Overview: https://docs.cloud.google.com/dataflow/docs/gpu
- GPU support matrix: https://docs.cloud.google.com/dataflow/docs/gpu/gpu-support
- Develop with GPUs: https://docs.cloud.google.com/dataflow/docs/gpu/develop-with-gpus
- L4-specific: https://docs.cloud.google.com/dataflow/docs/gpu/use-l4-gpus
- vLLM install: https://docs.vllm.ai/en/latest/getting_started/installation.html
- Flex Templates with custom containers: https://cloud.google.com/dataflow/docs/guides/templates/configuring-flex-templates
