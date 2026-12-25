# Deployment prerequisites — GCS & BigQuery

What must exist before a run: buckets, tables, files and roles. **The pipeline creates none
of it.** A missing table or bucket fails the job, so a typing error cannot create a table.

One command checks everything on this page and changes nothing in Google Cloud:

```bash
uv run python scripts/deployment_prerequisites.py \
    --project my-proj --source-table my-proj.raw.customers \
    --model-uri gs://my-proj-models/synthetic/models/gemma4/e4b-it/v1/ \
    --staging-bucket my-proj-dataflow-staging \
    --templates-bucket my-proj-dataflow-templates \
    --rag-chunks-table my-proj.synthetic_rag.rag_chunks
```

Create things in this order: datasets, tables, buckets, model weights, then roles. For a
personal project, [`public_cloud/deploy/gcp/`](../public_cloud/deploy/gcp/README.md) has
scripts that do it all.

## ① Portable core

### GCS — buckets & objects

You need a bucket for models and one for staging and temporary files. Templates need a third
bucket or a prefix.

| What | Path | Needed for |
| :-- | :-- | :-- |
| **LLM weights** | `gs://{bucket}/synthetic/models/{family}/{model}/{version}/` | every run ([files](MODEL_LAYOUT.md)) |
| **Embedder weights** | `gs://{bucket}/synthetic/models/embedders/{model}/{version}/` | `b1_rag`; without them it uses a simple hash embedder |
| **Staging and temp** | `gs://…-dataflow-staging/{staging,temp}/` | every run |
| **Flex Template** | `gs://…-dataflow-templates/synthetic/sdfb-<ver>-template.json` | launches from a template ([build](DEPLOY_WORKFLOWS.md)) |
| **DDL file** | any `gs://…_ddl.json`, passed as `--ddl_uri` | optional: used only when the live schema cannot be read |
| **Adapters** | `nemo.adapters_uri` | optional, `b5_nemo_safe_synthesizer`; **as private as the source** |
| **NeMo worker image** | `<registry>/<image>-nemo:<version>` | `b5_nemo_safe_synthesizer` ([build](DEPLOY_WORKFLOWS.md#workflow-1-the-second-image-for-fine-tuning)) |

### BigQuery — datasets & tables

Create the datasets `synthetic_data`, `synthetic_data_quality` and `synthetic_rag` in the
region of the source data. The schema files are in `config/bq_schema/<dataset>/<table>.schema.json`.

| Table | Partition by day on | Needed? | Without it |
| :-- | :-- | :-- | :-- |
| the source table | – | yes, read only | – |
| `synthetic_data.<table>`, the landing table | as the source | yes ([steps](#provisioning-the-landing-table-step-by-step)) | the load fails |
| `synthetic_data_quality.dlq` | `dlq_inserted_at` | yes | the load fails |
| `synthetic_data_quality.validation_runs` | `created_at` | recommended | no verdicts, no generation record |
| `synthetic_data_quality.fk_fanout_stats` | – | optional | each launch measures the source again |
| `synthetic_data_quality.adapter_fits` | `created_at` | optional, for an engine that fine-tunes | no record of the adapters and their fits |
| `synthetic_data_quality.serving_telemetry` | `created_at` | optional, the same | no record of what the model server did |
| `synthetic_rag.rag_chunks` | `created_at` | for `--build_rag_layer` | `b1_rag` embeds its rows on each run |
| `synthetic_rag.freetext_pools` | – | optional | every worker process asks the model for each pool again |
| `synthetic_rag.source_table_stats` | – | optional | statistics stay in the log and a file |
| `synthetic_data_quality.evaluation_*` | created by the evaluator | for evaluations | [Evaluator](#evaluator-optional-a-separate-job-after-generation) |

```bash
bq mk --schema config/bq_schema/synthetic_data_quality/dlq.schema.json \
      --time_partitioning_field dlq_inserted_at project:synthetic_data_quality.dlq
bq mk --schema config/bq_schema/synthetic_data_quality/validation_runs.schema.json \
      --time_partitioning_field created_at project:synthetic_data_quality.validation_runs
bq mk --schema config/bq_schema/synthetic_data_quality/fk_fanout_stats.schema.json \
      project:synthetic_data_quality.fk_fanout_stats
bq mk --schema config/bq_schema/synthetic_data_quality/adapter_fits.schema.json \
      --time_partitioning_field created_at project:synthetic_data_quality.adapter_fits
bq mk --schema config/bq_schema/synthetic_data_quality/serving_telemetry.schema.json \
      --time_partitioning_field created_at project:synthetic_data_quality.serving_telemetry
bq mk --schema config/bq_schema/synthetic_rag/rag_chunks.schema.json \
      --time_partitioning_field created_at project:synthetic_rag.rag_chunks
bq mk --schema config/bq_schema/synthetic_rag/freetext_pools.schema.json \
      project:synthetic_rag.freetext_pools
bq mk --schema config/bq_schema/synthetic_rag/source_table_stats.schema.json \
      project:synthetic_rag.source_table_stats
```

**One set of tables serves every source.** Rows carry the source table and the version of
the embedder, so a new source needs no new store.

**The launcher finds `adapter_fits` and `serving_telemetry` beside `validation_runs`,** and no
flag names them ([ADR 0056](adr/0056-model-side-telemetry.md)). When one is missing or lacks a
column, the launch logs `telemetry_table_skipped` with the `bq` command and runs without its rows.

**When a release adds columns**, update the existing table with the same schema file. This
adds columns and rewrites no row:

```bash
bq update --schema config/bq_schema/synthetic_data_quality/validation_runs.schema.json \
      project:synthetic_data_quality.validation_runs
```

The five columns of [ADR 0038](adr/0038-measured-conflicts-adjust-the-model.md) are required
in `validation_runs`: without them the load is refused. The fourteen of
[ADR 0044](adr/0044-generation-record.md) and `status_reason` are optional: the generator
warns and writes the row without them.

**After the first run with 5,000 rows or more in `rag_chunks`**, add the vector index.
Searches work without it, but slower:

```sql
CREATE VECTOR INDEX rag_chunks_embedding_idx
ON `project.synthetic_rag.rag_chunks`(embedding)
OPTIONS(index_type = 'IVF', distance_type = 'COSINE');
```

#### Provisioning the landing table (step by step)

The landing table copies the schema of the source.

1. Extract the schema of the source:

   ```bash
   uv run python scripts/extract_ddl.py \
       --project "$(gcloud config get-value project)" \
       --dataset <source_dataset> --table <source_table> \
       --runner DirectRunner
   ```

2. Turn it into a BigQuery schema file. `--print-bq` also prints the `bq mk` command:

   ```bash
   uv run python scripts/derive_landing_schema.py \
       ./output/<source_dataset>/ddl_metadata_<source_dataset>_<source_table>.json \
       -o landing_ddl.json \
       --print-bq project:synthetic_data.<source_table>
   ```

3. Run the printed command, or use the file in Terraform. Copy the partitioning and the
   clustering that step 2 printed, because the file does not hold them:

   ```hcl
   resource "google_bigquery_table" "landing" {
     project    = var.project
     dataset_id = "synthetic_data"
     table_id   = "customers"
     schema     = file("${path.module}/landing_ddl.json")

     time_partitioning {
       type  = "DAY"
       field = "signup_at"
     }
     clustering = ["country", "tier"]
   }
   ```

4. Add your [column rules](DDL_CONTRACT_GUIDE.md) to the descriptions of this table.

### Config artifacts (required at run time)

| File | Passed as | Without it |
| :-- | :-- | :-- |
| `config/thresholds.yml` | `--thresholds_uri` | the blocker gate lets everything pass |
| `config/relationships/*.yaml` | `--relationships_uri` | every table is generated alone |
| `config/models.yml` | not passed: a list to look up | – |

### IAM — Dataflow worker SA

| Role | On | For |
| :-- | :-- | :-- |
| `roles/dataflow.worker` | the project | running the job |
| `roles/artifactregistry.reader` | the image repository | pulling the image |
| `roles/bigquery.dataViewer` | every source dataset, also one that a model names in `source_table` | the sample and the statistics |
| `roles/bigquery.dataEditor` | the landing, quality and RAG datasets | loads, and `TRUNCATE` of a table that landed no row |
| `roles/bigquery.jobUser` | the project | queries and loads |
| `roles/bigquery.readSessionUser` | the project | fast reads of source values; without it the read is slow |
| `roles/storage.objectViewer` | the models bucket | the weights |
| `roles/storage.objectAdmin` | the staging and temp bucket | the job's files |

### Composer: the generation DAG's folder ([ADR 0043](adr/0043-generator-config.md), [ADR 0045](adr/0045-whole-model-launches.md))

One DAG launches one table, a group or a whole model. It needs four files in its folder, and
its service account needs three roles: see
[`DEPLOY_WORKFLOWS.md`](DEPLOY_WORKFLOWS.md#workflow-3-import-the-generation-dag).

Set these Airflow Variables: `PROJECT_ID`, `REGION`, `DATAFLOW_SUBNET` and `SA_DATAFLOW`.
`DATAFLOW_NETWORK_TAGS` (separated by semicolons) and `SDFB_MAX_PARALLEL_JOBS` are optional.

### Whole-model launches (optional; [ADR 0045](adr/0045-whole-model-launches.md))

- **GPU quota.** Each batch job can hold four GPUs, and
  [`max_parallel_jobs`](DEPLOY_WORKFLOWS.md#how-many-batches-run-at-once) run at once. The
  default of 3 needs 12.
- **A shared Composer 3 environment with many DAG files.** The scheduler removes a DAG that it
  has not parsed for 600 seconds. Set `[scheduler] dag_stale_not_seen_duration` well above
  your parse cycle, for example 3600. The scheduler logs `Found (N) stales dags` when this happens.

### Evaluator (optional; a separate job after generation)

The generation DAG evaluates each run by default. Either prepare this part, or trigger with
`run_evaluation` false. The evaluator uses the same image and the same template
([ADR 0041](adr/0041-evaluation-standalone-package.md)).

**Tables.** Create the four tables and two views once. The dataset must exist:

```bash
uv run --project packages/sdfb-evaluation sdfb-eval schemas --project <PROJECT> --apply
```

An existing registry needs a migration before a new evaluator writes to it
([`UPGRADE_ACCEPTANCE.md`](UPGRADE_ACCEPTANCE.md#1-migrate-the-tables)).

**Roles**, for the account that runs the evaluation (the Dataflow service account when the
DAG starts it):

| Role | On | Needed when |
| :-- | :-- | :-- |
| `roles/bigquery.jobUser` | the project | always |
| `roles/bigquery.dataViewer` | source, landing and `validation_runs` datasets | always |
| `roles/bigquery.dataEditor` | the quality dataset | always |
| `roles/dataflow.viewer` | the project | the evaluation knows the generation job's id |
| `roles/bigquery.resourceViewer`, `roles/logging.viewer` | the project | the job id is all it knows, so it looks up the tables |
| `roles/bigquery.readSessionUser` | the project of each table it reads | optional: fast reads |
| `bigquery.tables.createSnapshot` and `getData` | the source and landing tables | optional: fixes the source at the start of the run |
| `bigquery.tables.deleteSnapshot` | the temporary dataset | optional: lets a snapshot expire |
| `roles/secretmanager.secretAccessor` | the secret | only with `--label_key_uri` |

- **No snapshot permission:** the evaluation reads the source as it is now, and warns.
- **No `readSessionUser`:** the evaluation pages through the table, up to 3.7 GB per minute
  per project (7.5 GB in the US and EU multi-regions). Use `mode=sampled` for large tables.

#### Temp and staging locations: where the reference panel is

**Treat both locations as source data.** The launch writes source rows, in clear, under
`<temp_location>/sdfb-evaluation/<evaluation_id>/panel/`, up to twice `reference_rows_limit`
per table. The job graph in the staging location holds table names, column names and quantiles.

1. Let only the worker account and people who may read the source read these prefixes. The
   launcher must be able to create objects in the temp location.
2. Add an [Object Lifecycle](https://cloud.google.com/storage/docs/lifecycle) rule that
   deletes objects after a few days, for the two prefixes only. Keep it longer than your
   longest job. The evaluation does not delete these files.
3. Check the bucket's [soft delete](https://docs.cloud.google.com/storage/docs/soft-delete)
   setting. By default, deleted objects can be recovered for seven days.

**Time travel.** Evaluate while the source and the landing table still have their history,
seven days by default.

## ② Optional hardening

- **Private workers.** The DAG starts workers without a public IP, so the subnet needs
  Private Google Access. It also turns on Secure Boot. Add network tags and KMS keys as your
  project requires.
- **Images** come from Artifact Registry through the worker account's role. No registry
  password is needed ([ADR 0015](adr/0015-worker-image-via-artifact-registry.md)).
- **Another region.** The region and the GPU are parameters. The default region is a decision
  for data residency ([ADR 0004](adr/0004-europe-west3-region.md)).

## Preflight checklist — `scripts/deployment_prerequisites.py`

The script writes `output/deployment_prerequisites_YYYY_MM_DD_HH_MM.md`. It exits with 0
when all is well and 1 when something needs work. **ACTION** means that you must do
something, and **SKIP** that a part is optional or could not be read. The script's docstring
has the same list: keep them in step.

| # | Check | If it fails |
| --: | :-- | :-- |
| 1 | **Source DDL** is extracted, and its schema file written | Check your BigQuery access. |
| 2 | **Landing schema** is derived from it | Fix step 1 first. |
| 3 | **Local weights** are complete under `./models/` | Download them ([`MODEL_LAYOUT.md`](MODEL_LAYOUT.md)). |
| 4 | **Tables** exist: source, landing, `dlq`, `validation_runs` | Create them. `adapter_fits` and `serving_telemetry` (4e): missing is SKIP, a column short is ACTION. |
| 5 | **Staging bucket** exists | Create it. |
| 6 | **Templates bucket** exists | Create it, or build the template. |
| 7 | **Datasets** exist | Create them. |
| 8 | **Others:** weights in Cloud Storage, the optional DDL file, local config files | Upload or restore them. |
| 9 | **`rag_chunks`** has the right columns, partition and index | Create it. `--rag-chunks-table ''` skips it. |
| 10 | **`freetext_pools`** has the right columns | Missing is SKIP, a different schema is ACTION. |
| 11 | **`source_table_stats`** has the right columns, `sample_rows`, `stats_tier` and `profiler_version` included | Missing is SKIP. For an old table, run `bq update` with the schema file. |
| 12 | **Relationship models** load, and their enabled tables exist | Fix the file, create the tables, or set `enabled: false`. |
| 13 | **Evaluation:** files, dataset, four tables, two views, template, label key | Nothing there is SKIP. `--require-evaluation` makes it ACTION. A half-made or different table is ACTION. |

Pass an empty value to leave out a store, for example `--source-stats-table ''`.
