# ADR 0027 — Wave 4 verified; operational integrity (build stamp, DDL-pin drift guard, source-side k-anonymity, nudge-first scrub, head TV, binary fast-path)

**Status:** ACCEPTED (2026-08-21). **Amends:** [ADR 0026](0026-measurement-first-mask-integrity.md).
**Amended by:** [ADR 0028](0028-constraint-router-relational-plan.md) D4 (binary columns with a constraint) and [ADR 0033](0033-pool-ladder-integrity-at-scale.md) D6 (`llm_route_unused`).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0027-verified-wave4-operational-integrity.md)

## Context

Four runs of 1M rows confirmed ADR 0026. Copies of rare values in the critical column fell from 0.522 to 0.253, on both cold runs. The runs also showed three operating problems:

- The logs did not name the build, so a fix was reported as chance.
- New prompt constraints never reached a launch. A pinned schema file, older than the edit, won without a message.
- Reports held infrastructure names.

## Decision

**D1 — Every log names its build.** The image holds `SDFB_BUILD_COMMIT`. The launcher and each worker log `build_info`. Compare builds before you compare runs.

**D2 — The live schema wins at every launch, and descriptions come from the landing table only.**

| Part | Source |
| :-- | :-- |
| Columns, types, modes | Live `INFORMATION_SCHEMA` of the **source** table |
| Descriptions, with `llm_prompt_constraint` | The **landing** table (`target_metadata_overlaid`). The source table's descriptions are never used. |
| Fallback when live extraction fails | The file in `--ddl_uri` (`ddl_live_extract_failed`) |

When the landing table cannot be read, a live launch has no descriptions (`target_metadata_unavailable`), and a fallback launch uses those of the file. The log also says whether the file is out of date (`ddl_pin_drift`, `ddl_pin_fresh`).

**D3 — The source says which integers are frequent.** A value in at least 10 source rows stays exact (`fetch_frequent`). A count in the sample is not enough: a value seen twice there can still be rare in the source.

**D4 — Move first, then draw again.** An integer that equals a rare source value moves to the nearest free integer, at most 24 away. Only then does the engine draw again. This keeps the distribution. A value that still collides is kept and counted in `numeric_source_rejected`.

**D5 — `shape_head_tv` is the metric for shapes.** It compares each shape with at least 2 % of the source, and all other shapes as one group. `shape_mass_tv` is near 1 for identifiers with unique masks, even when they are right.

**D6 — Say when the LLM did nothing.** `llm_route_unused` means that the run can use CPU workers. A column where at least half of the values hold control characters skips the LLM and uses its shapes (`freetext_pool_binary_fallback`).

**D7 — Infrastructure names stay out of reports.** The probe masks buckets, registries, service accounts, keys and networks when it collects them.

## Consequences

- An edit of a description works at the next launch, with no extraction step.
- D4 leaves some collisions in very dense ranges, about 0.14 by the workers' counts. A lower number needs values outside the observed range.
- `b2_library` has no integer scrub, binary shortcut or `llm_route_unused`.

## Alternatives

- **Change to CPU workers during a run:** Dataflow fixes the worker pool at launch.
- **Keep the file first and only warn:** the edit would still fail when nobody reads the warning.
- **Stop on an old file:** a launcher without access to `INFORMATION_SCHEMA` could not run.

## Related

- Evidence: [figure](../designs/assets/wave4-verified.png) and [design, section 6](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-08-20-measurement-and-mask-integrity-wave4.md).
