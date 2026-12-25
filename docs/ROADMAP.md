# Roadmap

What is shipped, what is open and what we will not do. Decisions are in [`adr/`](adr/README.md). Each release has a report in [`releases/`](releases/README.md), and [`CHANGELOG.md`](../CHANGELOG.md) lists its changes.

| Milestone | Goal | State |
| :-- | :-- | :-- |
| M1 | rows that match the schema for one BigQuery table, on Dataflow with a GPU, checked in the pipeline | shipped (v0.1.0) |
| M2 | validation in more depth, more use cases, larger scale | most of it shipped, see below |
| M3 | an operations team can adopt it without us | mostly open |

## M1: one table on Dataflow

All twelve tasks are done:

- **On a laptop:** the workspace, the contracts and code generation, the DDL extractor, the fake client and the engine interface.
- **The engines and the job:** `b2_library`, `b1_rag`, the Beam DAG and the vLLM `ModelClient` ([ADR 0014](adr/0014-vllm-model-client-owns-server.md)).
- **On Dataflow:** the image and CI, the runs, and the thresholds gate with `validation_runs`.

The runs used Qwen on a T4, on a personal project with a cost cap ([ADR 0016](adr/0016-personal-gcp-cloud-build.md)). The largest had 10 million rows in a table.

**The constraints of M1 still hold** ([ADR 0001](adr/0001-no-managed-gcp-services.md)): no Vertex AI, Dataplex or Looker; no Hugging Face Hub at run time; no external LLM API. The constraint "one table only" ended when relational generation shipped.

## M2: validation and scale

### Shipped

"Dataflow" says what has run there. An open acceptance is a box or a status line of the ADR.

| What | Release | Decision | Dataflow |
| :-- | :-- | :-- | :-- |
| Relationships as versioned config, one job for a whole model, keys drawn from the parent | v0.1.0 | [0032](adr/0032-relationships-as-config.md), [0030](adr/0030-single-job-relational-generation.md), [0031](adr/0031-joint-fk-key-draws.md) | yes: 0 orphans in 10 million child rows |
| Free-text pools at 10 million rows | v0.1.0 | [0033](adr/0033-pool-ladder-integrity-at-scale.md) | open: its next cold launch |
| Children generated from their parent's keys | v0.3.0 | [0036](adr/0036-parent-driven-fanout-generation.md) | yes, five tables on 2026-09-13; open at 10 million parent rows |
| Several parents, and a model that a launch corrects | v0.3.0 | [0037](adr/0037-multi-parent-children.md), [0038](adr/0038-measured-conflicts-adjust-the-model.md) | yes, the same launch |
| The evaluator, `sdfb-evaluation` | v0.6.0 | [0041](adr/0041-evaluation-standalone-package.md) | open: criteria 5 to 14 of its [design](designs/2026-07-07-evaluation-framework-design.md) |
| The GUI, on a laptop or on Cloud Run | v0.6.0 | [0042](adr/0042-self-hosted-platform-gui.md) | not a Dataflow job |
| One config file, the generation record, whole-model launches | v0.7.0 | [0043](adr/0043-generator-config.md), [0044](adr/0044-generation-record.md), [0045](adr/0045-whole-model-launches.md) | open: [`UPGRADE_ACCEPTANCE.md`](UPGRADE_ACCEPTANCE.md) |
| Driving keys as candidate keys | v0.7.0 | [0046](adr/0046-driving-key-candidate-keys.md) | open |
| The local stack and its loop, on a Mac | v0.8.0, v0.9.0 | [0047](adr/0047-local-macos-inference-and-emulators.md) | not for Dataflow |
| Rows that keep the ties between columns | v0.11.0 | [0048](adr/0048-row-coherent-sampling.md) | open: it decides if the default stays |
| Model requests sized by what a pool still needs | v0.12.0 | [0050](adr/0050-llm-requests-sized-and-observable.md) | open: it decides if the two defaults stay |
| Column routes on record, and rules within a row as metrics | v0.13.0 | [0051](adr/0051-column-routes-on-record.md) | open |
| `b5_nemo_safe_synthesizer`, a row model fine-tuned in the job | v0.14.0 | [0054](adr/0054-b5-nemo-safe-synthesizer.md) | an operator ran it on L4 workers; open on this project's own tiers, and in float16 |
| One registry for model, GPU, dtype and context | v0.14.0 | [0055](adr/0055-serving-compatibility-registry.md) | open: the move to another GPU on Composer |
| A table that lands no row fails (`FAILED_NO_ROWS`) | v0.14.0 | [0039](adr/0039-row-projection-before-the-graph.md) | open |

### Open

- **The Dataflow acceptances in the table above.**
- **A split of CPU and GPU workers** for the generation stage. A launch of 10 million rows used the model for about 9 of its 272 billed GPU minutes (ADR 0033).
- **Relational models:** schedule tables of one level in parallel, and write a full production-shaped model in `config/relationships/`, which holds examples only.
- **`b3_diffusion`:** run it on Dataflow, put its column plan on record, and keep it from landing a number that one sample row holds ([ADR 0052](adr/0052-b3-tabular-diffusion-engine.md#acceptance)).
- **`b5_nemo_safe_synthesizer`:** compare how much its text copies with the text pools, and decide if `b2_library` should keep columns that look like identifiers.
- **Privacy metrics for small sources.** Below 2 × `reference_rows_limit`, the source has too few rows for a holdout beside the reference sample. The metrics then read `not_evaluated`, with the reason. Deferred on 2026-10-26.
- **Very small sources.** A launch that lands few rows, but not none, still reads `PASSED`. `row_projection_shortfall` is its only sign.
- **Launch again only the tables that failed.** The `TABLE VERDICTS` banner names them. To run them again is a manual recipe today ([`RUN_PLAYBOOK.md`](RUN_PLAYBOOK.md#9d-whole-model-launch--every-enabled-table-of-one-model) §9d).
- **Mode B validation:** a GX 1.x checkpoint and a Soda Core scan for structural quality, with results in `synthetic_data_quality.*`. In CI, a failed checkpoint blocks a merge. Fidelity and privacy belong to the evaluator.
- **A fallback for guided JSON:** `outlines` or `lm-format-enforcer`, for schemas that vLLM cannot guide.
- **A reference snapshot:** a cached Parquet sample in Cloud Storage, as a repeatable alternative to the live `SELECT`.
- **A list of allowed personal data:** mask sensitive columns before they reach embeddings or reports.
- **`b2_library` and constraints:** it has no sampler for the `pattern` of a constraint, which `b1_rag` has. The relational part is done: both engines generate from parent keys.

The comparison of engines that decides on a library is done on the local stack: [four engines on five open datasets](designs/2026-12-08-engines-compared.md).

### Decided against

| Idea | Why not |
| :-- | :-- |
| A streaming service that keeps vLLM warm between launches (2026-10-31) | Dataflow has no permanent worker pool, so it would be another architecture. `launch.max_tables_per_job` spreads the start cost over more tables ([ADR 0045](adr/0045-whole-model-launches.md)) |
| A co-partitioned join for parents with more than 100,000 keys | a driven child gets its keys from the fan-out (ADR 0036). The join stays as a way out for a shape that the fan-out cannot key |

**Not goals:** managed dashboards and data-quality services (Looker, Looker Studio, Dataplex), OpenLineage, Marquez, Dagster, and external LLM APIs. A self-hosted GUI that only reads is allowed ([ADR 0042](adr/0042-self-hosted-platform-gui.md)).

## M3: production hardening

- **Terraform** for buckets, datasets, secrets, IAM and image repositories. The [Dataflow Solution Guides module](../dsg/terraform/README.md) already covers datasets, service accounts and the image repository of that copy.
- **Run metadata, version 2:** a full audit trail and signed links to reports, in a structure that OpenLineage could read, without the dependency. The generation record (ADR 0044) is the first part.
- **A second region:** at least `us-central1`, equal to `europe-west3` ([ADR 0004](adr/0004-europe-west3-region.md)).
- **Quota:** read it before asking for workers, and fail with a clear message. Today, a batch job of a `tables=all` launch that fails for capacity is launched again.
- **A comparison of `b1_rag` and `b2_library` on Dataflow:** fidelity, cost for 1,000 rows, throughput, and which engine suits which column.
- **More engines:** GAN models, if research supports them.
- **A documentation site** built from `docs/`. The Markdown stays the source.

## How this page changes

- Add a task to its milestone. Do not move a task between milestones without saying so.
- Write a decision as an ADR, not here and not in a skill.
- If a "not goal" starts to look like a goal, open a discussion first. Then update the ADR.
