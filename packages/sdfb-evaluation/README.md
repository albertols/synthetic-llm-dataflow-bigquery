# sdfb-evaluation

Standalone statistical evaluation of synthetic BigQuery tables against their
live source: fidelity, privacy, integrity, and diversity, computed with Apache Beam and
written to BigQuery (`synthetic_data_quality.*`).

**It runs after a generation job, as a separate CPU-only Dataflow job or on your machine, and it never fails the generation run.**

![One Flex Template starts a generation job on GPU workers or an evaluation job on CPU workers; the evaluation reads the landing and source tables and writes the evaluation tables](../../docs/assets/diagrams/evaluation-job.svg)

## What it is

- **Standalone.** It has its own `pyproject.toml` and `uv.lock` and imports nothing of `sdfb-core`, `sdfb-beam` or `sdfb-tests` ([ADR 0041](../../docs/adr/0041-evaluation-standalone-package.md)). `tests/unit/test_independence.py` checks it.
- **It plans before it reads a row:** the scope of each table, the reference panel, the method per column, and the bytes against a cap.
- **It compares with the full source,** pinned by time travel at the generation job's create time when possible.
- **One file defines every metric,** from a field up to the whole relationship model: `src/sdfb_evaluation/catalogue/metrics.yaml`.
- **It writes** a `RUNNING` row, then one terminal row, and the metric, profile and row-flag rows. A status describes the run, not the data.

![The levels a metric belongs to, from a field to the whole relationship model](../../docs/designs/assets/eval-levels.png)

> **Status.** It has run on Dataflow in a deployment. This repository keeps no evidence bundle of such a run, so ADR 0041's [acceptance criteria](../../docs/adr/0041-evaluation-standalone-package.md#acceptance) 5 to 14 are open here.

## How it is built

**There is one image and one template. The parameter `sdfb_job` decides which job a launch runs.**

| File | Role |
| :-- | :-- |
| `docker/Dockerfile` | copies this package's `src` when it exists, so a tree without it still builds. It installs nothing for it: the evaluator runs on the generator's environment. A build step imports its entry modules, so a lost dependency fails the build |
| `docker/flex_entry.py` | reads `sdfb_job`. Absent, empty or `generation` calls `sdfb_beam.cli.run_pipeline.main`. `evaluation` calls `sdfb_evaluation.cli.run_evaluation.main`. Any other value exits 2 |
| `docker/flex_template_metadata.json` | declares both jobs' parameters, all optional. Each job's own parser refuses what it lacks |

The Python and Beam versions here equal the generator's, and tests hold them equal. This package's own lock serves development and CI. The workers run the same image, which carries its own name in `SDFB_EVAL_SDK_CONTAINER_IMAGE`.

## How to use it

**1. On your machine**, from the repository root, with Application Default Credentials:

```bash
uv sync --project packages/sdfb-evaluation --frozen   # its own .venv
alias sdfb-eval='uv run --project packages/sdfb-evaluation sdfb-eval'
sdfb-eval schemas --project <PROJECT> --apply          # once: 4 tables (kept if present), 2 views
sdfb-eval plan    --project <PROJECT> --region <REGION> --job_id <GENERATION_JOB_ID>
sdfb-eval run     --project <PROJECT> --region <REGION> --job_id <GENERATION_JOB_ID>
sdfb-eval report  --project <PROJECT> --evaluation_id <EVALUATION_ID>
sdfb-eval compare --project <PROJECT> --evaluation_ids <ID_A>,<ID_B>
sdfb-eval catalogue --format md
```

`run` prints the `evaluation_id` and reads a salted sample of each large side by default. [`docs/CLI.md`](docs/CLI.md) has every flag, the other targets and an offline trial without GCP.

**2. On Dataflow**, from the deployment's one template:

```bash
gcloud dataflow flex-template run sdfb-evaluation-$(date +%s) \
  --project <PROJECT> --region <REGION> \
  --template-file-gcs-location gs://<TEMPLATES_BUCKET>/synthetic/sdfb-<VERSION>-template.json \
  --parameters sdfb_job=evaluation,generation_job_id=<GENERATION_JOB_ID>,disk_size_gb=200 \
  --temp-location gs://<BUCKET>/temp \
  --worker-machine-type e2-standard-8 --launcher-machine-type e2-standard-8
```

The launch submits the job and returns. [`docs/DATAFLOW.md`](docs/DATAFLOW.md) explains the parameters, the launcher's 12 minutes and the source rows under the temp location.

**3. From Composer** (source repository only): the generation DAG evaluates its own run by default. The DAG `composer/evaluation_framework.py` evaluates a run that has already landed. See [`docs/COMPOSER.md`](docs/COMPOSER.md).

**4. In the Dataflow Solution Guides copy**, step 6 evaluates a run: `scripts/06_run_evaluation.sh RUN_ID`.

## Reading results

**Read a value against its baseline and its noise floor, never against zero.** [`docs/RESULTS.md`](docs/RESULTS.md) explains statuses, lifts, thresholds and what the outputs may reveal.

| Table or view | One row per |
| :-- | :-- |
| `evaluation_data_history` | event: `RUNNING`, then one terminal row with status, scores and counts |
| `evaluation_metrics` | metric and table, column, pair or edge: value, baseline, noise floor, status, score |
| `evaluation_profiles` | distribution payload per table, column or edge and side |
| `evaluation_row_flags` | flagged synthetic row, keys and keyed hashes only |
| view `evaluation_latest` | evaluation: its last event |
| view `evaluation_latest_per_job` | generation job: the latest `FINAL` row naming it |

## More

- [`GUI.md`](GUI.md): the Synthetic Platform, a self-hosted read-only web app on these tables. It stays in the source repository.
- [`RUN_PLAYBOOK.md` §5a](../../docs/RUN_PLAYBOOK.md#5a-evaluate-a-run): operate an evaluation.
- [`DEPLOYMENT_PREREQUISITES.md`](../../docs/DEPLOYMENT_PREREQUISITES.md), "Evaluator": tables, roles, temp location.
- [`DESIGN.md` §11](../../docs/DESIGN.md#11-evaluation-sdfb-evaluation) and the [evaluation design](../../docs/designs/2026-07-07-evaluation-framework-design.md): derivations and each metric's formula.
- [`.claude/skills/evaluation-framework/SKILL.md`](../../.claude/skills/evaluation-framework/SKILL.md): the skill card for agents.
