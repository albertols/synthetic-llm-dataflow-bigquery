# ADR 0015 — Dataflow worker image served via Artifact Registry (amends ADR 0003)

**Status:** ACCEPTED (2026-05-26), amended the same day (archive copy). **Replaces:** [ADR 0003](0003-jfrog-image-registry.md) (withdrawn).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0015-worker-image-via-artifact-registry.md)

## Context

ADR 0003 kept the image in a private third-party registry, and [ADR 0009](0009-single-flex-template-image.md) made one image serve launcher and workers. The launcher started, but every worker failed on the same image: `ImagePullBackOff … 403 Forbidden`.

**The cause** is in the pod manifest of the worker VM. Dataflow Runner v2 runs each SDK harness as a kubelet pod without an `imagePullSecret`. The kubelet gets a token from the worker service account, and only for Google registries. Google's own containers in the same pod pull that way and succeed. Any other registry is read without credentials.

Each other way out was checked, and none fixes it:

| Tried | Why it fails |
| :-- | :-- |
| `imageRepositoryUsernameSecretId` and `imageRepositoryPasswordSecretId` in the template | They sign in the launcher VM only, and the worker's pod manifest does not have them. The same credentials worked in a manual `docker pull`. |
| Network rules | The firewall showed traffic to the registry. The 403 is an authentication answer. |
| Credentials in the image or a start script | The pull comes before the container |
| A pull in advance on the worker VM | Dataflow manages the VM's start data, so there is no place to add one |

For a private worker image, Dataflow supports only Google's own registries, with the worker's IAM ([guide](https://cloud.google.com/dataflow/docs/guides/using-custom-containers)).

## Decision

**Launcher and workers pull one image from Artifact Registry**, with the worker service account's IAM.

- The build pushes `${AR_LOCATION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/${IMAGE_NAME}:<tag>` and bakes that address as `SDFB_SDK_CONTAINER_IMAGE`. The launcher gives it to the workers as `sdk_container_image`.
- The Flex Template uses the same address as `--image`, with no `imageRepository*SecretId`.
- Tags are immutable (`<branch>-<sha>`), never `latest`.
- Base images are read during the build, not by a worker, so they may come from another registry.

**An earlier step was dropped.** At first only the workers moved to Artifact Registry, and the launcher stayed on the private registry. Two sources for one image caused confusion, so both moved.

**Amendment (2026-05-26):** a build may also push an archive copy to a private registry, as a second tag of the same build. Nothing pulls from that copy at run time, where it would give the same 403. The CI account needs write access there, for new tags only.

## IAM

| Role | Granted to |
| :-- | :-- |
| `roles/artifactregistry.writer` | Build service account |
| `roles/artifactregistry.reader` | Dataflow worker service account (covers launcher and workers) |

## Consequences

- One registry and one IAM grant cover every runtime pull. No secret is involved.
- The repository must exist before the first build.
- Artifact Registry storage has a cost.

## Related

- [ADR 0009](0009-single-flex-template-image.md): one image for both roles. [ADR 0016](0016-personal-gcp-cloud-build.md): scripts that create this setup on a personal project.
