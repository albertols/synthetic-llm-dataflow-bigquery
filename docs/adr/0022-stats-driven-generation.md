# ADR 0022 — source_table_stats as a bounded generation input (tiered stats, inverse-CDF sampling, measured prompt hints)

**Status:** ACCEPTED (2026-08-05).
**Amended by:** [ADR 0033](0033-pool-ladder-integrity-at-scale.md) (pool size without exact statistics).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0022-stats-driven-generation.md)

## Context

Two defects came from statistics that the engines did not have:

- **Pools too small.** The 10,000-row sample showed 95 distinct values where the source had 4,000 to 146,000. Pool size followed the sample.
- **Flat distributions.** `b2_library` drew numbers and dates evenly between the minimum and the maximum, so skewed columns came out flat.

## Decision

**1. Two tiers of statistics, both computed by the launcher:**

| `--source_stats` | Source | What it gives |
| :-- | :-- | :-- |
| `off` | None | No stored statistics |
| `sample` (default) | The reference sample | Entropy, top share, deciles, calendar mixes, which columns are null together |
| `exact` | One aggregate `SELECT` over the live table | The same, plus approximate distinct counts of the full table |

A failed `exact` query logs `source_stats_exact_failed` and falls back to `sample`.

**2. Workers never read the statistics table.** They use their own profile of the sample, plus values the launcher sends:

- Numbers and dates in `b2_library` come from **inverse transform sampling** ([Devroye 1986](http://luc.devroye.org/rnbookindex.html)) over 11 quantile points.
- The exact distinct count sets the pool size, up to `free_text.free_text_pool_max` (512).
- The measured length range becomes a constant suffix of the pool prompt. The prompt prefix stays the same ([ADR 0018](0018-parallel-batched-freetext-pools.md)).

**3. The skip key holds the tier and the profiler version.** A new profiler, or a first `exact` run, computes again.

**4. Values are stored only for columns with at most 50 distinct values** (`sampling.top_values_max_distinct`). Other columns store shapes, lengths and entropy. A rare value can identify a person ([Carlini et al. 2021](https://arxiv.org/abs/2012.07805)).

## How to read the table

- **`distinct` depends on the tier.** Always group by `stats_tier`. Fractions and deciles from a sample are reliable, and its distinct counts are not ([ADR 0005](0005-live-select-reference-data.md)).
- Sentinel dates are removed before the deciles are computed.
- The null pattern covers at most 64 columns and keeps the top 8 patterns.
- Calendar mixes and null patterns are measured here, not used by the samplers.
- Each sample, tier and profiler version adds a set of rows. Nothing is deleted.

## Alternatives

- **Dataplex profiling:** forbidden by [ADR 0001](0001-no-managed-gcp-services.md).
- **One LLM call per row** ([GReaT](https://arxiv.org/abs/2210.06280)): against [ADR 0013](0013-distribution-estimator-spine.md).
- **Learned joint structure** ([CTGAN](https://arxiv.org/abs/1907.00503)): left to a fitted library. [ADR 0048](0048-row-coherent-sampling.md) later added coupled columns.
- **Workers read the table:** one BigQuery read per worker, for values the launcher already has.

## Related

- Figures and the map from statistic to engine: [source statistics design](../designs/2026-08-05-source-table-stats.md).
