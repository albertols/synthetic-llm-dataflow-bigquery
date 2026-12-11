# synthetic-llm-dataflow-bigquery — roadmap

Single source of truth for milestone scope. Locked decisions per milestone live as ADRs in [`adr/`](adr/); operational runbooks live in this directory's other docs; shipped-version history lives in [`releases/`](releases/README.md).

## M1 — laptop-spine + GPU + first Dataflow E2E ✅ shipped

**Goal**: produce schema-conformant synthetic rows for one BigQuery table on real Dataflow with GPU workers, validated in-pipeline (Mode A).

| # | Task | Status | Where |
|---|---|---|---|
| 1 | Bootstrap workspace + harness | ✅ done | laptop |
| 2 | Pydantic contracts + Pandera / BQ-DDL codegen | ✅ done | laptop |
| 3 | DDL extractor `sdfb_beam/ddl/` | ✅ done | laptop |
| 4 | `FakeModelClient` + fixtures | ✅ done | laptop |
| 5 | `GenerationEngine` ABC + 5 contract tests | ✅ done | laptop |
| 6 | B.2 library-wrapper engine (sdgx; bake-off deferred, ADR 0013) | ✅ done | laptop |
| 7 | B.1 RAG engine (FAISS retrieval + distribution inference) | ✅ done | laptop |
| 8 | Beam DAG end-to-end on DirectRunner + `FakeModelClient` | ✅ done | laptop |
| 9 | vLLM `ModelHandler` + `ModelClient` | ✅ done | laptop + Dataflow |
| 10 | `docker/Dockerfile` + CI workflows | ✅ done | CI |
| 11 | E2E Dataflow runs on GPU workers | ✅ done | R-series campaigns on T4 (Qwen; Gemma needs L4 — see `RUN_PLAYBOOK.md` §1), 1M and 10M rows/table measured; evidence in [`releases/`](releases/README.md) |
| 12 | `thresholds.yml` wiring + `validation_runs` BQ table | ✅ done | verified on real runs |

The personal-GCP T4 E2E layer (`public_cloud/deploy/gcp`, ADR 0016) is what executed the run matrix on a self-managed, cost-capped project.

**Hard constraints (immutable)** — see [`adr/0001-no-managed-gcp-services.md`](adr/0001-no-managed-gcp-services.md):
- No Vertex AI, Dataplex, Looker.
- No HuggingFace Hub at runtime.
- No external LLM APIs (GPT / Claude / Grok / Deepseek).

(The original "single-table only" M1 constraint was retired when relational generation shipped in v0.1.0.)

History note: the 2026-07 engine-fix/E2E-tooling cycle and the 2026-08 fidelity/relational waves are recorded where they belong — ADRs 0017–0033, the design docs under [`designs/`](designs/), and the release reports under [`releases/`](releases/README.md); this file no longer narrates them.

## M2 — validation breadth + scale

**Goal**: production-grade validation, broader use cases, foundations for managed adoption.

**Shipped early (v0.1.0, 2026-08)** — most of the original multi-table theme landed ahead of schedule: relationships as versioned config ([ADR 0032](adr/0032-relationships-as-config.md), superseding the description contract of [ADR 0021](adr/0021-relational-contract-in-descriptions.md)), minimal-input launch scenarios ([ADR 0029](adr/0029-fk-model-scenarios-and-history-mappings.md)), one Dataflow job for the whole model ([ADR 0030](adr/0030-single-job-relational-generation.md)), referential integrity by construction — joint key tuples, IPF-fitted weights, `fk.orphan` BLOCKER gate ([ADR 0031](adr/0031-joint-fk-key-draws.md)) — plus pool-ladder integrity at 10M scale ([ADR 0033](adr/0033-pool-ladder-integrity-at-scale.md)). R6 acceptance pair: PK 1.0, **0 orphans on 10M child rows**, `copy_fraction` 0.

**Shipped next (v0.3.0, 2026-09)** — the relational follow-through became its own wave: a PK that contains an FK cannot be drawn at random ([ADR 0035](adr/0035-pk-capacity-fk-bound-members.md)), so a child is generated FROM its parent's landed keys with the source's measured fan-out — ratio, key uniqueness and referential integrity by construction ([ADR 0036](adr/0036-parent-driven-fanout-generation.md)); a child may have several parents, each enforced edge taking one of five roles and its own DAG path, so star, diamond, tree, chain, forest and grandparent shapes all generate from one model ([ADR 0037](adr/0037-multi-parent-children.md)); and a declared `pk:` the full source disproves adjusts the effective model with a loud banner instead of refusing the launch ([ADR 0038](adr/0038-measured-conflicts-adjust-the-model.md)). Laptop-proven (unit + DirectRunner); **Dataflow acceptance for this path is still open** — it is the open box in ADRs 0036–0038.

**Built next (unreleased, the config-record-model-launch release)** — laptop-proven, **Dataflow and Composer acceptance still open** (RUN_PLAYBOOK §2d, §2e, §2f): every generator setting has one default in `generator.yaml`, a sparse `config_uri` file wins over flags and DAG params, and a Composer env overlay sits between the two ([ADR 0043](adr/0043-generator-config.md), revised 2026-10-26); `validation_runs` records what generated each row, and the evaluator reads it ([ADR 0044](adr/0044-generation-record.md)); `tables: all` generates every enabled table of a model in batch jobs that never split a component, from one generation DAG with an explicit and a `tables=all` branch ([ADR 0045](adr/0045-whole-model-launches.md), D6 revised 2026-10-26), where a failed table fails itself and its component, not its batch job, and the run fails from the tables' `validation_runs` rows (D6 revised 2026-10-31).

**Remaining themes**:
- **Relational follow-through** — the M4 Dataflow acceptance launch for ADRs 0036–0038; transcribe the full production-shaped model into `config/relationships/`; level-parallel scheduling; ADR 0033's next cold-launch gate; CPU/GPU worker split for the generate stage (10M: ~9 busy GPU-minutes of 272 billed). The co-partitioned join for parents beyond the 100k key cap is no longer the plan for a **driven** child — the fan-out keys it instead (ADR 0036), and ADR 0037 uses a co-partitioned `CoGroupByKey` for conditional edges; the join survives only as the documented escape hatch for a shape the fan-out cannot key.
- **`b5_nemo_safe_synthesizer` (ADR 0054)** — a fine-tuned row model as an opt-in engine: NVIDIA NeMo Safe Synthesizer fits a LoRA adapter once per table in a stage of the DAG and the job's vLLM server writes the rows. Built and proved on the local stack with a real model (first readings: [`docs/designs/2026-12-11-b5-nemo-safe-synthesizer.md`](designs/2026-12-11-b5-nemo-safe-synthesizer.md)). **Open: everything on CUDA** — the NeMo worker image built on the real base image, a fit on an L4 or an A100 (and on a T4 in float16), the image's vLLM serving a NeMo adapter, and a Dataflow launch (tiers `B5S0`, `B5T4`, `B5T4w` on the personal project; RUN_PLAYBOOK §0c for the build workflow). Then: the copy readings of model-written text against the pool path, and whether identifier-like columns should stay with `b2_library`.
- **sdfb-evaluation (ADR 0041)** — the standalone evaluator (fidelity, privacy, integrity, diversity; four `evaluation_*` tables; a separate CPU job) is built and reviewed on a laptop. It ships in the generator's image and template and the generation DAG chains it, opt-in (ADR 0041's amendment of 2026-10-06). Open: the first build, launch and Airflow parse (design §11 criteria 5-14), then a DSG unit of its own.
- Evaluator holdout sizing for sources between 1× and 2× `reference_rows_limit` (privacy metrics read not_evaluated); decided 2026-10-26 to defer. Why: below 2× the limit the source has no room for a holdout the size of the reference sample beside it (below 1× the sample is the whole source and the holdout is empty), so the reference-based privacy metrics read not_evaluated with the reason (`|R|` and `|H|` differ) instead of failing; sizing the panel for that case is evaluator work, outside the one-DAG change.
- The thresholds gate reads PASSED for a run that landed nothing (found 2026-10-26, Ruling R11; not changed by the one-DAG change). Why: on a 37-row PK source, a 1,000-row FakeModelClient launch sends every row to the DLQ as `schema.batch` (each batch repeats a key drawn from the 37-value sample), and `schema.batch` is not a BLOCKER, so `validation_runs` says PASSED with `valid_count = 0`. A run with `valid_count == 0` and `num_rows_requested > 0` should read FAILED, or at least WARN. Open with it: how the real engines behave on a source this small is unverified (no Dataflow run yet), so a tiny-source launch may land few or no rows behind a PASSED. The pin to change with the fix is `packages/sdfb-tests/tests/unit/io/test_small_source_sample.py`. Narrowed on 2026-11-03: a column-level Pandera failure (no row index, so the whole micro-batch) is now `schema.column`, a BLOCKER, so a table that fails its contract wholesale reads FAILED_BLOCKER; row-level `schema.batch` losses stay as described here.
- A streaming generation service that keeps vLLM warm across requests, so a queue of launches pays the image pull and the vLLM ignition once; decided 2026-10-31 to keep out. Why: Dataflow has no persistent worker pool, every batch job pays both, and the amortisation knob is `launch.max_tables_per_job` (K, the tables per job), with the generation DAG's mapped `start_batch` under the parallel cap as the queue ([ADR 0045](adr/0045-whole-model-launches.md) D5). A warm, queue-fed service would be a streaming job, a different architecture.
- Re-launching only the failed tables of a whole-model launch. Why open: the `TABLE VERDICTS` banner of `fail_if_a_table_failed` names them ([ADR 0045](adr/0045-whole-model-launches.md) D6, revised 2026-10-31), but re-running them is a recipe today (an explicit launch per table, or a model copy with the others `enabled: false`; RUN_PLAYBOOK §2e step 12), not a DAG option.
- **Synthetic Platform GUI ([ADR 0042](adr/0042-self-hosted-platform-gui.md))** — a local-first TypeScript app under `gui/` (Cloud Run behind IAP optional) that reads evaluation, validation, source-stats and RAG data through named, read-only, bytes-capped BigQuery queries, with a complete mock mode. Its types are generated from the Python-side schemas; it is not part of the DSG donation.
- **Mode B validation pipeline** — GX 1.x Checkpoint + Soda Core scan (structural data quality); results to `synthetic_data_quality.*`, artifacts to GCS. Statistical fidelity and privacy are `sdfb-evaluation`, not Mode B.
- **Constrained-decoding fallback chain** — `outlines` / `lm-format-enforcer` for schema edge cases that beat vLLM's guided JSON.
- **Reference snapshot pattern** — cached parquet under `gs://{project}-dataflow/reference/{table}/sample.parquet` as a deterministic alternative to live SELECT.
- **PII allow-list** — mask / format-template sensitive columns before they touch embeddings or validation reports.
- **B.2 routing parity** — B.2 through the relational/constraint seams B.1 already has; head-to-head fidelity numbers to finalize the library lock.
- **CI gating** — Mode B checkpoint blocks PR merges; thresholds.yml is the source of truth.

**Explicit non-goals for M2**:
- Managed dashboard and data-quality services — Looker, Looker Studio / Data Studio, Dataplex ([ADR 0001](adr/0001-no-managed-gcp-services.md), narrowed by [ADR 0042](adr/0042-self-hosted-platform-gui.md): a self-hosted GUI that reads the project's BigQuery tables read-only is allowed).
- OpenLineage / Marquez / Dagster.
- External LLM APIs.

## M3 — production hardening

**Goal**: operations team can adopt without us.

- **IaC / Terraform** — buckets, datasets, secrets, IAM, AR repos.
- **Run metadata schema v2** — full audit trail, signed-URL report links, OpenLineage-compatible structure (without taking the OpenLineage dependency).
- **Multi-region** — at least `us-central1` parity with `europe-west3`.
- **Quota-aware autoscaling** — pipeline reads quota before requesting workers, fails gracefully.
- **B.1 / B.2 head-to-head report** — fidelity (read from `sdfb-evaluation`, ADR 0041), cost-per-1k-rows, throughput, suitability matrix per column shape.
- **B.3 candidates** — diffusion-based tabular or GAN-only engines if research warrants.
- **Documentation site** — render `docs/` as a static site (mdBook / Docusaurus); not in lieu of the markdown source.

## How milestones evolve

- Add new tasks to the relevant milestone's table; never silently move tasks between milestones.
- Add new locked decisions as ADRs under [`adr/`](adr/); don't sneak them into a memory file or a skill.
- When an "explicit non-goal" feels like a goal, open a discussion before changing the roadmap — and update the relevant ADR.
