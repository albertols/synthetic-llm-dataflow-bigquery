# ADR 0032 — Relationships live in versioned YAML, not in table descriptions

**Status:** ACCEPTED (2026-08-24). On Dataflow: [ADR 0033](0033-pool-ladder-integrity-at-scale.md) and [ADR 0037](0037-multi-parent-children.md).
**Supersedes:** [ADR 0021](0021-relational-contract-in-descriptions.md) (the contract in table descriptions) · [ADR 0029](0029-fk-model-scenarios-and-history-mappings.md) D3 (`informational: true` is now `enforced: false`).
**Keeps:** [ADR 0024](0024-structured-prompt-constraint-templates.md). A column's `llm_prompt_constraint` stays in its column description.
**Amended by:** [ADR 0036](0036-parent-driven-fanout-generation.md) (`drives`) · [ADR 0045](0045-whole-model-launches.md) (`source_table`, `num_rows`).
**More:** [how to write a model](../../config/relationships/README.md) · [full text](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0032-relationships-as-config.md) and [design doc](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-08-24-relationships-as-config.md) at v0.14.0

## Context

The keys and edges of a model were JSON inside each BigQuery table description. One model of N tables lived in N places, and the launcher read each table to find it. To leave one branch out of a launch, an operator had to edit production metadata.

## Decision

**D1. `config/relationships/<model>.yaml` is the only source of relational structure.** One file holds one model. [`relationships.py`](../../packages/sdfb-core/src/sdfb_core/contracts/relationships.py) owns the schema, the loader and each question about the graph.

**D2. Table descriptions are never read for structure.** An old `{"sdfb": 1, …}` object in a description has no effect, and a test proves it.

**D3. Two flags do two jobs.** `enabled` belongs to a table, and `enforced` belongs to an edge.

![enabled vs enforced](../designs/assets/relationships-flags.png)

*`enabled: false` detaches a table, with each table that reached the model only through it. The table can still generate alone. `enforced: false` keeps the edge as documentation and draws no keys from it.*

**D4. The models are a folder, and `--relationships_uri` replaces it.**

- The default is `config/relationships`, which ships in the image. A `gs://` path changes the model without a new image.
- The loader reads one level of the folder.
- **An explicit path without models stops the launch.** Otherwise a wrong bucket name would read as "no relationships", and each table would generate alone.

**D5. The model wins over the command line.** For a declared table, the launcher ignores a different `--pk_cols` and logs a WARNING. For any other table, the command-line keys apply.

**D6. One card appears in both logs.** The launcher resolves the model once and sends the `relationship_model` card to the workers. The two logs cannot disagree. Workers do not read the model file.

**D7. A wrong model stops before it costs anything.** The loader checks references, column counts, ownership and cycles. Preflight P2 checks each column against the real schema. Step 12 of `deployment_prerequisites.py` lists model tables that do not exist yet.

**D8. Real models are never committed.** Git ignores the folder except the README and the example models. An ignored model still ships in an image built from that clone.

## Consequences

- A relationship change is a code review or a file upload.
- [`card.py`](../../scripts/relationships/card.py) shows offline what a launch would plan.
- **Move old contracts by hand.** Nothing reads them, so a forgotten one loses its keys. The card then shows `model=none`.

## Alternatives

- **Descriptions plus an override file:** two sources of truth, with rules of precedence.
- **One file for all models:** harder to review and to own.
- **JSON:** it has no comments, and people read this file.
- **A BigQuery table:** no review, no diff, and one more live dependency.
