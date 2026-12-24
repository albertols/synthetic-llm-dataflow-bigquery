# ADR 0039 — A launch says how many rows it will generate, and a table that lands none fails

**Status:** ACCEPTED. Proposed on 2026-09-14, in the code since then, revised on 2026-12-17.
**Extends:** [ADR 0036](0036-parent-driven-fanout-generation.md) D5 and D7 · [ADR 0038](0038-measured-conflicts-adjust-the-model.md) D9.
**Keeps:** each sizing rule and each preflight check of ADRs 0035 to 0038. The projection changes no count and stops no launch.
**More:** [full text](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0039-row-projection-before-the-graph.md) at v0.14.0, with a complete example of the log block.

## Context

Fan-outs multiply. A launch of 2026-09-13 asked for 210,958 rows and planned 32,858,875:

| Table | Driven by | Distinct parent keys × mean fan-out | Rows | Share |
| :-- | :-- | :-- | --: | --: |
| B | root | `--num_rows` | 210,958 | 0.6% |
| C | B | 210,958 × 4.0145 | 846,891 | 2.6% |
| E | B | 210,958 × 2.0099 | 423,999 | 1.3% |
| A | C | 846,891 × 36.5302 | 30,937,138 | 94.2% |
| F | E | 210,958 × 2.0852 | 439,889 | 1.3% |

Table A alone is 146.7 times the request, about 18 hours of L4 time. The launcher knew each number, but no log line said so before the workers started. The counts were one field among five on a line about edges, with no total and no origin. An operator had to repeat arithmetic that the launcher had already done.

Two other measurements of that launch made part of the plan uncertain, and nothing connected them to the counts:

- **Table E covers a small part of its keys.** Its source holds 583,134 distinct values on the driving edge, and the source parent has 52,545. That is 9%.
- **The PK of table E was dropped** (ADR 0038). Its count, and the count of table F, assume that the source's repeats are reproduced. Table F follows the 210,958 distinct keys of E, not its 423,999 rows.

## Decision

**D1. The launcher prints a row projection before it builds the job.** The `row_projection` block has one line per table, in the order of generation. Each line gives the count, its share of the total, and where the count comes from: `--num_rows`, or the parent, the mean and the edge.

**D2. The projection reuses measured numbers.** It runs no query. It uses the same two factors as the launch, so it cannot disagree with the requested rows. `row_projection_table` carries both (`rows=` and `requested=`), so a difference would show. Code: [`row_projection.py`](../../packages/sdfb-core/src/sdfb_core/contracts/row_projection.py).

One number had to be added to the cached fan-out: the count of source parents. With orphans in the source, the fan-out alone cannot give it back. An older cache entry does not have it, and the projection then says nothing about orphans.

**D3. A count that cannot be derived says `not derivable`.** The total leaves that table out and says so. It never falls back to `--num_rows`, which is certainly wrong for a child.

**D4. Four warnings name a measurement that makes the projection less certain.** They stop nothing.

| Code | Fires when | Meaning for the landed table |
| :-- | :-- | :-- |
| `fk_source_orphans` | less than 0.5 of the child's source keys exist in the source parent | The child copies only that part of the key range, and the mean is an upper bound. Check the columns of the edge. |
| `projection_explodes` | a child has more than 10 times the rows of the root of its chain | This table decides the cost of the job. |
| `fanout_zero_share` | more than 0.5 of the parent keys have no child | Most parents have no child, as in the source. The count is right. |
| `adjusted_key_projection` | the launch dropped the `pk:` (ADR 0038) | The count assumes that the source's repeats are reproduced. `model_adjustment_repeat_share` proves it at the end. |

The root of a chain has `--num_rows` rows, or its own `num_rows` when the model sets one ([ADR 0045](0045-whole-model-launches.md)).

**Why these limits.** They are loose on purpose, because operators learn to ignore a warning that fires on a clean launch.

- **10 times:** two ordinary fan-outs of 2 to 4 already give 4 to 16. In the launch above, table C at 4.0 stays silent and table A at 146.7 fires.
- **0.5 of the keys matched:** below half, "the source is a little dirty" is no longer a credible reading. The launch had 0.09.
- **0.5 of the parents without a child:** table F had 0.2024, which needs no comment.

**D5. The block is for people, and the milestones are for search.** They are `row_projection_table`, `row_projection_total` and `row_projection_warning`. A launch of one table prints the block too, because the simplest launch must not be the silent one.

### Revision (2026-12-17)

Two launches of the b5 engine showed that a table can land nothing and still read `PASSED`:

| Launch | What happened | What it read |
| :-- | :-- | :-- |
| 2026-12-16 | One table's engine made no valid row, so its child had no parent key. Both landed nothing | both `PASSED`, and the job ended well |
| 2026-12-17 | One table landed each row that its keys had drawn | a shortfall warning at 0.2355 of the plan |

So the first verdict missed a failure, and the second blamed a success.

**R1. A table that lands none of its planned rows fails.** Its status is `FAILED_NO_ROWS`, in each environment. The gate could not say this: it divides blockers by rows, and 0 of 0 is not a failure. It also reads 0 when each row is lost to a rule that is not a blocker. The status ignores the gate of the environment: a loose gate accepts more bad rows, but an empty table is of no use anywhere. An explicit launch fails its job after each table has its `validation_runs` row. A whole-model batch records the verdict instead (ADR 0045).

**R2. A driven child is compared with the rows that its keys drew, not with the mean.** On a long tail the two differ. One edge had a mean of 35.6 children and a median of none. The projection was 35,649 rows, and its 1,000 keys drew 8,396. All of them landed. ADR 0036 D7 knows the drawn number before the first request, so the check now uses it.

- `num_rows_requested` keeps the projection, because that is what the operator was told before the job.
- `fk_fanout_planned` gives `drawn_share` when the draw is below 0.9 of the projection.
- A child whose keys drew no row passes with none.

**R3. A child fails with the parent that gave it no key.** Its reason starts with `parent_empty:`. With R2 alone it would pass, because no key means no planned row. A parent that passed with no row had none to land, and its child passes too.

**R4. In `overwrite` mode, a table that received no row is emptied.** No load job runs for such a table, so the rows of an earlier launch would stay. This happened to both tables of 2026-12-16: 2,010,546 and 3,142,607 old rows stayed, and an evaluation scored them as new. The job runs [`TRUNCATE TABLE`](https://cloud.google.com/bigquery/docs/reference/standard-sql/dml-syntax#truncate_table_statement), which keeps the schema and the descriptions, and logs `landing_truncated`.

- The account needs more than the permission to load. `roles/bigquery.dataEditor` on the landing dataset is enough. Which single permission a custom role needs is not confirmed.
- A refusal is logged as `landing_truncate_failed` (ERROR) and does not fail the job. The verdict of the table matters more than this step.
- An append launch removes nothing.

| Valid rows against planned rows | Verdict |
| :-- | :-- |
| none of some | `FAILED_NO_ROWS` |
| none of none | `PASSED` |
| less than 0.9 | `PASSED`, with the WARNING `row_projection_shortfall` |

## Consequences

- An operator sees the largest table before paying for it. `--num_rows` stays the control, and the block says what it buys.
- **A table that lands few rows still passes.** No evidence yet supports a limit.
- The evaluator leaves out a table without valid rows, and adds a note. It also does so for older runs that read `PASSED` with no valid row.

## Alternatives

- **Stop above a limit of rows:** the count is the measured fan-out, copied faithfully. A stop would refuse what the pipeline promises. ADR 0038 answered the same question for the model: say what happened, and do not refuse the data.
- **Put the total in `relational_single_job`:** that line describes the job, not its size. An operator needs a table to read, not one more field.
- **Query BigQuery for exact counts:** each number was already measured, so a second scan would only slow the launch.

## Acceptance

- [x] Unit tests check the counts of the launch above, line by line (`test_row_projection.py`).
- [x] A launch without orphans, dropped keys, childless parents or a large child logs no warning (same file).
- [x] The empty tables of the revision have tests (`test_no_rows_gate.py`).
- [ ] `FAILED_NO_ROWS` on Dataflow. It is open in the [roadmap](../ROADMAP.md).
