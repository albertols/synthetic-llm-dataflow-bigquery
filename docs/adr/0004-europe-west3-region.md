# ADR 0004 — europe-west3 (Frankfurt) as the M1 Dataflow region

**Status:** ACCEPTED (2026-05-19).

## Context

Only some regions have L4 GPUs and `g2-standard-*` machines. The reference data is in the EU, so EU workers keep the reads and the traffic to Google APIs in the region. That also fits an EU data-residency policy. Frankfurt is the closest region with broad L4 capacity.

## Decision

- M1 Dataflow jobs run in **`europe-west3`**. The decision also set a default worker zone, `europe-west3-b`. No launch path sets a zone today.
- The region is a launch setting. It is never written in Python sources of the packages or in a Dockerfile.

## Where the region is set today

| Launch path | Source of the region |
| :-- | :-- |
| Composer DAG | Airflow Variable `REGION`. Dataflow chooses the zone. |
| Personal project | `REGION` in `public_cloud/deploy/gcp/env.sh` (`us-central1`, for T4 capacity) |

## Consequences

- Image pulls and BigQuery reads stay in the EU.
- M1 is tested in one production region. Parity with `us-central1` is on the [roadmap](../ROADMAP.md).
- When L4 capacity runs out, follow [`RUN_PLAYBOOK.md`](../RUN_PLAYBOOK.md) section 4.

## Related

- [ADR 0015](0015-worker-image-via-artifact-registry.md): the worker image in a same-region repository.
