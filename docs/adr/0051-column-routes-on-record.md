# ADR 0051 — A generation records how it produced each column, and the evaluation reads it

**Status:** ACCEPTED on the local loop (2026-12-05) for D1 and D2. Unit tests cover the engine's plan against what a worker then does, the record, and the evaluator's reading of it. D3 (rules within a row as evaluator metrics) is built (2026-12-07): unit tests and an offline-fixture evaluation through the real pipeline; it reads only what every evaluation already holds. **Not yet run on Dataflow.** D4 (the GUI) is decided here and follows in the same change.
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

The local loop measured rules the source obeys within a row (an order between two columns, columns empty on the same rows, a value that fixes another, a calendar part of a timestamp) in `scripts/local/row_checks.py`, so a Dataflow run had none. The discovery and the count moved into the evaluator (`sdfb_evaluation/stats/rules.py`, NumPy only, the loop's constants and decisions) as two catalogue metrics (catalogue 1.1.0), and the loop's scoreboard reads them; `row_checks.py` keeps only the partition spread.

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563
  S["⚪ source rows read"]:::data --> B["🔀 bottom-k sample<br/>per side"]:::beam
  Y["⚪ landed rows read"]:::data --> B
  B --> V["⚪ detection views<br/>≤ detection_sample_rows a side"]:::data
  V --> D["⚙️ DetectionFn<br/>detection AUC, pMSE"]:::cpu
  V --> R["⚙️ RulesFn<br/>discover on source,<br/>count on landed"]:::cpu
  R --> M["⚪ pair.rule_violation_rate<br/>table.rule_violation_max"]:::data
```

- **Where.** In the Privacy transform, on the two detection views it already holds (`beam/privacy.py`, `RulesFn`): one element per table on one worker, the same code on BigQuery and on an offline fixture (`--fixture_dir`). No extra read, no full-table shuffle.
- **On how many rows.** A sample. Rules are discovered on the source view, a simple random sample of min(source rows read, `--detection_sample_rows`) rows (50,000 by default: every row of a smaller table), and counted on the landed view, drawn the same way; the baseline is the rule's rate on the source view itself. In sampled mode both views are drawn from the rows read.
- **Which columns.** The content columns of a scalar type: every column but the primary-key, identity and foreign-key columns (the membership pass's "content"; FK columns are not in the sample at all). A rule between a key and a value is about how keys are made, not about a row.
- **What is written.** One `pair.rule_violation_rate` row per rule: `value` the share of landed rows, among those the rule applies to, that break it; `baseline_value` (and `source_value`) the source view's own rate; a Wilson interval; the rule's first two columns in `column_name` / `column_name_2`; in `detail` the kind (`rule`), the calendar part (`rule_detail`), every column (`columns`), `support`, `chance`, `broken` and `rule_id` (`kind (part): a, b`), which is unique within a table where the column pair is not (a code can both determine its label and be NULL with it); `sdfb-eval compare` pairs rule rows by it. Then `table.rule_violation_max`, the worst counted rule with its `rule_id` and how many rules were found, counted and broken. A table whose source obeys no rule writes neither, and that is not a failure; an empty source view or a sampling failure writes only `table.rule_violation_max`, not evaluated with the reason.
- **Thresholds.** Lower is better, target 0; warn at 0.02 and fail at 0.05, heuristic: twice and five times the largest exception rate (1 %) a kept rule may have in the source. Rule rows count in the table's fidelity score (the pair group) but not in `table.pair_trend_score`, whose pairs stay the planned ones.
- **One reading differs from the loop's.** Every temporal value is in UNIX microseconds, so a DATE and a TIMESTAMP column are ordered on one axis (the loop read a DATE on a scale of its own and found no order between the two), and a key column takes part in no rule.
- **Against the loop's own count.** The loop counted over every row of the fixture (up to 100,000 a side); the evaluator counts over its detection sample, so below 50,000 rows a side the two read the same rows. On the kept public claims run (`inpatient_claims`, `b1_rag`, 2026-12-05: 4,000 / 2,296 / 27,203 source rows and 5,000 / 2,820 / 34,165 landed rows in its three tables), the offline evaluation finds the loop's seven rules, none more, with the same support and the same violation rates to six decimals (the worst, an order between two amounts of the beneficiaries table, broken on 0.0432 of the landed rows against 0.006 in the source: WARN), and leaves the one `determines` rule not evaluated where the loop printed no rate (no landed value of its first column is a source value). Above 50,000 rows a side the evaluator's numbers are those of a 50,000-row sample.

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
- **The pairs an evaluation grades depend on the engine.** Pair metrics are graded among the columns planned as categorical or numeric; a column the record routes to the model is planned as text and leaves the pair set. Two engines that route different columns to the model are graded on different pairs of the same table: on the local loop's payments table `b2_library` (which writes the merchant, city and ZIP columns with the model) grades 1 category-dependent pair where `b1_rag` (which expands or samples them) grades 18. A count of lost pairs compares two engines only together with the count graded: the loop's readings carry both (`dependence lost · …`, `dependence graded · …`), and a comparison across engines should use a pair set fixed by the source.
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
7. D3: the four kinds are discovered on invented rows, a rule independent columns keep anyway is rejected, rows that keep the links break none and columns drawn apart break each (`packages/sdfb-evaluation/tests/unit/test_rules.py`); an offline-fixture evaluation through the real pipeline writes one failing `pair.rule_violation_rate` row per rule with a baseline of 0 and the worst as `table.rule_violation_max`, passing rows when the links are kept, and no rule row for a table without rules (`tests/cli/test_rules.py`); the loop's scoreboard reads them under its former reading names (`packages/sdfb-tests/tests/unit/scripts/test_local_loop.py`). Open: the first evaluation of a Dataflow run with these rows. D4.
