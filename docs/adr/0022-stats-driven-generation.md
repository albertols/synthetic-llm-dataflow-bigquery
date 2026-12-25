# ADR 0022 — source_table_stats as a bounded generation input (tiered stats, inverse-CDF sampling, measured prompt hints)

**Status:** ACCEPTED (2026-08-05).
**Amended by:** [ADR 0033](0033-pool-ladder-integrity-at-scale.md) (pool size without exact statistics).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0022-stats-driven-generation.md)

## Context

`source_table_stats` began as a view for people: one profile of the reference sample, stored to follow drift. Three findings made it an input of generation:

- **Pools too small.** A review of five runs (2026-08-05) found that free-text columns landed exactly as many distinct values as their pool held. The 10,000-row sample showed at most 95 distinct values in a column where the source had 4,000 to 146,000. A sample cannot see the true number.
- **Flat distributions.** `b2_library` drew numbers and dates evenly between the minimum and the maximum. Skewed columns, such as amounts, came out flat.
- **No measure of skew.** The plan for foreign keys was to weight draws when a column is skewed ([ADR 0021](0021-relational-contract-in-descriptions.md)). Nothing measured skew.

## Decision

**1. Two tiers of statistics, both computed by the launcher:**

| `--source_stats` | Source | What it gives |
| :-- | :-- | :-- |
| `off` | None | No stored statistics |
| `sample` (default) | The reference sample | [Entropy](https://ieeexplore.ieee.org/document/6773024) and top share (the measures of skew), deciles, calendar mixes, which columns are null together |
| `exact` | One aggregate `SELECT` over the live table | The same, plus approximate distinct counts of the full table |

![The stored statistics are for people; generation takes the exact distinct counts from the launcher and profiles the sample itself](../assets/diagrams/source-stats-tiers.svg)

- **`exact` costs one table scan,** whatever the number of columns. It uses BigQuery's [approximate aggregates](https://cloud.google.com/bigquery/docs/reference/standard-sql/approximate_aggregate_functions), and distinct counts come from [HyperLogLog++](https://research.google.com/pubs/archive/40671.pdf).
- A failed `exact` query logs `source_stats_exact_failed` and falls back to `sample`.
- The null pattern is the only joint statistic. No other was cheap enough.

**2. Workers never read the statistics table.** They use their own profile of the sample, plus values the launcher sends:

- Numbers and dates in `b2_library` come from **inverse transform sampling** ([Devroye 1986](http://luc.devroye.org/rnbookindex.html)) over 11 quantile points. Skewed columns stay skewed, and each draw is new and in range.
- The exact distinct count sets the pool size, up to `free_text.free_text_pool_max` (512). The cap stays, because GPU cost grows with the pool.
- The measured length range becomes a constant suffix of the pool prompt. The prompt prefix stays the same ([ADR 0018](0018-parallel-batched-freetext-pools.md)).

**3. The skip key holds the tier and the profiler version.** A new profiler, or a first `exact` run, computes again. The reference digest covers rows, not code. Without the version, a better profiler would never run on a known sample. Without the tier, a `sample` row would block the `exact` query.

**4. Values are stored only for columns with at most 50 distinct values** (`sampling.top_values_max_distinct`). Other columns store shapes, lengths and entropy. A rare value can identify a person. Language models are known to repeat such values from their training data ([Carlini et al. 2021](https://arxiv.org/abs/2012.07805)), and one of our T4 runs leaked prompt examples into its output.

## How to read the table

- **`distinct` depends on the tier.** Always group by `stats_tier`. Fractions and deciles from a sample are reliable, and its distinct counts are not ([ADR 0005](0005-live-select-reference-data.md)).
- Sentinel dates are removed before the deciles are computed.
- The null pattern covers at most 64 columns and keeps the top 8 patterns.
- Calendar mixes and null patterns are measured here, not used by the samplers.
- Each sample, tier and profiler version adds a set of rows. Nothing is deleted.

## Alternatives

- **Dataplex profiling:** forbidden by [ADR 0001](0001-no-managed-gcp-services.md). One `SELECT` keeps the cost visible and the profile in SQL.
- **One LLM call per row** ([GReaT](https://arxiv.org/abs/2210.06280)): against [ADR 0013](0013-distribution-estimator-spine.md).
- **Learned joint structure** (copulas, [CTGAN](https://arxiv.org/abs/1907.00503)): left to a fitted library. A correlation model written by hand for the NumPy sampler was M2 work. [ADR 0048](0048-row-coherent-sampling.md) later added coupled columns.
- **Workers read the table:** one BigQuery read per worker, for values the launcher already has.

## What it opens, and what was left out

**A fidelity check without a new library.** Profile the landed table the same way and compare. Entropy difference and decile overlap work like SDMetrics' [KSComplement](https://docs.sdv.dev/sdmetrics/metrics/quality-metrics/kscomplement), [TVComplement](https://docs.sdv.dev/sdmetrics/metrics/quality-metrics/tvcomplement) and [CategoryCoverage](https://docs.sdv.dev/sdmetrics/data-metrics/quality/categorycoverage). A column that collapsed to a few values shows as an entropy gap, even when its distinct count looks right.

**Left for later on purpose:**

- samplers that keep the mix of weekdays and hours, which is already measured
- statistics of correlation and dependence between columns
- in the `exact` tier: deciles of dates, and JSON, GEOGRAPHY and BYTES columns, which keep their `sample` entry

## Related

- Figures and the map from statistic to engine: [source statistics design](../designs/2026-08-05-source-table-stats.md).
