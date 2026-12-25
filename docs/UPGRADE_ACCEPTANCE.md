# Upgrade and acceptance

Use this page when a deployment moves to a release with the generation record
([ADR 0044](adr/0044-generation-record.md)) and whole-model launches
([ADR 0045](adr/0045-whole-model-launches.md)). Migrate two tables, and then prove the
release with small launches.

**Status: open.** The laptop tests pass, but no Dataflow or Composer result is recorded in
this repository. Record yours in the two ADRs. The step-by-step checklist, with every
expected log line, is
[RUN_PLAYBOOK §2d to §2f at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/RUN_PLAYBOOK.md#2d-corp-acceptance-of-the-generation-record-a2).

## 1. Migrate the tables

Do this in one session with the new image, template and DAG
([`DEPLOY_WORKFLOWS.md`](DEPLOY_WORKFLOWS.md)). No evaluation may run in between.

1. Add the new columns, and refresh the views:

   ```bash
   bq update --schema config/bq_schema/synthetic_data_quality/validation_runs.schema.json \
         <project>:<quality_dataset>.validation_runs
   bq update --schema packages/sdfb-evaluation/src/sdfb_evaluation/schemas/evaluation_data_history.schema.json \
         <project>:<evaluation_dataset>.evaluation_data_history
   uv run --frozen --project packages/sdfb-evaluation sdfb-eval schemas \
         --project <project> --dataset <evaluation_dataset> --apply
   ```

2. Check the result. Expect OK for step 4d (`36 cols`), 13c, 13g and 13h:

   ```bash
   uv run --frozen python scripts/deployment_prerequisites.py --project <project> \
         --source-table <project>.<source_dataset>.<table> \
         --validation-runs-table <project>.<quality_dataset>.validation_runs \
         --evaluation-dataset <project>.<evaluation_dataset>
   ```

3. Until the new template is up, trigger the generation DAG with `run_evaluation` false.
4. Deploy the new GUI last. It reads the new columns.

| Table | Without the new columns |
| :-- | :-- |
| `validation_runs` | The generator still runs. It logs a warning and writes no generation record. |
| `evaluation_data_history` | The new evaluator **fails** at its registry write. |

**An old evaluator cannot write to the migrated registry**, because BigQuery refuses a load
whose schema lacks a column of the table. To roll the evaluator back, first drop the
columns it does not know, then refresh the views from the checkout you roll back to. The
values in those columns are lost.

```bash
bq query --use_legacy_sql=false \
  'ALTER TABLE `<project>.<evaluation_dataset>.evaluation_data_history`
     DROP COLUMN generator_version, DROP COLUMN generator_config_digest,
     DROP COLUMN generation_job_ids'
```

For an image from between ADR 0044 and ADR 0045, drop only `generation_job_ids`.

## 2. Prove the generation record

1. Launch one table with a config file that changes two values:
   `generation: {similarity: 0.6}` and `sampling: {reference_rows_limit: 5000}`.
2. Read the launcher log. Expect `config_resolved … file=2`, and none of
   `generation_record_degraded`, `generator_defaults_mismatch` or `config_sets_evaluation_input`.
3. Read the worker log. Expect `generation_record_job_id` with `source=metadata:job_id`.
4. Run the probe. It checks every record column of the launch:

   ```bash
   SDFB_RECORD_TABLE=<project>.<quality_dataset>.validation_runs \
   SDFB_RECORD_RUN_ID=<run id> SDFB_RECORD_DAY=<YYYY-MM-DD> \
   uv run --frozen python -m pytest -m gcp packages/sdfb-tests/tests/integration/test_generation_record_gcp.py
   ```

5. Query `evaluation_latest` for the job. Expect `params_source` = `validation_runs` and
   `reference_rows_limit` = 5000: the evaluation followed the file, not the DAG.
6. Open the run in the GUI. Download its config, and check that
   `scripts/config/config_digest.py` prints the row's `config_digest`.

An L4 launch now serves `bfloat16`; earlier DAGs served `float16`. To compare with an old
run, set `serving: {vllm_dtype: float16}` in the config file (never for Gemma).

## 3. Prove a whole-model launch

**Use a scratch landing dataset with `write_disposition=overwrite`.** The evaluation reads
each landing table whole, so rows of an older launch make it end as `PARTIAL`. Never point
`overwrite` at real landing tables.

1. Copy your model file, enable five unrelated tables, and upload the copy under its own
   prefix, `gs://<bucket>/synthetic/relationships/acceptance/`. In the main folder, two
   files that declare one table stop every launch that reads the folder.
2. Create the empty landing tables with `CREATE TABLE … LIKE`, which keeps the column
   descriptions.
3. Plan it with [`run_model.py --dry_run`](RUN_PLAYBOOK.md#9d-whole-model-launch--every-enabled-table-of-one-model)
   and `--max_tables_per_job=3`. Expect two batches.
4. Trigger the DAG with `tables=all`, `num_rows=1000` and the same batch size.
5. Repeat with each failure below, on a copy of the model.
6. Run the probe `packages/sdfb-tests/tests/integration/test_model_launch_gcp.py`. It prints
   the launch margin of each batch.
7. Launch the whole model. If a margin is under two minutes, lower `max_tables_per_job`.
8. Delete the scratch dataset and the `acceptance/` prefix. Check the names first.

| Launch | Expect |
| :-- | :-- |
| All five tables are fine | `TABLE VERDICTS \| 5 planned · 5 passed · 0 failed · 0 no row`, and one evaluation per batch |
| One `pk:` is not a key of its table | that table reads `FAILED_PREFLIGHT`, the other four land, and the DAG run fails |
| One `source_table` does not exist | the same, with a reason that quotes no value |
| A thresholds file sets the gate to 0.0 and a table repeats rows | the table lands and reads `FAILED_BLOCKER`, its job ends DONE, and the DAG run fails |

The launch margin is 12 minutes minus the time from the job's `createTime` to `launched_at`
in `validation_runs`. Dataflow stops a template launch after 12 minutes.

## 4. Check the GUI

Open the evaluation of the whole-model launch. Check that:

- the model card counts the same tables, keys and batch jobs as `validation_runs`
- a table with no `pk:` reads "Not applicable" for uniqueness, not "Fail"
- the filters narrow the table list and stay in the URL
- an evaluation from before the migration still opens
- the page of a one-table evaluation shows no model card

## When a step fails

| You see | Cause and fix |
| :-- | :-- |
| `Provided Schema does not match Table … is missing in new schema` | An old evaluator wrote to the migrated registry. Deploy the new image, or roll back as above. |
| The GUI list fails with `Unrecognized name: generator_version` | The registry or its views are not migrated. Do step 1. |
| `params_source` is not `validation_runs` | The evaluation found no record. Check the columns, then `roles/dataflow.viewer`. |
| `source=none` in `generation_record_job_id` | No metadata answered. `job_id` stays NULL and readers match the job's name. Report it. |
| `route` fails at once | The model or config file cannot be planned. The message names the value. |
| `route` fails with a 403 | The Composer service account cannot read the file ([roles](DEPLOY_WORKFLOWS.md#what-the-composer-service-account-needs)). |
| The explicit chain ran instead of the batches | The config file sets `launch.tables: explicit`, which wins over the trigger. |
| `scope count_mismatch` in a `PARTIAL` evaluation | The landing table held older rows. Use the scratch dataset with `overwrite`. |
| `NO ROW` in the verdicts | That batch did not reach DONE. Read its launcher log. |
| `per-table verdicts are not recorded` | No `validation_runs_table` is set in the overlay. |
| `ModuleNotFoundError: sdfb_core` or `sdfb_evaluation` | A launch from a checkout without `--sdk_container_image`. |
