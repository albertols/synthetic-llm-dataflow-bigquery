# Synthetic data generation

**This solution guide generates fictitious but realistic rows for any BigQuery table, from its DDL and a bounded sample of real rows.** The LLM runs inside the Dataflow job, on GPU workers in your own project. The job validates each row before it lands and records a verdict for each table.

Development, testing and analytics prototypes need realistic tables, but privacy, regulation or residency rules usually forbid a copy of production. Masking loses statistical realism, and hand-written fixtures do not scale. Real rows sent to an external LLM API leave your control.

## Assets included in this repository

- [Terraform code to deploy the infrastructure for synthetic data generation](../terraform/synthetic-llm-dataflow-bigquery/)
- [Sample pipeline in Python generating relational synthetic data with a self-hosted LLM on Dataflow](../pipelines/synthetic-llm-dataflow-bigquery/)

## Architecture

![One Dataflow job in your Google Cloud project: a Beam pipeline plans, generates and validates rows, a vLLM server on the GPU answers it, and BigQuery receives the rows, the rejects and a summary](../pipelines/synthetic-llm-dataflow-bigquery/docs/assets/diagrams/architecture-overview.svg)

1. **Plan.** The launcher reads the DDL and a relationship model (primary keys, foreign keys, identity columns). It orders the connected tables parents first.
2. **Learn once, sample in bulk.** Workers profile the sample and call the LLM a bounded number of times to build value pools for free-text columns. Vectorized code then samples the rows, so the LLM cost does not grow with the row count.
3. **Keep relations valid.** Child tables use the keys that their parents landed in the same job, so foreign keys hold by construction.
4. **Validate and audit.** Each row passes schema, uniqueness and integrity checks. Failures go to a dead-letter table, and each run writes a verdict to `validation_runs`.
5. **Evaluate the run.** A second job from the same Flex Template, on CPU workers, compares each landed table with its source. Run `./scripts/06_run_evaluation.sh RUN_ID` from the pipeline directory.

The sample deployment generates `users → orders → order_items` from the fictitious `bigquery-public-data.thelook_ecommerce` dataset, with the same table names and schemas. The [Terraform README](../terraform/synthetic-llm-dataflow-bigquery/README.md) describes the tables and the relationship model.

## What the evaluation measures

| Family | Examples |
| :-- | :-- |
| Fidelity | column distributions, dependence between columns, a classifier that tells real rows from synthetic ones |
| Privacy | copies, memorization, distance to the closest real record against a holdout |
| Integrity | duplicate keys, foreign-key orphans |
| Diversity | distinct values, entropy, repeated rows |

Each graded metric carries a baseline or a noise floor, so sampling noise alone does not raise a `WARN` or `FAIL`. The metrics are risk indicators, not privacy guarantees. The evaluation never fails the generation job.

The results are four BigQuery tables and two views in `synthetic_data_quality`. The [evaluator's README](../pipelines/synthetic-llm-dataflow-bigquery/packages/sdfb-evaluation/README.md) explains how to read them. A web app to browse them, the [Synthetic Platform GUI](https://github.com/albertols/synthetic-llm-dataflow-bigquery/tree/master/gui), stays in the source repository because it is written in TypeScript.

## Technical benefits

- **No data egress and no external AI API.** Cloud Build stages the model weights once in Cloud Storage, and vLLM serves them on the workers. Reference rows and prompts stay in the project.
- **Batch GPU inference on Dataflow.** One image serves the launcher and the NVIDIA L4 or T4 workers. Dataflow provisions the GPUs and releases them when the job ends.
- **Relational integrity.** One job generates a whole group of related tables (chains, stars, diamonds) with the parent-to-child fan-out measured on the source.
- **Quality you can query.** Dead-letter rows with their error context, verdicts per table and evaluation metrics are plain BigQuery tables.
- **Portable.** The engines are pure Python behind one interface. The pipeline also runs locally with the DirectRunner and a fake model client.
