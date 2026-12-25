# ADR 0023 — free-text pools reject against the full source domain, and warm pools must prove they are clean

**Status:** ACCEPTED (2026-08-07), corrected 2026-08-08.
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0023-source-domain-pool-rejection.md)

## Context

A run of 1M rows (2026-08-05) landed real source values in 10 free-text columns. Between 33% and 99% of their values were copies, from source domains of 2,500 to 146,000 distinct values. The status was `PASSED`: `freetext.copy_fraction` is a BLOCKER, but its scope is `post_run`, so nothing in the job could act on it.

There were two causes:

1. **The engine compared new values with the sample only.** The sample holds at most 10,000 rows. In a dense column, a value in the right format easily equals a source value that the sample does not show. The LLM answers and the shape fallback had the same gap.
2. **A stored pool was trusted because it existed.** A run of 10M rows (2026-08-07) found the pools of the first run, skipped the build and repeated the copies at ten times the scale.

## Decision

1. **A pool value must not exist in the source.** `SourceValueStore.fetch_distinct(column)` returns every distinct value of the column. Both the LLM answers and the shape fallback are compared with that set.
2. **The set has a limit**, `free_text.source_domain_cap` (1,000,000 values). The largest domain seen was 146,000. Above the limit, or when the query fails, the engine compares with the sample only. It logs `freetext_pool_source_filter_absent` or `_error`.
3. **Stored pools are checked before use.** The launcher counts how many stored values exist in the live source:

| Result | Action |
| :-- | :-- |
| No overlap | Use the stored pools |
| Some overlap | Log `pool_taint_rebuild` (counts only), delete the rows and build again |
| The check or the delete fails | Keep the stored pools, and log it |

The last row is deliberate. A pool is an optimisation, so a failed check must not stop a launch. A rebuild without a clean delete would leave old and new rows side by side in the store.

![A pool value passes the decoder, a cut to the column width, a format check and a check that it is new](../assets/diagrams/pool-checks.svg)

*This ADR adds the source to the fourth check. The width cut comes from [ADR 0033](0033-pool-ladder-integrity-at-scale.md) D5.*

### `b2_library` (2026-08-08)

It had the same gap and follows the same rule since 2026-08-08. It builds its pools lazily in the Generate workers, so there the workers read the source, with one cached fetch per process.

One exception stays: `b2_library` mixes observed values into columns with at most 100 distinct values. That is the reuse of categories, and the corrected copy metric leaves it out.

## Consequences

- With the full set, a stored pool holds no source value by construction.
- Each build adds one `SELECT DISTINCT` per free-text column. The first table had 13 such columns and 1.9M rows, which costs seconds, once per digest.
- A column with few free values left gets a smaller pool (`freetext_pool_undersized`). Privacy comes before variety. A `freetext.distinct_floor` finding there describes the source, not a defect.
- Tainted pools from before this ADR repair themselves at the next launch. Clean pools are still reused.
- `freetext.copy_fraction` stays an independent check after the run.

## Correction (2026-08-08)

Part of the first evidence was a measurement error: the probe counted empty values as copies. The engine repeats empty values on purpose, and some of the 10 columns are 73% to 99% empty.

The probe now reports `copy_ratio_substantive`. It leaves out nulls, empty values and sentinels. It also leaves out values that many source rows share ([k-anonymity](https://doi.org/10.1142/S0218488502001648)). Real copies were also present, for example in the columns with 146,000 distinct values, so the decision stands. Frequent literals do not need the pool: they are drawn separately, at their own share.

## Alternatives

- **A check in the job, after landing:** 1M to 10M copied rows would already be in the table. The job would also need one more BigQuery join. The check at pool time is earlier and cheaper.
- **A Bloom filter** ([Bloom 1970](https://doi.org/10.1145/362686.362692)): saves memory that we do not need. One million values take tens of MB on an `n1-highmem-8`. Its false positives would shrink the pools of dense columns without a message. Look at it again only for a column above the limit.
- **Send the values from the launcher:** each worker would load up to 146,000 values per column with the job graph. A store that the worker attaches is the pattern of the other stores.

## Related

- [ADR 0020](0020-freetext-pools-as-persisted-artifact.md): the store. [ADR 0026](0026-measurement-first-mask-integrity.md): the same check for numbers.
