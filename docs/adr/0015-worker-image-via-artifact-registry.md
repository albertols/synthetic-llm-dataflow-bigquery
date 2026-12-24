# ADR 0015 — Dataflow worker image served via Artifact Registry (amends ADR 0003)

**Status:** ACCEPTED (2026-05-26). **Replaces:** [ADR 0003](0003-jfrog-image-registry.md) (withdrawn).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0015-worker-image-via-artifact-registry.md)

## Context

With the image in a private third-party registry, the launcher started but every worker failed: `ImagePullBackOff … 403 Forbidden`.

Dataflow Runner v2 runs each SDK harness as a kubelet pod without an `imagePullSecret`. The kubelet gets a token from the worker service account, and only for Google registries. Any other registry is read without credentials.

These do **not** fix it:

- `imageRepositoryUsernameSecretId` and `imageRepositoryPasswordSecretId` in the template: they sign in the launcher VM only.
- Network rules: the 403 is an authentication answer.
- Credentials in the image or a start script: the pull comes before the container.

[Dataflow's guide](https://cloud.google.com/dataflow/docs/guides/using-custom-containers) describes the supported registries.

## Decision

**Launcher and workers pull one image from Artifact Registry**, with the worker service account's IAM.

- The build pushes `${AR_LOCATION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/${IMAGE_NAME}:<tag>` and bakes that address as `SDFB_SDK_CONTAINER_IMAGE`. The launcher gives it to the workers as `sdk_container_image`.
- The Flex Template uses the same address as `--image`, with no `imageRepository*SecretId`.
- Tags are immutable (`<branch>-<sha>`), never `latest`.
- **Amendment (2026-05-26):** a build may also push an archive copy to a private registry. Nothing pulls from that copy at run time.

## IAM

| Role | Granted to |
| :-- | :-- |
| `roles/artifactregistry.writer` | Build service account |
| `roles/artifactregistry.reader` | Dataflow worker service account (covers launcher and workers) |

## Consequences

- One registry and one IAM grant cover every runtime pull. No secret is involved.
- Artifact Registry storage has a cost.

## Related

- [ADR 0009](0009-single-flex-template-image.md): one image for both roles. [ADR 0016](0016-personal-gcp-cloud-build.md): scripts that create this setup on a personal project.
