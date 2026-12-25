# Design: synthetic BigQuery data with self-hosted LLMs on Dataflow

> **Status: ACCEPTED.** This page describes the design as built. For what the
> project does, read the [README](../README.md). To operate it, read
> [`DEPLOYMENT_PREREQUISITES.md`](DEPLOYMENT_PREREQUISITES.md),
> [`DDL_CONTRACT_GUIDE.md`](DDL_CONTRACT_GUIDE.md) and [`MODEL_LAYOUT.md`](MODEL_LAYOUT.md).
>
> **From a code comment to a decision.** The code cites decisions by number
> (`ADR 0036`). The docstring of the module names the section to read here, and
> [§9](#9-adr-reference-map) maps each number to its section and its record.

## 1. Architecture and the CPU/GPU split

**Claim: one Dataflow job reads a bounded sample, calls the GPU a bounded number of times and writes validated rows. Nothing leaves the project.**

![One Dataflow job: a Beam pipeline plans, generates and validates rows, a vLLM server on the GPU answers it, and BigQuery holds the source, the landing tables, the rejects and the summary](assets/diagrams/architecture-overview.svg)

- **The split is by stage, not by machine.** One worker pool runs the job. The
  CPU samples, validates and writes rows. The GPU builds text values and,
  optionally, embeddings.
- **No managed AI or data-quality service** serves the job
  ([ADR 0001](adr/0001-no-managed-gcp-services.md)). Inference runs inside a Beam `DoFn`.
- Reference rows are a live, bounded `SELECT` with a deterministic order ([ADR 0005](adr/0005-live-select-reference-data.md)), so a run is reproducible from its inputs.
- **The launcher also measures the full source** with aggregate queries: fan-out,
  key uniqueness and, on request, exact statistics. It does not copy those rows.
- **One image serves the launcher and the workers** ([ADR 0009](adr/0009-single-flex-template-image.md)).
  CI builds it ([ADR 0008](adr/0008-ci-driven-builds.md)) and Artifact Registry holds it
  ([ADR 0015](adr/0015-worker-image-via-artifact-registry.md)).
- **The same image and template run the evaluation** (§11). `docker/flex_entry.py`
  reads the parameter `sdfb_job` and starts the right job.
- All sinks use BigQuery `FILE_LOADS`: the job is batch-shaped.

Code: [`sdfb_beam/pipeline.py::build_pipeline`](../packages/sdfb-beam/src/sdfb_beam/pipeline.py).

## 2. Engines and the LLM as a distribution estimator

**Claim: the engine asks the LLM once which values a column can take, and then samples rows without it.**
The cost of the model grows with the number of text columns, not with the number
of rows ([ADR 0013](adr/0013-distribution-estimator-spine.md)).

![b1_rag and b2_library build value pools once per text column and sample every row without the model; b5 fine-tunes once per table and writes every row with the model](assets/diagrams/engines-overview.svg)

All engines implement `GenerationEngine` and reach the model through the
`ModelClient` Protocol ([ADR 0006](adr/0006-generation-engine-abc.md)). An engine
therefore runs in a test with no Beam, no GPU and no network. On an Apple Silicon
Mac, the production client runs against a local server ([ADR 0047](adr/0047-local-macos-inference-and-emulators.md)).

| Engine | How it works | Limit |
| :-- | :-- | :-- |
| `b1_rag` (default) | Finds typical rows in an exact vector index and puts them in the prompt. The index is our own, because the stored text must equal the embedded text byte for byte ([ADR 0017](adr/0017-custom-rag-layer-over-beam-ml-rag.md)). | It embeds only the columns that need it ([ADR 0019](adr/0019-rag-population-scoped-to-consumers.md)). |
| `b2_library` | Fits a tabular sampler once per worker. | It was built for `sdgx` (CTGAN), but the locked version cannot run. A NumPy sampler does the work (`b2_backend_fallback`). |
| `b5_nemo_safe_synthesizer` (opt-in) | NVIDIA NeMo Safe Synthesizer fine-tunes the base model once per table with LoRA ([ADR 0054](adr/0054-b5-nemo-safe-synthesizer.md)). | It is the exception to the claim: the model writes every row. Keys still come from the `b2_library` code. |

Each run logs one `generation_plan` line with the strategy of every column.

**The b5 fit is a stage of the DAG.** An engine is built once per SDK process, so a
fit in `setup()` would train the same table once per vCPU.

![Each table has one fit branch; generation waits for every fit, and the vLLM server loads the adapters from Cloud Storage](assets/diagrams/b5-fit-stage.svg)

A hash of the fit's inputs names the adapter, so a repeated launch trains nothing.
When a fit fails, only its own table fails.

**Row documents.** `--rag_row_docs_limit` sets how many reference rows `b1_rag`
embeds (default 1,024). The writer and the reader use the same first N rows.
[`RUN_PLAYBOOK.md` §6e](RUN_PLAYBOOK.md#6e---rag_row_docs_limit-b1-row-documents) explains each case.

Code: [`engines/base.py`](../packages/sdfb-core/src/sdfb_core/engines/base.py),
[`b1_rag/`](../packages/sdfb-core/src/sdfb_core/engines/b1_rag),
[`b2_library/`](../packages/sdfb-core/src/sdfb_core/engines/b2_library),
[`b5_nemo_safe_synthesizer/`](../packages/sdfb-core/src/sdfb_core/engines/b5_nemo_safe_synthesizer),
[`dofns/adapters.py`](../packages/sdfb-beam/src/sdfb_beam/dofns/adapters.py),
[`packages/sdfb-nemo/`](../packages/sdfb-nemo).

## 3. Serving: a vLLM server owned by the engine

**Claim: each worker runs one vLLM server, which the first model call starts and sizes to the GPU it finds.**
[ADR 0014](adr/0014-vllm-model-client-owns-server.md) records it, and amends [ADR 0011](adr/0011-adopt-beam-vllm-model-handler.md).

![The first model call copies the weights, starts the vLLM server and waits for it; later calls only send requests](assets/diagrams/vllm-start-sequence.svg)

- **Weights come from Cloud Storage**, never from a model hub at run time.
  [ADR 0002](adr/0002-gemma-4-model-shortlist.md) lists the models.
- **Each request carries the JSON schema of its column** in `response_format`
  ([vLLM structured outputs](https://docs.vllm.ai/en/latest/usage/structured_outputs.html)).
- **The pool prompt of a column is the same bytes in every round**, so vLLM reuses it
  ([automatic prefix caching](https://docs.vllm.ai/en/latest/features/automatic_prefix_caching.html)).
- **Extra server flags** come from `serving.vllm_server_args`. A server that exits with
  them starts once more without them ([ADR 0050](adr/0050-llm-requests-sized-and-observable.md)).

**One registry decides what a launch serves with**
([ADR 0055](adr/0055-serving-compatibility-registry.md)). It never replaces the
model. A dtype, context or GPU that cannot work changes to the nearest one that
can, and the launch logs `serving_adjusted`.

| Who reads the registry | What it decides |
| :-- | :-- |
| Composer DAG, from a generated copy | the worker machine and its GPU |
| Launcher | the GPU and the dtype in the config |
| Model client on the worker | the longest context the checkpoint allows |

### Why not `apache_beam.ml.inference.vllm_inference`

**Claim: Beam's handlers need every prompt before inference starts. Here, each answer decides the next prompt, and a Beam graph has no loop.**

![The engine sends a prompt, keeps the new values in the right format and asks again until the pool is full; then it samples rows without the model](assets/diagrams/pool-loop.svg)

| | [Beam `vllm_inference`](https://beam.apache.org/releases/pydoc/current/apache_beam.ml.inference.vllm_inference.html) | `VLLMModelClient` |
| :-- | :-- | :-- |
| **Data in the inference step** | a `PCollection` of prompts | none: the engine calls the model inside `generate_batch()` |
| **Request arguments** | one `inference_args` for every element | a schema and a sampling level per call |
| **Number of calls** | one per element | bounded per text column |
| **Server start** | in `load_model()`, on every worker | on the first call, so stored pools need no server |
| **GPU memory and dtype** | the flags the caller passes | fitted to the free memory, and checked against the GPU |

Both start the same vLLM server, so both get continuous batching, PagedAttention
and prefix caching. Use Beam's handler when the prompts are the data: to classify,
summarize or extract from each element. The price of our client is its lifecycle
code and the loss of the `RunInference` metrics.

Code: [`handlers/vllm_client.py`](../packages/sdfb-beam/src/sdfb_beam/handlers/vllm_client.py),
[`compatibility/registry.yaml`](../packages/sdfb-core/src/sdfb_core/compatibility/registry.yaml),
[`b1_rag/engine.py::_pool_llm_yield`](../packages/sdfb-core/src/sdfb_core/engines/b1_rag/engine.py).

## 4. Relational generation

**Claim: the job generates a child table from the landed keys of its parent. The ratio, the key uniqueness and the referential integrity hold by construction.**

One job generates a whole connected component of the relationship model, parents
first ([ADR 0030](adr/0030-single-job-relational-generation.md)). The landing table
and one flag decide which tables join ([ADR 0029](adr/0029-fk-model-scenarios-and-history-mappings.md), §8).
Versioned YAML declares the structure, never a table description
([ADR 0032](adr/0032-relationships-as-config.md), which supersedes [ADR 0021](adr/0021-relational-contract-in-descriptions.md)).

### 4.1 Children from parent keys

![Parent-driven fan-out](designs/assets/fanout-generation.png)

*Left: the parent keys and the source's children-per-parent histogram give the size of a child table. Right: random draws inside one parent key collide, and draws without replacement never do.*

- **The size is derived, not requested** ([ADR 0036](adr/0036-parent-driven-fanout-generation.md)).
  The histogram includes parents with no children.
- **A primary key that contains a foreign key is unique within each parent key**, so
  the draw is made per parent key. A preflight compares the keys the model can
  produce with the rows asked for ([ADR 0035](adr/0035-pk-capacity-fk-bound-members.md)).
- **Requests are sized by rows.** Small families share a request, and a large family
  is split over several. The rows are the same either way.

Code: [`engines/fanout.py`](../packages/sdfb-core/src/sdfb_core/engines/fanout.py),
[`pipeline.py::_fanout_requests`](../packages/sdfb-beam/src/sdfb_beam/pipeline.py).

### 4.2 Several parents: every edge gets a role

Stars, diamonds, trees, forests, 1:1 chains and a child that reaches both its parent and its grandparent all generate from one declared model ([ADR 0037](adr/0037-multi-parent-children.md)).

![Star, diamond and grandparent shapes: one driving edge per child, and an independent, conditional or implied role for each other edge](assets/diagrams/relationship-shapes.svg)

*Arrows go from a child to its parent. The letters are the primary key.*

The columns and the graph decide the role. Nobody declares it.

| Role | When | What the child gets |
| :-- | :-- | :-- |
| `driving` | marked `drives: true`, or chosen by the launcher, which logs its choice | its rows, one family per parent key |
| `implied` | the driving parent already carries these columns | a copy: no data moves |
| `conditional` | shares a column with the driving edge | the other columns, from the parent rows with the shared value |
| `independent` | shares no column with the driving edge | a whole key, drawn from a pool |
| `external` | the parent is a landed table outside the model | a whole key, drawn from that table |

![Candidate cap vs wrapping](designs/assets/multi-parent-candidate-cap.png)

*A conditional edge keeps at most `--fk_candidate_cap` candidates per shared value (default 64). The list is cut only when the source has more.*

Code: [`contracts/relationships.py::RelationshipRegistry`](../packages/sdfb-core/src/sdfb_core/contracts/relationships.py),
[`pipeline.py::_conditional_candidates`](../packages/sdfb-beam/src/sdfb_beam/pipeline.py).

### 4.3 Key tuples are drawn jointly

![Measured orphan rate vs the per-column bound](designs/assets/fk-orphan-rate.png)

*Separate draws per key column orphan more rows than no enforcement at all. Draws of whole observed keys orphan none.*

An `independent` or `external` edge draws whole keys that exist in the parent,
with weights that also keep each column's distribution
([ADR 0031](adr/0031-joint-fk-key-draws.md)). A check then compares each drawn key with
the keys of the parent. Keys from the driving edge are copies and need no check. An
orphan goes to the DLQ as `fk.orphan` and does not land. The blocker gate (§7) does
not count this rule today.

Code: [`engines/fk_keys.py::FkKeyPool`](../packages/sdfb-core/src/sdfb_core/engines/fk_keys.py),
[`dofns/fk_integrity.py`](../packages/sdfb-beam/src/sdfb_beam/dofns/fk_integrity.py).

### 4.4 When the source disproves the model

The launch measures each declared primary key on the full source. When a key is
not unique there, the launch drops it for this run and prints `MODEL ADJUSTED` with
the YAML to paste back. `--on_model_conflict=stop` stops the launch instead
([ADR 0038](adr/0038-measured-conflicts-adjust-the-model.md)). A model that
contradicts itself always stops. The launch also prints how many rows each table
will get, and why ([ADR 0039](adr/0039-row-projection-before-the-graph.md)).

Code: [`contracts/model_adjustment.py`](../packages/sdfb-core/src/sdfb_core/contracts/model_adjustment.py),
[`contracts/row_projection.py`](../packages/sdfb-core/src/sdfb_core/contracts/row_projection.py).

### 4.5 Whole-model launches

**Claim: `launch.tables: all` generates every enabled table of a model. A table that fails takes only its own component with it.**

![The planner puts whole components into batch jobs; each table gets its own verdict in validation_runs, and a DAG task fails and names the tables that did not pass](assets/diagrams/batch-verdicts.svg)

- **A batch never splits a component.** The planner fills batches of at most
  `launch.max_tables_per_job` tables ([ADR 0045](adr/0045-whole-model-launches.md)).
- **A batch job ends `DONE`** even when a table fails. The verdict is in `validation_runs`:
  `PASSED`, `FAILED_BLOCKER`, `FAILED_NO_ROWS` or `FAILED_PREFLIGHT`, with the reason.
- **The DAG reports at the end.** `fail_if_a_table_failed` fails the DAG run and names
  each table that did not pass.
- **An explicit launch still fails its job** when a table fails.

Code: [`launch/batches.py::plan_batches`](../packages/sdfb-core/src/sdfb_core/launch/batches.py),
[`cli/run_pipeline.py::_prep_relational_specs`](../packages/sdfb-beam/src/sdfb_beam/cli/run_pipeline.py),
[`composer/sdfb_batches.py`](../composer/sdfb_batches.py).

### 4.6 A tuple that drives a grandchild keeps one value per key

**Claim: when a non-key tuple of a parent drives a grandchild, each parent row gets its own tuple.**
Without this rule, two parent rows can draw the same tuple, and the grandchild
loses parent keys. The launch measures whether the tuple is unique per primary key
in the source, and logs `candidate_key_adopted` or `candidate_key_rejected`. After
adoption, the engine sets one column of the tuple from the row number, by a keyed
permutation. `fk_parent_key_collapse` reports the keys lost per edge
([ADR 0046](adr/0046-driving-key-candidate-keys.md)).

Code: [`engines/candidate_keys.py::CandidateKeyEncoder`](../packages/sdfb-core/src/sdfb_core/engines/candidate_keys.py).

## 5. Fidelity, value pools and constraints

**Claim: numeric and temporal values are drawn where the source is dense, not uniformly across its range.**

![Inverse transform sampling through the 11-point decile vector](designs/assets/stats-inverse-cdf.png)

*Uniform sampling flattens a skewed column; sampling through its quantiles keeps the shape.*

The method is inverse transform sampling through a piecewise-linear CDF
([ADR 0022](adr/0022-stats-driven-generation.md)). The engines use a different
number of points: `b1_rag` uses every value of the sorted sample, and `b2_library`
uses 11 deciles, as in the figure.

- **Categories** come from the measured frequencies. The engine never invents one
  ([ADR 0025](adr/0025-marginal-fidelity-by-construction.md), refined by
  [ADR 0026](adr/0026-measurement-first-mask-integrity.md) and [ADR 0027](adr/0027-verified-wave4-operational-integrity.md)).
- **Identifiers** follow the shape of the source and never reach the model.
- **Text pools** are the only model output of `b1_rag` and `b2_library`. Columns build
  in parallel ([ADR 0018](adr/0018-parallel-batched-freetext-pools.md)), and later
  runs reuse a stored pool ([ADR 0020](adr/0020-freetext-pools-as-persisted-artifact.md)).
- **A pool rejects values that exist in the source**, not only in the sample
  ([ADR 0023](adr/0023-source-domain-pool-rejection.md)).
- **The request size follows what the pool still needs**
  ([ADR 0033](adr/0033-pool-ladder-integrity-at-scale.md), [ADR 0050](adr/0050-llm-requests-sized-and-observable.md)).
- **Prompt constraints** come from the DDL contract ([ADR 0024](adr/0024-structured-prompt-constraint-templates.md)).
  A router sends to the model only those that sampling cannot satisfy
  ([ADR 0028](adr/0028-constraint-router-relational-plan.md)). Examples:
  [`DDL_CONTRACT_GUIDE.md`](DDL_CONTRACT_GUIDE.md).

**The columns of a row belong together** on `b1_rag`. `generation.row_structure`
has two values. Both were compared on the local stack, not yet on Dataflow
([ADR 0048](adr/0048-row-coherent-sampling.md)):

| Value | Effect |
| :-- | :-- |
| `coupled` (default) | One Gaussian copula links the columns. The engine computes a column that is a function of others, and NULLs that appear together stay together. |
| `independent` | Each column is drawn alone. The columns are right, the rows are not. |

A value from a text pool is still drawn independently of its row.

Code: [`b1_rag/_fidelity.py::ColumnSampler`](../packages/sdfb-core/src/sdfb_core/engines/b1_rag/_fidelity.py),
[`engines/joint/`](../packages/sdfb-core/src/sdfb_core/engines/joint/),
[`stats/source_stats.py`](../packages/sdfb-core/src/sdfb_core/stats/source_stats.py).

## 6. Throughput

**Claim: the time of a job goes to CPU generation and shuffle, not to the GPU.**

![Where time went](designs/assets/throughput-where-time-went.png)

*Stored pools remove only the pool branch. CPU generation and the uniqueness shuffle dominate both jobs.*

This measurement led to three rules ([ADR 0034](adr/0034-generation-throughput-single-barrier-shared-engines.md)):

- Exact uniqueness shuffles full rows **once**.
- A worker process builds one engine per table, and every `DoFn` instance shares it.
- A launch that names its worker count keeps it: the autoscaler gets that number as both limits.

`sdk_containers: multi`, the default, runs one Python process per vCPU. All of them share one vLLM server.

Code: [`dofns/uniqueness.py`](../packages/sdfb-beam/src/sdfb_beam/dofns/uniqueness.py),
[`dofns/generate.py::GenerateRecordsDoFn`](../packages/sdfb-beam/src/sdfb_beam/dofns/generate.py).

## 7. Validation and the dead-letter queue

**Claim: no row is dropped silently. Every rejection has a reason you can query, and the summary row lands even when the run fails.**

![Generated rows pass foreign key, record, batch and uniqueness checks; valid rows land, rejected rows go to the DLQ, and the blocker gate runs after the load commits](assets/diagrams/validation-lines.svg)

1. **Foreign keys.** Every key drawn from a pool exists in its parent (§4.3).
2. **Pydantic.** Each record matches the DDL and the types of the landing table.
3. **Pandera.** Each batch of 1,000 to 10,000 rows matches the table schema.
4. **Uniqueness.** No duplicate row, primary key or identity value.

The code and the articles number these lines differently: the foreign key check
came last, as line 4.

- **The landing table can type a column differently from the source.** A value it cannot
  hold goes to the DLQ as `schema.landing_type`. One such value in a load would
  fail the whole job.
- **The blocker gate** compares the share of blocker failures with a budget per
  environment in [`config/thresholds.yml`](../config/thresholds.yml): 20 % in dev, 5 % in uat, 1 % in prd.
- **The job does not check for copied source rows.** The pool filter (§5) prevents
  copied text. The evaluation (§11) and the post-run probes measure what landed.

Code: [`dofns/validate_record.py`](../packages/sdfb-beam/src/sdfb_beam/dofns/validate_record.py),
[`dofns/pandera_batch.py`](../packages/sdfb-beam/src/sdfb_beam/dofns/pandera_batch.py),
[`validation/landing_type.py`](../packages/sdfb-core/src/sdfb_core/validation/landing_type.py),
[`validation/summary.py`](../packages/sdfb-core/src/sdfb_core/validation/summary.py).

### 7.1 The generation record

**Claim: a `validation_runs` row says what generated it: the job, the code version and the whole resolved config.**

The launcher writes 14 columns beside the summary, once per table. They name
the Dataflow job, the generator version and the relationship model. They also hold
a JSON snapshot of the config. The snapshot
is itself a valid `--config_uri` file. The evaluator and the GUI read this record
instead of the logs. A table without the columns still gets its summary row, and a
warning (`generation_record_degraded`) gives the `bq update` that adds them
([ADR 0044](adr/0044-generation-record.md)).

Code: [`sdfb_core/record.py`](../packages/sdfb-core/src/sdfb_core/record.py),
[`pipeline.py::_BuildValidationRunDoFn`](../packages/sdfb-beam/src/sdfb_beam/pipeline.py).

### 7.2 What a job records of its model side

**Claim: two optional tables record the adapters, their fits and the model server of a job that fine-tunes. No failure there can stop the job.**

![Requests are counted where they are made, a thread of its own reads the server and the GPU, and the end of the bundle joins them into one row](assets/diagrams/telemetry-serving-rows.svg)

| Table | One row per | It holds |
| :-- | :-- | :-- |
| `adapter_fits` | table and job | the adapter's shape, its fit and loss curve, and whether this job trained or reused it |
| `serving_telemetry` | generation bundle and worker process | requests and tokens, records drawn and refused, the server's latency histograms, the GPU |

- **The tables stand beside `validation_runs`,** and no flag names them. A missing one
  costs one WARNING at launch (`telemetry_table_skipped`).
- **Generation never waits for a fit's row.** The row is built behind a shuffle and
  loaded best effort.
- **A serving row holds gains.** Sum the rows, and take the maximum of the peaks.
- **The server's numbers belong to a worker, not to a table.** vLLM labels them by the
  base model.

Decision: [ADR 0056](adr/0056-model-side-telemetry.md). Code:
[`sdfb_core/telemetry.py`](../packages/sdfb-core/src/sdfb_core/telemetry.py),
[`dofns/telemetry.py`](../packages/sdfb-beam/src/sdfb_beam/dofns/telemetry.py),
[`handlers/serving_meter.py`](../packages/sdfb-beam/src/sdfb_beam/handlers/serving_meter.py).

## 8. Configuration

Relational structure is configuration, in [`config/relationships/*.yaml`](../config/relationships/README.md) ([ADR 0032](adr/0032-relationships-as-config.md)).

![What each scenario generates](designs/assets/relationships-scenarios.png)

*One model, four launches: the landing table and one flag decide which tables a launch generates and which edges draw keys.*

![enabled vs enforced](designs/assets/relationships-flags.png)

*`enabled: false` on a table removes it from the graph, with anything that reached the model only through it. `enforced: false` on an edge keeps the table and stops drawing keys through that edge.*

**Every other setting has one default, in [`config/generator.yaml`](../config/generator.yaml)**
([ADR 0043](adr/0043-generator-config.md)). A key takes the value of the highest layer that sets it:

| Launch | Highest to lowest |
| :-- | :-- |
| Command line | flag, `generator.yaml` |
| Command line with `--config_uri` | config file, flag, `generator.yaml` |
| Composer DAG | config file, trigger value, `sdfb_env.yaml`, `generator.yaml` |

- **A config file holds only the keys it changes.** The launcher logs `config_resolved`,
  and one `config_override` warning per flag that the file replaced.
- **The DAG passes only the keys that differ** from its own `generator.yaml`. When that
  file is not the one in the image, the launcher logs `generator_defaults_mismatch`.
- **A setting that shapes stored data is part of the key of that store.** A run never
  reads statistics, embeddings or pools made with another value of it.

| What | Where |
| :-- | :-- |
| Tables, keys and edges | `config/relationships/*.yaml` |
| Tables of a launch, source and rows per table | `launch.*`, and `source_table` and `num_rows` in the model (§4.5) |
| GPU, dtype, context | `serving.*`, checked against the registry (§3) |
| Failure budgets | [`config/thresholds.yml`](../config/thresholds.yml) (§7) |
| Constraints of a column | the DDL contract of the table (§5) |
| Models and their licences | [`config/models.yml`](../config/models.yml), for reference: no code reads it at run time |

Code: [`config/resolve.py::resolve`](../packages/sdfb-core/src/sdfb_core/config/resolve.py),
[`config/salt.py::settings_salt`](../packages/sdfb-core/src/sdfb_core/config/salt.py),
[`composer/sdfb_batches.py::launch_overrides`](../composer/sdfb_batches.py).

## 9. ADR reference map

Decision records live in the source repository. Each row links the section that
summarizes the decision and the full record.

<!-- adr-map:start -->
| ADR | Section | Decision record |
| :-- | :-- | :-- |
| 0001 | [§1 Architecture](#1-architecture-and-the-cpugpu-split) | [No managed GCP services in the serving path](adr/0001-no-managed-gcp-services.md) |
| 0002 | [§3 Serving](#3-serving-a-vllm-server-owned-by-the-engine) | [Open-weight model shortlist](adr/0002-gemma-4-model-shortlist.md) |
| 0003 | [§1 Architecture](#1-architecture-and-the-cpugpu-split) | [Private container registry (withdrawn)](adr/0003-jfrog-image-registry.md) |
| 0004 | [§1 Architecture](#1-architecture-and-the-cpugpu-split) | [Dataflow region](adr/0004-europe-west3-region.md) |
| 0005 | [§1 Architecture](#1-architecture-and-the-cpugpu-split) | [Live SELECT for reference rows](adr/0005-live-select-reference-data.md) |
| 0006 | [§2 Engines](#2-engines-and-the-llm-as-a-distribution-estimator) | [`GenerationEngine` ABC and `ModelClient` Protocol](adr/0006-generation-engine-abc.md) |
| 0007 | [§9 ADR reference map](#9-adr-reference-map) | [One source of truth across docs and code](adr/0007-dry-documentation-policy.md) |
| 0008 | [§1 Architecture](#1-architecture-and-the-cpugpu-split) | [Images are built in CI](adr/0008-ci-driven-builds.md) |
| 0009 | [§1 Architecture](#1-architecture-and-the-cpugpu-split) | [One image for launcher and workers](adr/0009-single-flex-template-image.md) |
| 0010 | [§2 Engines](#2-engines-and-the-llm-as-a-distribution-estimator) | [Local smoke test on Apple Silicon (superseded by 0047)](adr/0010-m4-local-smoke-mlx.md) |
| 0011 | [§3 Serving](#3-serving-a-vllm-server-owned-by-the-engine) | [Adopt Beam's vLLM handler (amended by 0014)](adr/0011-adopt-beam-vllm-model-handler.md) |
| 0012 | [§1 Architecture](#1-architecture-and-the-cpugpu-split) | [Image build under network constraints (withdrawn)](adr/0012-enterprise-image-build.md) |
| 0013 | [§2 Engines](#2-engines-and-the-llm-as-a-distribution-estimator) | [The LLM as a distribution estimator](adr/0013-distribution-estimator-spine.md) |
| 0014 | [§3 Serving](#3-serving-a-vllm-server-owned-by-the-engine) | [The model client owns the vLLM server](adr/0014-vllm-model-client-owns-server.md) |
| 0015 | [§1 Architecture](#1-architecture-and-the-cpugpu-split) | [Worker image in Artifact Registry](adr/0015-worker-image-via-artifact-registry.md) |
| 0016 | [§1 Architecture](#1-architecture-and-the-cpugpu-split) | [Images on Cloud Build](adr/0016-personal-gcp-cloud-build.md) |
| 0017 | [§2 Engines](#2-engines-and-the-llm-as-a-distribution-estimator) | [Own retrieval layer instead of `apache_beam.ml.rag`](adr/0017-custom-rag-layer-over-beam-ml-rag.md) |
| 0018 | [§5 Fidelity](#5-fidelity-value-pools-and-constraints) | [Batched, parallel free-text pool builds](adr/0018-parallel-batched-freetext-pools.md) |
| 0019 | [§2 Engines](#2-engines-and-the-llm-as-a-distribution-estimator) | [Embedding population scoped to its consumers](adr/0019-rag-population-scoped-to-consumers.md) |
| 0020 | [§5 Fidelity](#5-fidelity-value-pools-and-constraints) | [Free-text pools as a persisted artifact](adr/0020-freetext-pools-as-persisted-artifact.md) |
| 0021 | [§4 Relational generation](#4-relational-generation) | [Relational contract in column descriptions (superseded by 0032)](adr/0021-relational-contract-in-descriptions.md) |
| 0022 | [§5 Fidelity](#5-fidelity-value-pools-and-constraints) | [Source table statistics as a generation input](adr/0022-stats-driven-generation.md) |
| 0023 | [§5 Fidelity](#5-fidelity-value-pools-and-constraints) | [Pools reject against the full source domain](adr/0023-source-domain-pool-rejection.md) |
| 0024 | [§5 Fidelity](#5-fidelity-value-pools-and-constraints) | [Structured prompt-constraint templates](adr/0024-structured-prompt-constraint-templates.md) |
| 0025 | [§5 Fidelity](#5-fidelity-value-pools-and-constraints) | [Marginal fidelity by construction](adr/0025-marginal-fidelity-by-construction.md) |
| 0026 | [§5 Fidelity](#5-fidelity-value-pools-and-constraints) | [Measurement first, then mask integrity](adr/0026-measurement-first-mask-integrity.md) |
| 0027 | [§5 Fidelity](#5-fidelity-value-pools-and-constraints) | [Verification cycle and operational integrity](adr/0027-verified-wave4-operational-integrity.md) |
| 0028 | [§5 Fidelity](#5-fidelity-value-pools-and-constraints) | [Constraint router and relational plan](adr/0028-constraint-router-relational-plan.md) |
| 0029 | [§4 Relational generation](#4-relational-generation) | [Launch scenarios for a relationship model](adr/0029-fk-model-scenarios-and-history-mappings.md) |
| 0030 | [§4 Relational generation](#4-relational-generation) | [Single-job relational generation](adr/0030-single-job-relational-generation.md) |
| 0031 | [§4 Relational generation](#4-relational-generation) | [Joint foreign-key draws](adr/0031-joint-fk-key-draws.md) |
| 0032 | [§8 Configuration](#8-configuration) | [Relationships are configuration](adr/0032-relationships-as-config.md) |
| 0033 | [§5 Fidelity](#5-fidelity-value-pools-and-constraints) | [Pool-ladder integrity at scale](adr/0033-pool-ladder-integrity-at-scale.md) |
| 0034 | [§6 Throughput](#6-throughput) | [One barrier, shared engines](adr/0034-generation-throughput-single-barrier-shared-engines.md) |
| 0035 | [§4 Relational generation](#4-relational-generation) | [Key capacity counts foreign-key-bound members](adr/0035-pk-capacity-fk-bound-members.md) |
| 0036 | [§4 Relational generation](#4-relational-generation) | [Parent-driven fan-out generation](adr/0036-parent-driven-fanout-generation.md) |
| 0037 | [§4 Relational generation](#4-relational-generation) | [Multi-parent children](adr/0037-multi-parent-children.md) |
| 0038 | [§4 Relational generation](#4-relational-generation) | [Measured conflicts adjust the model](adr/0038-measured-conflicts-adjust-the-model.md) |
| 0039 | [§4 Relational generation](#4-relational-generation) | [Row projection before the graph](adr/0039-row-projection-before-the-graph.md) |
| 0040 | [§9 ADR reference map](#9-adr-reference-map) | [Publishing this design to the Dataflow Solution Guides](adr/0040-dsg-donation-golden-source-sync.md) |
| 0041 | [§11 Evaluation (sdfb-evaluation)](#11-evaluation-sdfb-evaluation) | [Evaluation is a standalone package and a separate job](adr/0041-evaluation-standalone-package.md) |
| 0042 | [§12 Platform GUI](#12-platform-gui) | [A self-hosted GUI; managed dashboards stay out](adr/0042-self-hosted-platform-gui.md) |
| 0043 | [§8 Configuration](#8-configuration) | [Generator config: a typed model, a catalogue, file wins](adr/0043-generator-config.md) |
| 0044 | [§7 Validation and the dead-letter queue](#7-validation-and-the-dead-letter-queue) | [The generation record](adr/0044-generation-record.md) |
| 0045 | [§4 Relational generation](#4-relational-generation) | [Whole-model launches](adr/0045-whole-model-launches.md) |
| 0046 | [§4 Relational generation](#4-relational-generation) | [A driving tuple is a candidate key of its owner](adr/0046-driving-key-candidate-keys.md) |
| 0047 | [§3 Serving](#3-serving-a-vllm-server-owned-by-the-engine) | [A local Apple Silicon stack: the production client over vllm-metal, BigQuery and GCS emulators](adr/0047-local-macos-inference-and-emulators.md) |
| 0048 | [§5 Fidelity](#5-fidelity-value-pools-and-constraints) | [The columns of a row are drawn together](adr/0048-row-coherent-sampling.md) |
| 0050 | [§5 Fidelity](#5-fidelity-value-pools-and-constraints) | [What `b1_rag` asks the model is measurable, a pool round is sized from what the pool misses, and the server takes flags from the config](adr/0050-llm-requests-sized-and-observable.md) |
| 0051 | [§11 Evaluation (sdfb-evaluation)](#11-evaluation-sdfb-evaluation) | [A generation records how it produced each column, and the evaluation reads it](adr/0051-column-routes-on-record.md) |
| 0054 | [§2 Engines](#2-engines-and-the-llm-as-a-distribution-estimator) | [NeMo Safe Synthesizer fine-tunes a base model once per table, inside the job, and the job's vLLM server writes the rows (`b5_nemo_safe_synthesizer`)](adr/0054-b5-nemo-safe-synthesizer.md) |
| 0055 | [§3 Serving](#3-serving-a-vllm-server-owned-by-the-engine) | [One compatibility registry decides what a launch serves with: the model stays, and the dtype, the context and the GPU give way](adr/0055-serving-compatibility-registry.md) |
| 0056 | [§7 Validation and the dead-letter queue](#7-validation-and-the-dead-letter-queue) | [A job records its adapters, their fits and its model server](adr/0056-model-side-telemetry.md) |
| 0057 | [§10 Figure provenance](#10-figure-provenance) | [Diagrams are draw.io or D2 with official icons, and documents are short plain English](adr/0057-diagrams-and-plain-english.md) |
<!-- adr-map:end -->

## 10. Figure provenance

Every figure has a source in the repository, and this page types no measured number of its own.

| Figure | Source | Kind |
| :-- | :-- | :-- |
| `assets/diagrams/*.svg` | the `.drawio` or `.d2` file of the same name, rendered by `scripts/doc/render_diagrams.py` ([ADR 0057](adr/0057-diagrams-and-plain-english.md)) | architecture, flow, sequence |
| `designs/assets/fanout-generation.png` | `scripts/doc/make_fanout_figures.py` | concept, seeded |
| `designs/assets/multi-parent-candidate-cap.png` | `scripts/doc/make_multi_parent_figures.py` | concept |
| `designs/assets/fk-orphan-rate.png` | `scripts/doc/make_fk_integrity_figures.py` | evidence (`MEASURED` block) |
| `designs/assets/stats-inverse-cdf.png` | `scripts/doc/make_source_stats_figures.py` | concept |
| `designs/assets/throughput-where-time-went.png` | `scripts/doc/make_throughput_figures.py` | evidence (`MEASURED` block) |
| `designs/assets/relationships-scenarios.png` | `scripts/doc/make_relationships_figures.py` | concept |
| `designs/assets/relationships-flags.png` | `scripts/doc/make_relationships_figures.py` | concept, one panel per mode |
| `designs/assets/eval-levels.png`, `designs/assets/eval-noise-floor.png` | `scripts/doc/make_eval_figures.py` | concept |

## 11. Evaluation (sdfb-evaluation)

**Claim: a separate CPU job scores the landed tables against the full source. It never fails the generation run.**

![One Flex Template starts a generation job on GPU workers or an evaluation job on CPU workers; the evaluation reads the landing and source tables and writes the evaluation tables](assets/diagrams/evaluation-job.svg)

![Seven levels, each a unit of the data](designs/assets/eval-levels.png)

*Concept figure, no data.*

A metric belongs to one level, from a cell to a whole launch, and to one family:
fidelity, privacy, integrity or diversity.

![The same KS value is noise at 1,000 rows and an effect at a million](designs/assets/eval-noise-floor.png)

*Concept figure, a seeded simulation, not a measurement of a run.*

- **A metric fails only above its threshold and above its noise floor.** The floor is
  the sampling noise at that number of rows. There are no p-values.
- **Each metric has a baseline:** the score of a perfect copy of the reference sample.
- **Privacy metrics compare with a holdout.** Rows that match the sample more often
  than the holdout point to copies.
- **Literal values are stored only for common ones:** at most 50 distinct values, each
  seen 10 times or more. The others are keyed hashes.
- **The package stands alone.** It imports no generator package, and golden files keep
  both sides equal ([ADR 0041](adr/0041-evaluation-standalone-package.md)).

The generation DAG starts the evaluation unless `run_evaluation` is false. A second
DAG evaluates a run that has already landed. Both read the generation record (§7.1)
to find the tables and the settings.

To run it, and for its status on Google Cloud, read its
[README](../packages/sdfb-evaluation/README.md). For every metric, read the
[design document](designs/2026-07-07-evaluation-framework-design.md).

Code: [`packages/sdfb-evaluation/src/sdfb_evaluation/`](../packages/sdfb-evaluation/src/sdfb_evaluation/),
[`docker/flex_entry.py`](../docker/flex_entry.py).

## 12. Platform GUI

**Claim: a self-hosted app reads the project's BigQuery tables through named, read-only queries with a bytes cap. It writes nothing, and the pipeline does not depend on it.**

![The browser sends a query name to a local backend, which reads BigQuery or serves mock data; the Dataflow job only loads the tables](assets/diagrams/gui-read-path.svg)

- **The browser never sends SQL.** The backend holds the queries, dry-runs each one and
  caps the bytes it can bill (10 GiB by default).
- **`DATA_SOURCE=mock` needs no Google Cloud access.** The mock data has the same
  types, and CI fails when they differ from the Python schemas.

| Where the backend runs | Whose access it uses | What keeps it read-only |
| :-- | :-- | :-- |
| your machine (default) | your own credentials | the backend runs only named `SELECT`s |
| Cloud Run, behind Identity-Aware Proxy | a service account with Data Viewer and Job User | the same, and IAM |

The FINE-TUNING section reads the two tables of §7.2, with a sub-section per engine
that fine-tunes ([ADR 0056](adr/0056-model-side-telemetry.md) D9).

The GUI does not ship to the Dataflow Solution Guides
([ADR 0040](adr/0040-dsg-donation-golden-source-sync.md)). Managed dashboards stay
out; [ADR 0042](adr/0042-self-hosted-platform-gui.md) allows this one app.

Code: [`gui/apps/web/src/router.tsx`](../gui/apps/web/src/router.tsx).
