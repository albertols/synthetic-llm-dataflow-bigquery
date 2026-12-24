# ADR 0030 — One Dataflow job generates a whole relational model

**Status:** ACCEPTED (2026-08-22). On Dataflow: a two-table job at 10M rows ([ADR 0033](0033-pool-ladder-integrity-at-scale.md)) and a five-table job ([ADR 0037](0037-multi-parent-children.md)).
**Supersedes:** the one-job-per-table runs of [ADR 0029](0029-fk-model-scenarios-and-history-mappings.md) D5.
**Amends:** [ADR 0028](0028-constraint-router-relational-plan.md) P4: a composite primary key passes when one member has no bound.
**Amended by:** [ADR 0031](0031-joint-fk-key-draws.md) (whole tuples) · [ADR 0035](0035-pk-capacity-fk-bound-members.md) (sample size) · [ADR 0036](0036-parent-driven-fanout-generation.md) (children follow parent keys) · [ADR 0045](0045-whole-model-launches.md) (batches).
**More:** [full text](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0030-single-job-relational-generation.md) · [design doc](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-08-22-fk-model-generation-scenarios.md), both at v0.14.0

## Context

One job per table paid the start of the job, the workers and vLLM for each table. That start took 911 s, against 353 s of generation (`make_constraint_router_figures.py::PHASES`). A model of six tables would lose about 91 minutes. Parallel waves shorten the wait, but each table still starts its own fleet.

## Decision

**D1. One pipeline holds one subgraph per table.** [`pipeline.py::build_relational_pipeline`](../../packages/sdfb-beam/src/sdfb_beam/pipeline.py) puts the landing table name in front of each Beam label. Pools, retrieval, validation, DLQ, gate and sinks stay separate per table. One fleet serves all tables, with one vLLM server per worker.

**D2. A parent hands its landed keys to the child inside the job.** The keys arrive after the parent's uniqueness check, as a [side input](https://beam.apache.org/documentation/programming-guide/#side-inputs).

- The side input also orders the work: the child cannot start before the parent keys exist.
- A side input reaches `process()`, not `setup()`. A child therefore builds its engine with its first bundle, still once per instance.
- A `Distinct` runs first, unless the columns contain the parent's primary key.
- The side input holds a sample of the parent keys, not all of them. The first limit was 100,000 keys, the same as for a parent read from BigQuery. ADR 0035 now sizes it per edge.
- An empty parent stops the run. The child never falls back to values without a parent.
- **This path now serves `independent` edges only.** A driving parent hands over its keys as requests (ADR 0036).

**D3. `--multi_table_mode` chooses the shape.** `single_job` is the default. `sequential_jobs` runs one job per table, parents first, and stops at the first failure. Independent tables (scenario 3) also share one job.

**D4. The logs say what ran, per table.**

- `launch_config` holds each argument and the resolved plan in one block.
- Engine and DoFn milestones carry `table=`.
- Each table has its own run id, `<base>-NN-<table>`, in the DLQ and in `validation_runs`. That needed no change of their schemas.

**Preflight P4, corrected by the first launch (2026-08-22).** The check of ADR 0028 D2 stopped a healthy table. It judged each key column alone, and read a numeric column with a decorative constraint as a pool of 512 values. P4 now multiplies the capacities of all members. A member without a bound makes the key pass, and a closed list of `values` counts its entries. A single key column on a pool still stops the launch.

## Consequences

- The job pays one start and one vLLM start for all tables. Their pools share one prefix cache.
- **An explicit launch shares its fate:** one table that fails its gate fails the job. Tables that already loaded stay loaded. A whole-model batch records the verdict instead (ADR 0045).
- A landed parent outside the launch still gives its keys through a BigQuery read (ADR 0031).

## Alternatives

- **One job per table:** one start and one vLLM start for each table. It stays as `sequential_jobs`.
- **`Wait.on` and a BigQuery read between stages:** one write and one read per edge, and the stages would depend on load-job timing.
- **Whole key tuples in the side input:** cheap to add, but the engines then drew each column alone. A composite key was therefore not exact in this ADR. ADR 0031 closed the gap one day later.
- **Several jobs from one Flex launcher:** nobody had validated that behaviour.
