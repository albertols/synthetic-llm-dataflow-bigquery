# ADR 0044 — The generation record: `validation_runs` records what generated it

**Status:** Accepted (2026-10-21). Built and tested on a laptop. The acceptance on Dataflow and Composer (AC-A2-5) is open.
**Amended by:** [ADR 0045](0045-whole-model-launches.md) (the `batch` block, and `generation_job_ids` in the registry). [ADR 0051](0051-column-routes-on-record.md) (`derived.generation_plan`). [ADR 0055](0055-serving-compatibility-registry.md) (`derived.compatibility`).
**Design:** [`docs/DESIGN.md` §7.1](../DESIGN.md#71-the-generation-record). **Full text:** [this record at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0044-generation-record.md).
**Code:** [`sdfb_core/record.py`](../../packages/sdfb-core/src/sdfb_core/record.py). [`sdfb_core/version.py`](../../packages/sdfb-core/src/sdfb_core/version.py). `sdfb_beam/cli/run_pipeline.py` (`record_supported`, `finish_record`). `sdfb_beam/io/gce_metadata.py`.
**Builds on:** [ADR 0041](0041-evaluation-standalone-package.md). [ADR 0042](0042-self-hosted-platform-gui.md). [ADR 0043](0043-generator-config.md).

## Context

**An evaluation could not say what it evaluated.** Most generation cells of the GUI's evaluation list were empty. Both Composer evaluations name a seed table and a job id. On that path the evaluator read the Dataflow job, whose display data has the engine, the model and the settings. It then kept only the job's identity. It also found the `validation_runs` rows, but read eight columns and none of these. The table had no column for the embedder, the retrieval, the similarity, the seed or the tier.

**The generator had no version.** Each package said `0.1.0`, and a release existed only as a git tag. The one build stamp was a commit id in a log line, without a branch, and no table stored it.

**[ADR 0043](0043-generator-config.md) left two gaps open:**

- A config file can change the tables, the relationship model or the row limit. The chained evaluation read its DAG params, so it evaluated something else than the launch generated.
- A pool setting that is not the default changes the key of the free-text pool store. The evaluator cannot compute that key, because it imports nothing from the generator. It looked for the pools under the wrong one.

## Decision

A `validation_runs` row says what generated it: the Dataflow job, the code version and the whole resolved config.

### D1 — Fourteen NULLABLE columns, appended

The launcher fills twelve of them once per job, and each table of the job writes the same record. Each worker adds `job_id` and `generator_version`, because the worker's code made the rows.

| Column | Value |
|---|---|
| `job_id` | the Dataflow job id, read from the worker's [metadata server](https://cloud.google.com/compute/docs/metadata/querying-metadata); NULL when that gives none |
| `job_name`, `launch_run_id`, `launched_at` | the job's name, the launch's base run id, the time the graph was built |
| `generator_version` | the worker's version (D3) |
| `embedder_uri`, `retrieval_method`, `similarity`, `seed`, `source_stats` | the settings of the same name; `seed` reads `derived` when none was given, and `retrieval_method` is NULL without retrieval |
| `relationships_uri`, `relationships_digest` | the relationship model and the hash of its content |
| `config_digest` | a hash of the snapshot's `values`: the same digest means the same config |
| `config` | the snapshot (D2), as JSON text |

The worker asks the metadata server for `job_id`, then for `dataflow_job_id`, with one second for each. It asks only when the launch runs on Dataflow. `created_at` stays the time of the row, which is later than `launched_at`.

`config` is a STRING because Beam's support for the JSON type in `FILE_LOADS` was not reliable enough for a job's last write. BigQuery's [JSON functions](https://cloud.google.com/bigquery/docs/reference/standard-sql/json_functions) read a STRING the same way. `dlq_by_rule`, the table's other JSON column, is a STRING too.

### D2 — The snapshot: `values` replays the launch

| Block | Holds |
|---|---|
| `config_version`, `values`, `provenance`, `overridden` | the resolved config, where each key came from, and each flag that a file replaced |
| `derived` | what the launch computed: the store keys (`cache_keys`), the generation plan, the serving decision |
| `thresholds`, `relationships` | the failure budget applied; the relationship model itself, because its file can change after the run |
| `beam`, `launcher`, `batch` | the job's options, the launcher's version and defaults digest, the batch of a whole-model launch |

`values` alone is a valid `--config_uri` file. It gives the same config and the same `config_digest`. `scripts/config/config_digest.py` prints the digest of a file.

- **The run id is left out of `values`,** because it names a launch and not a config. It stays a flag.
- **A derived default is written as `null`,** which a config file reads as "not pinned". The replay derives it again.
- **Readers accept what they do not know.** They ignore an unknown key. When `config` is NULL or not a JSON object, they use the typed columns of the row. A row from before this ADR has NULL in all of them.

### D3 — `generator_version` = `<base>-<branch>-<sha7>[-dirty]`

The base is one constant, `GENERATOR_VERSION_BASE`. The release Action sets it in the commit that it tags, so a tagged checkout carries its own version. Branch and commit come from `git` in a checkout, else from the image's [build arguments](../DEPLOY_WORKFLOWS.md#one-version-number), else `unknown`. The packages stay at `0.1.0`: a version change there would change `uv.lock` at every release.

```text
0.6.1-master-edcfdcd         a build of master
0.6.1-master-edcfdcd-dirty   a checkout with uncommitted changes to tracked files
```

- A character outside `[A-Za-z0-9._-]` becomes `-`, and a branch name is cut to 24 characters. A detached HEAD reads `detached`.
- The image declares both build arguments after its `uv sync` layer. A new commit therefore never invalidates the cached install.
- The evaluator keeps its own `EVALUATOR_VERSION`. The two versions are independent, and the registry stores both.

### D4 — Degrade, never reject

The launcher reads the schema of `validation_runs` once per launch.

| The table | The launch writes | It logs |
|---|---|---|
| has the columns | the record | nothing |
| lacks some, or cannot be read | the row without the record; the landed rows are the same | `generation_record_degraded`, with the `bq update` command that adds them |

**Why the launcher does not always write the wider row.** BigQuery would refuse it at the end of a long job, because `FILE_LOADS` rejects a field that the table lacks. The launcher therefore decides before the job starts, and the landed rows never depend on the record.

Nothing on a worker fails either. A metadata read without an answer leaves `job_id` NULL.

Without a record, a chained evaluation reads the DAG's params. The launcher then logs `config_sets_evaluation_input` for each input that the file changed.

### D5 — The evaluator reads the record first

- The order is the record, then the job's log or display data, then the values given by hand. Each source fills only what the earlier ones left open.
- The seed path reads no log, so its order is the record, then the values given by hand.
- The record names the tables, their datasets, the relationship model and the row limit. A value given by hand that differs is ignored, with a warning.
- When the record says that relationships were off, the evaluator scores each table alone, whatever the caller's model says.
- **A record can be unusable for the targets:** its tables span several datasets, or a name is not a table. The evaluator then warns and keeps the caller's tables. It still takes the parameters from the record.
- The evaluator reads all columns (`SELECT *`) and keeps those it knows. One code path therefore reads a table with or without the record.
- The evaluator reads free-text pools under the recorded key, because it cannot compute the generator's salt ([ADR 0043](0043-generator-config.md) D8).
- The registry `evaluation_data_history` gains `generator_version` and `generator_config_digest`.

### D6 — The pool store key is computed once, on the launcher

The launcher computes the keys of the four stores (pools, RAG chunks, source statistics, fan-out statistics) in one place. The workers use the pool key that the record states, for the read and for the write. The key on record is therefore the key the job used.

### D7 — The GUI shows the record, read-only

The evaluation list, the run page and the comparison page show it. The run page marks each value as `file`, `flag` or `default`, and can download `values` as a config file that replays the run. The comparison shows only the keys that differ, and says when an evaluation has no record.

## Consequences

- Two evaluations with the same `generator_config_digest` ran the same config.
- Who can read `validation_runs` can read the whole config of a launch.
- A worker whose version differs from the launcher's logs `generator_version_mismatch`, and records its own.
- **Cost:** fourteen more columns, of which `config` is the largest. A launch adds one schema read, and each summary step one metadata read.
- **Not allowed:** a missing or malformed record must not fail a launch. A NULL `config` must not fail a reader. The workers must not compute a store key again.
- `job_id` is not confirmed on Dataflow. The worker tries two attribute names, and `generation_record_job_id` names the one that answered. When none does, readers match `job_name` in the job's time window. That name is not unique: Composer gives each launch of a model the same one. The evaluator therefore keeps the latest launch before the job's end, and a warning names the rows it left out.

**Rollout: migrate the registry and deploy the image in one session.** The evaluator's load jobs carry the schema of its own release. BigQuery refuses a load whose schema lacks a column the table has ([table schemas](https://cloud.google.com/bigquery/docs/managing-table-schemas)): a load can add a column, never drop one. So these pairs fail:

| Evaluator image | Registry `evaluation_data_history` | Result |
|---|---|---|
| new | not migrated | the registry write fails |
| older than this ADR | migrated | the registry write fails |

The generator has no such problem. Its write to `validation_runs` passes no schema, so an older generator image keeps writing to a migrated table.

1. Let no evaluation run until step 3 is done. Launch with `run_evaluation` false.
2. Add the columns to the registry, then run `sdfb-eval schemas --apply`. Do the same for `validation_runs` if you want records; it is optional.
3. Build the image and the Flex Template. Import the DAG. Deploy the GUI last, because its list reads the new columns.

To go back to an older evaluator, drop the added registry columns and run `sdfb-eval schemas --apply`. Their values are lost. [The upgrade page](../UPGRADE_ACCEPTANCE.md#1-migrate-the-tables) has the commands, and [its next section](../UPGRADE_ACCEPTANCE.md#2-prove-the-generation-record) proves the record.

## Alternatives

- **A `config` column of BigQuery's [JSON type](https://cloud.google.com/bigquery/docs/json-data).** It would type the value, but the write is the risk (D1), and readers gain nothing.
- **The job id from Beam's runtime.** The Python SDK gives a DoFn no public API for it. The metadata server is the one source that each worker VM has.
- **Fail the launch on a table that is not migrated.** Every deployment would have to migrate before it could launch again. One WARNING with the command is enough (D4).
- **A degraded path for the registry write.** Deferred: the migration is a required step instead, and the preflight script checks it.
- **The release version in each `pyproject.toml`.** Each release would change `uv.lock`, and with it the install that uses `--frozen`. One stamped constant says the same (D3).

## Acceptance criteria

| | Criterion | Proof |
|---|---|---|
| AC-A2-1 | a run writes every record column, and `values` gives the same `config_digest` | `tests/unit/cli/test_generation_record.py`, `tests/unit/test_record_snapshot.py` |
| AC-A2-2 | the version reads right from a checkout and from an image | `tests/unit/test_version.py` |
| AC-A2-3 | a table without the columns gives one WARNING and the same landed rows | `tests/unit/cli/test_generation_record.py` |
| AC-A2-4 | an evaluation takes its settings, tables and inputs from the record | `sdfb-evaluation/tests/unit/context/test_launch.py`, `tests/cli/test_main.py` |
| AC-A2-5 | on Google Cloud, a chained run fills the GUI's cells and `job_id` is not NULL | open: `tests/integration/test_generation_record_gcp.py` |
