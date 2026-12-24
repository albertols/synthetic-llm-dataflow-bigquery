# ADR 0027 — Wave 4 verified; operational integrity (build stamp, DDL-pin drift guard, source-side k-anonymity, nudge-first scrub, head TV, binary fast-path)

**Status:** ACCEPTED (2026-08-21). **Amends:** [ADR 0026](0026-measurement-first-mask-integrity.md).
**Amended by:** [ADR 0028](0028-constraint-router-relational-plan.md) D4 (binary columns with a constraint) and [ADR 0033](0033-pool-ladder-integrity-at-scale.md) D6 (`llm_route_unused`).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0027-verified-wave4-operational-integrity.md)

## Context

Four runs of 1M rows confirmed ADR 0026. Copies of rare values in the critical column fell from 0.522 to 0.253, on both cold runs. The top mask of one identifier landed at 0.485, where the source has 0.475. False `copy_fraction` failures fell from 16 to 2.

The first report of these runs read three of the results wrong, and that is why this ADR exists:

- **The logs did not name the build.** The report called the fix chance, although both runs gave the same number.
- **The metric was the wrong one.** Two repaired identifiers were reported as broken, from the shape recall that ADR 0026 had already ruled out for them.
- **A run without vLLM was called random.** All 13 free-text columns drew from their shapes, as designed. The workers still billed about 28 GPU-minutes.

The runs also showed three operating problems:

- **New prompt constraints never reached a launch.** A pinned schema file, older than the edit, won without a message.
- **The integer scrub had a cost and a gap** (D3 and D4).
- **Reports held infrastructure names.** The redaction did not cover the Dataflow environment.

## Decision

**D1 — Every log names its build.** The image holds `SDFB_BUILD_COMMIT`. The launcher and each worker log `build_info`. Compare builds before you compare runs.

**D2 — The live schema wins at every launch, and descriptions come from the landing table only.**

| Part | Source |
| :-- | :-- |
| Columns, types, modes | Live `INFORMATION_SCHEMA` of the **source** table |
| Descriptions, with `llm_prompt_constraint` | The **landing** table (`target_metadata_overlaid`). The source table's descriptions are never used. |
| Fallback when live extraction fails | The file in `--ddl_uri` (`ddl_live_extract_failed`) |

When the landing table cannot be read, a live launch has no descriptions (`target_metadata_unavailable`), and a fallback launch uses those of the file. The log also says whether the file is out of date (`ddl_pin_drift`, `ddl_pin_fresh`).

This rule changed twice on the day it was written. The first version kept the file first and only warned. The second put the live schema first. The third takes descriptions from the landing table, because another team writes those of the source table.

**D3 — The source says which integers are frequent.** A value in at least 10 source rows stays exact (`fetch_frequent`). A count in the sample is not enough: a value seen twice there can still be rare in the source. The sample was about 21 times smaller than the source. The worker logs explained a copy share of about 0.14, and this gap explains the rest of the 0.253. Without the source, the sample count is the fallback.

**D4 — Move first, then draw again.** An integer that equals a rare source value moves to the nearest free integer, at most 24 away. Only then does the engine draw again. This keeps the distribution. A value that still collides is kept and counted in `numeric_source_rejected`.

![Drawing again resolved most collisions, and raised the decile KS of a version-number column from 0.038 to 0.166](../designs/assets/wave4-scrub-anatomy.png)

*The first order, measured. In the version-number column, 190 of 197 collisions per batch were drawn again and spread over the whole range.*

**D5 — `shape_head_tv` is the metric for shapes.** It compares each shape with at least 2 % of the source, and all other shapes as one group. `shape_mass_tv` is near 1 for identifiers with unique masks, even when they are right: two sets of unique masks share nothing. One healthy column read 0.956. The raw number stays in the report, for columns with few shapes.

**D6 — Say when the LLM did nothing.** `llm_route_unused` means that the run can use CPU workers. A column where at least half of the values hold control characters skips the LLM and uses its shapes (`freetext_pool_binary_fallback`). An LLM cannot write control characters: one such column spent 8.6 minutes on answers that were almost all refused.

**D7 — Infrastructure names stay out of reports.** The probe masks buckets, registries, service accounts, keys and networks when it collects them.

## Consequences

- An edit of a description works at the next launch, with no extraction step.
- D4 leaves some collisions in very dense ranges, about 0.14 by the workers' counts. A lower number needs values outside the observed range, which would trade truth for privacy.
- `b2_library` has no integer scrub, binary shortcut or `llm_route_unused`.

## Alternatives

- **Change to CPU workers during a run:** Dataflow fixes the worker pool at launch.
- **Keep the file first and only warn:** the edit would still fail when nobody reads the warning.
- **Stop on an old file:** a launcher without access to `INFORMATION_SCHEMA` could not run.
- **Estimate source counts from the sample (D3):** the counts from 2 to 9 decide, and at 21 times fewer rows noise dominates them. One `GROUP BY` on the source is exact.
- **Remove `shape_mass_tv` (D5):** it is still the better number when every shape is common.

## Related

- Evidence: [figure](../designs/assets/wave4-verified.png) and [design, section 6](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-08-20-measurement-and-mask-integrity-wave4.md).
