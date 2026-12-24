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

So the evaluator scored model-written text as a closed list. `field.category_adherence` then failed a column that did its job, because a pool refuses source values ([ADR 0023](0023-source-domain-pool-rejection.md)). The metrics for text never ran on it.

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

`b1_rag` plans with the same predicates that its build uses, and a test compares the plan with what a worker does.

### D2 — The plan is in the generation record, and the evaluator's kind follows it

The plan is `derived.generation_plan` in the snapshot. The evaluator adds one rule: a column routed to `freetext_llm_pool` that its statistics call `categorical` is `text`. Every other route is read as before. A launch without a plan is evaluated as before. A plan that cannot be built logs `generation_plan_unrecorded` and never stops a launch.

### D3 — Rules within a row are evaluator metrics

The evaluator finds four kinds of rule in the source rows:

- an order between two columns
- columns that are NULL together
- a value that fixes another
- a calendar part of a timestamp

It then counts the landed rows that break each one (`sdfb_evaluation/stats/rules.py`).

| Metric | Reads |
|---|---|
| `pair.rule_violation_rate` | one row per rule: the share of landed rows that break it, with the source's own rate as baseline |
| `table.rule_violation_max` | the worst rule of the table |

- It warns at 0.02 and fails at 0.05: twice and five times the largest exception rate that a kept rule may have in the source.
- It reads the detection sample, at most `--detection_sample_rows` rows a side (50,000), with no extra scan.
- Key columns take part in no rule. A table with no rule writes neither metric, and that is not a failure.
- `rule_id` in `detail` identifies a rule. A column pair can carry two.

### D4 — The GUI shows the engine's route beside the evaluator's kind

It flags the columns where the two disagree, and a model-written column links to its pool.

## Consequences

- Scores of a model-written column are not comparable across this change. The route in the record says which side an evaluation is on.
- **The pairs graded depend on the engine.** A column planned as text leaves the pair metrics. On the payments table `b2_library` is graded on 1 category pair and `b1_rag` on 18. Compare a count of lost pairs only beside the count graded.
- The launcher profiles each reference sample once more. On a 10,000-row sample that takes well under a second. On a very wide table it is not measured.

## Alternatives

- **Make the two limits equal.** They answer different questions, and a sample's distinct count is not the source's.
- **Infer the route from the landed values.** A generator that invents categories would then pass as text.
- **Read the pool store.** It says which pools exist, not which route a launch took.

## Acceptance

Met by tests: the plan equals what a worker does, the record carries it, and the evaluator follows it. A rule that is broken fails, and a rule that is kept passes. Met on the local loop: five columns of the energy certificates moved from `categorical` to `text`.

Open: the same on Dataflow, for the routes and for the rules, with the time the launcher adds on a very wide table.
