# ADR 0033 — Pool-ladder integrity at scale (transient retry, filter-sized targets, format-collapse exit, prose ceiling)

**Status:** ACCEPTED (2026-08-29).
**Amends:** [ADR 0018](0018-parallel-batched-freetext-pools.md), [ADR 0022](0022-stats-driven-generation.md) and [ADR 0027](0027-verified-wave4-operational-integrity.md) D6.
**Amended by:** [ADR 0034](0034-generation-throughput-single-barrier-shared-engines.md) (D5 also covers columns checked by mask) and [ADR 0050](0050-llm-requests-sized-and-observable.md) (request size).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0033-pool-ladder-integrity-at-scale.md)

## Context

A *ladder* is the loop that fills one free-text pool. Two relational runs, of 1M and 10M rows per table, landed with unique keys and no orphans. The worker logs still showed five problems:

| Problem | Measured |
| :-- | :-- |
| One ladder waited too long for GPU memory, and Dataflow retried the bundle | 161 s needed, 60 s more than it waited |
| A pool was sized from the sample | 94 values, where the source had 4,022 |
| A column repeated rounds that could not succeed | 385 of 386 values refused for format |
| Prose had no maximum length | 62 characters, where the source has 35 |
| `llm_route_unused` warned although stored pools were in use | 64 warnings in one job |

## Decision

**D1 — A client that is not ready yet is retried in the process.** The error is `ModelClientTransientError`. The other ladders finish, then the failed column runs once more (`freetext_pool_ladder_retried`). The wait for GPU memory is 12 tries, 220 s between the first and the last.

**D2 — The source filter's cardinality sizes the pool target** when exact statistics are absent. The order is exact count, size of the source filter ([ADR 0023](0023-source-domain-pool-rejection.md)), then distinct values of the sample.

**D3 — Two rounds in a row without one value in the right format end the ladder** (`free_text.pool_format_collapse_rounds`). It logs `freetext_pool_format_collapse`, and the shape fallback fills the pool.

**D4 — The examples of a constraint are checked before the first round.** An example in the wrong format logs `prompt_constraint_example_off_format`. It stays in the prompt, because the table owner wrote it.

**D5 — Prose is cut at the source's fixed width.** A width counts as fixed when p95 equals the maximum and the spread below it is real: `max − p05 ≥ max(4, max / 4)`. Longer values are cut before the check against the source (`freetext_pool_length_clamped`).

**D6 — Stored pools log `freetext_pools_warm` at INFO.** `llm_route_unused` again means that no column needed the LLM.

**D7 — Network tags are masked in reports** (`scripts/e2e/redaction.py`).

## Consequences

- A lost race for GPU memory costs one more ladder, not a bundle retry of about 8 minutes.
- Give examples that have the column's real length.
- Not solved here: generation still runs on GPU workers. In the 10M run vLLM worked for about 9 of 93 minutes, and 272 GPU-minutes were billed.
- The limit of 512 values per pool stays. It is a choice about GPU time.

## Related

- Evidence: [figure](../designs/assets/r6-scale-where-time-went.png) and [design](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-08-29-r6-scale-pool-ladder-integrity.md).
