# ADR 0016 — Personal-project images build on Cloud Build (ADR 0008 carve-out)

**Status:** ACCEPTED (2026-07-14). **Amends:** [ADR 0008](0008-ci-driven-builds.md), for the personal path only.

## Context

A personal, cost-capped GCP project runs the T4 end-to-end tests ([README](../../public_cloud/deploy/gcp/README.md)). An organization's CI cannot push to its registry, and the image of about 15 to 20 GB is not practical to build on a laptop.

## Decision

On the personal path, **Cloud Build is the builder** (`gcloud builds submit`, in `public_cloud/deploy/gcp/06_build_image.sh`). It uses `docker/Dockerfile` without changes. A local `docker build` or `docker push` stays forbidden on both paths.

## Consequences

- ADR 0008 stays the rule for the CI path.
- Images live only in the personal Artifact Registry repository, which keeps the newest one.
- The personal path accepts two wider permissions:
  - `run.googleapis.com` and `eventarc.googleapis.com` are enabled, because the function that stops billing needs them.
  - The build account holds `roles/storage.objectAdmin` on the project. The bucket that Cloud Build creates for sources does not exist yet when IAM is set.
