---
name: evaluation-framework
description: Use when scoring a generation run's landed tables against their source with sdfb-eval, reading an evaluation (baselines, noise floors, lifts, run status), querying the evaluation_* tables, or adding or changing a metric in the evaluator's catalogue.
---

# Evaluation framework (`sdfb-evaluation`)

| To learn | Read |
| :-- | :-- |
| the decisions, and the acceptance criteria | [ADR 0041](../../../docs/adr/0041-evaluation-standalone-package.md) |
| the job in one page | the package [README](../../../packages/sdfb-evaluation/README.md) and [`docs/DESIGN.md` §11](../../../docs/DESIGN.md#11-evaluation-sdfb-evaluation) |
| every flag, scope and exit status | [`CLI.md`](../../../packages/sdfb-evaluation/docs/CLI.md) |
| how to read a result, and what an output may reveal | [`RESULTS.md`](../../../packages/sdfb-evaluation/docs/RESULTS.md) |
| reads, staging, budgets, sizing | [`DATAFLOW.md`](../../../packages/sdfb-evaluation/docs/DATAFLOW.md) |
| the two DAGs | [`COMPOSER.md`](../../../packages/sdfb-evaluation/docs/COMPOSER.md) |
| each metric's formula | the catalogue tables in the [design](../../../docs/designs/2026-07-07-evaluation-framework-design.md) §4.10 |

**State.** A deployment has run the evaluator on Dataflow. This repository keeps no evidence bundle of a run, so acceptance
criteria 5 to 14 of ADR 0041 stay open. Never quote a cloud measurement that no document or bundle holds.

**One image, one template, one DAG import** (ADR 0041, amendment of 2026-10-06):

- The evaluator has no image or template of its own. `docker/Dockerfile` carries its source, and `docker/flex_entry.py`
  dispatches on `sdfb_job`: absent means generation, `evaluation` means this package.
- The generation DAG evaluates its own run when `run_evaluation` is true, which is the default.
- The package keeps its own lock for development and CI only. In the image it runs on the generator's environment.
- **Never add an import between the two sides.** The dispatcher is the only file that names both.

## When to run it

- After a generation job has landed and **before the time-travel window closes**. The evaluator pins the source and
  recovers the job's rows through BigQuery time travel. Past the window a scope is `expired`, and the evaluator reads
  the source as it is now.
- To compare engines, flags or releases on the same source (`sdfb-eval compare`).
- Not as a gate on generation: an evaluation is a separate job with its own status, and never fails the
  generation run.

## The surfaces

| Surface | Use |
| :-- | :-- |
| `sdfb-eval plan --dry_run …` | scope, panel, bytes and predicted shuffle; no registry row |
| `sdfb-eval run …` | one evaluation; exit 0 ok, 1 the optional `--fail_on` gate, 2 usage (nothing started), 3 evaluation failed |
| `sdfb-eval report` / `compare` / `catalogue` / `schemas` | read a stored run (markdown or `--format json`), compare two, print the catalogue, create the tables |
| the generation DAG with `run_evaluation` true (the default) | the same job, chained after the run. It launches the generation template with `sdfb_job=evaluation`, `generation_job_id`, `seed_table`, `relationships_uri`, `scope=manual`, `reference_rows_limit` and `validation_runs_table`. It evaluates what the launch generated and reads no job log |
| the template with `sdfb_job=evaluation,generation_job_id=<ID>,disk_size_gb=200` | the same job, for a run that already finished. Not `job_id`: the launcher drops that name |
| the optional DAG `sdfb_evaluation_framework` | the same, from Composer. It waits for its job and closes the registry row. Name the run with one row of the table below |
| BigQuery | `evaluation_data_history` (events), `evaluation_metrics`, `evaluation_profiles`, `evaluation_row_flags`; views `evaluation_latest`, `evaluation_latest_per_job` |
| E2E validation prompt | optional Step 3.6 folds the report into the evidence bundle (single-table evaluations) |
| Evaluation assessment prompt | `.github/prompts/end_to_end_evaluation_report_generation.prompt.md` judges one evaluation or a fleet on a fixed rubric: engine status, configuration quick wins, code-level candidates. `scripts/e2e/evaluation_digest.py` prepares its input, with an aliased `oss/` twin. The `evaluation-interpreter` agent checks the hand-off against the code |

What to give the standalone DAG:

| You know | Parameters |
| :-- | :-- |
| the table and the job, and its logs are gone | `seed_table` + `generation_job_id` |
| only the table | `seed_table` |
| only the job, and its logs are there | `generation_job_id`, with `seed_table` empty: the full lookup |
| several jobs | `generation_job_ids`: one full lookup for each |
| the run | `run_id` or `tables` |

`--runner DirectRunner` is the local spelling. The pipeline then runs on Beam's in-process runner, never on Prism, which can
read a side input before it is complete. `--runner PrismRunner` is a usage error.

## Reading a result

- **Run status** (`SUCCEEDED`, `PARTIAL`, `SKIPPED`, `FAILED`, …) describes the evaluation, not the data. A run
  whose metrics fail still `SUCCEEDED`.
- **Baseline.** Every fidelity row has `baseline_value = metric(R, source)`: the floor a perfect copier of the
  reference sample reaches. Judge `value` against it, not against zero.
- **Noise floor.** A metric fails only when `value` crosses the threshold *and* exceeds its noise floor. No
  p-values. Size-dependent metrics (entropy, distinct, coverage, DCR, density, detection AUC) are computed at
  matched n. In `compare`, `≈` means the delta is inside both rows' noise.
- **Lifts.** Memorization, exposure and value lifts are matches to R over matches to the holdout H; 1 is chance,
  and status reads the confidence **lower bound**. The holdout share is 0.5 at chance.
- **Narrow tables.** `row.near_match_rate` and `row.exact_match_rate_nonkey` are absolute rates against fixed
  thresholds: with few non-key columns they FAIL by chance, with nothing copied. Read them next to their lifts,
  which are the calibrated signal.
- **Sampled mode.** A row computed from a sampled side carries `method = sample` and `sample_rate`, over the rows
  read. A metric that needs every row of a side is `not_evaluated` ("sampled mode cannot measure …; run exact
  mode"). [`RESULTS.md`](../../../packages/sdfb-evaluation/docs/RESULTS.md#what-sampled-mode-cannot-measure) lists them. Use `--mode exact` for those verdicts.
- Privacy metrics are risk indicators, not guarantees.
- **Outputs follow the literal policy.** A column shows literal values only when it has at most 50 distinct source values.
  Each value shown occurs at least 10 times. The rest are keyed hashes.

## Extending the catalogue

`catalogue/metrics.yaml` is the single definition of a metric. In order:

1. **YAML** — add the entry (id `<level>.<name>`, family, direction, thresholds, noise method, text, references).
   The loader is strict; a bad key or vocabulary value fails at load.
2. **Code** — implement it under `stats/` and the Beam transform that owns it (`beam/dense.py`, `census.py`,
   `membership.py`, `privacy.py`, `relational.py`); status and score come from the catalogue via `scoring`,
   never from per-metric code. New code cites sources by author and year; URLs live in the YAML.
3. **Renderer** — `uv run python scripts/doc/render_eval_catalogue.py` rewrites the design's catalogue tables;
   `--check` (also in CI) must exit 0.
4. **GUI** — `gui/` reads the catalogue and the table schemas as its contract. After a catalogue or schema change, run
   `npm run contracts:sync` in `gui/`.

Tests: `uv run --project packages/sdfb-evaluation pytest packages/sdfb-evaluation/tests -q -m "not gcp"` (always the
explicit path: a bare `pytest` picks up the root config) and `uv run --project packages/sdfb-evaluation mypy
packages/sdfb-evaluation/src`. The package must import none of `sdfb_core`, `sdfb_beam`, `sdfb_tests`; a piece
that must match the generator is mirrored and pinned by the two-sided golden file.

## Pitfalls

- The package has its own environment. With the root environment active in the shell, `uv` warns that `VIRTUAL_ENV`
  does not match. Run `env -u VIRTUAL_ENV uv run …`. **Never pass `--active`** (it would install the evaluator's
  dependencies into the root environment). A test that hangs fails after 300 s (`pytest-timeout`) and prints every
  thread's stack.
- The holdout share cannot tell one heavy copied cluster from split noise; the exact-copy metrics own that case.
- The detection baseline is taken at n = |R| (`baseline_n`).
- An orphan rate whose rate x n is below k reveals sums only. [`RESULTS.md`](../../../packages/sdfb-evaluation/docs/RESULTS.md#what-the-outputs-may-reveal) says what is published and what is withheld.
- On a column of a few hundred rows the histogram and quantile payloads are coarse by design. Published edges are
  at least 10 source records apart. The metrics still use the full grid.
- An edge whose key columns differ in type family (`INT64` against `NUMERIC`) is `not_evaluated`, not 100 % orphans.
- A scope whose window was contaminated by another writer reads nothing unless `--allow_contaminated`.
- BigQuery's `APPROX_*` aggregates are estimates: two plannings may differ slightly; metrics are deterministic for
  a given plan.
- A temporal column's mean keeps 9 significant digits of an epoch value (about ten seconds).
- Beam arguments are passed through; the experiment `enable_data_sampling` is refused.
- **Reads.** The job reads through the Storage Read API (`DIRECT_READ`) where the table's project grants
  `bigquery.readsessions.create`, and by pages (`tabledata.list`) where it refuses. The launch probes once per project.
  One `WARNING` says what it pages (`the BigQuery Storage Read API refused a read session on project …`), also in the
  registry row's `warnings`. Paging is slower, and the job fails if a table changes meanwhile. For large tables use `--mode sampled`.
- **A Flex Template launch has 12 minutes**, and a chained evaluation is always the first reader of freshly landed tables.
  Planning scans up to eight tables at once, so the per-table lines overlap. `planning <id> (all tables): scans <s>s` is
  the wall time of the phase. Ctrl-C during the scans stops them.
- **The temp location holds source rows. Restrict it and give it a lifecycle rule.** On Dataflow the launcher stages the
  reference panel under `<temp_location>/sdfb-evaluation/<evaluation_id>/panel/`, and the workers verify it by sha256. The
  line is `evaluation <id>: panel staging: <n> objects, …`. A launch that dies after staging leaves its objects there.
- On the shared image an evaluation launch must pass `sdfb_job=evaluation`, else it is a generation launch. It must also
  pass `disk_size_gb=200`, because the image is multi-GB and the evaluator pins no boot disk. Both DAGs do.
- **A chained evaluation** (`trigger=chained`) evaluates the tables of the launch's generation record (ADR 0044). Without a
  record it takes the enabled component of `--seed_table` in the model, else the table alone. The job id is only the launch's identity (`--generation_job_id` next to the seed).
  - It reads the Dataflow job, which needs `roles/dataflow.viewer`, and never the log.
  - With `--validation_runs_table` it also reads this launch's `validation_runs` rows. Their digest verifies the reference
    sample. Without it, the reference-based privacy metrics are `not_evaluated`, with the reason.
  - It does not see a relationship model that the launch adjusted.
- **A `RUNNING` row is the registry's last event, not proof that a job runs.** A failure callback closes the row of a
  launcher that dies: in the standalone DAG on its launch task, in the generation DAG on `wait_for_evaluation_launch`.
  - The callback runs after the task's last retry, about ten minutes after the job is seen dead with Composer's defaults.
  - **Nobody closes the row of a job that dies after the chain saw it running.** Close it by hand (`docs/RUN_PLAYBOOK.md`,
    "A RUNNING row that never closes").
  - The GUI shows a `RUNNING` event more than 24 hours old as Stale.
- A change of the evaluator's dependencies must stay inside what the root `uv.lock` holds and the image's extras
  install: `packages/sdfb-tests/tests/unit/docker/test_shared_image.py` fails otherwise.
- Do not propose Vertex AI, Dataplex, Looker or an external LLM API for any of this.
