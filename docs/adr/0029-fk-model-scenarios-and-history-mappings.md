# ADR 0029 — Two inputs decide what a relational launch generates

**Status:** ACCEPTED (2026-08-22). D1 was simplified on the same day.
**Depends on:** [ADR 0021](0021-relational-contract-in-descriptions.md), [ADR 0028](0028-constraint-router-relational-plan.md).
**Amended by:** [ADR 0030](0030-single-job-relational-generation.md) (D5: one job) · [ADR 0032](0032-relationships-as-config.md) (D2, D3: a YAML model) · [ADR 0045](0045-whole-model-launches.md) (whole models).
**More:** [full text](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0029-fk-model-scenarios-and-history-mappings.md) · [design doc](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-08-22-fk-model-generation-scenarios.md), both at v0.14.0

## Context

The first run with a foreign key (FK) reported 0 orphans, but the FK was not active and no log line said so. The next target was a model of six tables, with composite keys and one join key that no schema contains. Dozens of unrelated tables would follow. Three things were missing:

- An operator had no switch between related and isolated tables, and no log showed the model that a run used.
- The graph of the FKs was private to `run_tableset.py`, which ran one table after the other.
- Each report invented new table aliases, so two reports could not be compared, and each drew the model again.

## Decision

**D1. The landing table and `--generate_fk_relationships` (default `true`) decide the launch.** The launcher derives the rest and logs it as `launch_scenario`.

| Scenario | Landing tables | Flag | What the launch generates |
| :-- | :-- | :-- | :-- |
| 1 | one | `false` | That table alone. A WARNING names each enforced edge that it ignores. |
| 2 | one | `true` | Its whole connected component, parents first. A table without relationships runs as in scenario 1. |
| 3 | several | `false` | Each table on its own, in the given order. |
| 3b | several | `true` | The union of their components, parents first. |

![What each scenario generates](../designs/assets/relationships-scenarios.png)

*One model, four launches. The planner is `run_pipeline.py::plan_launch`.*

- Parents land in the dataset of the landing table, so the launcher derives `fk_parent_landing`. The flag `--fk_parent_landing` stays for a parent in another dataset.
- An empty parent stops the run where its keys load. The message names the missing parents.

*What changed on 2026-08-22:* the first version refused a declared FK without `--fk_parent_landing`, and accepted `skip` as a way out (ADR 0028 D3). That asked the operator for a value that the launcher can derive. The check moved to the place where the keys load, which also catches a parent that exists but is empty.

**D2. One module owns the graph.** The launcher, the workers and `scripts/run_tableset.py` read the same registry. Today it is [`relationships.py::RelationshipRegistry`](../../packages/sdfb-core/src/sdfb_core/contracts/relationships.py). Before, `run_tableset.py` had its own graph. It compared dataset and table name, so it dropped each edge that named the landing dataset, without a message.

At first the launcher found the component with a scan of the landing dataset, and planned one table when the scan failed. The YAML model of ADR 0032 replaced the scan.

**D3. An edge can be documented without being enforced.** It appears in the model and draws no keys. Use it when the schema lacks the join key. As a normal FK, such an edge fails preflight P2, because the column is unknown. Today the flag is `enforced: false`. A documented edge still groups tables, but never orders them: an edge that nobody can enforce must not make one table wait for another.

**D4. The logs show the resolved model.** Today it is the `relationship_model` card, on the launcher and on the workers. The first version logged mermaid source, which [ADR 0036](0036-parent-driven-fanout-generation.md) Rev 2 removed.

**D5. `run_tableset.py` runs one job per table, in parent-first waves.** The six-table model has three waves: `[A, C]`, `[B, D, E]`, `[F]`. `--max-parallel` bounds a wave, and the first failure stops the next waves. `--emit-trigger-configs` writes the ordered Airflow configurations. A normal launch now uses one job instead (ADR 0030).

**D6. One alias registry serves every report.** [`history_mappings.py`](../../scripts/e2e/history_mappings.py) gives each real table a prefix in order of arrival: A to Z, then AA. Columns become `<PREFIX>_COL_NNN` in DDL order.

- An alias never changes. New columns go at the end.
- A field outside the DDL is `retained`: redaction leaves it as it is.
- The commands are `seed-example`, `adopt` and `assign`.
- The registry holds real names, so it stays on the local disk. **Never commit it.**

## Consequences

- Each run states its relational mode, so "0 orphans" cannot hide an inactive FK.
- Aliases stay equal across reports, and diagrams can be reused.

## Alternatives

- **One job for the whole model, at once:** the largest saving, because a start took 911 s and generation 353 s. It also changes the shape of the DAG, and ADR 0021 had chosen one job per table to isolate failures. It was left for its own decision, which followed on the same day (ADR 0030).
- **Synthesize the missing join column:** it would change the landing schema.
- **One alias file per model:** prefixes would collide as new tables arrive.
- **Diagrams as images in the logs:** Cloud Logging holds text.
