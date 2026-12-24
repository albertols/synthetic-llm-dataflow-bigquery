# ADR 0039 — A launch says how many rows it will generate, and a table that lands none fails

**Status:** ACCEPTED. Proposed on 2026-09-14, in the code since then, revised on 2026-12-17.
**Extends:** [ADR 0036](0036-parent-driven-fanout-generation.md) D5 and D7 · [ADR 0038](0038-measured-conflicts-adjust-the-model.md) D9.
**More:** [full text](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0039-row-projection-before-the-graph.md) at v0.14.0, with a complete example of the log block.

## Context

Fan-outs multiply. A launch of 2026-09-13 asked for 210,958 rows and planned 32,858,875. One table held 94.2% of them, 146.7 times the request, because a fan-out of 4.0 fed one of 36.5. The launcher knew each number, but no log line said so before the workers started.

## Decision

**D1. The launcher prints a row projection before it builds the job.** The `row_projection` block has one line per table, in the order of generation. Each line gives the count, its share of the total, and where the count comes from.

**D2. The projection reuses measured numbers.** It runs no query. It uses the same two factors as the launch, so it cannot disagree with the requested rows. Code: [`row_projection.py`](../../packages/sdfb-core/src/sdfb_core/contracts/row_projection.py).

**D3. A count that cannot be derived says `not derivable`.** The total leaves that table out and says so.

**D4. Four warnings name a measurement that makes the projection less certain.** They stop nothing.

| Code | Fires when | Meaning for the landed table |
| :-- | :-- | :-- |
| `fk_source_orphans` | less than 0.5 of the child's source keys exist in the source parent | The child copies only that part of the key range. Check the columns of the edge. |
| `projection_explodes` | a child has more than 10 times `--num_rows` | This table decides the cost of the job. |
| `fanout_zero_share` | more than 0.5 of the parent keys have no child | Most parents have no child, as in the source. |
| `adjusted_key_projection` | the launch dropped the `pk:` (ADR 0038) | The count assumes that the source's repeats are reproduced. |

**D5. The block is for people, and the milestones are for search.** They are `row_projection_table`, `row_projection_total` and `row_projection_warning`. A launch of one table prints the block too.

### Revision (2026-12-17)

Two launches showed that a table can land nothing and still read `PASSED`. The gate divides blockers by rows, and 0 of 0 is not a failure.

**R1. A table that lands none of its planned rows fails.** Its status is `FAILED_NO_ROWS`, in each environment. An explicit launch fails its job after each table has its `validation_runs` row. A whole-model batch records the verdict instead ([ADR 0045](0045-whole-model-launches.md)).

**R2. A driven child is compared with the rows that its keys drew, not with the mean.** On a long tail the two differ. One table had a projection of 35,649 rows, and its 1,000 keys drew 8,396. All of them landed. `num_rows_requested` keeps the projection. A child whose keys drew no row passes with none.

**R3. A child fails with the parent that gave it no key.** Its reason starts with `parent_empty:`.

**R4. In `overwrite` mode, a table that received no row is emptied.** No load job runs for such a table, so the rows of an earlier launch would stay. The job runs [`TRUNCATE TABLE`](https://cloud.google.com/bigquery/docs/reference/standard-sql/dml-syntax#truncate_table_statement) and logs `landing_truncated`.

- The account needs more than the permission to load. `roles/bigquery.dataEditor` on the landing dataset is enough.
- A refusal is logged as `landing_truncate_failed` (ERROR) and does not fail the job.

| Valid rows against planned rows | Verdict |
| :-- | :-- |
| none of some | `FAILED_NO_ROWS` |
| none of none | `PASSED` |
| less than 0.9 | `PASSED`, with the WARNING `row_projection_shortfall` |

## Consequences

- An operator sees the largest table before paying for it.
- **A table that lands few rows still passes.** No evidence yet supports a limit.
- The evaluator leaves out a table without valid rows, and adds a note.

## Alternatives

- **Stop above a limit of rows:** the count is the measured fan-out, copied faithfully.
- **Put the total in `relational_single_job`:** that line describes the job, not its size.
- **Query BigQuery for exact counts:** each number was already measured.
