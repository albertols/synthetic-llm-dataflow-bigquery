# ADR 0032 — Relationships live in versioned YAML, not in table descriptions

**Status:** ACCEPTED (2026-08-24). On Dataflow: [ADR 0033](0033-pool-ladder-integrity-at-scale.md) and [ADR 0037](0037-multi-parent-children.md).
**Supersedes:** [ADR 0021](0021-relational-contract-in-descriptions.md) (the contract in table descriptions) · [ADR 0029](0029-fk-model-scenarios-and-history-mappings.md) D3 (`informational: true` is now `enforced: false`).
**Keeps:** [ADR 0024](0024-structured-prompt-constraint-templates.md). A column's `llm_prompt_constraint` stays in its column description.
**Amended by:** [ADR 0036](0036-parent-driven-fanout-generation.md) (`drives`) · [ADR 0045](0045-whole-model-launches.md) (`source_table`, `num_rows`).
**More:** [how to write a model](../../config/relationships/README.md) · [full text](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0032-relationships-as-config.md) and [design doc](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-08-24-relationships-as-config.md) at v0.14.0

## Context

The keys and edges of a model were JSON inside each BigQuery table description. The Terraform module in use had no block for primary keys, and BigQuery does not enforce its constraints. It worked, and three runs showed what it costs:

- **One model of N tables lived in N places.** To find what is related, the launcher read each table of the dataset at every launch.
- **Each change was a write to production metadata.** A wrong table name needed `bq update` or `terraform apply`: slow, with special rights, and outside code review.
- **To leave one branch out of a launch, an operator had to edit production descriptions.**
- **The state was hard to see.** The run of 2026-08-23 spent 49 GPU-minutes on a model whose only edge was documented, not enforced ([ADR 0031](0031-joint-fk-key-draws.md)). The answer was there at launch, in two descriptions.

## Decision

**D1. `config/relationships/<model>.yaml` is the only source of relational structure.** One file holds one model. [`relationships.py`](../../packages/sdfb-core/src/sdfb_core/contracts/relationships.py) owns the schema, the loader and each question about the graph.

**D2. Table descriptions are never read for structure.** The old reader was deleted, not deprecated. An old `{"sdfb": 1, …}` object in a description has no effect, and a test proves it. A column's `llm_prompt_constraint` stays where it is, because it guides one field and belongs next to it.

**D3. Two flags do two jobs.** `enabled` belongs to a table, and `enforced` belongs to an edge.

![enabled vs enforced](../designs/assets/relationships-flags.png)

*`enabled: false` detaches a table, with each table that reached the model only through it. The table can still generate alone: the flag is about membership, not permission. `enforced: false` keeps the edge as documentation and draws no keys from it.*

**D4. The models are a folder, and `--relationships_uri` replaces it.**

- The default is `config/relationships`, which ships in the image. A `gs://` path changes the model without a new image.
- The Flex template and the Composer DAG declare the parameter too. A launch refuses a parameter that the template does not declare.
- The loader reads one level of the folder, because `*` in a Beam path does not cross `/`.
- **An explicit path without models stops the launch.** Otherwise a wrong bucket name would read as "no relationships". Each table would generate alone, and the run would still read `PASSED`.

**D5. The model wins over the command line.** For a declared table, the launcher ignores a different `--pk_cols` and logs a WARNING. For any other table, the command-line keys apply, so dozens of unrelated tables need no model file.

**D6. One card appears in both logs.** The launcher resolves the model once and sends the `relationship_model` card to the workers. The two logs cannot disagree. Workers do not read the model file.

**D7. A wrong model stops before it costs anything.** The loader checks references, column counts, ownership and cycles. Preflight P2 checks each column against the real schema. Step 12 of `deployment_prerequisites.py` lists model tables that do not exist yet.

**D8. Real models are never committed.** Git ignores the folder except the README and the example models. An ignored model still ships in an image built from that clone. With a `gs://` path, the real names never reach the disk of the clone.

## Consequences

- A relationship change is a code review or a file upload.
- The launcher reads one folder, and no longer scans the landing dataset.
- [`card.py`](../../scripts/relationships/card.py) shows offline what a launch would plan. `run_tableset.py` plans from the same registry, so its dry run and the pipeline agree.
- **Move old contracts by hand.** Nothing reads them, so a forgotten one loses its keys. The card then shows `model=none`.

## Alternatives

- **Descriptions plus an override file:** two sources of truth, with rules of precedence.
- **One file for all models:** harder to review and to own, and the `enabled` flags of one model are harder to find.
- **JSON:** it has no comments, and people read this file to decide what a run does.
- **A BigQuery table:** no review, no diff, and one more live dependency. That is the first problem again.
- **Keep the name `informational`:** `enabled` and `enforced` form one vocabulary. `enforced: false` names what it switches off.
