# Source statistics: what is measured and what uses it

**Status:** Evidence for [ADR 0022](../adr/0022-stats-driven-generation.md), which holds the decision and the values of `--source_stats` (2026-08-05).
**Default:** `sample`. **Figures:** concept figures with invented data, drawn by `scripts/doc/make_source_stats_figures.py`.

![The sample gives the stored profile and the worker's own profile; only the exact tier adds distinct counts to generation](../assets/diagrams/source-stats-tiers.svg)

Generation never reads `source_table_stats`. The engine profiles the same sample on the worker. The launcher adds one input: the exact distinct count of each column. The table is for people, the GUI and drift checks.

Two measurements led to this design (10M rows, 2026-08-04):

- Each text column had as many distinct values as its pool: 95 to 512, where the source had 4,000 to 146,000.
- 11 of 13 text columns had the wrong share of empty values, and the synthetic prose was too short.

## 1. Entropy and `top1_share`

**A distinct count cannot tell an even column from a collapsed one.**

![Two columns with four categories each: one even, one with 85 % of its rows on one value](assets/stats-entropy-skew.png)

[Shannon entropy](https://doi.org/10.1002/j.1538-7305.1948.tb01338.x) is `H = −Σ p·log₂ p`. `entropy_norm = H / log₂(distinct)` lies between 0 and 1, so you can compare columns of different size. A synthetic column with far less entropy than its source has collapsed, even with the right distinct count.

The profiler reads both from the counter that gives `distinct`, so the extra cost is one pass over the distinct values.
Code: `source_stats.py::_add_value_mix`.

## 2. Deciles and inverse transform sampling

**A uniform draw between minimum and maximum flattens a skewed column. A draw through its quantiles keeps the shape.**

![A skewed source, its inverse CDF through 11 points, and the two ways to draw from it](assets/stats-inverse-cdf.png)

If `U` is uniform on (0, 1), then `F⁻¹(U)` has the distribution `F` ([Devroye 1986](http://luc.devroye.org/rnbookindex.html), chapter II). `b2_library` stores 11 quantiles, p0 to p100, and interpolates between them in a straight line. `b1_rag` interpolates over all the sorted sample values.

The limit of 11 points is the tail: the mass from p90 to p100 is spread evenly over that range.
Code: `b2_library/fidelity.py::_decile_points`, `backends.py::sample_column`.

## 3. Deciles of dates

**Deciles sit close together where events are dense, so a burst stays a burst.**

![The deciles of a year of timestamps crowd into a burst in June](assets/stats-epoch-deciles.png)

This is the method of §2 on seconds since the epoch. The `b2_library` profile first takes out the sentinel years 1 and 9999, and puts them back at their observed share. Then it moves every quantile older than the age limit (10 years by default) up to that limit.

**Limit:** one CDF over time says nothing about weekdays or hours. `dow_mix`, `hour_mix` and `month_mix` are measured, and no sampler uses them.
Code: `b2_library/temporal.py::sample_temporal`, `fidelity.py::_temporal_profile`.

## 4. Null patterns

**Independent NULL draws create patterns that the source does not have.**

![Observed NULL patterns of three columns against the patterns of independent draws](assets/stats-null-patterns.png)

In the figure, columns B and C are NULL on the same rows, 50 % of the time. Independent draws keep each rate, but they also give rows where only one of them is NULL.

The entry `__table__` stores the 8 most frequent patterns of a table with at most 64 columns. No engine reads it. `b1_rag` reaches the same goal from the sample: columns that are NULL together share one draw ([ADR 0048](../adr/0048-row-coherent-sampling.md)). `b2_library` still draws each column alone.
Code: `source_stats.py::_null_pattern_entry`.

## Why two tiers

**A sample bounds shares and quantiles. It does not bound distinct counts.**

- **Shares and quantiles.** With 10,000 rows, each is within about ±1.4 points at 95 % confidence, whatever the table size ([sampling design, §3.1](2026-07-24-reference-sample-scaling.md#31-distributions-dkw-bound)).
- **Distinct counts.** A sample of 10,000 rows can show at most 10,000 of 146,000 values. One sparse column showed 95. No formula corrects that.

So `exact` adds one aggregate query over the full table. `APPROX_COUNT_DISTINCT` uses [HyperLogLog++](https://research.google.com/pubs/archive/40671.pdf), with a typical error of about 0.5 % in constant memory ([BigQuery](https://cloud.google.com/bigquery/docs/reference/standard-sql/approximate_aggregate_functions)).

The query skips `STRUCT`, repeated, `JSON`, `GEOGRAPHY` and `BYTES` columns. They keep their sample entry, so read `stats_tier` per row. It reads the top values of a column only when the **sample** shows at most 50 distinct values.

## Which statistic feeds which column

| Column | Used by generation | From | Stored only |
| :-- | :-- | :-- | :-- |
| Constant, category, boolean | frequencies | sample | entropy, `top1_share`, `top_values` |
| Number | quantiles | sample | exact deciles, mean, deviation |
| Date, timestamp | quantiles, sentinels | sample | calendar mixes, share in the future |
| Text pool | length range p05 to p95 | sample | exact share of empty values |
| Text pool in `b1_rag` | distinct count, for the pool size | `exact`; else the source values, else the sample ([ADR 0033](../adr/0033-pool-ladder-integrity-at-scale.md)) | |
| Identifier | shapes | sample | shape mix |
| Any column | NULL and empty shares | sample | null patterns |

**Exact counts size a pool, but they do not raise its cap.** A pool stops at 512 values, because its cost grows with its size.

## Length hints and the prefix cache

A statistic that goes into a prompt is a constant per column, and it goes last:

```text
[shared instructions, the same bytes in every call]      cached once
[examples of the column, stable per column]              cached per column
[column constraint] [Most values are 12-48 characters]   appended last
```

[vLLM reuses the work for a shared prefix](https://docs.vllm.ai/en/stable/design/prefix_caching/). A change at the end keeps the cache, and a change at the start loses it ([ADR 0018](../adr/0018-parallel-batched-freetext-pools.md)).

## Check what ran

| Milestone | Meaning |
| :-- | :-- |
| `source_stats_written` | rows stored in `--source_stats_table`, with `sample_rows`, `stats_tier` and `profiler_version` |
| `source_stats_skipped` | the same sample, tier and profiler version are already stored |
| `source_stats_exact` | the full-table query ran, with its number of columns |
| `source_stats_exact_failed` | the query failed; the run continues with the sample tier |

## Alternatives

| Method | Why not |
| :-- | :-- |
| [GReaT](https://arxiv.org/abs/2210.06280): a fine-tuned LLM writes each row | One model call per row. The 10M-row run took 26 minutes at 6,300 rows per second because it samples on the CPU. `b5_nemo_safe_synthesizer` offers that method as an option ([ADR 0054](../adr/0054-b5-nemo-safe-synthesizer.md)) |
| [CTGAN](https://arxiv.org/abs/1907.00503): a trained generator for the joint distribution | Needs training per table. The `sdgx` backend of `b2_library` fits it as an option (`sdgx_ctgan`). Both engines use a copula by default (ADR 0048, ADR 0049) |

How `b1_rag` picks the examples of a prompt: [retrieval geometry](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-07-25-rag-retrieval-geometry-roadmap.md).

Code: [`stats/source_stats.py`](../../packages/sdfb-core/src/sdfb_core/stats/source_stats.py), [`io/exact_stats.py`](../../packages/sdfb-beam/src/sdfb_beam/io/exact_stats.py).
**Full text:** [this page at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-08-05-source-table-stats.md).
