# The evaluator on Dataflow

[README](../README.md) · [CLI](CLI.md) · **Dataflow** ·
[Composer](COMPOSER.md) · [Results](RESULTS.md) · [GUI](../GUI.md)

**On Dataflow the evaluator is a CPU-only batch job. It starts from the same image and Flex Template as generation.** This package has no image or template of its own ([ADR 0041, amendment of 2026-10-06](../../../docs/adr/0041-evaluation-standalone-package.md#amendment-2026-10-06-one-image-one-template)). [How it is built](../README.md#how-it-is-built) says how the image carries it.

## What runs where

![The launcher VM pulls the image, plans, writes RUNNING, builds the graph and submits within 12 minutes; the Dataflow job then reads both sides, computes the metrics and writes FINAL](../../../docs/assets/diagrams/evaluation-launch.svg)

The template entry (`src/sdfb_evaluation/cli/run_evaluation.py`) takes the flags of `sdfb-eval run`. It submits the job, returns without waiting, and never applies `--fail_on`.

- If something raises before the submission, the entry writes the `FAILED` row.
- After the submission, the job writes the `FINAL` row.
- A job that dies leaves its `RUNNING` row open ([who closes it](RESULTS.md#the-registry)).

## Launch it from the template

```bash
gcloud dataflow flex-template run sdfb-evaluation-$(date +%s) \
  --project <PROJECT> --region <REGION> \
  --template-file-gcs-location gs://<TEMPLATES_BUCKET>/synthetic/sdfb-<VERSION>-template.json \
  --parameters sdfb_job=evaluation,generation_job_id=<GENERATION_JOB_ID>,disk_size_gb=200 \
  --temp-location gs://<BUCKET>/temp \
  --worker-machine-type e2-standard-8 --launcher-machine-type e2-standard-8
```

In the Dataflow Solution Guides copy the template path is `${TEMPLATE_PATH}`. The launcher supplies the runner, project and region, so they are not parameters. An unset parameter arrives as an empty string and means "not given".

| Parameter | Why it matters |
| :-- | :-- |
| `sdfb_job=evaluation` | selects the evaluator. Without it the launch is a generation launch and fails |
| a target | exactly one, as in [CLI.md](CLI.md#a-target-exactly-one). `generation_job_id` is the template's name for `--job_id`, because the launcher drops a parameter named `job_id` |
| `disk_size_gb=200` | the workers unpack the multi-GB image, and the evaluator sets no boot disk itself. Never pass it empty: Beam refuses an empty number |
| `scope=manual` | with `seed_table`, `tables` or a model alone: reads each landing table whole |
| `reference_rows_limit`, `validation_runs_table` | with a hand-named target: rebuild and verify the reference sample for the privacy metrics |
| `mode` | empty means exact on Dataflow. Use `sampled` for tables too large to read in full |
| `output_dataset`, `temp_dataset` | where the four tables, and the expiring scope, pin and sample tables, go |

`generation_job_id` alone is the full lookup. It reads the job's log and BigQuery job metadata, so it needs `roles/logging.viewer`, `roles/dataflow.viewer` and `roles/bigquery.resourceViewer`.

The seed path reads no log. The launched table names the tables, and the job id is only the launch's identity:

```bash
--parameters sdfb_job=evaluation,seed_table=<TABLE>,landing_dataset=<PROJECT>.<LANDING_DATASET>,reference_dataset=<PROJECT>.<SOURCE_DATASET>,scope=manual,generation_job_id=<GENERATION_JOB_ID>,reference_rows_limit=10000,validation_runs_table=<PROJECT>.synthetic_data_quality.validation_runs,disk_size_gb=200
```

`docker/flex_template_metadata.json` has each parameter with its help text. The evaluator's start with "Evaluation only".

## Or from the command line

```bash
sdfb-eval run --runner DataflowRunner \
  --project <PROJECT> --region <REGION> --job_id <GENERATION_JOB_ID> \
  --temp_location gs://<BUCKET>/temp \
  --sdk_container_image <THE_DEPLOYMENT_IMAGE> --disk_size_gb 200
```

- The defaults on this runner are `--mode exact --sink bq`.
- The command waits for the job, so `--fail_on` decides its exit code.
- **Pass `--sdk_container_image` outside the image.** Without it the workers boot the stock Beam image and cannot import `sdfb_evaluation`.
- The evaluator adds the experiment `upload_graph` and sizes the workers' side-input cache from the plan. It keeps your other Beam arguments.
- The job name is `sdfb-` plus the `evaluation_id` in lower case, unless you give `--job_name`.

## The read path

**A project that refuses a read session costs speed, not the evaluation.** After the prepare statements, the launch asks for one read session per project of the tables it will read:

| The project's answer | The launch |
| :-- | :-- |
| accepted | reads its tables with `DIRECT_READ`, the [BigQuery Storage Read API](https://docs.cloud.google.com/bigquery/docs/reference/storage) |
| refused with 403 | pages its tables with [`tabledata.list`](https://docs.cloud.google.com/bigquery/docs/paging-results), and logs one `WARNING` |
| any other error | fails, with a `FAILED` row |

| | `DIRECT_READ` | Paged read |
| :-- | :-- | :-- |
| Needs, on the read table's project | `bigquery.readsessions.create` (`roles/bigquery.readSessionUser`) | `bigquery.tables.get` and `getData` (`roles/bigquery.dataViewer`) |
| Speed | the API's streams | [3.7 GB per minute, 7.5 GB in the US and EU](https://docs.cloud.google.com/bigquery/quotas). The quota belongs to the project that holds the table, and all its readers share it |
| A table that changes during the read | is read as the session saw it | fails the job (`TableChangedError`): evaluate when nothing writes to it |
| A throttled request | the client's retry | waits up to 60 s between attempts, for 15 minutes in all, then fails |
| A table too large for it | | `--mode sampled` |

The warning starts `the BigQuery Storage Read API refused a read session on project`, and the registry row keeps it in `warnings`. If you grant the role later, the same image takes the fast read. No parameter chooses the path.

The paged read checks the table's row count and modification time after every row range. A pinned source, a sample and an `appends` scope cannot change during the read. The landing table of a `table` or `manual` scope and an unpinned source can.

**Failures stay per table.** A side that cannot be read, or a batch that cannot be encoded, turns that table's metrics into `not_evaluated` rows with the reason. A worker that runs out of memory fails its bundle instead, so the runner retries it (R113).

## The launcher's 12 minutes

A Flex Template launch has [12 minutes](https://docs.cloud.google.com/dataflow/docs/guides/troubleshoot-templates) for everything up to the submission, the image pull included. A larger launcher VM (`--launcher-machine-type`) pulls faster. Each step prints its seconds, in this order:

| Line | What it times |
| :-- | :-- |
| `evaluation <id>: target check`, `launch lookup`, `relationship models` | naming the tables and resolving the launch |
| `planning <id> <table>: locate`, `source pin`, `planning tables` | per table, one after another: metadata only |
| `planning <id> (all tables): dry runs` | the byte budget, before anything is billed |
| `planning <id> <table>: planning statistics`, `scope verification`, `reference panel` | one table's scans. Up to eight tables run at once, so these lines overlap |
| `planning <id> (all tables): scans` | the wall time of that whole phase |
| `planning <id> <table>: sampling`, then `(all tables): census` | table after table again |
| `evaluation <id>: RUNNING row`, `prepare statements`, `read path` | the registry row, the DDL, the read-session probe (at most 45 s per project) |
| `evaluation <id>: free text pools`, `pipeline options`, `graph`, `pipeline run`, then `submission` (their sum) | building the pipeline and handing it to the runner |
| `evaluation <id>: panel staging: <n> objects, <size>, <s>s (<w>s in the writes)` | the panel objects, written while the graph was built (part of `graph`) |
| `evaluation <id>: pipeline run: Starting GCS upload to …` | Beam's own upload lines, relayed |

[`RUN_PLAYBOOK.md` §5a](../../../docs/RUN_PLAYBOOK.md#5a-evaluate-a-run) says what a full-size launch must show. [ADR 0041, note of 2026-10-11](../../../docs/adr/0041-evaluation-standalone-package.md#the-launch-that-did-not-fit-2026-10-11) has the measured launch that did not fit.

## Three budgets

| Budget | Where the evaluator enforces it |
| :-- | :-- |
| BigQuery bytes, `--max_bytes_billed` | dry runs come first. A run above the cap stops before BigQuery bills anything. An `as_of_diff` scope reads about twice the table's bytes |
| Shuffle, `--max_shuffle_gb` | the plan predicts it (`predicted_shuffle_gb`) and value-samples the columns that do not fit. Nobody has compared the prediction with a real job |
| Worker memory | the full source's record hashes are a side input up to 160 MB, and a parent's keys up to 10 million. Above that the job shuffles instead |

**Size the workers from rows × columns.** On a laptop core the statistics ran faster than the encoder that turns BigQuery rows into arrays. The privacy block costs about sampled rows × panel rows × feature columns, whatever the table's size. Detection trains on one worker per table.

## The reference panel lives under the temp location

**Source rows, in clear, sit under the temp location. Restrict who can read it.** The privacy metrics need the reference sample R and an equal holdout H. On Dataflow the launch writes them as objects under `<temp_location>/sdfb-evaluation/<evaluation_id>/panel/`. The job graph carries only each object's name, sha256 and element count.

- The temp location is `--temp_location`, or the staging location when none is given.
- A worker checks the digest before it unpickles an object. The digest stops accidents; it hides nothing.
- **Give the location a lifecycle rule longer than a job.** Nothing deletes the objects when the job ends.
- A launch that cannot write there fails before it submits, with a `FAILED` row.
- The staging location is as sensitive: the graph names each column and carries the source's quantile grids, extremes included.
- A local run keeps the panel in the pipeline and writes no object.

[`DEPLOYMENT_PREREQUISITES.md`](../../../docs/DEPLOYMENT_PREREQUISITES.md), "Evaluator", lists the permissions, the lifecycle rule and the other roles.
