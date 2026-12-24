# ADR 0023 — free-text pools reject against the full source domain, and warm pools must prove they are clean

**Status:** ACCEPTED (2026-08-07), corrected 2026-08-08.
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0023-source-domain-pool-rejection.md)

## Context

A 1M-row run landed real source values in 10 free-text columns, and its status was `PASSED`. There were two causes:

1. The engine compared new values with the 10,000-row sample only. It could not see the rest of the source.
2. A later run found stored pools and used them without a check.

## Decision

1. **A pool value must not exist in the source.** `SourceValueStore.fetch_distinct(column)` returns every distinct value of the column. Both the LLM answers and the shape fallback are compared with that set.
2. **The set has a limit**, `free_text.source_domain_cap` (1,000,000 values). Above it, or when the query fails, the engine compares with the sample only. It logs `freetext_pool_source_filter_absent` or `_error`.
3. **Stored pools are checked before use.** The launcher counts how many stored values exist in the live source:

| Result | Action |
| :-- | :-- |
| No overlap | Use the stored pools |
| Some overlap | Log `pool_taint_rebuild` (counts only), delete the rows and build again |
| The check or the delete fails | Keep the stored pools, and log it |

`b2_library` follows the same rule since 2026-08-08.

## Consequences

- With the full set, a stored pool holds no source value by construction.
- Each build adds one `SELECT DISTINCT` per free-text column.
- A column with few free values left gets a smaller pool (`freetext_pool_undersized`). Privacy comes before variety.
- `freetext.copy_fraction` stays an independent check after the run.

## Correction (2026-08-08)

Part of the first evidence was a measurement error: the probe counted empty values as copies. It now reports `copy_ratio_substantive`, which leaves out nulls, empty values, sentinels and values that many source rows share ([k-anonymity](https://doi.org/10.1142/S0218488502001648)). Real copies were also present, so the decision stands.

## Alternatives

- **A check after landing:** the copied rows would already be in the table.
- **A Bloom filter** ([Bloom 1970](https://doi.org/10.1145/362686.362692)): saves memory that we do not need below 1M values, and its false positives shrink pools.
- **Send the values from the launcher:** too large for the job graph.

## Related

- [ADR 0020](0020-freetext-pools-as-persisted-artifact.md): the store. [ADR 0026](0026-measurement-first-mask-integrity.md): the same check for numbers.
