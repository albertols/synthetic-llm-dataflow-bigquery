# The evaluator from Composer

[README](../README.md) · [CLI](CLI.md) · [Dataflow](DATAFLOW.md) ·
**Composer** · [Results](RESULTS.md) · [GUI](../GUI.md)

**Two Airflow DAGs launch evaluations, both from the deployment's one Flex Template with `sdfb_job=evaluation`.** They live in the source repository only (`composer/`), not in the Dataflow Solution Guides copy.

| DAG | File | Use it when |
| :-- | :-- | :-- |
| the generation DAG | `composer/synthetic_beam_bigquery.py` | you want each generation run evaluated as soon as it lands (on by default) |
| `sdfb_evaluation_framework` | `composer/evaluation_framework.py` | a run has already landed and you want it evaluated on its own |

## The generation DAG evaluates its own run

With `tables=explicit` (one table and its relationship group) the tasks run in this order:

| Task | What it does |
| :-- | :-- |
| `route` | picks the branch from `tables`, or from `launch.tables` of a `config_uri` file |
| `start_sdfb` | launches the generation job and does not wait |
| `run_evaluation_gate` | stops here when `run_evaluation` is false |
| `wait_for_generation` | waits for `JOB_STATE_DONE` |
| `trigger_evaluation` | launches the evaluation job and returns when it is queued |
| `wait_for_evaluation_launch` | waits until the evaluation job runs, and closes the registry row when the launch dies |

| Param | Default | Goes to |
| :-- | :-- | :-- |
| `run_evaluation` | true | the gate; false launches generation alone |
| `evaluation_mode` | empty (`exact`, `sampled`) | template `mode`; empty is exact on Dataflow |
| `evaluation_machine_type` | `e2-standard-8` | the evaluation job's workers |
| `evaluation_launcher_machine_type` | `e2-standard-8` | the launcher VM (`environment.launcherMachineType`) |
| `evaluation_max_workers` | 8 | `maxWorkers` |
| `source_dataset` | empty: the dataset of `table_fqn` | template `reference_dataset` (under `tables=all` it is the generator's source dataset) |
| `evaluation_output_dataset` | the dataset of the validation-runs table, else `synthetic_data_quality` | template `output_dataset` |

The defaults come from `generator.yaml` and the deployment's `composer/sdfb_env.yaml` ([ADR 0043](../../../docs/adr/0043-generator-config.md)). `composer/sdfb_batches.py` builds the launch bodies.

`trigger_evaluation` passes the [seed path](DATAFLOW.md#launch-it-from-the-template) with `scope=manual`, `trigger=chained` and `disk_size_gb=200`. `relationships_uri` is empty when `generate_fk_relationships` is false.

- **What it evaluates.** The launched table's enabled component in the relationship model, parents first, or that table alone. It does not find a landing table whose name differs from its source.
- **It reads each landing table whole.** With `write_disposition` append, that includes earlier launches. The row count then differs, and the run is `PARTIAL`.
- **The generation record wins** ([ADR 0044](../../../docs/adr/0044-generation-record.md)) when the generator wrote one. It names the tables, datasets, relationship model and `reference_rows_limit`, and each difference is a warning. A record whose tables span several datasets keeps the seed's tables and datasets.
- **What it needs.** It runs under the generation job's service account and needs read on `validation_runs`. It needs `roles/dataflow.viewer` too; without it there is no window and no generation record, and the DAG's values decide. The four tables and two views must exist.
- **What stays open.** A job that dies after the sensor saw it running leaves its `RUNNING` row. [Close it by hand](../../../docs/RUN_PLAYBOOK.md#a-running-row-that-never-closes).
- **Run slot.** `max_active_runs` is 1, and a run holds the slot until the evaluation's launch is over. Later triggers queue.

### A whole-model launch (`tables=all`)

**A launch of N batches writes N evaluations under one base run id.** `route` plans the batches from the model file, and one mapped `bundle` task group runs per batch ([ADR 0045](../../../docs/adr/0045-whole-model-launches.md) D5, D7).

1. The bundle's tasks `gate`, `launch` and `wait_generation` run the batch job.
2. When the job is `JOB_STATE_DONE`, `eval_body` builds this bundle's evaluation: `run_id` (the base run id) and `generation_job_ids` (this one job).
3. `trigger_eval` launches it as `<evaluation name>-bNN-<ts>`.
4. `wait_eval_launch` waits for the launch. It finds the row to close by the bundle's generation job id, never by the shared base run id.

A bundle whose batch failed skips its evaluation, and `fail_if_a_batch_failed` fails the run. With `run_evaluation` false every `eval_body` skips.

## The standalone DAG

`sdfb_evaluation_framework` has no schedule. It evaluates by the seed path, as the chain does. Its launch waits for the job (`wait_until_finished=True`), so a job that dies fails the task, and the callback closes the row. The cost is a worker slot during the evaluation.

Its tasks are `begin`, `fan_out`, `wait_gate`, `wait_for_generation_job` and `start_evaluation`.

| Trigger shape | Params | Reads |
| :-- | :-- | :-- |
| a landed run, no logs | `seed_table` and the datasets as the import filled them, plus `generation_job_id` when known | the Dataflow job (needs `roles/dataflow.viewer`) and this launch's `validation_runs` rows |
| job id unknown | `seed_table` alone | neither: the reference sample is not verified |
| the full lookup | `generation_job_id` alone, `seed_table` emptied | the job's log and BigQuery job metadata (`roles/logging.viewer`, `roles/dataflow.viewer`, `roles/bigquery.resourceViewer`) |
| a run id or named tables | `run_id`, or `tables` with the datasets | `validation_runs`, or the tables |

| Param | Default | Goes to |
| :-- | :-- | :-- |
| `generation_job_id` | empty | template `generation_job_id`; the sensor's job |
| `generation_job_ids` | empty list | `fan_out`: one run of this DAG per id, each a full lookup, one after another |
| `seed_table` | the table name of the import's default table | template `seed_table`, unless `run_id` or `tables` is given |
| `run_id`, `tables`, `relationships_uri` | empty | the template parameter of the same name |
| `landing_dataset`, `source_dataset` | from the import's landing and default tables | template `landing_dataset`, `reference_dataset` |
| `reference_dataset` | empty | replaces `source_dataset` when set |
| `scope` | empty: `manual` with a seed or `tables`, else the evaluator's `auto` | template `scope` |
| `reference_rows_limit` | 10000 | template `reference_rows_limit` |
| `validation_runs_table` | the import's validation-runs table | template `validation_runs_table` |
| `mode`, `allow_contaminated`, `output_dataset` | empty, false, `synthetic_data_quality` | the template parameters of the same name |
| `trigger` | `composer` | template `trigger` |
| `wait_for_generation` | false | `wait_gate`: wait for `JOB_STATE_DONE` first |
| `machine_type`, `launcher_machine_type`, `max_workers` | `e2-standard-8`, `e2-standard-8`, 8 (at least 4) | the launch environment, not the template |

**The import workflow fills its markers** (`{{PROJECT_VERSION}}`, `{{ENV}}`, two bucket markers, three table markers) with the values it uses for `composer/sdfb_env.yaml`. The DAG reads the Airflow Variables `PROJECT_ID`, `REGION`, `SA_DATAFLOW`, `DATAFLOW_SUBNET` and, optionally, `DATAFLOW_NETWORK_TAGS`.

## The failure callback

Each waiting task has a callback that closes the registry row of a dead evaluation. It runs after the task's last retry, and it reads the job's state first.

| It finds | It does |
| :-- | :-- |
| the job ended `FAILED`, `CANCELLED`, `UPDATED` or `DRAINED` | appends one `FAILED` row, unless a `FINAL` row exists |
| the job is running, done or unreadable, or XCom has no job id | logs one warning and writes nothing |
| the launch named only `tables` | cannot match a row, so it writes nothing |

Both DAGs name their launcher VM, because the image pull counts against [the launcher's 12 minutes](DATAFLOW.md#the-launchers-12-minutes).
