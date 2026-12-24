# ADR 0045 — One launch generates every enabled table of a model, in batch jobs

**Status:** ACCEPTED (2026-10-21), revised on 2026-10-26, 2026-10-31, 2026-11-03 and 2026-11-04. The first whole-model launches ran on Dataflow on 2026-11-02 and 2026-11-03. The sensors and the relaunch of 2026-11-04 are proven on a laptop with Airflow 2.10.5, not on Composer. [The acceptance steps](../UPGRADE_ACCEPTANCE.md#3-prove-a-whole-model-launch) check them.
**Builds on:** [ADR 0030](0030-single-job-relational-generation.md) · [ADR 0032](0032-relationships-as-config.md) · [ADR 0036](0036-parent-driven-fanout-generation.md) · [ADR 0043](0043-generator-config.md) · [ADR 0044](0044-generation-record.md)
**More:** [how to launch](../RUN_PLAYBOOK.md#9d-whole-model-launch--every-enabled-table-of-one-model) · [the model keys](../../config/relationships/README.md#whole-model-launches-tables-all-adr-0045) · [full text](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0045-whole-model-launches.md) at v0.14.0

## Context

A model can list more than 100 unrelated tables, but a launch took only named tables. Each source was the dataset of the reference table plus the table's name, and every table got the same `--num_rows`.

One launcher prepared the tables one after another, inside the [12-minute window](https://cloud.google.com/dataflow/docs/guides/troubleshoot-templates) of a Flex Template. A launch of five tables on 2026-10-12 already left less than one minute of it. No single job could hold a model of 100 tables.

Two launches of the same model then shaped the revisions. It had 132 tables without edges, in 14 batches at a cap of 1:

| Launch | What happened | What it changed |
| :-- | :-- | :-- |
| 2026-11-02 | the first batch ran, and the scheduler failed the other 13 before they started | [the launch gate](#the-launch-gate-2026-11-03) |
| 2026-11-03 | 77 tables passed, 5 failed their gate, 50 had no row | [the gate as a sensor](#the-gate-as-a-sensor-in-a-bundle-2026-11-04), D7, D9, D10 |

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

- **Why no global key under `all`:** it would become the key of each table that the model leaves without one. Declare `pk:` and `identity:` per table.
- **Why `io.ddl_uri` is ignored:** a pinned DDL describes one table. A whole-model launch extracts each schema live.
- The launcher refuses a wrong combination before it reads BigQuery.

**The default model (2026-10-31).** In Composer, `sdfb_env.yaml` gives the default `relationships_uri` of each launch, so a trigger that sets only `tables=all` works. It is also the default of an explicit launch. A table that this model declares then takes its `pk:`, `identity:` and `enabled` from it. An empty value there stops the DAG import, because the launcher reads empty text as "relationships off". An unfilled deploy marker would then run every launch without a model.

### D2 — A table's own source and rows: `source_table`, `num_rows`

The model can set both keys per table, and both launch modes read them. The model wins over the launch, and `table_override` announces it. The table always lands under its own name.

- `source_table` is `[project.]dataset.table`. Without a project, it takes the one of the launch's source dataset.
- `num_rows` is a whole number from 1. The types are strict: `"5000"`, `5000.0` and `true` are errors. The evaluator has its own parser of the model, and both must accept and refuse the same values.
- **`num_rows` on a table that a parent drives stops the load.** That table gets its rows from the parent's keys, so the number could only be ignored or break the ratio.
- A driving parent is measured on its own source. Otherwise an override would take the fan-out from another table.
- **A model without these keys keeps its digest,** and so its caches. The digest contains the keys only when they are set.

### D3 — The planner: first-fit-decreasing over whole components

The planner sorts the components by size and puts each one into the first batch with space ([Johnson et al., 1974](https://doi.org/10.1137/0203025)). A batch holds at most K tables (`launch.max_tables_per_job`, default 10).

- With K = 4 and components of 3, 2, 1 and 1 tables, the plan is two batches: 3 + 1 and 2 + 1.
- A component larger than K runs whole in its own batch, with the WARNING `model_batch_oversized`.
- The plan depends on the content of the model and on K, not on the order in the file. Each launcher plans again (D4), so the same input must always give the same plan.
- A disabled table is not part of any component. A branch that only it connects becomes a component of its own.
- **A component is never split.** A child needs the landed keys of its parent in the same job.
- K = 10 is an estimate, not a measurement. Lower it when a launcher gets close to 12 minutes.

### D4 — Orchestration: the launcher is authoritative

Each batch launcher plans the model again. When its number of batches differs from the orchestrator's, it stops with `model_batch_count_mismatch`, before it reads a table. An edit that keeps the number is not detected. To prove one model, compare `relationships_digest` across the rows of the launch.

| Orchestrator | What it does |
| :-- | :-- |
| The generation DAG | one Flex launch per batch, up to the cap (D5) |
| [`run_model.py`](../../scripts/launch/run_model.py), from a checkout | one launcher process per batch, up to the cap. Exit 0: all finished. Exit 1: a batch failed. Exit 2: wrong usage. When it stops, its Dataflow jobs continue: it prints the commands that cancel them. |
| The launcher alone | the batches in sequence. It continues after a failed batch and names each one at the end. In a Flex Template it refuses a plan of several batches. |

- The job of a batch has the run id `<base>-bNN`, and its tables `<base>-bNN-MM-<table>`. Each row stores `<base>` as `launch_run_id`.
- **All batches of a launch share one `config_digest`.** The batch numbers are launch identity, so the digest leaves them out.
- Composer has no `sdfb-core`, so [`sdfb_batches.py`](../../composer/sdfb_batches.py) holds a copy of the planner in plain Python. A parity test compares the two on every committed model and on generated models of up to 120 tables.

### D5 — The parallel cap

`launch.max_parallel_jobs` (default 3) limits the batch jobs that hold GPUs at the same time. It never changes what they generate.

The default was 1 until 2026-11-04, the only value that fits every GPU quota. Three jobs of four workers need 12 GPUs. The region of the first launches had 16 T4 and 32 L4. Set 1 or 2 where the quota is smaller.

In the DAG, the first value that exists wins:

1. the `max_parallel_jobs` parameter of the trigger;
2. the Airflow Variable `SDFB_MAX_PARALLEL_JOBS`;
3. `launch.max_parallel_jobs` in `sdfb_env.yaml`;
4. the same key in `generator.yaml`.

The Variable exists so that an operator can change the cap without a new import of the DAG. The parameter came last, on 2026-11-04. Before that, Airflow fixed the cap when it parsed the file. A `config_uri` file does not change the cap of the DAG. A value that is not a number stops the import and names its origin.

#### The launch gate (2026-11-03)

**No task of the DAG sets a task-level limit such as `max_active_tis_per_dag`.** The first version held the cap with that limit. On 2026-11-02, the scheduler failed 13 of 14 batches before they started, 10 minutes into the launch, with no start date and no try. Two mechanisms of Airflow 2 combined:

- The scheduler removes a DAG whose file was not parsed for `dag_stale_not_seen_duration` (600 s by default). That environment parsed the file about each 670 s ([source](https://github.com/apache/airflow/blob/2.11.0/airflow/jobs/scheduler_job_runner.py#L2143-L2165)). The DAG was therefore missing for up to a minute in each cycle.
- When a DAG has a task-level limit and is missing, the scheduler fails each of its waiting tasks ([source](https://github.com/apache/airflow/blob/2.11.0/airflow/jobs/scheduler_job_runner.py#L524-L541)). It needs the DAG only to read that limit. Without a limit, it never looks.

The limit did both kinds of harm: it switched on the check, and it kept the other batches waiting for the whole launch.

A gate task holds the cap instead. A batch starts when each batch K or more places before it has ended, where K is here the cap. A failed batch counts as ended. A batch waits only for lower numbers, so two batches never wait for each other. A higher `dag_stale_not_seen_duration` stops the cause too, but the DAG does not depend on it.

- **Clearing a failed batch** launches it again. If later batches still run, one job more than the cap can run.
- `fail_if_a_batch_failed` names the batches that never started, because an operator must clear those.

These designs were rejected for the gate:

| Design | Why not |
| :-- | :-- |
| A gate that sleeps in its worker slot (the first draft) | With cap 1 and 14 batches of half an hour, the waiting tasks hold about 45 slot-hours. On a full environment later tasks stay queued, and Airflow [fails them](https://github.com/apache/airflow/blob/2.11.0/airflow/jobs/scheduler_job_runner.py#L1788-L1859) after `task_queued_timeout` (600 s) and two more tries. That loses batches again. |
| One dispatcher task that launches and polls every batch | One slot and no waiting task. But no batch can be cleared alone, and the task needs its own code to cancel jobs. It stays the fallback if the gate fails on Composer. |
| `max_active_tis_per_dagrun` | It switches on the same check. |
| An Airflow [pool](https://airflow.apache.org/docs/apache-airflow/stable/administration-and-deployment/pools.html) | It is a setting outside the DAG file, and the DAG cannot check it. A task in a pool that does not exist never starts. |
| A deferrable gate | It needs a triggerer process, which this DAG does not need today. |
| Only a higher `dag_stale_not_seen_duration` | It is useful, but a DAG must not depend on a setting it cannot check. |

#### The gate as a sensor, in a bundle (2026-11-04)

![Each batch is one bundle: gate, launch, wait for the generation, then its evaluation](../assets/diagrams/dag-bundle.svg)

*The gate reads only the generation waits, so an evaluation never holds a place of the cap (`synthetic_beam_bigquery.py::bundle`).*

Only a sensor waits between two checks in reschedule mode ([source](https://github.com/apache/airflow/blob/2.10.5/airflow/sensors/base.py#L170)). The first gate was an operator that asked for a new check two minutes later. Airflow ignored that date and queued it again within 1 to 4 seconds:

| Batch, 2026-11-03 | Times it was queued |
| :-- | --: |
| b03 | 1,098 |
| b06 | 2,392 |
| b11 | 2,804 |
| b13 | 4,949 |
| The whole launch | about 25,000 |

*Measured on Composer: `TaskInstance Finished` events from 18:00 to 00:30 UTC.*

One batch was lost that way. The executor reported b11 as finished while its state still read queued, and the scheduler failed it. It launched no job, and its ten tables had no row.

The gate and both waits are now sensors. They hold no worker slot between checks, where the first version held one per running batch for hours. The gate checks every two minutes. Each check is a short task that parses the DAG file, about 3 s in that environment. So a batch starts at most about two minutes after the one it waited for. A batch holds its place of the cap from its launch until its generation ends.

At cap 3, 14 batches of about 30 minutes need about 2.5 hours, in five waves. At cap 1 they took 4.5.

- **Rejected: keep the operator and mark it as reschedulable.** Airflow takes the rule from the class, not from an attribute, so the operator would have to become a sensor.
- **Rejected: map the gate, the launch and the wait separately.** Outside a [mapped task group](https://airflow.apache.org/docs/apache-airflow/2.10.5/authoring-and-scheduling/dynamic-task-mapping.html#mapping-over-a-task-group), a mapped task waits for all instances of the one before it. Each launch would wait for every gate.
- **What the laptop proves:** [`check_dags.py`](../../scripts/composer/check_dags.py) runs 14 bundles under Airflow at cap 1 and cap 3, with Google calls replaced. Airflow's test mode runs one task at a time, so a property test covers the number of parallel jobs.
- **What stays open:** that Composer's scheduler keeps the sensors' check times, and survives a cycle in which the DAG is missing. If a capacity failure happens there, D10 also gets its first real proof.

### D6 — One generation DAG, two branches

`route` reads `tables` and chooses the branch. A `launch.tables` value in the `config_uri` file wins over the trigger. The `explicit` branch launches one job and one evaluation. The `all` branch runs one bundle per batch.

The first version was a second DAG with six tasks of its own. It repeated most of the generation DAG, and was deleted on 2026-10-26 before any release.

- **`launch` has `retries=0`.** Dataflow can accept a launch whose call then fails. A second launch with the same run ids would replay the same rows, and land them twice under append. To run a failed batch again, fix the cause and clear its `launch` with the tasks after it, once the DAG run has ended.
- **A plan that cannot be made fails `route` at once.** Bad YAML or a model that is not one file fails the same way at each retry. Another error, such as a failed read, is retried.
- **Importing the DAG starts one launch.** Its schedule is `@once`, as before this ADR: Composer runs one explicit launch of the default table. A whole-model launch is always a manual trigger.
- The service account of Composer reads the model file, the config file and `validation_runs`. An explicit launch without a config file reads nothing from GCS.

#### The table is the unit of failure (2026-10-31)

Before this revision the batch was the unit of failure. One table that failed preflight stopped its whole batch before the launch. One tripped gate failed the job, so the good tables of the batch were never evaluated.

Under `all`, a batch job now ends `DONE` when the infrastructure worked. The verdict of each table is its row in `validation_runs`.

| Status | What happened | What lands |
| :-- | :-- | :-- |
| `PASSED` | the table passed its gate | the table |
| `FAILED_PREFLIGHT` | the table, or another table of its component, failed a check | nothing: the component is skipped, and the rest of the batch runs |
| `FAILED_BLOCKER` | the gate tripped; the job records it and continues | the table |
| `FAILED_NO_ROWS` | no planned row was valid ([ADR 0039](0039-row-projection-before-the-graph.md) R1) | nothing |
| no row | the job failed, or the record is off | unknown |

- **Any error during the preparation of a table skips its component,** not only a preflight stop. A parent that is already prepared is dropped with its failed child.
- `status_reason` holds the cause. For an error that is not a preflight stop it holds only the type, because the text could contain a source value. The launcher log keeps the rest.
- When all tables of a batch are skipped, the job fails and writes no row. A batch of one table does the same at a preflight stop. The reason is then only in the launcher log.
- **`fail_if_a_table_failed` fails the DAG run** and prints `TABLE VERDICTS`. It names each planned table that did not pass or has no row. It can trust the rows of a `DONE` job, because Dataflow ends a job only after its load jobs.
- `fail_if_a_batch_failed` names each bundle that failed, and the task.
- **An older `validation_runs` still gives verdicts.** Rows without a record match by the run id. Without the column `status_reason`, the task asks again without it, and the reasons read "no reason recorded". It recognises that case by BigQuery's documented error text, which no real run has confirmed yet. With no table named, the task skips with a WARNING.
- With the fake client, `FAILED_BLOCKER` is information only. The gate of that client never failed a job.
- **An explicit launch differs:** one preflight stop stops the launch, and a tripped gate fails the job.

To run the failed tables again, launch each one as `explicit`. Or copy the model, set each other table to `enabled: false`, and launch the copy with `tables=all`. The DAG has no option for this.

### D7 — The evaluator: one evaluation per bundle

Each bundle evaluates its own job after `DONE`. A failed bundle skips only its own evaluation.

The first version ran one evaluation for the whole launch, so that one registry row held all scores. On 2026-11-03 its 77 tables did not fit the 12-minute window, and the launcher failed with `Timeout in polling result file`. A batch of K tables does fit. The price is one registry row per batch: 14 evaluations under one base run id. Each evaluation is a CPU job, and holds no place of the cap.

- The target is `--run_id <base> --generation_job_ids <job>`. It compares each table with the source in its `validation_runs` row, so a `source_table` override is respected.
- **Rejected: `--tables` as the target.** It builds each source from one dataset and the table's name, and so ignores an override. The evaluator also takes only one target.
- The evaluator keeps a row without a job id, and adds a note. The worker could not read its id, so the row may belong to another batch.
- The registry column `generation_job_ids` holds the evaluated jobs. A dead launcher's `RUNNING` row is found by the job id, never by the base run id that all bundles share. So one failure closes no other bundle's row.
- The DAG passes `scope=manual`. A `--run_id` evaluation has no labelled writes, and `auto` would give each table the scope `unknown`.
- The evaluator leaves out `FAILED_PREFLIGHT` and `FAILED_NO_ROWS` tables, and any other table without a valid row. Its landing table can hold only rows of another launch. It evaluates `FAILED_BLOCKER` tables, because they landed.

### D8 — Parallel prep

`launch.prep_workers` (default 8) threads read schemas, samples and statistics ahead. All other steps keep the order of the plan, so the output does not change. The value 1 creates no thread. Only a job of several tables uses it.

- **A thread only reads and profiles.** It never loads a model or an embedder, because the lazy imports of transformers v5 raced between threads on 2026-07-30.
- The fan-out, the key capacity check, the pools and the stores still run table by table. Some of them pass values from a parent to its child.
- A failed read raises at the turn of its own table, as before. The statistics are written only after preflight, so a table that preflight stops writes none.
- **This changes explicit launches too.** The log order differs, and BigQuery gets more reads at once. A table that preflight stops has already paid for its reads. Under `--source_stats=exact` that includes a full scan. Set 1 to get the old sequence back.

### D9 — One load job per shared table per job (2026-11-04)

The tables of a job share one write each for RAG chunks, the DLQ and `validation_runs`. Four batches (b02, b03, b08 and b12) failed on 2026-11-03 after 16 to 19 minutes with `rateLimitExceeded`. Each table wrote its own load into `rag_chunks`. The branches of a batch finish together, and BigQuery allows about [five table updates per 10 seconds](https://cloud.google.com/bigquery/quotas#standard_tables).

| Loads into `rag_chunks`, per batch | Loads | Refused | Time between first and last |
| :-- | --: | --: | --: |
| b01 | 10 | 0 | 32 s |
| b02 | 8 | 2 | 15 s |
| b03 | 8 | 2 | 12 s |
| b08 | 7 | 1 | 8 s |
| b12 | 10 | 1 | 22 s |
| the others | 10 | 0 | 24–68 s |

| Shared table, whole launch | Loads | Peak in 10 s |
| :-- | --: | --: |
| `rag_chunks` | 105 | 7 |
| `source_table_stats` | 112 | 3 |
| `validation_runs` | 82 | 3 |
| `freetext_pools` | 17 | 1 |
| `dlq` | 9 | 1 |

*Both from `INFORMATION_SCHEMA.JOBS_BY_PROJECT`, launch of 2026-11-03 at cap 1. Parallel batches would multiply the burst.*

- **A Beam retry cannot repair such a load.** Beam gives the load job a fixed name, so each of Dataflow's four retries read the same failed job again.
- Other shared tables use `bq_load.py::load_json_rows`. It tries up to five times at a rate limit or a backend error, each time with a new job. It retries only when no row can have landed. When the outcome is unknown, it raises, because a retry could append the rows twice.
- **Each gate waits for the shared write.** A job that dies before it leaves no `validation_runs` row. Before, the tables that had finished kept theirs.
- A table that is alone in its job keeps its own write, so the graph of a single-table job did not change.
- A launch of 14 batches now costs each shared table about 14 loads, not about 100. The [daily limit](https://cloud.google.com/bigquery/quotas#load_jobs) is 1,500.

### D10 — A capacity failure is relaunched (2026-11-04)

A zone can be out of GPUs, or the other bundles can use up the quota. Waiting heals that. `wait_generation` launches a failed job again when both conditions hold (`sdfb_batches.py::is_capacity_failure`):

- a job message names a [capacity cause](https://cloud.google.com/dataflow/docs/guides/common-errors#worker-pool-failure), such as `ZONE_RESOURCE_POOL_EXHAUSTED` or an exceeded Compute quota;
- the job processed no element, so it wrote no row.

It waits 10, 20 and then 40 minutes, at most `capacity_retries` times (default 3). The run ids stay the same, and the job name gets `-rN`. The bundle keeps its place of the cap. **No other failure is relaunched.**

- **"Startup of the worker pool failed" is not enough.** The same message also covers network, permission and image errors, which no wait heals.
- **BigQuery's own rate and quota errors do not count.** That job ran, so it may have written rows.
- **A marker is written before each relaunch.** When a worker dies during the call, the bundle fails. It never starts a second job next to one that may run. The attempts are stored with the `launch` task, because Airflow clears a sensor's own values at each check.
- **Rejected: a look at the GPU quota before a launch.** Other bundles can take the quota in between, so the retry is needed anyway.

## Consequences

- One trigger generates a model of more than 100 tables, and each batch has its own launch window.
- **A DAG run can fail while each batch job is `DONE`.** Read `TABLE VERDICTS`. From a checkout, `run_model.py` prints the query for the tables that did not pass. Its exit code does not show a tripped gate.
- Before the first launch, [update the tables](../UPGRADE_ACCEPTANCE.md#1-migrate-the-tables) `validation_runs` and `evaluation_data_history` from `config/bq_schema/`. Without the column `status_reason`, the launch works, but reasons are missing.
- Rebuild the image and the template together, and import the four DAG files ([workflow 3](../DEPLOY_WORKFLOWS.md#workflow-3-import-the-generation-dag)).
- Give the service account of Composer `roles/bigquery.dataViewer` on the dataset of `validation_runs`.
- A run id that ends in `-bNN` and has no record is read as a batch.
- A sequence of batches from the command line reads the schema of `validation_runs` once per batch, and repeats its warnings.

## Alternatives

D5, D7 and D10 hold their own. These concern the whole design:

- **A second DAG for whole models:** built first, then deleted. It repeated most of the generation DAG (D6).
- **One evaluation for the whole launch:** built first. It did not fit the launch window (D7).
- **A cap that the trigger can set:** impossible at first, because Airflow fixes a task-level limit when it parses the file. The gate made it possible (D5).
- **A split component, to fill the batches better:** it breaks referential integrity (D3).
- **Separate writes of the DLQ and `validation_runs` per table:** the first version postponed a shared write as an optimisation. The rate limit of 2026-11-03 made it necessary (D9).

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
| 13 | The cap belongs to the orchestrators. The launcher does not read it, because it runs one job or a sequence. | D5 |
| 14, 15 | Names of run ids. The command line continues after a failed batch. | D4 |
| 16 | "In a Flex Template" means that `FLEX_TEMPLATE_PYTHON_PY_FILE` is set. The image sets it, so run the command line from a checkout. | D4 |
| 17 | Parallel prep does not change the output. | D8 |
| 18 | `route` plans, and `batch_bodies` returns one launch body per batch. Airflow maps only over a return value, and `route` must return its branch. | D6 |
| 19 | `sdfb_batches.py` holds each pure part of the launch, tested without Airflow. | D4 |
| 20 | Under `all`, `model_launch_plan` states the plan once per launcher. | D4 |
| 21, 22, 23 | The card and the row projection show an override. A parent is measured on its own source. | D2 |
| 24 | The DAG parameters of a whole-model launch are the generator's own keys. | D6 |
| 25 | Each abbreviated flag that worked before still works. The first version stopped such a launch, because the new flags made some prefixes ambiguous. Hidden aliases repaired it on 2026-10-26 ([ADR 0043](0043-generator-config.md) R6). | D1 |
| 26 | The Dataflow Solution Guides copy has no Composer DAG and no `run_model.py`. It runs the batches in sequence. | D4 |
| 27 | The example model uses generic names. | D2 |
| 28 | The `explicit` branch keeps its tasks and its launch. | D6 |
| 29, 30 | The evaluation key does not change, because it already contains each run id. The DAG passes no row limit and no `validation_runs_table`. | D7 |
| 31 | Each batch logs its own `launch_scenario` and `launch_config`, so a batch evaluated alone resolves like any job. | D4 |
| 32, 33 | The table rule applies to each batch of `all`, also to a batch of one table, and to no explicit launch. The unit is the component inside the job. | D6 |
| 34 | `status_reason` is written only when the live table has the column. It is not part of the all-or-nothing record of ADR 0044, so an older table still gets its record. | D6 |
| 35 | The verdict task finds rows by `launch_run_id` or by the run id prefix. | D6 |
| 36 | An empty `relationships_uri` in `sdfb_env.yaml` is refused. | D1 |
| 37 | `launch_config` also lists the skipped tables, because the launcher logs it before the preparation. `model_batch_partial` names them. | D6 |
| 38 | The reason of an unexpected error holds no value. | D6 |

## Acceptance

Tests: `tests/unit/launch/`, `tests/unit/composer/`, `test_model_launch_main.py`, `test_shared_writes.py` and `test_bq_load.py` in `packages/sdfb-tests`.

- [x] AC-B-1, 2: `all` selects exactly the enabled tables. The plan is deterministic, never splits a component, and equals its Composer copy.
- [x] AC-B-3, 4: `source_table` and `num_rows` land in `validation_runs`. The digest of each committed model is unchanged.
- [ ] AC-B-5: on Composer and Dataflow, each of two or more batches launches inside the 12 minutes. Each table that did not pass is named.
- [x] AC-B-6, 7, 8: a failed component is skipped, and the rest lands. A tripped gate ends the job `DONE`. A trigger with only `tables=all` uses the default model.
- [x] AC-B-9: no task has a task-level limit, and at most the cap runs at once. A failed batch does not stop the later ones.
- [ ] AC-B-9 on Composer: a launch of 14 batches runs all of them.
- [x] AC-B-10, 11, 12: ten tables make one write per shared table. Each bundle evaluates its own job. Only a capacity failure is relaunched.
