# ADR 0033 — Pool-ladder integrity at scale (transient retry, filter-sized targets, format-collapse exit, prose ceiling)

**Status:** ACCEPTED (2026-08-29). Its acceptance list is at the end.
**Amends:** [ADR 0018](0018-parallel-batched-freetext-pools.md), [ADR 0022](0022-stats-driven-generation.md) and [ADR 0027](0027-verified-wave4-operational-integrity.md) D6.
**Amended by:** [ADR 0034](0034-generation-throughput-single-barrier-shared-engines.md) (D5 also covers columns checked by mask) and [ADR 0050](0050-llm-requests-sized-and-observable.md) (request size).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0033-pool-ladder-integrity-at-scale.md)

## Context

A *ladder* is the loop that fills one free-text pool. Two relational runs, of 1M (2026-08-25) and 10M rows per table (2026-08-26), landed with unique keys. A separate join over the full tables found no orphan in 10,000,000 child rows. Both reports said that nothing was wrong. The worker logs still showed five problems, which the reports did not read:

| Problem | Measured |
| :-- | :-- |
| One ladder gave up waiting for GPU memory, and Dataflow retried the whole bundle | 161 s needed, 60 s more than it waited |
| A pool was sized from the sample, in a column that is 95% empty | 94 values, where the source had 4,022 |
| A column repeated rounds that could not succeed | 3 rounds of about 150 s; 385 (1M) and 386 (10M) of 393 values refused for format |
| Prose had no maximum length | 62 characters, where the source has 35 |
| `llm_route_unused` warned although stored pools were in use | 64 warnings in one job |

## Decision

**D1 — A client that is not ready yet is retried in the process.** The error is `ModelClientTransientError`. The other ladders finish, then the failed column runs once more (`freetext_pool_ladder_retried`). A second failure stops the bundle. The error never leads to the fallback values: a client that did not answer is not an LLM without results. The wait for GPU memory is 12 tries, 220 s between the first and the last. It was 6 tries.

**D2 — The source filter's cardinality sizes the pool target** when exact statistics are absent. The order is exact count, size of the source filter ([ADR 0023](0023-source-domain-pool-rejection.md)), then distinct values of the sample. The filter was read anyway, just after the target was set. A report had blamed the small pool on an LLM that repeats itself, but the target was the cause.

**D3 — Two rounds in a row without one value in the right format end the ladder** (`free_text.pool_format_collapse_rounds`). It logs `freetext_pool_format_collapse`, and the shape fallback fills the pool. A higher temperature cannot repair a wrong length, so one retry is enough.

**D4 — The examples of a constraint are checked before the first round.** An example in the wrong format logs `prompt_constraint_example_off_format`. It stays in the prompt, because the table owner wrote it. This was the cause behind D3: the column has 31 characters, its example had 28, and the LLM copied that length. Prose has no format to check.

**D5 — Prose is cut at the source's fixed width.** A width counts as fixed when p95 equals the maximum and the spread below it is real: `max − p05 ≥ max(4, max / 4)`. Longer values are cut before the check against the source (`freetext_pool_length_clamped`). The source cuts its own values the same way. A single long value, or a narrow range of lengths, is not a fixed width.

**D6 — Stored pools log `freetext_pools_warm` at INFO.** Stored pools are the normal state (ADR 0020), not idle hardware. `llm_route_unused` again means that no column needed the LLM.

**D7 — Network tags are masked in reports** (`scripts/e2e/redaction.py`). One shared report had shown them inside the `experiments` option.

### The race behind D1

![One ladder raised at 191 s, three others finished by 706 s, and then the bundle failed. The pools were stored at 1,188 s](../designs/assets/r6-scale-pool-race.png)

*The 1M run, on a T4. Four ladders run in parallel (ADR 0018).*

One ladder gave up 60 s before another part of the worker freed the GPU memory. The engine then waited for the other three, 564 to 685 s of work each, and raised the first error. Dataflow embedded the rows again and repeated the missing ladder, which takes 70 s. The 10M run passed with about 300 MiB to spare, so on a T4 this is chance.

## Consequences

- A lost race for GPU memory costs one more ladder, not a bundle retry of about 8 minutes. It cannot discard finished ladders.
- Give examples that have the column's real length. A wrong one costs two rounds, not three.
- Not solved here: generation still runs on GPU workers, although it is CPU work. In the 10M run vLLM worked for about 9 of 93 minutes, and 272 GPU-minutes were billed.
- The limit of 512 values per pool stays. It is a choice about GPU time.
- One foreign-key column of the 10M run is over the warning limit of its column shares. ADR 0031 accepts that price.

## Acceptance

Unit tests and DirectRunner proved the decisions first. The ADR then asked five things of the next cold launch:

- `freetext_pool_ladder_retried` is absent, or `freetext_pool_built` follows for the same column.
- The column with 4,022 source values has a pool target of 512.
- The column with the wrong example stops after two rounds.
- The fixed-width column lands no value longer than its source.
- Each Generate setup logs `freetext_pools_warm`, and none logs `llm_route_unused`.

That launch, at 10M rows per table, missed one of them. The fixed-width column was checked by mask that time, so D5 did not apply, and its values reached 48 characters against 35. ADR 0034 therefore extended D5.

## Related

- Evidence: [figure](../designs/assets/r6-scale-where-time-went.png) and [design](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-08-29-r6-scale-pool-ladder-integrity.md).
