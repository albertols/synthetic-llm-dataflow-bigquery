# `sdfb-eval`: the command line

[README](../README.md) · **CLI** · [Dataflow](DATAFLOW.md) ·
[Composer](COMPOSER.md) · [Results](RESULTS.md) · [GUI](../GUI.md)

**One command plans, runs, reports on and compares evaluations.** Its entry point is `sdfb_evaluation.cli.main:main`.

## Install

Run this from the repository root. The package has its own environment and lock.

```bash
uv sync --project packages/sdfb-evaluation --frozen
uv run --project packages/sdfb-evaluation sdfb-eval --help
uv run --project packages/sdfb-evaluation pytest packages/sdfb-evaluation/tests -q -m "not gcp"
```

- Never pass `--active` to `uv` here. It would install this package's dependencies into the root environment.
- `uv` warns about `VIRTUAL_ENV` when the root environment is active, and ignores it. `env -u VIRTUAL_ENV uv …` silences the warning.
- Commands that reach BigQuery or Dataflow read Application Default Credentials.

Below, `sdfb-eval` stands for `uv run --project packages/sdfb-evaluation sdfb-eval`.

## The commands

| Command | What it does |
| :-- | :-- |
| `plan` | plan an evaluation without running it |
| `run` | run one evaluation (Beam arguments may follow) |
| `report` | render a stored evaluation |
| `compare` | compare two stored evaluations (A,B) |
| `catalogue` | print the metric catalogue |
| `schemas` | print or create the evaluation tables and views |

`sdfb-eval --version` prints the evaluator's version.

## A target: exactly one

`plan` and `run` take the same target flags. Name exactly one target. `--project` is always required.

| Target | Flags |
| :-- | :-- |
| a generation Dataflow job | `--job_id J --region R` (alias `--generation_job_id`) |
| a launch by its base run id | `--run_id B`, looked up in `validation_runs` of `--output_dataset` |
| a whole-model launch (ADR 0045) | `--run_id B --generation_job_ids J1,J2`: only the rows that those batch jobs wrote. A row without a job id is kept, with a warning. The registry records each id. Without the ids, `--run_id B` evaluates the rows of every batch |
| tables named by hand | `--tables A,B --landing_dataset L --reference_dataset D`, parents first |
| what a launch of one table generated | `--seed_table T --landing_dataset L --reference_dataset D`. With `--relationships_uri`, T's enabled component, parents first |
| the same, with the job that ran it | the line above plus `--job_id J --region R`. The job id is only the launch's identity: the evaluator reads the Dataflow job for its window, never its log |
| every enabled table of a model | `--relationships_uri M --landing_dataset L --reference_dataset D` |

- **`--relationships_uri` may accompany any target.** It is a file or directory, local or `gs://`, and supplies the model when the launch's records name none.
- **Pass `--scope manual` with a hand-named target** (`--tables`, `--seed_table` or a model alone). Such a target has no write disposition, so the evaluator cannot find the job's rows.
- **Pass `--reference_rows_limit` and `--validation_runs_table` with a hand-named target,** and `--job_id` next to `--seed_table`. The evaluator needs them to rebuild and verify the reference sample. Without them the reference-based privacy metrics are `not_evaluated`.
- **The generation record wins** (ADR 0044). With `--seed_table`, `--job_id` and `--validation_runs_table`, the record names the tables, datasets, relationship model and `reference_rows_limit`. Each difference from the flags is a warning. A record that says relationships were off is evaluated without a model.

With `--job_id` alone, the evaluator asks four sources and reports each fallback as a warning:

| Source | Answers | Missing when |
| :-- | :-- | :-- |
| job labels in [`INFORMATION_SCHEMA.JOBS`](https://docs.cloud.google.com/bigquery/docs/information-schema-jobs) | which tables the job wrote, when, and how many rows | no `roles/bigquery.resourceViewer` |
| the launcher's `launch_config` log entry | each launch argument, the table order, the run ids | the log expired, or no `roles/logging.viewer` |
| the Dataflow job's display parameters | the launch arguments | the job is past Dataflow's retention |
| `validation_runs` | run ids, reference digests, valid row counts | the table cannot be read |

Manual flags only fill gaps. A flag that disagrees with a found value is ignored with a warning.

## The scope: which rows did the job write?

Landing rows carry no run id. The evaluator recovers a job's rows from the write disposition and the job's own commit window.

| `--scope` | When `auto` picks it | What it reads |
| :-- | :-- | :-- |
| `table` | the job overwrote the table and nobody wrote after it | the table as it is |
| `as_of` | the job overwrote the table, then someone else wrote | a snapshot clone at the window's end |
| `appends` | the job appended by load jobs or DML | [`APPENDS`](https://docs.cloud.google.com/bigquery/docs/change-history) over the window |
| `as_of_diff` | the job appended by copy jobs, which `APPENDS` does not list | the table at the window's end minus a snapshot of its start |
| `manual` | never: you choose it | the table as it is, with no window |

The scope then gets a status:

| `scope_status` | When | What is read |
| :-- | :-- | :-- |
| `ok` | the row count agrees with the job's: equal below 1,000 rows, within 0.5 % above | the scope |
| `count_mismatch` | it does not agree | the scope, and the run is `PARTIAL` |
| `contaminated` | another writer may have committed inside the window | nothing, unless `--allow_contaminated` |
| `expired` | the window is older than the table's time travel less one hour | nothing |
| `empty` | the job wrote nothing | nothing |
| `unknown` | the window cannot be placed | nothing. An overwrite launch without labelled writes is the exception: it reads the whole table, with a warning |

A streaming insert is invisible to the JOBS view, so the row count is the only guard there.

**The source is pinned to the generation job's create time** while time travel allows. When BigQuery refuses the pin (HTTP 400, 403 or 404), the evaluator reads the source as it is now and warns. Any other error fails the run, because a retry could succeed (R89).

## `plan`

`plan` prints tables, roles, scope, row counts, the panel and the method per column. It also prints the dry-run bytes against `--max_bytes_billed` and the predicted shuffle against `--max_shuffle_gb`. It writes no registry row.

It runs the planning queries, which BigQuery bills. It may create one thing: the zero-byte start snapshot of an `as_of_diff` table, which expires after 24 hours.

| Flag | Help |
| :-- | :-- |
| `--dry_run` | a plan never writes; the flag only says so |
| `--no_planning_snapshots` | do not create `as_of_diff` start snapshots; those tables are reported UNPLANNED |
| `--format {text,json}` | output |

It also takes each target flag and the mode, scope, sampling, limit and budget flags below.

## `run`

`run` plans, writes the `RUNNING` row, runs the prepare statements and the pipeline, and writes the terminal row. It first prints the `evaluation_id` it mints (`eval-<UTC yyyymmddThhmmssZ>-<8 hex>`). It refuses `--evaluation_id`.

| Group | Flags, with their defaults |
| :-- | :-- |
| mode and scope | `--runner` (DirectRunner), `--mode {exact,sampled}` (sampled on the DirectRunner, exact on Dataflow), `--scope {auto,table,as_of,appends,as_of_diff,manual}` (auto), `--allow_contaminated` |
| sampling | `--sample_rows` (200000), `--privacy_sample_rows` (50000), `--detection_sample_rows` (50000) |
| limits | `--pair_max_columns` (20), `--row_flags_top_k` (100), `--row_flags_source_keys {hashed}` |
| budgets | `--max_bytes_billed` (1 TiB), `--max_shuffle_gb` (500) |
| output | `--output_dataset` (synthetic_data_quality), `--temp_dataset` (the output dataset), `--sink {bq,bq_client,local_json}`, `--output_local DIR` |
| control | `--thresholds_uri`, `--fail_on {none,warn,fail}` (none), `--trigger {cli,composer,chained,agent}` (cli), `--label_key_uri` |

- **An empty value means "not given"** (`--mode=`), because a Flex Template and Composer pass each parameter. A boolean flag takes an optional value (`--allow_contaminated=false`).
- **Beam's own arguments** follow the evaluator's (`--temp_location`, `--num_workers`, …). A malformed one is a usage error. `enable_data_sampling` is refused, because it would show the label key in Dataflow's monitoring UI.
- **`--runner DirectRunner` runs on Beam's in-process `FnApiRunner`.** `--runner PrismRunner` is refused ([ADR 0041](../../../docs/adr/0041-evaluation-standalone-package.md)). For `DataflowRunner`, see [DATAFLOW.md](DATAFLOW.md).
- **Sampled mode** reads a salted sample of each side above `--sample_rows`. [What it cannot measure](RESULTS.md#what-sampled-mode-cannot-measure) is `not_evaluated`.

The sink decides where the rows go:

| `--sink` | Default on | Path of the rows |
| :-- | :-- | :-- |
| `bq` | Dataflow | the pipeline writes BigQuery with file loads. The only sink that Dataflow accepts |
| `bq_client` | DirectRunner | local NDJSON, then load jobs of the client |
| `local_json` | none | files under `DIR/<evaluation_id>`, nothing in BigQuery. Needs `--output_local DIR` |

`--output_local DIR` also keeps the files of `bq_client`, which uses a temporary directory otherwise.

**The label key.** Row flags and profile labels are keyed hashes. Without `--label_key_uri` the key is random and lives for one run. With it, labels stay the same across runs. The URI is a Secret Manager version (`projects/P/secrets/S/versions/V`), a `gs://` object or an absolute path. The registry records only `operator` or `ephemeral`.

### Exit codes of `run`

| Code | Meaning |
| :-- | :-- |
| 0 | the evaluation finished and no gate tripped |
| 1 | the `--fail_on` gate tripped, and nothing else |
| 2 | a usage error: nothing started. A bad thresholds file and `--runner PrismRunner` are usage errors |
| 3 | the evaluation failed: its terminal row reads `FAILED`, or the command raised. `--fail_on none` does not mask it |

| Run status | `--fail_on none` | `--fail_on warn` or `fail` |
| :-- | :-- | :-- |
| `SUCCEEDED`, `SUCCEEDED_WITH_WARNINGS` | 0 | 1 if a metric is at FAIL (`fail`), or at WARN or FAIL (`warn`) |
| `PARTIAL` | 0 | 1: the gate cannot vouch for a table that was not evaluated |
| `SKIPPED` | 0 | 0: an empty scope is a planned outcome |
| `FAILED` | 3 | 3 |

The Flex Template entry never applies `--fail_on`, because it submits the job and returns. The other commands exit 0 when done and 2 on a usage error.

## `report`, `compare`, `catalogue`, `schemas`

| Command | Flags |
| :-- | :-- |
| `report` | `--project` (the project of the evaluation tables), `--output_dataset` (synthetic_data_quality), `--local DIR` (read a local evaluation directory instead of BigQuery), `--evaluation_id`, `--format {md,json}` (md), `--out PATH` |
| `compare` | the same store flags, `--evaluation_ids A,B` (exactly two), `--format {md,json}` (md), `--out PATH` |
| `catalogue` | `--format {json,md}` (json), `--out PATH` |
| `schemas` | `--project` (required), `--dataset` (synthetic_data_quality), `--apply` |

`schemas` prints four `bq mk` commands and two `CREATE OR REPLACE VIEW` statements. With `--apply` it creates the missing tables and replaces the views, in a dataset that must exist. It never alters an existing table. [RESULTS.md](RESULTS.md#report-and-compare) says what `report` and `compare` show.

## Try it offline

`--fixture_dir DIR` is a hidden flag of `plan` and `run`. It evaluates rows from JSON files with no call to GCP, and it is its own target. `DIR/fixture.json` names the tables, and `DIR/<table>.source.json` and `DIR/<table>.synthetic.json` hold the rows. The docstring of `src/sdfb_evaluation/cli/fixture.py` has the format.

```bash
sdfb-eval plan --fixture_dir DIR
sdfb-eval run  --fixture_dir DIR --sink local_json --output_local OUT
sdfb-eval report  --local OUT/<EVALUATION_ID>
sdfb-eval compare --local OUT --evaluation_ids <ID_A>,<ID_B>
```

`run` writes the four tables' rows as NDJSON under `OUT/<evaluation_id>/`, one directory per table.
