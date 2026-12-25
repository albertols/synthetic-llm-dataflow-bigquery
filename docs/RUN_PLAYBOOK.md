# Run playbook

How to launch a generation job on Dataflow, watch it, and decide if the result is good.

| Before or beside this page | Read |
| :-- | :-- |
| What must exist: buckets, tables, roles | [`DEPLOYMENT_PREREQUISITES.md`](DEPLOYMENT_PREREQUISITES.md) |
| Building the image, the template and the DAG files | [`DEPLOY_WORKFLOWS.md`](DEPLOY_WORKFLOWS.md) |
| Moving a deployment to a new release | [`UPGRADE_ACCEPTANCE.md`](UPGRADE_ACCEPTANCE.md) |
| What a log line means | [`LOG_MILESTONES.md`](LOG_MILESTONES.md) |
| The fine-tuning engine | [`NEMO_LAUNCH.md`](NEMO_LAUNCH.md) |
| Running on a Mac, with no cloud | [`LOCAL_STACK.md`](LOCAL_STACK.md) |

**The short version:**

1. Write a [config file](#2b-launch-with-a-config-file) for your environment, once.
2. Launch a small run, and read the [row projection](#2a-sizing-a-launch--read-the-row-projection-before-you-pay-for-it) in the launcher log.
3. Launch the real run ([recipes](#9-launch-recipes)).
4. Check the [pass criteria](#2-run-defaults--universal-pass-criteria).
5. [Evaluate](#5a-evaluate-a-run) it the same day.

Section numbers are stable, because code and ADRs cite them. Missing numbers moved to the
pages above.

## 0. From-scratch reset (before a cold campaign)

A **cold** run builds the pools, embeddings and statistics. A **warm** run reads them from
their tables. To measure a cold run, empty the stores first:

```bash
for t in \
  "synthetic_data.<LANDING_A>" "synthetic_data.<LANDING_B>" \
  "synthetic_data_quality.dlq" "synthetic_data_quality.validation_runs" \
  "synthetic_rag.freetext_pools" "synthetic_rag.rag_chunks" \
  "synthetic_rag.source_table_stats"; do
  bq query --use_legacy_sql=false "TRUNCATE TABLE \`${PROJECT}.${t}\`"
done
```

**This deletes the landed rows and the run history in those tables.** Check the project
name first. Run the warm launches right after their cold twin, because the cold part is
the expensive one.

## 1. GPU verdict — Gemma cannot run on T4

| GPU | Machine | Served in | Use it for |
| :-- | :-- | :-- | :-- |
| L4 (default) | `g2-standard-8` | bfloat16 | every model that fits, Gemma included |
| T4 | `n1-standard-8` | float16 | Qwen3 4B, measured here; other families are assumed to work |
| A100 | `a2-highgpu-1g` | bfloat16 | a model too large for an L4 |

**You cannot launch a wrong pair.** The
[compatibility registry](../packages/sdfb-core/src/sdfb_core/compatibility/registry.yaml)
knows each model and GPU. A launch that asks for Gemma on a T4 runs on an L4, and says so
with `serving_adjusted` ([ADR 0055](adr/0055-serving-compatibility-registry.md)). The model
itself is never replaced.

Three facts keep Gemma off a T4, and quantized weights change none of them:

1. Gemma is trained in bfloat16, which a T4 does not support. In float16 it returns empty
   text with no error ([vLLM #40290](https://github.com/vllm-project/vllm/issues/40290)).
2. No attention backend of vLLM works for Gemma's shapes on a T4
   ([vLLM #38918](https://github.com/vllm-project/vllm/issues/38918),
   [#38887](https://github.com/vllm-project/vllm/issues/38887)).
3. Its attention blocks need about 96 KB of shared memory, and a T4 has 64 KB.

For a T4, use `qwen3_4b_instruct_2507` in [`config/models.yml`](../config/models.yml).

## 2. Run defaults + universal pass criteria

Every default is in [`config/generator.yaml`](../config/generator.yaml), with the effect of
raising or lowering it. Two of them suit small runs only:

| Setting | Default | For 1M rows or more |
| :-- | :-- | :-- |
| `batch_size` | 16 | 1000 |
| `initial_workers` | empty: Dataflow decides | 4, with `autoscaling=fixed` |

Declare the primary keys and identity columns in
[`config/relationships/`](../config/relationships/README.md). Leave `vllm_dtype` unset: it
follows the GPU.

**A run is good when all of these hold:**

1. The Dataflow **job** is DONE. For a launch of one table or group, the DAG does not wait
   for the job, so a green Airflow task proves nothing:
   `gcloud dataflow jobs describe <job_id> --region <region>`.
2. `validation_runs.status` is `PASSED`, one row per table.
3. `valid_count` equals `num_rows_requested`. The gate checks a ratio, so a `PASSED` run
   can still miss whole batches.
4. `dlq_by_rule` has no surprise. `pk.duplicate` is about 0, and `fk.orphan` is absent.
5. Worker logs show `vllm_ready` once per worker on a cold run, and no `freetext_llm_fallback`.
6. `copy_ratio` is under 0.3 for each text column with more than 100 distinct source
   values. The [probe](#5-after-every-run--the-three-command-report-recipe) measures it.
7. `b1_embed_done` shows `rows` equal to `rag_row_docs_limit` (1,024), or
   `b1_chunks_reused` on a warm run.

[Section 8](#8-extended-pass-criteria-stats-privacy-fk-marginals) has the SQL for deeper checks.

### 2a. Sizing a launch — read the ROW PROJECTION before you pay for it

`--num_rows` sizes only the root tables. A child table gets its parent's distinct keys
times the children per key in the source. Two such steps multiply: one five-table launch
asked for 210,958 rows and got 32,858,875, with 94.2 % in one table.

The launcher prints the result before it builds the job
([ADR 0039](adr/0039-row-projection-before-the-graph.md)). Look for `ROW PROJECTION`:

```text
ROW PROJECTION | 5 table(s), 32,858,875 rows — what this launch WILL generate, …
 B_TABLE |       210,958 |   0.6% |                      | root — sized by --num_rows=210,958
 C_TABLE |       846,891 |   2.6% | #                    | driven by B_TABLE — 210,958 distinct keys x 4.0145 mean fan-out …
 A_TABLE |    30,937,138 |  94.2% | ###################  | driven by C_TABLE — 846,891 distinct keys x 36.5302 mean fan-out …
```

1. **Read the total and the bars.** The largest table decides the time and the cost.
2. **To shrink it, lower `--num_rows`.** Every child shrinks with it. To drop a table, set
   `enabled: false` in the model.
3. **Read every warning.** A clean launch prints none.
4. **After the run,** compare each `row_projection_table rows=` with `num_rows_requested`.

| Warning | It means | Do this |
| :-- | :-- | :-- |
| `fk_source_orphans` | Over half of the child's keys are missing from the parent. | Check the columns of the edge. |
| `projection_explodes` | Child rows are over 10 × `--num_rows`. | Lower `--num_rows`, or drop the table. |
| `fanout_zero_share` | Over half of the parents have no child. | Nothing: the source is like that. |
| `adjusted_key_projection` | The launch dropped this table's `pk:`. | Read `model_adjustment_repeat_share` after the run. |

A table marked `not derivable` is left out of the total.

### 2b. Launch with a config file

One YAML file per environment holds what differs there. **The file wins over flags and DAG
parameters**, and they win over the defaults ([ADR 0043](adr/0043-generator-config.md)).

1. Copy the example. Git ignores `config/*.local.yaml`.

   ```bash
   cp config/generator.personal.example.yaml config/personal.local.yaml
   ```

2. Keep only the keys that differ, with the quotes that `generator.yaml` uses. **Never pass
   a full copy of `generator.yaml`**: it pins every key, so no flag works any more.
3. Check it, then upload it:

   ```bash
   uv run python -c "import sys; from sdfb_core.config import parse_config_text, resolve; p = sys.argv[1]; resolve({}, parse_config_text(open(p).read(), source=p), config_uri=p); print(p, 'ok')" config/personal.local.yaml
   gcloud storage cp config/personal.local.yaml "gs://${BUCKET}/synthetic/config/personal.yaml"
   ```

4. Pass it as `config_uri`:

   | From | How |
   | :-- | :-- |
   | the command line | `--config_uri gs://…/personal.yaml`, or a local path |
   | the Flex Template | the parameter `config_uri` |
   | Composer | the trigger parameter `config_uri` |
   | Terraform (the Solution Guides copy) | the variable `config_uri` |
   | `public_cloud/deploy/gcp/tiers.yaml` | `config_uri` under `defaults.params` |

5. Read what the launcher decided:

   ```text
   config_resolved uri=gs://my-bucket/synthetic/config/personal.yaml file=6 flag=4 default=…
   config_override key=guardrails.env typed='uat' file='dev' (the file wins)
   ```

Each `config_override` is a flag that the file replaced. If you did not expect it, remove
that key from the file. A bad file stops the launch at once with one `error:` line.

**Some values make a store cold.** A setting that shapes a stored pool, statistic or
embedding is part of its key. The first launch with a new value builds that store again,
and the old rows stay for the old value. A release that changes such a default does the same.

**The chained evaluation follows the file**, through the generation record. If the launcher
logs `config_sets_evaluation_input`, there is no record, and the evaluation uses the DAG
parameters. Then [add the missing columns](UPGRADE_ACCEPTANCE.md#1-migrate-the-tables).

### 2c. Read the generation record

Each row of `validation_runs` says how its table was made
([ADR 0044](adr/0044-generation-record.md)):

| Column | Meaning |
| :-- | :-- |
| `job_id`, `job_name` | The Dataflow job. `job_id` is NULL on a local run. |
| `launch_run_id` | The launch. All its tables share it. |
| `generator_version` | The version of the workers. |
| `config_digest` | The same digest means the same configuration. |
| `relationships_uri`, `relationships_digest` | The relationship model. |
| `config` | JSON: `values`, where each value came from (`provenance`), `overridden`, store keys and thresholds. |

```sql
SELECT run_id, job_id, generator_version, config_digest, status, status_reason,
       JSON_VALUE(config, '$.values.generation.similarity') AS similarity,
       JSON_QUERY(config, '$.overridden') AS overridden
FROM `<project>.<quality_dataset>.validation_runs`
WHERE launch_run_id = '<run id>'
  AND created_at >= TIMESTAMP('<launch day>')   -- the table is partitioned by day
ORDER BY run_id;
```

**To repeat a run**, download its config from the GUI ("Download as config.yaml") and pass
the file as `config_uri`. `uv run python scripts/config/config_digest.py <file>` prints
the digest that the new run will have.

## 3. Dataflow options

| Option | Default | Change it when |
| :-- | :-- | :-- |
| `gpu` | `l4` | You need a T4 or an A100. The machine type and the driver follow. |
| `sdk_containers` | `multi` | Use `single` to compare with old runs. `multi` runs one Python process per vCPU. |
| `initial_workers` | empty | Set 4 for 10M rows. Without it a job starts small and grows. |
| `autoscaling` | `auto` | `fixed` holds the fleet at `initial_workers`. `throughput` lets Dataflow decide. |
| `launcher_machine_type` | `e2-standard-8` | A smaller launcher can miss the 12-minute limit. |
| `--disk_size_gb` | 200 | The template's `diskSizeGb` has no effect on workers; use this flag. |

**Measured on two 10M-row tables** (2026-09-07): `single` took about 76.5 minutes and
`multi` about 50.5. For 10M rows, use `multi`, `initial_workers=4` and `autoscaling=fixed`.

![With single, one Python process holds one engine; with multi, there is one process per vCPU, each with its own engine; both use one vLLM server on the GPU](assets/diagrams/sdk-containers.svg)

- **A fixed fleet** uses `THROUGHPUT_BASED` with equal minimum and maximum, not `NONE`. One
  job on `NONE` stayed *Running* for 20 minutes after its work ended
  ([ADR 0034](adr/0034-generation-throughput-single-barrier-shared-engines.md) D9).
- **A Beam flag wins.** `--max_num_workers`, `--num_workers` and `--autoscaling_algorithm`
  replace what these options would set.
- **The 12-minute limit.** Dataflow stops a template launch after 12 minutes. On its default
  launcher VM, the image pull alone took 7 min 24 s. The preflight reads each source in
  full, so it grows with the source.
- **Keep `use_runner_v2`.** One worker setup per process depends on it.
- **Fewer workers for small runs.** The DAG allows four. A 1,000-row check needs one or two.
- **NVIDIA MPS is not used.** One vLLM server per GPU leaves it nothing to share.
- **Zone.** The DAG sets the region (`europe-west3` by default) and Dataflow picks the zone.

## 4. L4 capacity strategy (`europe-west3` g2/L4 stockout)

L4 machines are sometimes sold out. Use the first option that works for you:

1. **Try on demand.** Dataflow tries the zones of the region. In `europe-west3`, zones `a`
   and `b` have L4 machines. This costs nothing extra, but can fail or wait.
2. **Reserve capacity for a campaign.** The DAG already asks Dataflow to use a matching
   reservation (`automatically_use_created_reservation`), and does nothing without one:

   ```bash
   gcloud compute reservations create sdfb-l4 \
       --machine-type=g2-standard-8 \
       --accelerator=count=1,type=nvidia-l4 \
       --zone=europe-west3-b \
       --vm-count=1
   ```

3. **Delete the reservation after the campaign.** It costs money while it is idle:

   ```bash
   gcloud compute reservations delete sdfb-l4 --zone=europe-west3-b
   ```

Your organization's policy can stop Dataflow from using a reservation. Watch its in-use
count on the first run. If it is not used, the job silently runs on demand. A job cannot be
tied to one named reservation this way.

## 5. After every run — the three-command report recipe

These commands measure a finished run and build a report folder. The
[validation report prompt](../.github/prompts/end_to_end_validation_report_generation.prompt.md)
runs the same steps. Put sample CSVs of the landed tables in `runs/<JOB_ID>/`, which Git ignores.

**1. Analyse the samples offline:** duplicates, repetition, empty values, key uniqueness.

```bash
python scripts/e2e/e2e_validation_analysis.py \
  $(for c in <CSVS>; do echo --csv $c; done) \
  --schema <SCHEMA> --pk <PK> --identity-cols <IDENTITY_COLS> \
  --batch-size <BATCH_SIZE> \
  --out runs/<JOB_ID>/e2e_validation_metrics.json
```

**2. Probe the live tables and the job:**

```bash
python scripts/e2e/e2e_gcp_probe.py \
  --project <PROJECT> \
  --source-fqn <SOURCE_FQN> --landing-fqn <LANDING_FQN> \
  --quality-dataset <QUALITY_DATASET> \
  --region <REGION> --pk <PK> \
  $(for j in <JOB_IDS>; do echo --job-id $j; done) \
  --run-id <RUN_ID> \
  --engine-label b1_rag=<JOB_ID_1> --engine-label b2_library=<JOB_ID_2> \
  --out runs/<JOB_ID>/e2e_gcp_metrics.json
```

**3. Export the bundle.** It writes `real/` (private) and `oss/` (names replaced), and fails
if its leak check finds a private name:

```bash
python scripts/e2e/e2e_bundle_export.py \
  --metrics gcp=runs/<JOB_ID>/e2e_gcp_metrics.json \
  --metrics offline=runs/<JOB_ID>/e2e_validation_metrics.json \
  --metrics stats_diff=runs/<JOB_ID>/stats_diff.json \
  --metrics freetext_crosscheck=runs/<JOB_ID>/freetext_crosscheck_metrics.json \
  --doc stats_diff=runs/<JOB_ID>/stats_diff.md \
  --doc freetext_crosscheck_report=runs/<JOB_ID>/freetext_crosscheck_report.md \
  $(for c in <CSVS>; do echo --csv $c; done) \
  --report output/end_to_end_validation_report_YYYY_MM_DD_HH_MM.md \
  --out-root runs \
  --no-redact-values \
  --prune-inputs
python scripts/e2e/build_full_report.py \
  --dir runs/<JOB_ID>/real \
  --dir runs/<JOB_ID>/oss
```

- Keep the four `--metrics` labels as they are. Drop the pair of a step you did not run.
- `--prune-inputs` deletes the metrics files it copied, after a clean check.
- **Share only `oss/`.** `real/` and its `mapping.json` stay on your machine. Job ids and job
  names are not replaced.
- Never commit a bundle. `scripts/dsg/precheck.py` refuses any `evidence/` folder.

### 5a. Evaluate a run

The [evaluator](../packages/sdfb-evaluation/README.md) scores the landed tables against the
source, in its own CPU job. It never fails the generation run.

![A CPU job reads the landed tables and the source, scores them on four families and writes the evaluation tables](assets/diagrams/evaluation-job.svg)

**Evaluate the same day, before anything else writes to the landing tables.** The evaluator
finds the rows and the source of the run through BigQuery time travel. After that window
(seven days by default), it cannot find the rows of the job.

| Start it from | How | Use it when |
| :-- | :-- | :-- |
| the generation DAG | nothing: `run_evaluation` is true by default | always, unless you turn it off |
| the standalone DAG | trigger `sdfb_evaluation_framework` with a `generation_job_id`, a list of them, a `run_id` or `tables` | the run has already landed |
| a checkout | `sdfb-eval`, below | you want to see the plan, or read a result |
| the template | `sdfb_job=evaluation,generation_job_id=<JOB_ID>,disk_size_gb=200` | there is no Composer |

```bash
cd packages/sdfb-evaluation
uv run sdfb-eval plan --dry_run --project <PROJECT> --region <REGION> --job_id <JOB_ID>
uv run sdfb-eval run --project <PROJECT> --region <REGION> --job_id <JOB_ID>
uv run sdfb-eval report --project <PROJECT> --evaluation_id <ID>
```

`run` exits with 0 when it finished, 1 when `--fail_on` tripped, 2 for a wrong argument and
3 when the evaluation failed.

The generation DAG runs one launch at a time (`max_active_runs=1`), and it waits until the
evaluation has started. Later triggers queue behind it.

**How to read a score:**

| Field | Read it as |
| :-- | :-- |
| `value` and `baseline_value` | The baseline is what a perfect copy of the reference sample scores. Good means near the baseline, not near zero. |
| noise floor | A difference below it is sampling noise and reads `PASS`. |
| `row.memorization_lift` and other lifts | Copies of the sample against copies of rows never seen. 1 is chance. |
| `row.dcr_train_holdout_share` | 0.5 is chance. |
| the status of the evaluation | It describes the evaluation, not the data. `PARTIAL`: a table was not evaluated. |

Privacy metrics are risk indicators, not guarantees. For a full assessment, use the
[evaluation report prompt](../.github/prompts/end_to_end_evaluation_report_generation.prompt.md).

#### A RUNNING row that never closes

The launch writes a `RUNNING` row, and the job later adds a `FINAL` row. When a launch or a
job dies, someone else must add it. The GUI shows such a row as **Stale** after 24 hours.

| What died | Who closes the row |
| :-- | :-- |
| a launch or job started by the standalone DAG | the DAG, after its task retries |
| the launcher of a chained evaluation | the generation DAG, after its task retries |
| a chained job, after it started | **nobody** |
| a job started by hand, after the command stopped watching | **nobody** |
| a job whose id or state the DAG cannot read | **nobody**; the DAG logs a warning |

With Composer's default of two retries, the DAG closes a row about ten minutes after the job
died. To close one by hand:

1. **List the open evaluations:**

   ```sql
   SELECT evaluation_id, recorded_at, `trigger`, generation_job_id,
          TIMESTAMP_DIFF(CURRENT_TIMESTAMP(), recorded_at, HOUR) AS hours_open
   FROM `<PROJECT>.<QUALITY_DATASET>.evaluation_latest`
   WHERE event = 'RUNNING'
   ORDER BY recorded_at;
   ```

2. **Make sure that no job still runs for it:**
   `gcloud dataflow jobs list --region <REGION> --status active`. Evaluation jobs are named
   `sdfb-evaluation-…`.
3. **Add the final row.** An evaluation that already has one is skipped. This statement was
   not run on BigQuery in this form, so run its `SELECT` first:

   ```sql
   INSERT INTO `<PROJECT>.<QUALITY_DATASET>.evaluation_data_history`
   SELECT * REPLACE (
     'FINAL' AS event,
     'FAILED' AS status,
     'closed by hand: the launch ended without a result' AS status_reason,
     CURRENT_TIMESTAMP() AS recorded_at,
     CURRENT_TIMESTAMP() AS finished_at)
   FROM `<PROJECT>.<QUALITY_DATASET>.evaluation_data_history` AS running
   WHERE running.evaluation_id IN ('<evaluation id>')
     AND running.event = 'RUNNING'
     AND NOT EXISTS (
       SELECT 1 FROM `<PROJECT>.<QUALITY_DATASET>.evaluation_data_history` AS closed
       WHERE closed.evaluation_id = running.evaluation_id AND closed.event = 'FINAL')
   QUALIFY ROW_NUMBER() OVER (
     PARTITION BY running.evaluation_id ORDER BY running.recorded_at DESC) = 1;
   ```

4. **Remove its source rows.** A launch that died late leaves reference rows under
   `<temp_location>/sdfb-evaluation/<evaluation_id>/panel/`. Delete that folder, or let the
   bucket's lifecycle rule do it.

Two cases can fool the DAG. If you clear a finished DAG run, it no longer finds the older
row. If two evaluations of one job run in one DAG run, one can close the row of the other.

## 6. Stores, flags, and experiment hygiene

### 6a. Free-text pool store (optional, provision once)

Without this table, every worker process asks the model for every pool again. In one run
that took 19.1 GPU-hours and 68 minutes
([ADR 0020](adr/0020-freetext-pools-as-persisted-artifact.md)). Create it once:

```bash
bq mk --table "${PROJECT}:synthetic_rag.freetext_pools" \
  config/bq_schema/synthetic_rag/freetext_pools.schema.json
```

Then pass `--freetext_pools_table`. A slow run that logs `freetext_pool_store_absent` did
not get the flag.

### 6b. Target-table bootstrap flags

- **`--create_if_not_exists=true`** creates a missing landing table. The default is false, so
  a typing error in a table name fails instead of creating a table.
- **`--ddl_uri` is optional.** The launcher reads the live schema first, and uses the file
  only when that read fails.

### 6c. `--uniqueness_mode`

| Value | Duplicates | When rows land | Use it when |
| :-- | :-- | :-- | :-- |
| `exact` (default) | go to the DLQ | after one full shuffle | you want no duplicates |
| `exact_chained` | go to the DLQ | after three full shuffles | you compare with old runs |
| `streaming` | **land**, and are counted | while they are generated | you want rows early and accept a second run |

With `streaming`, a run with too many duplicates still reads `FAILED_BLOCKER`. Run it again
with `--write_disposition=overwrite`.

### 6d. Do not confound experiments

A stored pool hides the change you want to measure. The pool's key is the content of the
sample, so **a new column rule or prompt does not make a new pool**. Delete the old ones first:

```bash
bq query --use_legacy_sql=false \
  "DELETE FROM \`${PROJECT}.synthetic_rag.freetext_pools\`
   WHERE reference_digest = '<digest>'"
```

Settings that shape a pool are part of its key, so two arms that differ in one of them do
not share pools ([§2b](#2b-launch-with-a-config-file)). Leave out columns of control
characters when you compare runs: they never use the model.

### 6e. `--rag_row_docs_limit` (B.1 row documents)

How many reference rows `b1_rag` embeds as examples. The default is 1,024, and a value above
the sample size is lowered to it ([ADR 0019](adr/0019-rag-population-scoped-to-consumers.md)).

| The store holds, for this sample and embedder | With `--build_rag_layer` and `--rag_chunks_table`, the launch |
| :-- | :-- |
| nothing | embeds the first N rows and the distinct text values |
| N rows or more | skips the step (`rag_population_skipped`) |
| fewer than N rows | adds only the missing rows (`rag_population_topup`) |

- **On the first launch, workers can embed the N rows themselves**, because the store is
  not full yet.
- **N is not part of the pool's key.** With a stored pool, a new N changes nothing.
- Each engine holds two copies of N × 384 numbers in memory.

## 7. Milestone log dictionary — reading worker logs

Moved to [`LOG_MILESTONES.md`](LOG_MILESTONES.md).

## 8. Extended pass criteria (stats, privacy, FK, marginals)

Check these after a campaign, on top of [section 2](#2-run-defaults--universal-pass-criteria).

1. **Statistics were stored completely.** Expect the tiers you ran, and 0 in the last column:

   ```sql
   SELECT stats_tier, profiler_version, COUNT(*) n,
          COUNTIF(sample_rows IS NULL) missing_sample_rows
   FROM `${PROJECT}.synthetic_rag.source_table_stats`
   GROUP BY 1, 2;
   ```

2. **No stored statistic quotes a value** of a column with many values. Expect no rows:

   ```sql
   SELECT `column` FROM `${PROJECT}.synthetic_rag.source_table_stats`
   WHERE `distinct` > 50
     AND JSON_VALUE(stats, '$.top_values[0][0]') IS NOT NULL;
   ```

3. **Both tiers exist** for one sample, after an `exact` run that follows a `sample` run.
4. **No child row lacks a parent.** Compare the whole key; a NULL key counts as "no parent":

   ```sql
   SELECT COUNT(*) AS orphans
   FROM `${PROJECT}.synthetic_data.<LANDING_B>` c
   LEFT JOIN (SELECT DISTINCT <REF_COLS>
              FROM `${PROJECT}.synthetic_data.<LANDING_A>`) p
     USING (<REF_COLS>)
   WHERE p.<FIRST_REF_COL> IS NULL
     AND c.<FIRST_FK_COL> IS NOT NULL;
   ```

   Before the run, the `relationship_model` card in the launcher log must show enforced
   edges. With `0 enforced`, nothing later can give you integrity.
5. **Distributions match.** In `stats_diff`, `numeric.decile_ks` is at most about 0.2, and
   `entropy_gap` and `top1_delta` are near 0.
6. **Text is varied.** The distinct count is not stuck at the pool size.
7. **The `freetext.*` rules pass** in [`thresholds.yml`](../config/thresholds.yml).
   `freetext.copy_fraction` allows 1 in 10,000, for chance matches.

`scripts/e2e/freetext_crosscheck.py` gives the detail per text column.

## 9. Launch recipes

### 9a. Constraint acceptance rerun (after `llm_prompt_constraint` edits)

Use this after you change a [column rule](DDL_CONTRACT_GUIDE.md).

1. Apply the change to the **landing** table's descriptions. The next launch reads them live.
2. Delete the stored pools of those tables. If you skip this, the old pools hide your edit:

   ```sql
   DELETE FROM `${PROJECT}.synthetic_rag.freetext_pools` WHERE reference_digest IN (
     SELECT DISTINCT reference_digest
     FROM `${PROJECT}.synthetic_rag.source_table_stats`
     WHERE table_fqn IN ('<A_FQN>','<B_FQN>'));
   ```

3. Launch each table.
4. Before you read any metric, check three log lines. `build_info` names your build,
   `target_metadata_overlaid` counts your rules, and `prompt_constraints_found` shows a new
   `clause_sha12` for each edited column.
5. Compare the text shapes with `freetext_crosscheck.py`. For columns with a fixed format,
   read `shape_head_tv` (near 0 is good), not the recall.

### 9b. Relational run — parent + FK child (full config recipe)

Declare tables, keys and edges in
[`config/relationships/<model>.yaml`](../config/relationships/README.md). Descriptions of
tables are not read for this ([ADR 0032](adr/0032-relationships-as-config.md)).

1. **See the plan without a launch.** It shows each edge and its
   [role](DESIGN.md#42-several-parents-every-edge-gets-a-role):

   ```bash
   uv run --no-sync python3 scripts/relationships/card.py --table <CHILD>
   ```

2. **Launch any table of the group.** With `generate_fk_relationships` on, the whole group
   runs in one job, parents first. `--num_rows` sizes only the roots.
3. **Read the row projection** ([§2a](#2a-sizing-a-launch--read-the-row-projection-before-you-pay-for-it))
   and the `MODEL ADJUSTED` block, if there is one.
4. **After the run,** check for orphans (§8.4) and repeated keys. Expect 0 rows:

   ```sql
   SELECT COUNT(*) AS duplicated_pk_tuples FROM (
     SELECT <PK_COLS>, COUNT(*) AS c
     FROM `${PROJECT}.synthetic_data.<CHILD>`
     GROUP BY <PK_COLS>
     HAVING c > 1
   )
   ```

   Rows here while `validation_runs` counts none mean that the check in the job missed them.
5. **To run one job per table instead,** use [`scripts/run_tableset.py`](../scripts/run_tableset.py).
6. **For one verdict per table and check,** use the
   [key validator prompt](../.github/prompts/e2e_fk_pk_validator.prompt.md).

| Flag | Default | What it does |
| :-- | :-- | :-- |
| `--on_model_conflict` | `adjust` | When the source proves that a `pk:` is not a key, `adjust` drops it for this run and `stop` ends the launch. |
| `--fk_candidate_cap` | 64 | How many matching rows of a second parent each shared value can use. Raise it for variety, lower it when requests get too large. |
| `--fk_fanout_stats_table` | empty | Stores the measured children per parent, so the next launch does not scan the source again. |
| `--driven_uniqueness_mode` | `streaming` | A child's key is unique by construction, so it skips the shuffle. A child with identity columns uses `exact`. |
| `--fk_parent_landing` | empty | `project.dataset` of parents that landed in an **earlier** job. The child draws its keys from them. |

**After an adjusted run** ([ADR 0038](adr/0038-measured-conflicts-adjust-the-model.md)), this
is normal for the adjusted table:

- Its keys repeat as often as in the source. Compare the count with `landing_repeat_share`,
  not with 0, and read `repeat_share_within_tolerance`.
- `pk.duplicate` is listed in `excluded_blocker_rules` and does not count toward the gate.
- Its `identity.unique` is not measured.
- Its child tables are smaller, because they use its distinct keys.

**`fk.unmatched` is a fact about the source.** A second parent has no row for that key. The
engine writes NULL when every column concerned can be NULL and is not in the primary key.
Otherwise the key is dropped and counted here.

**The fan-out store does not notice changes in the source.** Its key is the source table, the
edge and the model file. When the source changes, delete that table's row in
`fk_fanout_stats`.

### 9c. 10M scale (warm everything)

1. Run the same tables once at a smaller size, and do not empty the stores after it.
2. Launch with `num_rows=10000000`, `batch_size=1000`, `initial_workers=4`,
   `autoscaling=fixed` and `sdk_containers=multi`.
3. Check in the log that the run is warm: `pool_build_skipped`, `freetext_pool_store_hit`,
   `b1_chunks_reused` and `source_stats_skipped`.
4. Expect 6,000 rows per second or more.
5. Read `copy_ratio_substantive` again for number columns that act as identifiers. Chance
   matches grow with the number of rows.

If the source changed, the sample changes too, and the run is cold: a pool build then takes
41 % to 53 % of the time. A fully warm run may never start the model, so it can run on CPU
workers.

### 9d. Whole-model launch — every enabled table of one model

One launch generates every table with `enabled: true` in one model file, in batches of at
most `max_tables_per_job` ([ADR 0045](adr/0045-whole-model-launches.md)).

![A model is split into batch jobs; each table gets its own verdict in validation_runs, and the DAG task reports the tables that failed](assets/diagrams/batch-verdicts.svg)

**1. Plan it.** This needs no Google Cloud access for a local model file:

```bash
uv run --no-sync python3 scripts/launch/run_model.py --dry_run \
  --relationships_uri=<model>.yaml --source_dataset=<project>.<source_dataset> \
  --landing_dataset=<project>.<landing_dataset> \
  --dlq_table=<project>.synthetic_data_quality.dlq --num_rows=<N> \
  --run_id=plan --model_uri=gs://<bucket>/synthetic/models/<family>/<model>/<version>/
```

**2a. Launch it from Composer.** Trigger the generation DAG with `tables` = `all`,
`relationships_uri` (one `gs://` **file**), `source_dataset`, `landing_dataset` and `num_rows`.

- An empty value uses the default of the [overlay](DEPLOY_WORKFLOWS.md#workflow-3-import-the-generation-dag).
- `launch.tables` in a config file wins over the `tables` parameter.
- `max_parallel_jobs` batches run at once (3 by default). At that cap, 14 batches of half an
  hour take about 2.5 hours.
- Each batch is evaluated by itself when it is done.
- A batch that fails for lack of capacity is launched again after 10, 20 and 40 minutes, up
  to `capacity_retries` times (3 by default).

**2b. Launch it from a checkout.** Use the command of step 1 without `--dry_run`, with a new
`--run_id`, and add the options that the DAG would pass:

```bash
  --validation_runs_table=<project>.synthetic_data_quality.validation_runs \
  --embedder_uri=<embedder URI> --env=<env> --engine=<b1_rag or b2_library> \
  --write_disposition=<append or overwrite> \
  --rag_chunks_table=<table> --freetext_pools_table=<table> --source_stats_table=<table> \
  --runner=DataflowRunner --project=<project> --region=<region> \
  --temp_location=gs://<bucket>/temp --staging_location=gs://<bucket>/staging \
  --sdk_container_image=<the image of the template> \
  --machine_type=g2-standard-8 --max_num_workers=4 \
  --experiments=use_runner_v2 --experiments=upload_graph \
  --experiments=enable_secure_boot \
  --experiments="worker_accelerator=type:nvidia-l4;count:1;install-nvidia-driver" \
  --experiments=automatically_use_created_reservation \
  --subnetwork=<subnetwork> --service_account_email=<service account> \
  --no_use_public_ips --max_parallel_jobs=2
```

- **`--sdk_container_image` is required here.** Beam's own image has no `sdfb_core`.
- **Without `--validation_runs_table` there are no verdicts**, and the evaluation finds nothing.
- Add `--experiments="use_network_tags=<tags>"` if your network needs tags.
- For a T4: `--gpu=t4`, `n1-standard-8` and
  `worker_accelerator=type:nvidia-tesla-t4;count:1;install-nvidia-driver:5xx`.
- Do not run it inside the image. There it counts as a template launch and refuses several batches.

It waits for every batch and prints one line per batch. Logs go to
`runs/model-launch/<run id>/bNN.log`. It ends with two commands: the evaluation, and the
query for tables that failed. Exit 0 means that every batch finished, 1 that one failed, 2
that nothing was launched. **Ctrl-C does not cancel the Dataflow jobs**; it prints the commands that do.

**The evaluation options.** Run the printed `sdfb-eval` command from the repository root,
and add:

```bash
  --sdk_container_image=<the image of the template> --disk_size_gb=200 \
  --machine_type=e2-standard-8 --max_num_workers=8 \
  --experiments=use_runner_v2 --experiments=enable_secure_boot \
  --subnetwork=<subnetwork> --service_account_email=<service account> \
  --no_use_public_ips
```

**3. Read the verdicts.** The last task of the DAG run prints one line per table that did
not pass, and fails the run:

```text
TABLE VERDICTS | <N> planned · <P> passed · <F> failed · <M> no row
  <project>.<landing_dataset>.<table> | FAILED_BLOCKER | <the reason>
```

| Verdict | It means | To run it again |
| :-- | :-- | :-- |
| `FAILED_PREFLIGHT` | The table and its group were skipped. The rest of the batch landed. | Fix the cause. Launch a copy of the model with only those tables enabled. |
| `FAILED_BLOCKER` | The table landed, but too many rows broke a rule. | the same |
| `FAILED_NO_ROWS` | The table landed nothing. | the same |
| `NO ROW` | The batch job did not finish. | Clear the `launch` task of its bundle, with the tasks after it. |

Clearing the `launch` of a batch that **did** finish runs the whole batch again. Marking a
waiting task as failed does not cancel its Dataflow job.
