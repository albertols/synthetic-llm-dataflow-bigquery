# ADR 0041 — Evaluation is a standalone package and a separate job

**Status:** ACCEPTED (2026-10-05). Amended 2026-10-06 (one image, one template) and 2026-10-13 (Python 3.14 and Beam 2.76). The package has run on Dataflow in a deployment: [ADR 0048](0048-row-coherent-sampling.md) and [ADR 0039](0039-row-projection-before-the-graph.md) use its results. This repository holds no evidence bundle of such a run, so the [acceptance criteria](#acceptance) 5 to 14 stay open here.
**Full text:** [at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0041-evaluation-standalone-package.md), with every launch log and rejected detail.
**Amended by:** [ADR 0044](0044-generation-record.md) (the generation record), [ADR 0045](0045-whole-model-launches.md) D7 (one evaluation per batch), [ADR 0051](0051-column-routes-on-record.md) (column routes, rules within a row).
**Relies on:** [ADR 0001](0001-no-managed-gcp-services.md), [ADR 0009](0009-single-flex-template-image.md) (dispatch entry point), [ADR 0022](0022-stats-driven-generation.md) (literal policy), [ADR 0032](0032-relationships-as-config.md) (relationship model), [ADR 0040](0040-dsg-donation-golden-source-sync.md) (DSG manifest).
**How to use it:** [`packages/sdfb-evaluation/`](../../packages/sdfb-evaluation/README.md) · **How to read a result:** [`RESULTS.md`](../../packages/sdfb-evaluation/docs/RESULTS.md) · **Evidence:** [evaluation design](../designs/2026-07-07-evaluation-framework-design.md)

## Context

The first design (2026-07-07, never merged) put the evaluation inside the generation job. One `DoFn` read a stratified sample after the landing write, and ran SDMetrics reports on a pandas frame. Its limits were structural, so no patch could remove them:

| Limit of the in-job branch | Why it matters |
| :-- | :-- |
| It compared the output with the generator's own reference sample | A generator that copied the sample would score perfectly. The real floor is how far the sample itself sits from the full source |
| It used one fixed threshold and no noise floor | On small tables sampling noise crosses it. On large ones every difference is "significant" ([Lin, Lucas & Shmueli 2013](https://doi.org/10.1287/isre.2013.0480)) |
| It ran on one worker, on a sample | Generation paid for its cost and its failures, and one worker's memory bounded the metrics |
| It needed SDMetrics and pandas at run time | Heavy dependencies in the generation image, and metrics defined by a library |
| A memorization gate failed the generation job | A measurement decided whether data landed |
| It wrote one history row per run | Nobody could query a column, a pair or an edge |

## Decision

**Evaluation is a separate CPU job. It shares files with the generator, never code. Each metric row says how far the synthetic data is from the source, and whether sampling noise explains the distance.**

![One Flex Template starts a generation job on GPU workers or an evaluation job on CPU workers; the evaluation reads the landing and source tables and writes the evaluation tables](../assets/diagrams/evaluation-job.svg)

| | Decision | Detail |
| :-- | :-- | :-- |
| **D1** | A standalone nested project | `packages/sdfb-evaluation` has its own `pyproject.toml` and `uv.lock`, and the root [uv workspace](https://docs.astral.sh/uv/concepts/projects/workspaces/) excludes it. A CI job installs it alone and checks that no generator module is importable |
| **D2** | Parity by golden files, never by import | The package re-implements the relationship reader, the reference digest, the reference query and the row-document limit. `scripts/evaluation/make_parity_goldens.py` writes one golden file from the originals, and both sides test against it. A syntax-tree test fails on any import of `sdfb_core`, `sdfb_beam` or `sdfb_tests` |
| **D3** | The reference sets come from the generator's own order | One ranking of the source by row fingerprint gives four sets. R is the sample the generator read, and E its first 1,024 rows, which a prompt could show. H is the next n rows, a [holdout](https://doi.org/10.3389/fdata.2021.679939), and H_E its first 1,024. Chance matches fall on R and H alike, so their ratio does not depend on how dense the values are |
| **D4** | Fidelity is measured against the full source, as the job saw it | [Time travel](https://docs.cloud.google.com/bigquery/docs/time-travel) pins the source at the generation job's create time while the window allows. Each fidelity row also stores `baseline_value = metric(R, source)`, the score of a perfect copier of the sample |
| **D5** | Status reads effect size and sampling noise | A metric warns or fails only when it crosses its threshold and noise does not explain the crossing. Lifts and the holdout share gate on a confidence bound. No p-value is reported. Metrics that depend on n are computed at the same n on both sides |
| **D6** | Outputs follow the literal policy | A value is written in clear only when its column has at most 50 distinct source values and the value occurs at least 10 times. Everything else is a keyed hash. The same k = 10 ([Sweeney 2002](https://doi.org/10.1142/S0218488502001648)) bounds published histogram edges and quantiles. [What the outputs may reveal](../../packages/sdfb-evaluation/docs/RESULTS.md#what-the-outputs-may-reveal) has the rules and the four accepted channels |
| **D7** | The registry is append-only events | A run writes one `RUNNING` row and one terminal row. The terminal row waits for the metric loads, so a finished run has readable metrics |

Why some of them have this form:

- **D1, not a fourth workspace member.** The image build copies three member project files and then syncs every package, so a fourth member would break it. It would also break the DSG copy, which shipped the root project and its lock. And it would force the evaluator's version pins onto the generator.
- **D2, a price paid on purpose.** The mirrored code can drift from the original. The golden file stops that. A root test proves that the originals still produce it, and a package test proves the same of the mirrors.
- **D3, the generator's own order.** The ranking is the `FARM_FINGERPRINT` order that the reference sample already uses ([hash functions](https://docs.cloud.google.com/bigquery/docs/reference/standard-sql/hash_functions)). R and H come from one ranking, so they are exchangeable.
- **D5, the same n.** Entropy, distinct count, coverage, distance to the closest record, density and detection AUC all move with the sample size. At different n, that would read as a difference in the data.
- **D6, k = 10.** A value that only a few records hold can identify a person together with other columns. A count is not a value, so a profile may still store a count below 10.
- **D7, events and not updates.** The terminal status is `SUCCEEDED`, `SUCCEEDED_WITH_WARNINGS`, `PARTIAL`, `SKIPPED` or `FAILED`. The view `evaluation_latest` takes the last event of each evaluation, and `evaluation_latest_per_job` the last final row of each generation job.

More decisions of the first version:

- **A status describes the run, not the data.** Evaluation never fails a generation run. Only the optional `--fail_on` turns metric statuses into an exit code.
- **The catalogue is the single source of truth.** `catalogue/metrics.yaml` defines each metric once. The scoring code, `sdfb-eval report`, the GUI and the generated catalogue tables read it.
- **Four tables and two views** in `synthetic_data_quality`, defined in the package's `schemas/`. `config/bq_schema/` belongs to the generator. The tables hold one row per event, per metric and unit, per profile and side, and per flagged row. The flagged rows are the most sensitive, so they expire after 180 days.
- **Planning asks BigQuery, and one Beam graph reads the rows.** BigQuery gives the counts, the quantile grids and the dictionaries. The graph then encodes each row once.
- **A local run uses Beam's in-process `FnApiRunner`.** The evaluator refuses Prism. In this package's tests on Beam 2.74, Prism started a step before its side input was complete ([apache/beam#36563](https://github.com/apache/beam/issues/36563)). A table that had failed then got a published `PASS`. The same scheduling code is in 2.76, and nobody has run the tests on Prism again.

## Amendment (2026-10-06): one image, one template

**The deployment's three actions (build the image, build the template, import the generation DAG) are enough to generate and to evaluate.** The package and the job stay separate.

The first version had a CPU image, a template and a DAG import of its own. Two reasons ended that, and neither is about the statistics:

1. The deployment has three actions and must need no fourth.
2. The generation job records `relationships_uri=config/relationships`, and the evaluator uses the recorded value again. That folder exists only in the generator's image. In an image of its own, the evaluator could not plan a relational launch.

| | Decision | Detail |
| :-- | :-- | :-- |
| **A1** | One image | `docker/Dockerfile` copies the evaluator's `src` through a [build stage](https://docs.docker.com/build/building/multi-stage/) that tolerates its absence. There is no second `uv sync`. The source is last on the launcher's `PYTHONPATH` and in the workers' bridge `.pth` |
| **A2** | One environment, checked | The evaluator runs on the generator's dependency versions. Tests check that the root lock holds each dependency inside the declared range, and that the image's extras still reach it. A build step imports the evaluator's entry modules in both contexts (`test_shared_image.py`). Without it, an image that lost scipy would fail only at the first evaluation |
| **A3** | One template, every parameter optional | `sdfb_job` selects the job in `docker/flex_entry.py`. A launch for one job cannot give the other job's parameters, so the [template metadata](https://docs.cloud.google.com/dataflow/docs/guides/templates/configuring-flex-templates) can require none. Each job's own parser refuses what it lacks, in the launcher |
| **A4** | The chain is inside the generation DAG | `start_sdfb >> run_evaluation_gate >> wait_for_generation >> trigger_evaluation >> wait_for_evaluation_launch`. The waits are [reschedule-mode sensors](https://airflow.apache.org/docs/apache-airflow/stable/core-concepts/sensors.html), so they hold no worker slot and need no triggerer |
| **A5** | The standalone DAG is optional | `composer/evaluation_framework.py` evaluates a run that has already landed. It waits for the job and closes the registry row when the job dies. For a list of job ids it starts one run of itself per id |

**Costs:**

- Evaluation workers unpack the multi-GB GPU image and need a 200 GB boot disk. They start slower than on a small CPU image.
- Which numpy, scipy and scikit-learn a worker imports is not verified, because the packages of the Beam base image come first on its path. The evaluator's suite passed once on the versions of the root lock, on a laptop.
- A generation launch that lacks a parameter now fails in the launcher and not at the template.

### Notes on the amendment

Most notes record what a real launch in a deployment showed.

**2026-10-08: the template parameter is `generation_job_id`.** The first chained launch reached the evaluator without its target, and the evaluator refused to start. The Flex Template launcher had dropped the parameter (its log: `Skipping dissallowed override: job_id`). Google documents [five names](https://docs.cloud.google.com/dataflow/docs/guides/troubleshoot-templates) that the launcher owns, and `job_id` is not one of them. The log line is the only evidence. The command line keeps `--job_id` as an alias. A test keeps each template parameter clear of the six names.

**2026-10-08, second: the chain names its tables by `seed_table` and the relationship model, and reads no log.** The second launch got HTTP 403 from Cloud Logging, because the deployment's service account has no `roles/logging.viewer`. Without the log nothing could name the tables. The job's labelled writes need a BigQuery location, and `validation_runs` needs its table name, and only the log gave them.

- The evaluator scores the enabled component of the seed table in the model, parents first. This mirrors the generator's rule. A table that no model names is scored alone, with a warning.
- Each landing table is read whole (`scope=manual`). With `write_disposition` "append" this includes the rows of earlier launches.
- **The job id travels only as the launch's identity (R134).** A first version left it out. The row then had no job id and no time window, and `evaluation_latest_per_job` never showed a chained run. The owner asked for it back. The evaluator reads the Dataflow job resource and nothing else about the job. The window lets it pin the source at the job's create time.
- **`validation_runs` verifies the reference sample (R136).** The launch had already passed the row limit (R133), so the evaluator could rebuild the sample. A rebuilt sample is not a verified one. Only the digest in `validation_runs` proves that it is what the generator read. Without it, the nearest-neighbour metrics and the lifts are `not_evaluated`. This reverses a part of R134, which read no `validation_runs`.
- The seed path needs `roles/dataflow.viewer` and read on `validation_runs`; without them it loses the window or the reference metrics, never the evaluation.
- **What the seed path could not see** was the launch's own list of tables. Since [ADR 0044](0044-generation-record.md) the generation record names them, and the seed is the fallback.

**2026-10-09: the standalone DAG takes the same seed path, and both launches name a launcher machine.** In the third launch the image pull took almost eight of the launcher's [12 minutes](https://docs.cloud.google.com/dataflow/docs/guides/troubleshoot-templates), so planning had too little left. A larger machine pulls faster, so the default is `e2-standard-8`. The limit itself cannot change from a DAG: gcloud has a flag for it, but the REST launch has no such field. The DAG also dropped `deferrable`, which needs a recent provider and a triggerer.

**2026-10-10: the evaluator pages a table when its project refuses a read session.** The fourth launch reached Dataflow and then failed on every read. `DIRECT_READ` needs `bigquery.readsessions.create` on the project of the table, and the worker account lacked it. The generator had met the same refusal on 2026-09-07 ([ADR 0034](0034-generation-throughput-single-barrier-shared-engines.md) D4).

- The launch asks for one read session per project. It pages the project's tables through `tabledata.list` if and only if the answer is HTTP 403. Any other answer of the probe fails the launch, so a transient error never changes how an evaluation reads.
- No parameter chooses the path, because the permission is a fact of the project. The rule is per project for the same reason: a public parent can be paged while the job's own tables keep the fast read.
- The price is speed. BigQuery limits paging to [3.7 GB per minute, 7.5 GB in the US and EU](https://docs.cloud.google.com/bigquery/quotas). All readers of the project share that quota. `--mode sampled` is the way out for a table that is too large.
- A table that changes while the job pages it fails the job, because the result could be wrong.
- **Rejected: an export to Cloud Storage** (`ReadFromBigQuery(method=EXPORT)`). It scales, but it needs [permissions](https://docs.cloud.google.com/bigquery/docs/exporting-data) that had never run in that deployment, and each refusal costs a build, a deploy and a day. Planning had just used the two permissions that paging needs. An Avro export also turns DATETIME into a string. And it leaves a copy of the source tables in the bucket, for longer when the job dies early. It stays a later choice for exact mode at a scale that paging cannot serve.
- Two points were open when the note was written: whether `tabledata.list` answers for a table snapshot in that project, and how paging behaves on large tables.
- [The read path](../../packages/sdfb-evaluation/docs/DATAFLOW.md#the-read-path) has the details.

**2026-10-11: planning scans up to eight tables at once, and the launch stages the reference panel beside the job graph.** The chain also waits for the evaluation's launch. The next section has the measurement and the reasons.

**2026-10-14: `run_evaluation` is true by default, and `evaluation_max_workers` is 8** (it was 4). The project owner decided it. A trigger with no parameters now needs the evaluation tables and roles. It keeps the DAG's one run slot until the evaluation has started, and it fails when that launch dies.

**2026-10-15: the evaluator's own image, template and build script are removed.** A5 had kept them for a copy of the package on its own, but nothing built or launched them. `docker/flex_template_metadata.json` is the one parameter file. A help text that starts "Evaluation only" assigns a parameter to the evaluator's test suite; the generator's suite checks the rest. So no parameter is without an owner, and neither suite imports the other package. What is lost: a copy of the package alone has no image. The same release ships the evaluator to the DSG copy ([ADR 0040](0040-dsg-donation-golden-source-sync.md)), as a part of the one pipeline.

### The launch that did not fit (2026-10-11)

**The launch spent 5 min 20 s of its 12 min 13 s planning five tables one after another. The launcher was shut down 1 min 24 s into handing over the job graph.** It was the sixth launch and the first chained evaluation of a full-size run: five tables, 212.6 M landed rows, an `e2-standard-8` launcher (2026-10-10). The gate, the wait, the trigger and the plan all worked. The launcher then ended with `Timeout in polling result file`, before Beam's first upload.

![Left: the twelve minutes of two evaluation launches. Right: the planning of the one that did not fit, table after table.](../designs/assets/eval-launch-budget.png)

Two steps inside the fixed window grow with the data:

- **Planning.** The scans took 308 s of the 320 s, and the slowest table alone took 81 s. A chained evaluation is the first reader of new tables, so the [BigQuery result cache](https://docs.cloud.google.com/bigquery/docs/cached-results) never helps it.
- **The graph.** `beam.Create` embedded the panel rows, and `pipeline.run()` serialises the graph, rebuilds the pipeline from it and serialises it again. The launcher paid for each panel row several times.

**Why the fourth launch had not shown it.** It ran the same 50 statements in 59 s. The likely reason is the result cache: that launch came 16 hours after another one on the same job, with the same query text. Nobody has confirmed it. The job history can (`cache_hit` in `INFORMATION_SCHEMA.JOBS`).

The two changes:

- **Up to eight threads scan the tables,** and each table keeps its own order. Sampling and all later steps run in table order after the last scan. The plan is therefore the same, whichever scan ends first. The dry runs took 9 s and stay as they were.
- **On Dataflow the launch stages the panel.** It writes each payload as one object under `<temp_location>/sdfb-evaluation/<evaluation_id>/panel/`. The graph carries only its name, sha256 and element count. A worker checks the digest before it reads the object. A local run still embeds the panel.

![The seconds until Beam's first upload could start, the panel in the graph and staged, at three sizes of the reference sample, on a laptop.](../designs/assets/eval-graph-staging.png)

*Measured on a laptop, not on a launcher.* At 10,000 reference rows the three steps before the first upload fall from 55 s to 10 s. The graph falls from 44 MB to 3.5 MB. The staged graph has the same size at 1,000 and at 10,000 reference rows. The `graph` step falls only from 29 s to 23 s, because most of it computes the panel's hashes and privacy inputs.

**What a launcher gains is an estimate.** It took 75 s for the `graph` step that the laptop does in 29 s. At that pace the three steps are about 130 to 140 s of the 221 s that `pipeline run` was estimated to need. Nobody measured the rest. A `pipeline run` near 100 s would fit this change. A `pipeline.pb` of tens of megabytes under the staging location would not.

**The change corrected a wrong statement.** The design had said that panel rows reach the bucket only with the `upload_graph` experiment. Beam stages the whole pipeline as [`pipeline.pb`](https://github.com/apache/beam/blob/v2.74.0/sdks/python/apache_beam/runners/dataflow/internal/apiclient.py#L834-L849) for every Dataflow job. So the rows had been in the bucket since the first launch. They still are, but no longer inside the graph.

Consequences:

- The temp location holds source rows in clear, and the launcher writes them there. Restrict access and set a lifecycle rule longer than a job ([DEPLOYMENT_PREREQUISITES](../DEPLOYMENT_PREREQUISITES.md), "Evaluator").
- Nothing deletes the objects when a job ends, and a launch that dies leaves them behind. The bucket's [soft delete](https://docs.cloud.google.com/storage/docs/soft-delete) keeps a deleted object for seven days by default.
- The staging location is as sensitive as before. The graph still carries the source's quantile grids, with their extremes.
- The digest stops accidents. It keeps nothing secret, and a party who can replace the graph can replace the digest.
- When one scan fails, the other tables' statements have already run and been billed.
- The scans take the time of the slowest table only if BigQuery has slots to run them side by side. Only a launch shows that.

**The chained wait.** The time limit ended two chained launches after they had written `RUNNING`, and those rows stayed open. `trigger_evaluation` returns when the job is queued, before the launcher writes `RUNNING`, so it cannot see a dead launcher. The sensor `wait_for_evaluation_launch` can, because it [raises for a terminal state](https://github.com/apache/airflow/blob/providers-google/10.0.0/airflow/providers/google/cloud/sensors/dataflow.py#L103-L111) that it does not expect. Its failure callback appends the `FAILED` row after the task's retries. With Composer's default of [two retries, five minutes apart](https://docs.cloud.google.com/composer/docs/composer-2/known-issues), that is about ten minutes after the first failed read.

| Rejected | Why |
| :-- | :-- |
| the callback on the launch task | that task has already succeeded, so the callback never runs |
| `retries=0` on the sensor | it closes the row at once, but one failed read would end the watch |
| a wait for the job's end | it would hold the DAG's one run slot for the whole evaluation |

A job that dies after the sensor saw it running therefore stays open ([manual close](../RUN_PLAYBOOK.md#a-running-row-that-never-closes)). A dead evaluation launch now fails the DAG run.

The chain needs `providers-google` 4.0.0 or later, and `[operators] default_deferrable` not set. Older providers ignored `wait_until_finished`, so the launch task would wait for the job's end. With a dead launcher that task would fail itself, and the sensor would never run. This comes from the provider's source and Google's pages. Nobody had run it when the note was written.

## Amendment (2026-10-13): Python 3.14 and Beam 2.76, with the shared image

**The evaluator's Python and Beam versions are the shared image's, and they move in one change with the generator's.** This replaces the sentence of D1 that a version bump touches this package alone. The rest of D1 holds.

D1 was written for an evaluator with an image of its own. Since the amendment of 2026-10-06 the evaluator runs on what the root lock installs. The image's interpreter pickles and unpickles the graph for both jobs, and the evaluator pins Beam exactly. The generator had moved to the baseline of the DSG ([ADR 0040](0040-dsg-donation-golden-source-sync.md) A6), so the evaluator had to follow. Three tests refuse a tree where the versions differ:

| Test | Compares |
| :-- | :-- |
| `packages/sdfb-tests/tests/unit/scripts/test_dsg_python_version.py` | each Python pin of the generator with the root `.python-version` |
| `packages/sdfb-tests/tests/unit/docker/test_shared_image.py` | both `.python-version` files, the image's paths, and the root lock against the evaluator's ranges |
| `packages/sdfb-evaluation/tests/unit/test_launch_surfaces.py` | the image's Beam tag and Python with the evaluator's own pin and lock |

Several decisions of this ADR rest on how Beam behaves inside. We read each of these again in 2.76.0, against 2.74.0, and they still hold:

- `WriteToBigQuery` yields the load and copy job ids that D7 waits for.
- `DIRECT_READ` opens its session on the read table's project.
- `max_cache_memory_usage_mb` defaults to 0, so the evaluator sizes the cache itself.
- Beam stages `pipeline.pb` for every Dataflow job.
- The result of a submitted pipeline is unchanged. Beam replaced its Dataflow client library, but the evaluator reads the job over REST itself.

Two breaking changes of the release notes do not reach us. [`DoFn.process` may no longer return a `str`, `bytes` or `dict`](https://github.com/apache/beam/issues/18712), and ours are generator functions. [Type hints of dataclass fields now count](https://github.com/apache/beam/pull/38797), and both suites pass unchanged.

**What a Mac cannot show about Python 3.14.** On Linux the default start method of `multiprocessing` is now [`forkserver`](https://docs.python.org/3.14/whatsnew/3.14.html#whatsnew314-multiprocessing-start-method). Neither package starts a Python child process: parallel work is threads, and the vLLM server starts through `subprocess`.

**What moved in the numbers.** Python 3.12 changed the builtin `sum()` of floats to a [compensated sum](https://docs.python.org/3.12/whatsnew/3.12.html#other-language-changes). Five functions that summed floats add left to right again, and a test pins a 3.11 value for each. No written value moved, because rows are rounded to nine significant digits. The three evaluations of the acceptance test write the same rows on 3.11 and on 3.14.

**Costs.** A version bump is now one change over two locks, two project files and two CI jobs. The two locks still resolve separately, and the tests check ranges and not equality. The evaluator's tests can run on other numpy and scikit-learn versions than the image does.

## Consequences

- The generator and the evaluator change independently. The price is the mirrored code of D2.
- Each metric row carries its own noise floor, so two runs can be compared without a significance test.
- Evaluation can run again on a past job while the time-travel windows allow it. After that, the evaluator reads the source as it is now and says so.
- The evaluator needs its own IAM roles ([DEPLOYMENT_PREREQUISITES](../DEPLOYMENT_PREREQUISITES.md), "Evaluator").
- The privacy metrics are risk indicators, not guarantees ([Stadler, Oprisanu & Troncoso 2022](https://arxiv.org/abs/2011.07018); [Ganev & De Cristofaro 2023](https://arxiv.org/abs/2312.05114)).

Four parts of the old design are gone:

| Gone | Now |
| :-- | :-- |
| the SDMetrics, SynthEval and Evidently reports, and the `--eval_tier` setting | Markdown and JSON reports (`sdfb-eval report`), without tiers |
| the stratified row sample with a limit per stratum | a deterministic bottom-k hash sample ([Cohen & Kaplan 2007](https://doi.org/10.1145/1281100.1281133)), uniform over the rows. The design gives no reason for the change |
| the comparison with the previous run, inside the job | `sdfb-eval compare` on two stored evaluations. It gives the population stability index only when both histograms have the same edges |
| the check that both sides have the same columns | the plan notes a column that exists on one side only. The evaluator reports it and does not fail on it |

## Acceptance

| # | Criterion | State |
| :-- | :-- | :-- |
| 1 | A faithful twin fails nothing, and each of seven planted defects fails only the metrics named for it (`tests/beam/test_acceptance.py`) | met on a laptop |
| 2 | The same plan and rows give byte-identical rows | met on a laptop |
| 3 | The package imports no generator module and installs alone | met |
| 4 | The catalogue tables equal `metrics.yaml` (`render_eval_catalogue.py --check`) | met |
| 5 | `sdfb-eval schemas --apply` creates four tables and two views | no evidence kept |
| 6 | `plan --dry_run` resolves a real job from its labels, and each table has `scope_status = ok` | no evidence kept |
| 7 | On an append launch, `APPENDS` or the two-state difference returns exactly the job's rows | no evidence kept |
| 8 | The evaluator's roles can create the source pin and the start snapshot | no evidence kept |
| 9 | `tables[].reference_verified` is true | no evidence kept |
| 10 | The one image runs a template launch with `sdfb_job=evaluation` to `DONE` | no evidence kept |
| 11 | The `FINAL` row is recorded after the metric tables' load jobs end | no evidence kept |
| 12 | The predicted shuffle is within a factor of two of the job's. This is a first target, not a measured tolerance | no evidence kept |
| 13 | The standalone DAG's callback closes the row of a killed job | no evidence kept |
| 14 | A generation run with `run_evaluation` true writes an evaluation whose `trigger` is `chained` | no evidence kept |

## Alternatives rejected

| Alternative | Why not |
| :-- | :-- |
| The in-job branch | It couples cost and failure to generation, holds the metrics in one worker's memory, and measures only against the generator's own sample (Context) |
| A fourth uv workspace member | It breaks the image build and the DSG copy (D1) |
| SDMetrics at run time | Heavy dependencies, and a metric is then whatever the library does. The metrics are numpy and scipy; some keep [SDMetrics](https://docs.sdv.dev/sdmetrics) names. The design gives no further reason |
| SQL only | An exact Gower nearest-neighbour search and a classifier do not fit standard BigQuery SQL. This is reasoning, not a measurement |
| Beam `ApproximateQuantiles` | It was in the first plan. A column of a hundred million rows cannot be sorted in a Beam combiner, and it need not be. Planning asks BigQuery for a 1,001-point grid per side ([`APPROX_QUANTILES`](https://docs.cloud.google.com/bigquery/docs/reference/standard-sql/approximate_aggregate_functions)), and the pipeline counts every row exactly against it |
| A gate inside generation | Evaluation runs after generation by decision. The generation job keeps its own blocker rules |
| p-values | At this scale everything is significant (D5) |
| `ReadFromBigQuery(method=EXPORT)` for a refused read session | Permissions, types and a copy of the source in the bucket (note of 2026-10-10) |
| A CPU-only second image | A faster pull, but a second image to build. The project owner may still choose it |

Also out of scope:

- Train-on-synthetic utility, because it needs a task and labels per table.
- Embedding-based text scores such as MAUVE, because they need a model on a CPU job.
- Attack-based privacy tests, because they train attack models against the generator.
- Differential-privacy accounting, because the generator makes no such claim.
