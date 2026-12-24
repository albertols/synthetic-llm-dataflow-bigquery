# ADR 0041 — Evaluation is a standalone package and a separate job

**Status:** ACCEPTED (2026-10-05). Amended 2026-10-06 (one image, one template) and 2026-10-13 (Python 3.14 and Beam 2.76). The package has run on Dataflow in a deployment: [ADR 0048](0048-row-coherent-sampling.md) and [ADR 0039](0039-row-projection-before-the-graph.md) use its results. This repository holds no evidence bundle of such a run, so the [acceptance criteria](#acceptance) 5 to 14 stay open here.
**Full text:** [at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0041-evaluation-standalone-package.md), with every launch log and rejected detail.
**Amended by:** [ADR 0044](0044-generation-record.md) (the generation record), [ADR 0045](0045-whole-model-launches.md) D7 (one evaluation per batch), [ADR 0051](0051-column-routes-on-record.md) (column routes, rules within a row).
**Relies on:** [ADR 0001](0001-no-managed-gcp-services.md), [ADR 0009](0009-single-flex-template-image.md) (dispatch entry point), [ADR 0022](0022-stats-driven-generation.md) (literal policy), [ADR 0032](0032-relationships-as-config.md) (relationship model), [ADR 0040](0040-dsg-donation-golden-source-sync.md) (DSG manifest).
**How to use it:** [`packages/sdfb-evaluation/`](../../packages/sdfb-evaluation/README.md) · **How to read a result:** [`RESULTS.md`](../../packages/sdfb-evaluation/docs/RESULTS.md) · **Evidence:** [evaluation design](../designs/2026-07-07-evaluation-framework-design.md)

## Context

The first design (2026-07-07, never merged) put the evaluation inside the generation job. Its limits were structural:

| Limit of the in-job branch | Why it matters |
| :-- | :-- |
| It compared the output with the generator's own reference sample | A generator that copied the sample would score perfectly |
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

More decisions of the first version:

- **A status describes the run, not the data.** Evaluation never fails a generation run. Only the optional `--fail_on` turns metric statuses into an exit code.
- **The catalogue is the single source of truth.** `catalogue/metrics.yaml` defines each metric once. The scoring code, `sdfb-eval report`, the GUI and the generated catalogue tables read it.
- **Four tables and two views** in `synthetic_data_quality`, defined in the package's `schemas/`. `config/bq_schema/` belongs to the generator.
- **A local run uses Beam's in-process `FnApiRunner`.** The evaluator refuses Prism. In this package's tests on Beam 2.74, Prism started a step before its side input was complete ([apache/beam#36563](https://github.com/apache/beam/issues/36563)). Nobody has tried it again on 2.76.

## Amendment (2026-10-06): one image, one template

**The deployment's three actions (build the image, build the template, import the generation DAG) are enough to generate and to evaluate.** The package and the job stay separate.

There were two reasons. The deployment must need no fourth action. The generation job also records `relationships_uri=config/relationships`, a folder that exists only in the shared image.

| | Decision | Detail |
| :-- | :-- | :-- |
| **A1** | One image | `docker/Dockerfile` copies the evaluator's `src` through a [build stage](https://docs.docker.com/build/building/multi-stage/) that tolerates its absence. There is no second `uv sync`. The source is last on the launcher's `PYTHONPATH` and in the workers' bridge `.pth` |
| **A2** | One environment, checked | The evaluator runs on the generator's dependency versions. Tests check that the root lock holds each dependency inside the declared range, and that the image's extras still reach it. A build step imports the evaluator's entry modules in both contexts (`test_shared_image.py`) |
| **A3** | One template, every parameter optional | `sdfb_job` selects the job in `docker/flex_entry.py`. Each job's own parser refuses what it lacks, in the launcher |
| **A4** | The chain is inside the generation DAG | `start_sdfb >> run_evaluation_gate >> wait_for_generation >> trigger_evaluation >> wait_for_evaluation_launch`. The waits are [reschedule-mode sensors](https://airflow.apache.org/docs/apache-airflow/stable/core-concepts/sensors.html), so they hold no worker slot and need no triggerer |
| **A5** | The standalone DAG is optional | `composer/evaluation_framework.py` evaluates a run that has already landed. It waits for the job and closes the registry row when the job dies |

**Costs.** Evaluation workers unpack the multi-GB GPU image and need a 200 GB boot disk. Which numpy, scipy and scikit-learn a worker imports is not verified, because the packages of the Beam base image come first on its path. A generation launch that lacks a parameter now fails in the launcher and not at the template.

### Notes on the amendment

| Note | Decision | Why |
| :-- | :-- | :-- |
| **2026-10-08** | The template parameter is `generation_job_id`. The command line keeps `--job_id` as an alias | The Flex Template launcher drops a parameter named `job_id` (its log: `Skipping dissallowed override: job_id`) |
| **2026-10-08, second** | The chain names its tables by `seed_table` and the relationship model, and reads no log. The job id travels only as the launch's identity (R134). `validation_runs` verifies the reference sample (R136) | The deployment's service account has no `roles/logging.viewer`. The seed path needs `roles/dataflow.viewer` and read on `validation_runs`; without them it loses the window or the reference metrics, never the evaluation |
| **2026-10-09** | The standalone DAG takes the same seed path. Both evaluation launches name a launcher machine, `e2-standard-8` by default | The image pull took almost eight of the launcher's [12 minutes](https://docs.cloud.google.com/dataflow/docs/guides/troubleshoot-templates). The REST launch has no field for that limit |
| **2026-10-10** | The evaluator pages a table through `tabledata.list` if and only if the table's project refused a read session (HTTP 403). Any other answer of the probe fails the launch | The worker account lacked `bigquery.readsessions.create`. No parameter chooses the path, because the permission is a fact of the project. [The read path](../../packages/sdfb-evaluation/docs/DATAFLOW.md#the-read-path) has the details |
| **2026-10-11** | The planner scans up to eight tables at once. On Dataflow the launch stages the reference panel beside the job graph. The chain waits for the evaluation's launch, and that wait closes the row of a dead launcher | [Measured below](#the-launch-that-did-not-fit-2026-10-11) |
| **2026-10-14** | `run_evaluation` is true by default, and `evaluation_max_workers` is 8 | The project owner decided it. A trigger with no parameters now needs the evaluation tables and roles |
| **2026-10-15** | The evaluator's own image, template and build script are removed. `docker/flex_template_metadata.json` is the one parameter file. The evaluator ships to the DSG copy | Nothing built or launched them. A help text that starts "Evaluation only" assigns a parameter to the evaluator's test suite; the generator's suite checks the rest |

### The launch that did not fit (2026-10-11)

**The launch spent 5 min 20 s of its 12 min 13 s planning five tables one after another. The launcher was shut down 1 min 24 s into handing over the job graph.** It was the first chained evaluation of a full-size run: five tables, 212.6 M landed rows, an `e2-standard-8` launcher (2026-10-10).

![Left: the twelve minutes of two evaluation launches. Right: the planning of the one that did not fit, table after table.](../designs/assets/eval-launch-budget.png)

- **Planning.** The scans took 308 s of the 320 s, and the slowest table alone took 81 s. A chained evaluation is the first reader of new tables, so the [BigQuery result cache](https://docs.cloud.google.com/bigquery/docs/cached-results) never helps it.
- **The graph.** `beam.Create` embedded the panel rows, and `pipeline.run()` serialises the graph twice. The launch now writes each payload as one object under `<temp_location>/sdfb-evaluation/<evaluation_id>/panel/`. The graph carries only its name, sha256 and element count.

![The seconds until Beam's first upload could start, the panel in the graph and staged, at three sizes of the reference sample, on a laptop.](../designs/assets/eval-graph-staging.png)

*Measured on a laptop, not on a launcher.* At 10,000 reference rows the three steps before the first upload fall from 55 s to 10 s. The graph falls from 44 MB to 3.5 MB. The `graph` step falls only from 29 s to 23 s. [RUN_PLAYBOOK §5a](../RUN_PLAYBOOK.md#5a-evaluate-a-run) lists what a launch must show.

Consequences:

- The temp location holds source rows in clear, and the launcher writes them there. Restrict access and set a lifecycle rule longer than a job ([DEPLOYMENT_PREREQUISITES](../DEPLOYMENT_PREREQUISITES.md), "Evaluator").
- The digest stops accidents. It keeps nothing secret, and a party who can replace the graph can replace the digest.
- When one scan fails, the other tables' statements have already run and been billed.

**The chained wait.** `trigger_evaluation` returns when the job is queued, before the launcher writes `RUNNING`, so it cannot see a dead launcher. The sensor `wait_for_evaluation_launch` can, and its failure callback appends the `FAILED` row after the task's retries. Two choices were rejected. `retries=0` would let one failed read end the watch. A wait for the job's end would hold the DAG's one run slot for the whole evaluation. A job that dies after the sensor saw it running therefore stays open ([manual close](../RUN_PLAYBOOK.md#a-running-row-that-never-closes)). The chain needs `providers-google` 4.0.0 or later, and `[operators] default_deferrable` not set.

## Amendment (2026-10-13): Python 3.14 and Beam 2.76, with the shared image

**The evaluator's Python and Beam versions are the shared image's, and they move in one change with the generator's.** This replaces the sentence of D1 that a version bump touches this package alone. The rest of D1 holds.

The image's interpreter pickles and unpickles the graph for both jobs, and the evaluator pins Beam exactly. Three tests refuse a tree where the versions differ:

| Test | Compares |
| :-- | :-- |
| `packages/sdfb-tests/tests/unit/scripts/test_dsg_python_version.py` | each Python pin of the generator with the root `.python-version` |
| `packages/sdfb-tests/tests/unit/docker/test_shared_image.py` | both `.python-version` files, the image's paths, and the root lock against the evaluator's ranges |
| `packages/sdfb-evaluation/tests/unit/test_launch_surfaces.py` | the image's Beam tag and Python with the evaluator's own pin and lock |

What the evaluator relies on inside Beam was read again in 2.76.0 and still holds:

- `WriteToBigQuery` yields the load and copy job ids that D7 waits for.
- `DIRECT_READ` opens its session on the read table's project.
- `max_cache_memory_usage_mb` defaults to 0, so the evaluator sizes the cache itself.
- Beam stages `pipeline.pb` for every Dataflow job.

Python 3.12 changed the builtin `sum()` of floats to a [compensated sum](https://docs.python.org/3.12/whatsnew/3.12.html#other-language-changes). Five functions that summed floats add left to right again, and a test pins a 3.11 value for each. No written value moved, because rows are rounded to nine significant digits.

**Cost.** The two locks still resolve separately. The evaluator's tests can run on other numpy and scikit-learn versions than the image does.

## Consequences

- Evaluation can run again on a past job while the time-travel windows allow it. After that, the evaluator reads the source as it is now and says so.
- The evaluator needs its own IAM roles ([DEPLOYMENT_PREREQUISITES](../DEPLOYMENT_PREREQUISITES.md), "Evaluator").
- The privacy metrics are risk indicators, not guarantees ([Stadler, Oprisanu & Troncoso 2022](https://arxiv.org/abs/2011.07018); [Ganev & De Cristofaro 2023](https://arxiv.org/abs/2312.05114)).
- The old design's parts are gone: SDMetrics and Evidently reports, `--eval_tier`, stratified row sampling and the in-job comparison with the previous run. `sdfb-eval compare` replaces the last one. A deterministic bottom-k hash sample ([Cohen & Kaplan 2007](https://doi.org/10.1145/1281100.1281133)) replaces the sampling.
- The evaluator reports a column that exists on one side only. It does not fail on it.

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
| The in-job branch | It couples cost and failure to generation (Context) |
| A fourth uv workspace member | It breaks the image build and the DSG copy (D1) |
| SDMetrics at run time | Heavy dependencies. The metrics are numpy and scipy; some keep [SDMetrics](https://docs.sdv.dev/sdmetrics) names |
| SQL only | An exact Gower nearest-neighbour search and a classifier do not fit standard BigQuery SQL. This is reasoning, not a measurement |
| Beam `ApproximateQuantiles` | Planning asks BigQuery for a 1,001-point grid, and the pipeline counts every row exactly against it |
| A gate inside generation | Evaluation runs after generation by decision |
| p-values | At this scale everything is significant (D5) |
| `ReadFromBigQuery(method=EXPORT)` for a refused read session | It needs permissions the deployment had not shown, turns DATETIME into a string, and leaves a copy of source tables in the bucket |
| A CPU-only second image | A faster pull, but a second image to build. The project owner may still choose it |

Also out of scope:

- Train-on-synthetic utility, because it needs a task and labels per table.
- Embedding-based text scores such as MAUVE, because they need a model on a CPU job.
- Attack-based privacy tests, because they train attack models against the generator.
- Differential-privacy accounting, because the generator makes no such claim.
