# ADR 0021 — Relational metadata as description-embedded JSON; parent-first multi-table

**Status:** SUPERSEDED (2026-08-24) by [ADR 0032](0032-relationships-as-config.md). It was accepted on 2026-08-05. Kept for what it explored.
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0021-relational-contract-in-descriptions.md)

## Context

To generate several tables, the pipeline must know which columns are keys and which parents they reference. BigQuery does not enforce key constraints, and the Terraform module in use could not declare them. The table description was the one text field that Terraform managed from end to end. The DDL extractor already read a `PRIMARY KEY: a, b` line from it, so the channel worked.

## Decision

**1. The keys live in the table description, as JSON with the marker `"sdfb"`.**

```json
{"sdfb": 1, "pk": ["…"], "fk": [{"cols": ["…"], "ref": "dataset.table", "ref_cols": ["…"]}], "identity": ["…"]}
```

Other text may stand around it. Terraform writes it with `jsonencode`, never a person, because BigQuery limits a description to 16,384 characters. Explicit `--pk_cols` and `--identity_cols` won over it.

**2. Tables run one after the other, parents first.** `scripts/run_tableset.py` sorts the tables by their foreign keys and runs the proven single-table job for each. A child draws its keys from the parent's landed rows (`io/fk_pools.py`).

| Way to run several tables | Verdict then |
| :-- | :-- |
| One job per table, parents first | **Chosen.** No new barrier in the DAG, and a failure stays in one table. |
| One job per table, with tables of the same level in parallel | Left for later |
| One DAG for all tables, joined by side inputs | Refused until pool builds could spread over workers |

Guessing foreign keys from column names was refused too.

## What it cost, and what replaced it

- **N jobs per set,** at about 12.6 minutes per 1M-row table with stored pools. [ADR 0030](0030-single-job-relational-generation.md) now runs a connected group in one job.
- **Keys with several columns were drawn column by column.** The pair of values was not guaranteed to exist in the parent. That limit was known here, and [ADR 0031](0031-joint-fk-key-draws.md) removed it with draws of whole keys.
- **One model lived in N descriptions.** To leave out one branch, an operator had to edit production metadata. ADR 0032 moved relationships to `config/relationships/*.yaml`, and no code reads the table description for them.

## Still in force

The code cites three of its rules:

- **A column description may carry `llm_prompt_constraint`** ([ADR 0024](0024-structured-prompt-constraint-templates.md)).
- **Missing metadata changes nothing, and broken metadata stops the launch** (decided here for both kinds of description). Marked JSON that does not parse is an error before any worker starts.
- **Parents before children.** `scripts/run_tableset.py` still runs one job per table for those who want it. A relational launch does the same in one job.

`source_table_stats` still marks key columns (`is_pk`, `is_fk`). The relationship model now supplies them.
