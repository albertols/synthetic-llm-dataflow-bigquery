# ADR 0009 — Single image for Flex Template launcher AND Dataflow workers

**Status:** ACCEPTED (2026-05-19), corrected 2026-06-30.

## Context

Dataflow starts two kinds of container. The Flex Template launcher runs `/opt/google/dataflow/python_template_launcher`. A worker runs `/opt/apache/beam/boot`. Two images would double the build time and could drift apart.

## Decision

**One image** serves both roles. Its `ENTRYPOINT` is `docker/entrypoint.sh`, which reads the arguments that Dataflow appends:

| Arguments | Role | Program started |
| :-- | :-- | :-- |
| `--id` or a Fn API endpoint flag (`--logging_endpoint`, `--control_endpoint`, `--artifact_endpoint`, `--provision_endpoint`) | Worker | `/opt/apache/beam/boot` |
| Anything else | Launcher | `python_template_launcher` |

Both programs come from the official base images. Their pins are `BEAM_SDK_IMAGE` and `LAUNCHER_IMAGE` in `docker/Dockerfile`.

> **Dataflow does not replace the `ENTRYPOINT` for workers.** It runs yours and [appends flags](https://cloud.google.com/dataflow/docs/guides/build-container-image). With the launcher as `ENTRYPOINT`, workers stopped in a loop with `flag provided but not defined: -logging_endpoint`.

## Consequences

- Workers and launcher share the same dependencies and source.
- The image grows by one launcher program, some tens of MB.
- Keep the flag check when you edit `docker/entrypoint.sh`: a worker cannot start without it.
- The image also carries the evaluator, with equal pins ([ADR 0041](0041-evaluation-standalone-package.md)). `b5_nemo_safe_synthesizer` workers use their own image ([ADR 0054](0054-b5-nemo-safe-synthesizer.md)).

## Related

- [ADR 0008](0008-ci-driven-builds.md): where the build runs. [ADR 0015](0015-worker-image-via-artifact-registry.md): where the image is stored.
