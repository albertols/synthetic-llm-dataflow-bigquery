# ADR 0051 — A generation records how it produced each column, and the evaluation reads it

**Status:** ACCEPTED on the local loop (2026-12-05) for D1 and D2. Unit tests cover the engine's plan against what a worker then does, the record, and the evaluator's reading of it. **Not yet run on Dataflow.** D3 (rules within a row as evaluator metrics) and D4 (the GUI) are decided here and follow in the same change.
**Extends:** [ADR 0044](0044-generation-record.md) (one more entry in the record's `derived` block; no column is added) · [ADR 0041](0041-evaluation-standalone-package.md) (the evaluator still imports nothing of the generator: it reads a label from the record).
**Keeps:** [ADR 0024](0024-structured-prompt-constraint-templates.md) / [ADR 0028](0028-constraint-router-relational-plan.md) (which column goes where is decided as before; this ADR only writes the decision down) · [ADR 0043](0043-generator-config.md) (no configuration key).

## Context

`b1_rag` sends a STRING column to the model when its reference sample holds more than 50 distinct values and nothing else claims it (`engines/b1_rag/profile.py`). The evaluator decides a column's kind on its own, from the source's statistics: a STRING column whose source holds 1,000 distinct values or fewer is `categorical` (`sdfb_evaluation/context/plan.py::string_kind`). Neither knew of the other.

```mermaid
flowchart LR
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563
  C["⚪ STRING column<br/>51 to 1,000 values"]:::data --> E["🧠 engine<br/>asks the model"]:::gpu
  C --> V["⚙️ evaluator<br/>reads a closed list"]:::cpu
  E --> L["⚪ landed values<br/>none from the list"]:::data
  L --> V
```

So every column between the two thresholds, and every short one above them, was written by a model and scored as a closed list:

- `field.category_adherence` asks whether landed values are source values. For such a column they are not, by design ([ADR 0023](0023-source-domain-pool-rejection.md) rejects source values from a pool), so the metric warns or fails on a column that did what it was meant to.
- The metrics that are for model-written text never run on it: `field.pool_memorization_lift`, `column.distinct_ceiling_hit`, the shape and length readings, and the gate on `field.substantive_copy_rate`.
- The GUI prints the evaluator's kind, so a reader sees "categorical" beside a column of street names a model wrote.

Nothing stored says which columns the engine routed where. The `generation_plan` milestone does, in the worker's log. `source_table_stats.generation_plan` was added for it and has been written empty since.

## Decision

### D1 — the engine says, before the job, how it will generate each column

`GenerationEngine.plan_columns(ctx)` returns column → route from the context alone: the reference sample, the descriptions and the launch's switches, with no model, no store and no fit. The default is the empty mapping (an engine that does not say). The launcher asks a throwaway instance per table (`run_pipeline.py::launch_plans`), with the same `GenerationContext` the job's workers are set up with (`pipeline.py::generation_context`).

The routes are the `generation_plan` milestone's labels, with a free-text column split by where its values come from:

| Route | The values come from |
|---|---|
| `constant`, `numeric`, `categorical`, `temporal` | the column's profile |
| `freetext_llm_pool` | a pool the model wrote |
| `shaped_identifier` | a per-position template of the observed shape |
| `shape_expansion` | the observed shape mix, expanded ([design](../designs/2026-08-05-freetext-expansion-modes.md)) |
| `constraint_pattern`, `constraint_byte_template` | the value space a declared clause defines ([ADR 0028](0028-constraint-router-relational-plan.md)) |
| `foreign_key` | the parent's landed keys |

`b1_rag` answers with the predicates its build uses (`_route_one`, `_draws_from_expansion`), so the plan cannot drift from what a worker does; a test sets an engine up for real and compares every column the build asked the model for, expanded or sampled from a clause against the plan. `b2_library` answers with its own profile labels.

### D2 — the plan is in the generation record, and the evaluator's kind follows it

The plans of a job's tables go into the record's snapshot as `derived.generation_plan` (landing table → column → route). No column is added to `validation_runs`, and `config_digest` hashes `values` only, so it does not move. A plan that cannot be built is logged (`generation_plan_unrecorded`, WARNING) and left out: it never costs a launch.

The evaluator already holds the record before it plans, on BigQuery and in an offline fixture alike. One rule is added to its routing of a STRING column (`context/plan.py::_planned`):

> a column the record routes to `freetext_llm_pool`, which the statistics read as `categorical`, is `text`.

It then receives the text metrics and leaves category adherence. Every other route is read as before, and so is a key. A launch that recorded no plan is routed from the statistics alone: its evaluation, and its `encoding_plan_digest`, are what they were. An evaluation of a launch that did record one has another digest where a column changed kind, as any change of kind gives.

### D3 — rules within a row are evaluator metrics

The local loop measures rules the source obeys within a row (an order between two columns, columns empty on the same rows, a value that fixes another, a calendar part of a timestamp) in `scripts/local/row_checks.py`, so a Dataflow run has none. The discovery and the count move into the evaluator (`sdfb_evaluation/stats/rules.py`, NumPy only) as two catalogue metrics, `pair.rule_violation_rate` (per rule, with the source's own rate as its baseline) and `table.rule_violation_max`. The loop's scoreboard reads them.

### D4 — the GUI shows the engine's route beside the evaluator's kind

Both are shown for a column, with a flag where they disagree, so the two cannot drift apart unseen again. A model-written column links to its pool. Every view reads tables a Dataflow run writes.

## Alternatives considered

- **Raise or lower one of the two thresholds until they agree.** They answer different questions (what to ask a model for; how to compare two value sets), and a column's cardinality in a 10,000-row sample is not its cardinality in the source. Any pair of numbers leaves a band of columns read both ways.
- **Have the evaluator infer the route from the landed values** (few source values among them means a model wrote them). It would turn a generator that invents categories into "text" and hide the defect category adherence exists to show.
- **Join `synthetic_rag.freetext_pools` in the evaluator or the GUI.** The pools say which columns have a stored pool, not which route a launch took for each column (a routed or expanded column has none; a pool can be left from an earlier configuration), and the local run history does not hold them.
- **Fill `source_table_stats.generation_plan` only.** That table is keyed by the source and written when statistics are; an evaluation is tied to a launch through its record. The column is filled too, from the same hook when the statistics are computed, for the configuration page that shows it.
- **A new `validation_runs` column.** The record's `derived` block exists for what a launch derived and ran with; a column would need a schema change in every deployment for the same information.

## Consequences

- A model-written column of fewer than 1,000 source values moves from the categorical metrics to the text metrics in every evaluation of a launch made after this change. Scores of such columns are not comparable across the change; the route in the record says which side of it an evaluation is on.
- The launcher profiles each table's reference sample once more (the engine's cheap pass, no model). On a 10,000-row sample that is well under a second a table locally; it is not measured on a deployment's widest table.
- An engine added later says nothing until it implements the hook, and its columns are read from the statistics alone.
- The plan is the launcher's reading of the reference sample. A worker that finds a stored pool, or builds one, takes the same route; what a pool then contains is not in the plan (the `freetext_pool_built` milestone and the pool store say).

## Acceptance

Local, done:

1. A `b1_rag` plan names a model-written column `freetext_llm_pool`, a clause-sampled one `constraint_pattern`, a foreign key `foreign_key`; switching expansion or constraints off moves the routes as the build does (`tests/unit/engines/test_plan_columns.py`).
2. For one table, the columns a real engine set-up asked the model for, expanded, or sampled from a clause equal the plan's (`test_the_plan_is_what_a_worker_then_does`).
3. A launch's `validation_runs` row carries `derived.generation_plan` for its landing table; a plan that raises leaves it out and the launch completes (`tests/unit/cli/test_generation_record.py`).
4. With the route, a STRING column of 60 or of 3,000 short source values is planned `text`; without it, or with another route, or as a key, it is planned as before (`packages/sdfb-evaluation/tests/unit/context/test_plan.py`); a fixture whose launch rows carry the plan evaluates that column as text and no other column moves (`tests/cli/test_fixture.py`).

Open:

5. On the local loop, a launch of a table with model-written columns records them, and its evaluation emits the text metrics for each and no `field.category_adherence`. *(Done on `housing_es.certificates`: five columns, `categorical` and failing adherence before, `text` after. `field.pool_memorization_lift` needs the launch's pools in the fixture, which the loop now writes; its first local reading is open.)*
6. On Dataflow, the same for one job; the launcher's added time on the deployment's widest table.
7. D3 and D4.
