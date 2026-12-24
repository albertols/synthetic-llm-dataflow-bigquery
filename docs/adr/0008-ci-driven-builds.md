# ADR 0008 — Container image builds happen in CI, not on developer laptops

**Status:** ACCEPTED (2026-05-19). [ADR 0016](0016-personal-gcp-cloud-build.md) lets Cloud Build play the CI role on a personal project.

## Context

An image built on a laptop has three problems in a regulated environment:

1. **Provenance:** nothing links the image to an audited run and a commit.
2. **Determinism:** an Apple Silicon Mac that emulates `linux/amd64` does not produce the image of a Linux runner.
3. **Speed:** a full rebuild took 15 to 25 minutes on the Mac, against under 5 minutes in CI with a registry layer cache.

## Decision

- **CI builds and pushes every container image.** The tag carries the commit SHA.
- CI signs in to Google Cloud with short-lived federated credentials. Developers hold no registry credentials.
- A launch uses an image that CI already pushed. No launch step builds an image.

## Consequences

- Each production image traces to a workflow run.
- A new image needs a CI run, so there is no offline image build.
- Do not commit scripts that run `docker build` or `docker push` on a laptop. Do not deploy an image built by hand.
- A test with a real model on a Mac uses the local stack instead ([ADR 0047](0047-local-macos-inference-and-emulators.md)).

## Related

- This repository ships the Cloud Build scripts: `06_build_image.sh`, `06b_build_nemo_image.sh` and `07_build_flex_template.sh` in [`public_cloud/deploy/gcp/`](../../public_cloud/deploy/gcp/README.md). The deployment workflows of an organization are not published here.
- [ADR 0009](0009-single-flex-template-image.md): what the image holds. [ADR 0015](0015-worker-image-via-artifact-registry.md): where it goes.
