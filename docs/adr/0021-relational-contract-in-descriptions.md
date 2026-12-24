# ADR 0021 — Relational metadata as description-embedded JSON; parent-first multi-table

**Status:** SUPERSEDED (2026-08-24) by [ADR 0032](0032-relationships-as-config.md). It was accepted on 2026-08-05.
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0021-relational-contract-in-descriptions.md)

This ADR put primary and foreign keys in the BigQuery table description, as JSON with the marker `"sdfb"`. Relationships now live in `config/relationships/*.yaml`, and no code reads the table description for them.

## Still in force

The code cites three of its rules:

- **A column description may carry `llm_prompt_constraint`** ([ADR 0024](0024-structured-prompt-constraint-templates.md)).
- **Missing metadata changes nothing, and broken metadata stops the launch.** Marked JSON that does not parse is an error before any worker starts.
- **Parents before children.** Children take their keys from the parent's landed rows (`scripts/run_tableset.py`, `io/fk_pools.py`). A relational launch now does this in one job ([ADR 0030](0030-single-job-relational-generation.md)).
