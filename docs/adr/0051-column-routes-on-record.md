# ADR 0051 — A generation records how it produced each column, and the evaluation reads it

**Status:** Accepted on the local loop (D1 and D2 on 2026-12-05, D3 on 2026-12-07). D4 is built in the GUI. Not run on Dataflow yet.
**Extends:** [ADR 0044](0044-generation-record.md) (one more entry in the record). [ADR 0041](0041-evaluation-standalone-package.md) (the evaluator still imports nothing of the generator).
**Keeps:** [ADR 0028](0028-constraint-router-relational-plan.md): which column goes where does not change.
**Full text:** [this record at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0051-column-routes-on-record.md).

## Context

The generator and the evaluator each decided a column's kind, with different limits:

| A STRING column with | `b1_rag`, when no other route claims it | Evaluator |
|---|---|---|
| up to 50 distinct values | category | category |
| 51 to 1,000 | the model writes it | category |
| more than 1,000 | the model writes it | text only when the values are long |

So the evaluator scored model-written text as a closed list. Three things followed:

- **`field.category_adherence` failed a column that did its job.** It asks whether landed values are source values, and a pool refuses source values ([ADR 0023](0023-source-domain-pool-rejection.md)).
- **The metrics for text never ran on it,** such as `field.pool_memorization_lift` and the gate on `field.substantive_copy_rate`.
- **The GUI showed "categorical"** beside street names that a model wrote.

Nothing stored said which route a column took. Only a worker's log did. `source_table_stats.generation_plan` had been added for it and was always written empty.

## Decision

### D1 — The engine says, before the job, how it will generate each column

`GenerationEngine.plan_columns(ctx)` returns one route per column. It needs no model and no store. An engine that does not implement it returns nothing.

| Route | The values come from |
|---|---|
| `constant`, `numeric`, `categorical`, `temporal` | the column's profile |
| `freetext_llm_pool` | a pool that the model wrote |
| `shaped_identifier`, `shape_expansion` | the observed shapes |
| `constraint_pattern`, `constraint_byte_template` | the value space of a declared constraint |
| `foreign_key` | the parent's landed keys |

`b1_rag` plans with the same predicates that its build uses, and a test compares the plan with what a worker does. So the plan cannot drift from the build.

### D2 — The plan is in the generation record, and the evaluator's kind follows it

The plan is `derived.generation_plan` in the snapshot. The evaluator adds one rule: a column routed to `freetext_llm_pool` that its statistics call `categorical` is `text`. Every other route is read as before. A launch without a plan is evaluated as before. A plan that cannot be built logs `generation_plan_unrecorded` and never stops a launch.

### D3 — Rules within a row are evaluator metrics

The local loop counted these rules in a script of its own, so a Dataflow run had none. The count moved into the evaluator, which finds four kinds of rule in the source rows:

- an order between two columns
- columns that are NULL together
- a value that fixes another
- a calendar part of a timestamp

It then counts the landed rows that break each one (`sdfb_evaluation/stats/rules.py`).

| Metric | Reads |
|---|---|
| `pair.rule_violation_rate` | one row per rule: the share of landed rows that break it, with the source's own rate as baseline |
| `table.rule_violation_max` | the worst rule of the table |

- It warns at 0.02 and fails at 0.05. Both limits are heuristic. A kept rule may fail on at most 1 % of the source rows, and the limits are twice and five times that.
- It reads the detection sample, at most `--detection_sample_rows` rows a side (50,000), with no extra scan and no shuffle of the whole table.
- Key columns take part in no rule. A rule between a key and a value is about how keys are made, not about a row.
- A table with no rule writes neither metric, and that is not a failure.
- `rule_id` in `detail` identifies a rule. A column pair can carry two: a code can fix its label and also be NULL with it.
- Rules count in the table's fidelity score, and not in `table.pair_trend_score`, whose pairs stay the planned ones.

**Checked against the loop's own count.** On a kept run of the public insurance claims (`b1_rag`, 2026-12-05, three tables), the evaluator found the same seven rules and no other. Support and violation rates agreed to six decimals. The worst rule was an order between two amounts, broken on 0.0432 of the landed rows and 0.006 of the source.

Two differences from the loop stay. Above 50,000 rows a side the evaluator reads a sample, where the loop read up to 100,000 rows. And it puts DATE and TIMESTAMP columns on one time axis, so it finds an order between the two that the loop missed.

### D4 — The GUI shows the engine's route beside the evaluator's kind

It flags the columns where the two disagree, and a model-written column links to its pool. So the two cannot drift apart unseen again.

## Consequences

- Scores of a model-written column are not comparable across this change. The route in the record says which side an evaluation is on.
- **The pairs graded depend on the engine.** A column planned as text leaves the pair metrics. On the payments table `b2_library` writes the merchant, city and ZIP columns with the model and is graded on 1 category pair. `b1_rag` samples or expands them and is graded on 18. Compare a count of lost pairs only beside the count graded. A fair comparison of engines needs a set of pairs that the source fixes.
- The launcher profiles each reference sample once more. On a 10,000-row sample that takes well under a second. On a very wide table it is not measured.
- The plan names the route, not the content. What a pool holds is in the pool store and in `freetext_pool_built`.

## Alternatives

- **Make the two limits equal.** They answer different questions: what to ask a model for, and how to compare two sets of values. A sample's distinct count is also not the source's. Any pair of numbers leaves a band of columns that is read both ways.
- **Infer the route from the landed values.** Few source values among them would mean that a model wrote them. A generator that invents categories would then pass as text, and hide the defect that category adherence exists to show.
- **Read the pool store.** It says which pools exist, not which route a launch took. A pool can be left from an earlier configuration, and the local run history does not hold the store.
- **Only fill `source_table_stats.generation_plan`.** That table is keyed by the source, and an evaluation belongs to a launch. The launcher fills it too, for the configuration page.
- **A new column in `validation_runs`.** Every deployment would need a schema change for what the record's `derived` block already carries.

## Acceptance

Met by tests: the plan equals what a worker does, the record carries it, and the evaluator follows it. A rule that is broken fails, and a rule that is kept passes. Met on the local loop: five columns of the energy certificates moved from `categorical` to `text`.

Open:

- the same on Dataflow, for the routes and for the rules
- the time the launcher adds on a very wide table
- a first local reading of `field.pool_memorization_lift`, which needs the launch's pools in the files that the evaluator reads
