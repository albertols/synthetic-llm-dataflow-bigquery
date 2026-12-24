# ADR 0009 — Single image for Flex Template launcher AND Dataflow workers

**Status:** ACCEPTED (2026-05-19), corrected 2026-06-30.

## Context

Dataflow starts two kinds of container. The Flex Template launcher runs `/opt/google/dataflow/python_template_launcher`. A worker runs `/opt/apache/beam/boot`.

Two contracts suggest two images. That would double the registry storage and the build time, and the two could drift apart. Both programs can live in one image, at their usual paths. The open question was how one `ENTRYPOINT` serves both.

## Decision

**One image** serves both roles. Its `ENTRYPOINT` is `docker/entrypoint.sh`, which reads the arguments that Dataflow appends:

| Arguments | Role | Program started |
| :-- | :-- | :-- |
| `--id` or a Fn API endpoint flag (`--logging_endpoint`, `--control_endpoint`, `--artifact_endpoint`, `--provision_endpoint`) | Worker | `/opt/apache/beam/boot` |
| Anything else | Launcher | `python_template_launcher` |

Both programs come from the official base images. A multi-stage build copies the launcher program in. The pins are `BEAM_SDK_IMAGE` and `LAUNCHER_IMAGE` in `docker/Dockerfile`. They moved from Python 3.11 and Beam 2.73.0 to Python 3.14 and Beam 2.76.0 ([ADR 0040](0040-dsg-donation-golden-source-sync.md), A6). The decision does not depend on them.

## Correction (2026-06-30)

The first version of this ADR said that Dataflow starts workers with `--entrypoint=/opt/apache/beam/boot`. The `ENTRYPOINT` of the image would then not matter, so it was the launcher program. **That was wrong.**

Dataflow runs the image's `ENTRYPOINT` for both roles and only [appends flags](https://cloud.google.com/dataflow/docs/guides/build-container-image). Each worker started the launcher with the Fn API flags. It stopped in a loop with `flag provided but not defined: -logging_endpoint`. The dispatch script is the fix: only a worker receives those flags.

## Consequences

- Workers and launcher share the same dependencies and source. One release has one tag, and no build waits for another.
- The image grows by one launcher program, some tens of MB beside CUDA and the Python packages.
- Keep the flag check when you edit `docker/entrypoint.sh`: a worker cannot start without it (`test_entrypoint.py`).
- The image also carries the evaluator, with equal pins ([ADR 0041](0041-evaluation-standalone-package.md)). `b5_nemo_safe_synthesizer` workers use their own image ([ADR 0054](0054-b5-nemo-safe-synthesizer.md)).

## Related

- [ADR 0008](0008-ci-driven-builds.md): where the build runs. [ADR 0015](0015-worker-image-via-artifact-registry.md): where the image is stored.
