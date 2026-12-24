# ADR 0016 — Personal-project images build on Cloud Build (ADR 0008 carve-out)

**Status:** ACCEPTED (2026-07-14). **Amends:** [ADR 0008](0008-ci-driven-builds.md), for the personal path only.

## Context

A personal, cost-capped GCP project runs the T4 end-to-end tests ([README](../../public_cloud/deploy/gcp/README.md)). ADR 0008 allows only CI to build images, for audited provenance, a shared layer cache and repeatable Linux runners. Here that rule has no builder: an organization's CI cannot push to a personal registry. A laptop is no way out either. The one in use had no Docker, and the image is about 15 to 20 GB.

## Decision

On the personal path, **Cloud Build is the builder** (`gcloud builds submit`, in `public_cloud/deploy/gcp/06_build_image.sh`). It uses `docker/Dockerfile` without changes, because the build needs only public base images, PyPI and the public URLs in `uv.lock`. An earlier revision replaced a private package index line with `sed` in the Cloud Build workspace. The Dockerfile no longer has that line. A local `docker build` or `docker push` stays forbidden on both paths.

## Consequences

- ADR 0008 stays the rule for the CI path. A test holds the launch tiers to the template's parameters (`test_tiers_matrix.py`).
- Images live only in the personal Artifact Registry repository, which keeps the newest one.
- The personal path accepts two wider permissions:
  - `run.googleapis.com` and `eventarc.googleapis.com` are enabled, because the function that stops billing needs them.
  - The build account holds `roles/storage.objectAdmin` on the project. The bucket that Cloud Build creates for sources does not exist yet when IAM is set.
