# ADR 0045 — One launch generates every enabled table of a model, in batch jobs

**Status:** ACCEPTED (2026-10-21), revised on 2026-10-26, 2026-10-31, 2026-11-03 and 2026-11-04. The first whole-model launches ran on Dataflow on 2026-11-02 and 2026-11-03. The sensors and the relaunch of 2026-11-04 are proven on a laptop with Airflow 2.10.5, not on Composer. [The acceptance steps](../UPGRADE_ACCEPTANCE.md#3-prove-a-whole-model-launch) check them.
**Builds on:** [ADR 0030](0030-single-job-relational-generation.md) · [ADR 0032](0032-relationships-as-config.md) · [ADR 0036](0036-parent-driven-fanout-generation.md) · [ADR 0043](0043-generator-config.md) · [ADR 0044](0044-generation-record.md)
**More:** [how to launch](../RUN_PLAYBOOK.md#9d-whole-model-launch--every-enabled-table-of-one-model) · [the model keys](../../config/relationships/README.md#whole-model-launches-tables-all-adr-0045) · [full text](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0045-whole-model-launches.md) at v0.14.0

## Context

A model can list more than 100 unrelated tables, but a launch took only named tables. One launcher prepared them one after another, inside the [12-minute window](https://cloud.google.com/dataflow/docs/guides/troubleshoot-templates) of a Flex Template. Five tables already left less than one minute of it.

## Decision

![The planner puts whole components into batch jobs; each table gets its own verdict in validation_runs, and a DAG task fails and names the tables that did not pass](../assets/diagrams/batch-verdicts.svg)

*A component is a set of tables that edges connect. It never crosses a batch (`batches.py::plan_batches`).*

### D1 — `launch.tables`: explicit or all

| | `explicit` (default) | `all` |
| :-- | :-- | :-- |
| Generates | the named tables and their components | each table with `enabled: true` of one model file |
| Jobs | one | one per batch |
| Needs | `io.reference_table`, `io.landing_table` | `io.source_dataset`, `io.landing_dataset`, and `relationships_uri` that names one file with one model |
| Refuses | `--batch_index`, `--batch_count` | a global `--pk_cols` or `--identity_cols`; one batch flag without the other |
| Ignores, with `launch_option_unused` | `io.source_dataset`, `io.landing_dataset` | `io.reference_table`, `io.landing_table`, `io.ddl_uri` |

The launcher refuses a wrong combination before it reads BigQuery. In Composer, `sdfb_env.yaml` gives the default `relationships_uri` of each launch, also of an explicit one. An empty value there stops the DAG import.

### D2 — A table's own source and rows: `source_table`, `num_rows`

The model can set both keys per table, and both launch modes read them. The model wins over the launch, and `table_override` announces it. The table always lands under its own name.

- `source_table` is `[project.]dataset.table`. `num_rows` is a whole number from 1.
- **`num_rows` on a table that a parent drives stops the load.** That table gets its rows from the parent's keys.
- A driving parent is measured on its own source.
- A model without these keys keeps its digest, and so its caches.

### D3 — The planner: first-fit-decreasing over whole components

The planner sorts the components by size and puts each one into the first batch with space ([Johnson et al., 1974](https://doi.org/10.1137/0203025)). A batch holds at most K tables (`launch.max_tables_per_job`, default 10).

- A component larger than K runs whole in its own batch, with the WARNING `model_batch_oversized`.
- The plan depends on the content of the model and on K, not on the order in the file.
- **A component is never split.** A child needs the landed keys of its parent in the same job.
- K = 10 is an estimate, not a measurement. Lower it when a launcher gets close to 12 minutes.

### D4 — Orchestration: the launcher is authoritative

Each batch launcher plans the model again. When its number of batches differs from the orchestrator's, it stops with `model_batch_count_mismatch`. An edit that keeps the number is not detected. To prove one model, compare `relationships_digest` across the rows of the launch.

| Orchestrator | What it does |
| :-- | :-- |
| The generation DAG | one Flex launch per batch, up to the cap (D5) |
| [`run_model.py`](../../scripts/launch/run_model.py), from a checkout | one launcher process per batch, up to the cap. Exit 0: all finished. Exit 1: a batch failed. Exit 2: wrong usage. When it stops, its Dataflow jobs continue: it prints the commands that cancel them. |
| The launcher alone | the batches in sequence. It continues after a failed batch and names each one at the end. In a Flex Template it refuses a plan of several batches. |

- The job of a batch has the run id `<base>-bNN`, and its tables `<base>-bNN-MM-<table>`. Each row stores `<base>` as `launch_run_id`.
- Composer has no `sdfb-core`, so [`sdfb_batches.py`](../../composer/sdfb_batches.py) holds a copy of the planner. A parity test compares the two.

### D5 — The parallel cap

`launch.max_parallel_jobs` (default 3) limits the batch jobs that hold GPUs at the same time. Three jobs of four workers need 12 GPUs. Set 1 or 2 where the quota is smaller.

In the DAG, the first value that exists wins:

1. the `max_parallel_jobs` parameter of the trigger;
2. the Airflow Variable `SDFB_MAX_PARALLEL_JOBS`;
3. `launch.max_parallel_jobs` in `sdfb_env.yaml`;
4. the same key in `generator.yaml`.

A `config_uri` file does not change the cap of the DAG.

#### The launch gate (2026-11-03)

**No task of the DAG sets a task-level limit such as `max_active_tis_per_dag`.** On 2026-11-02, the scheduler failed 13 of 14 batches before they started. Two mechanisms of Airflow 2 combined:

- The scheduler removes a DAG whose file was not parsed for `dag_stale_not_seen_duration` (600 s by default). That environment parsed the file about each 670 s ([source](https://github.com/apache/airflow/blob/2.11.0/airflow/jobs/scheduler_job_runner.py#L2143-L2165)).
- When a DAG has a task-level limit and is missing, the scheduler fails each of its waiting tasks ([source](https://github.com/apache/airflow/blob/2.11.0/airflow/jobs/scheduler_job_runner.py#L524-L541)).

A gate task holds the cap instead. A batch starts when each batch K or more places before it has ended, where K is here the cap. A failed batch counts as ended. A higher `dag_stale_not_seen_duration` stops the cause too, but the DAG does not depend on it.

- **Clearing a failed batch** launches it again. If later batches still run, one job more than the cap can run.

#### The gate as a sensor, in a bundle (2026-11-04)

![Each batch is one bundle: gate, launch, wait for the generation, then its evaluation](../assets/diagrams/dag-bundle.svg)

*The gate reads only the generation waits, so an evaluation never holds a place of the cap (`synthetic_beam_bigquery.py::bundle`).*

Only a sensor waits between two checks in reschedule mode ([source](https://github.com/apache/airflow/blob/2.10.5/airflow/sensors/base.py#L170)). The first gate was an operator, and Airflow queued it again at once: about 25,000 times in one launch. One batch was lost that way. The gate and both waits are now sensors, and they hold no worker slot between checks.

At cap 3, 14 batches of about 30 minutes need about 2.5 hours. At cap 1 they took 4.5.

### D6 — One generation DAG, two branches

`route` reads `tables` and chooses the branch. A `launch.tables` value in the `config_uri` file wins over the trigger. The `explicit` branch launches one job and one evaluation. The `all` branch runs one bundle per batch.

- `launch` has `retries=0`. A second launch with the same run ids could land the rows twice.
- The service account of Composer reads the model file, the config file and `validation_runs`.

#### The table is the unit of failure (2026-10-31)

Under `all`, a batch job ends `DONE` when the infrastructure worked. The verdict of each table is its row in `validation_runs`.

| Status | What happened | What lands |
| :-- | :-- | :-- |
| `PASSED` | the table passed its gate | the table |
| `FAILED_PREFLIGHT` | the table, or another table of its component, failed a check | nothing: the component is skipped, and the rest of the batch runs |
| `FAILED_BLOCKER` | the gate tripped; the job records it and continues | the table |
| `FAILED_NO_ROWS` | no planned row was valid ([ADR 0039](0039-row-projection-before-the-graph.md) R1) | nothing |
| no row | the job failed, or the record is off | unknown |

- `status_reason` holds the cause. For an error that is not a preflight stop it holds only the type, because the text could contain a source value.
- When all tables of a batch are skipped, the job fails and writes no row.
- **`fail_if_a_table_failed` fails the DAG run** and prints `TABLE VERDICTS`. It names each planned table that did not pass or has no row.
- `fail_if_a_batch_failed` names each bundle that failed, and the task.
- With the fake client, `FAILED_BLOCKER` is information only.
- **An explicit launch differs:** one preflight stop stops the launch, and a tripped gate fails the job.

To run the failed tables again, launch each one as `explicit`. Or copy the model, set each other table to `enabled: false`, and launch the copy with `tables=all`.

### D7 — The evaluator: one evaluation per bundle

Each bundle evaluates its own job after `DONE`. One evaluation of 77 tables did not fit the 12-minute window, and a batch of K tables does. A failed bundle skips only its own evaluation.

- The target is `--run_id <base> --generation_job_ids <job>`. It compares each table with the source in its `validation_runs` row, so a `source_table` override is respected.
- The evaluator keeps a row without a job id, and adds a note.
- The registry column `generation_job_ids` holds the evaluated jobs.
- The evaluator leaves out `FAILED_PREFLIGHT` tables. It evaluates `FAILED_BLOCKER` tables, because they landed.

### D8 — Parallel prep

`launch.prep_workers` (default 8) threads read schemas, samples and statistics ahead. All other steps keep the order of the plan, so the output does not change. The value 1 creates no thread. Only a job of several tables uses it.

### D9 — One load job per shared table per job (2026-11-04)

The tables of a job share one write each for RAG chunks, the DLQ and `validation_runs`. Four batches failed on 2026-11-03, because each table wrote its own load into `rag_chunks`. BigQuery allows about [five table updates per 10 seconds](https://cloud.google.com/bigquery/quotas#standard_tables). The peak was 7.

- A Beam retry cannot repair such a load, because it reads the same failed job again.
- Other shared tables use `bq_load.py::load_json_rows`. It retries a rate limit up to five times, when no row can have landed.
- **Each gate waits for the shared write.** A job that dies before it leaves no `validation_runs` row.
- A launch of 14 batches now costs each shared table about 14 loads, not about 100. The [daily limit](https://cloud.google.com/bigquery/quotas#load_jobs) is 1,500.

### D10 — A capacity failure is relaunched (2026-11-04)

`wait_generation` launches a failed job again when both conditions hold (`sdfb_batches.py::is_capacity_failure`):

- a job message names a [capacity cause](https://cloud.google.com/dataflow/docs/guides/common-errors#worker-pool-failure), such as `ZONE_RESOURCE_POOL_EXHAUSTED` or an exceeded Compute quota;
- the job processed no element, so it wrote no row.

It waits 10, 20 and then 40 minutes, at most `capacity_retries` times (default 3). The run ids stay the same, and the job name gets `-rN`. The bundle keeps its place of the cap. **No other failure is relaunched.**

## Consequences

- One trigger generates a model of more than 100 tables, and each batch has its own launch window.
- **A DAG run can fail while each batch job is `DONE`.** Read `TABLE VERDICTS`.
- Before the first launch, [update the tables](../UPGRADE_ACCEPTANCE.md#1-migrate-the-tables) `validation_runs` and `evaluation_data_history` from `config/bq_schema/`. Without the column `status_reason`, the launch works, but reasons are missing.
- Rebuild the image and the template together, and import the four DAG files ([workflow 3](../DEPLOY_WORKFLOWS.md#workflow-3-import-the-generation-dag)).
- Give the service account of Composer `roles/bigquery.dataViewer` on the dataset of `validation_runs`.
- A run id that ends in `-bNN` and has no record is read as a batch.

## Alternatives

- **A second DAG for whole models:** built first, then deleted. It repeated most of the generation DAG.
- **One evaluation for the whole launch:** built first. It did not fit the launch window.
- **A gate that sleeps:** each waiting batch holds a worker slot for hours, and Airflow can then fail queued tasks.
- **An Airflow pool:** the DAG cannot check that it exists.
- **A split component:** it breaks referential integrity.
- **A look at the GPU quota before a launch:** other bundles can take the quota in between.

## Rulings

Code comments cite these numbers.

| Ruling | Rule | See |
| :-- | :-- | :-- |
| 1 | The generator and the evaluator share the template parameters `tables` and `landing_dataset`. | D1 |
| 2, 3, 4 | An evaluation targets the base run id and job ids. Rows match by `launch_run_id`, then by the run id, then by the `-bNN` suffix. A row without a job id stays, with a note. | D7 |
| 5 | Each new registry row has `generation_job_ids`. | D7 |
| 6, 7 | The two model keys work in both modes, with strict types. | D2 |
| 8 | A table that an enabled parent drives cannot set `num_rows`. | D2 |
| 9 | An absent key changes no digest. | D2 |
| 10, 11 | What `all` needs and ignores; one file with one model. A sample loads by its file name. | D1 |
| 12 | Defaults: K 10, `prep_workers` 8, cap 3 (1 until 2026-11-04). | D3, D5, D8 |
| 13 | The cap belongs to the orchestrators. The launcher does not read it. | D5 |
| 14, 15 | Names of run ids. The command line continues after a failed batch. | D4 |
| 16 | "In a Flex Template" means that `FLEX_TEMPLATE_PYTHON_PY_FILE` is set. The image sets it, so run the command line from a checkout. | D4 |
| 17 | Parallel prep does not change the output. | D8 |
| 18 | `route` plans, and `batch_bodies` returns one launch body per batch. | D6 |
| 19 | `sdfb_batches.py` holds each pure part of the launch, tested without Airflow. | D4 |
| 20 | Under `all`, `model_launch_plan` states the plan once per launcher. | D4 |
| 21, 22, 23 | The card and the row projection show an override. A parent is measured on its own source. | D2 |
| 24 | The DAG parameters of a whole-model launch are the generator's own keys. | D6 |
| 25 | Each abbreviated flag that worked before still works. | D1 |
| 26 | The Dataflow Solution Guides copy has no Composer DAG and no `run_model.py`. It runs the batches in sequence. | D4 |
| 27 | The example model uses generic names. | D2 |
| 28 | The `explicit` branch keeps its tasks and its launch. | D6 |
| 29, 30 | The evaluation key does not change. The DAG passes no row limit and no `validation_runs_table`. | D7 |
| 31 | Each batch logs its own `launch_scenario` and `launch_config`. | D4 |
| 32, 33 | The table rule applies to each batch of `all`, and to no explicit launch. The unit is the component inside the job. | D6 |
| 34 | `status_reason` is written only when the live table has the column. | D6 |
| 35 | The verdict task finds rows by `launch_run_id` or by the run id prefix. | D6 |
| 36 | An empty `relationships_uri` in `sdfb_env.yaml` is refused. | D1 |
| 37 | `launch_config` also lists the skipped tables. `model_batch_partial` names them. | D6 |
| 38 | The reason of an unexpected error holds no value. | D6 |
