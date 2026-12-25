# synthetic-llm-dataflow-bigquery

[![CI](https://github.com/albertols/synthetic-llm-dataflow-bigquery/actions/workflows/ci.yml/badge.svg)](https://github.com/albertols/synthetic-llm-dataflow-bigquery/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/albertols/synthetic-llm-dataflow-bigquery?label=release&color=0f9d58)](https://github.com/albertols/synthetic-llm-dataflow-bigquery/releases)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.14-blue.svg)](pyproject.toml)
[![Apache Beam](https://img.shields.io/badge/Apache%20Beam-Dataflow-ff6d00.svg)](https://beam.apache.org/)
[![LLM](https://img.shields.io/badge/LLM-self--hosted%20vLLM-6f42c1.svg)](docs/DESIGN.md#3-serving-a-vllm-server-owned-by-the-engine)
[![Beam Summit](https://img.shields.io/badge/Beam%20Summit-2025-4285f4.svg)](https://beamsummit.org)
[![Dataflow Solution Guides](https://img.shields.io/badge/Google%20Cloud-Dataflow%20Solution%20Guides-4285f4.svg)](https://github.com/GoogleCloudPlatform/dataflow-solution-guides)

> [!NOTE]
> **Part of the [Google Cloud Dataflow Solution Guides](https://github.com/GoogleCloudPlatform/dataflow-solution-guides)**
> as the *synthetic data generation* guide. The guide adds Terraform, launch scripts and a demo on the public
> `thelook_ecommerce` dataset. Development happens in
> [albertols/synthetic-llm-dataflow-bigquery](https://github.com/albertols/synthetic-llm-dataflow-bigquery). A tagged
> release generates the guide's copy ([ADR 0040](docs/adr/0040-dsg-donation-golden-source-sync.md)).

**Synthetic BigQuery data with self-hosted LLMs on Apache Beam and Dataflow.**

Generate synthetic rows for a BigQuery table, or for a whole model of related tables.
The pipeline reads the DDL and a bounded sample of the source. An open-weight LLM runs
on GPU workers **inside** the Dataflow job, so no data and no prompt leaves your project.

![One Dataflow job in your Google Cloud project: a Beam pipeline plans, generates and validates rows, a vLLM server on the GPU answers it, and BigQuery receives the rows, the rejects and a summary](docs/assets/diagrams/architecture-overview.svg)

## Why use it

Teams need realistic tables for development and tests, and often cannot use the
production ones. Masking damages the statistics, hand-made fixtures do not scale, and
external LLM APIs would receive the real rows. This pipeline:

- **Keeps data in the project.** No external AI API, no managed AI service and no model
  hub at run time ([ADR 0001](docs/adr/0001-no-managed-gcp-services.md)).
- **Calls the model a bounded number of times,** not once per row
  ([ADR 0013](docs/adr/0013-distribution-estimator-spine.md)).
- **Keeps related tables consistent.** Children come from the landed keys of their parent.
- **Explains every rejection.** A row that fails a check goes to a table with its reason.

[Beam Summit 2025](https://beamsummit.org) accepted it as the session *"Building Banking Synthetic Data for a Lakehouse with Gemma"*.

## Try it

**On any laptop**, with a fake model and no Google Cloud access:

```bash
uv sync --group dev
uv run pytest -m "not gpu and not gcp" -q
```

**Then choose where to run it:**

| You have | Read | You get |
| :-- | :-- | :-- |
| An Apple Silicon Mac | [`docs/LOCAL_STACK.md`](docs/LOCAL_STACK.md) | the whole pipeline with a real LLM and BigQuery emulators |
| A Google Cloud project | [`public_cloud/deploy/gcp/README.md`](public_cloud/deploy/gcp/README.md) | a Dataflow run on a T4 GPU with a cost cap |
| An existing deployment | [`docs/DEPLOYMENT_PREREQUISITES.md`](docs/DEPLOYMENT_PREREQUISITES.md), then [`docs/RUN_PLAYBOOK.md`](docs/RUN_PLAYBOOK.md) | what to create, and how to launch and check a run |

## Choose an engine

![b1_rag, b2_library and b3_diffusion build value pools once per text column and sample every row without the LLM, b3 from a diffusion model of whole rows; b5 fine-tunes once per table and writes every row with the LLM](docs/assets/diagrams/engines-overview.svg)

| Engine | Use it when | Status |
| :-- | :-- | :-- |
| `b1_rag` | you want the default: rows whose columns agree with each other | run on Dataflow at 1M and 10M rows |
| `b2_library` | you want a simpler sampler with no retrieval | run on Dataflow; a NumPy sampler replaces `sdgx` ([why](packages/sdfb-core/src/sdfb_core/engines/b2_library/README.md)) |
| `b3_diffusion` | you want a model of whole rows that emits its own values | measured on the local stack, not yet run on Dataflow ([ADR 0052](docs/adr/0052-b3-tabular-diffusion-engine.md)) |
| `b5_nemo_safe_synthesizer` | you accept a fine-tuning step, and a model that writes every row | opt-in, run on Dataflow with L4 GPUs ([ADR 0054](docs/adr/0054-b5-nemo-safe-synthesizer.md)) |

How each column gets its values with `b1_rag` and `b2_library`:

| Column | Values come from |
| :-- | :-- |
| Constant, category, boolean | the frequencies of the sample; never a new category |
| Number, date, timestamp | the quantiles of the sample, so skew stays |
| Identifier, primary key | a hash of the run, the batch and the row; never the source |
| Free text | a pool that the LLM writes and that rejects values of the source |

You can add rules per column, such as a format or a length, in the
[DDL contract](docs/DDL_CONTRACT_GUIDE.md).

## Generate related tables

![Star, diamond and grandparent shapes: one driving edge per child, and an independent, conditional or implied role for each other edge](docs/assets/diagrams/relationship-shapes.svg)

Declare the keys once in [`config/relationships/*.yaml`](config/relationships/README.md).
One job then generates parents first and children from their landed keys.
One parent per child is the common case and needs no flags at all.
With several parents, the launcher gives each edge a role
([DESIGN §4](docs/DESIGN.md#4-relational-generation)).

**Measured on Dataflow:** 0 orphans in 10,000,000 child rows, from the
[v0.1.0 report](docs/releases/v0.1.0/report.md). In an earlier case, separate draws
per key column would have orphaned at least 97 % (a computed bound):

![FK orphan rate: per-column draws against joint draws](docs/designs/assets/fk-orphan-rate.png)

## Check the result

![Generated rows pass foreign key, record, batch and uniqueness checks; valid rows land, rejected rows go to the DLQ, and the blocker gate runs after the load commits](docs/assets/diagrams/validation-lines.svg)

- **During the run,** the job fails when too many rows break a blocker rule. The
  budget is 20 % in dev, 5 % in uat and 1 % in prd.
- **After the run,** [`sdfb-evaluation`](packages/sdfb-evaluation/README.md) scores
  fidelity, privacy, integrity and diversity against the full source. This is also where
  you learn whether the data copies real rows: the generation job does not check it.
- **In a browser,** the [Synthetic Platform GUI](gui/README.md) shows runs, scores and
  every setting. It has a mock mode that needs no Google Cloud access.

## Find your way

![Only sdfb-beam and the tests import sdfb-core; the fine-tuning runtime, the evaluator and the GUI meet them through files and BigQuery tables](docs/assets/diagrams/package-map.svg)

| Path | What it holds |
| :-- | :-- |
| `packages/sdfb-core/` | pure-Python contracts, codegen, engines, prompt templates (no Beam/GCP/torch) |
| `packages/sdfb-beam/` | Apache Beam pipeline + DoFns; extras: [gpu] vllm+torch, [embedding] faiss, [library] sdgx |
| `packages/sdfb-evaluation/`, `packages/sdfb-nemo/` | the evaluator and the fine-tuning runtime, each with its own lock file |
| `composer/`, `docker/` | the Airflow DAGs, and the one image for launcher and workers |
| `config/` | defaults, relationship models, thresholds |
| `gui/` | the web app |

| To learn | Read |
| :-- | :-- |
| how it works | [`docs/DESIGN.md`](docs/DESIGN.md) |
| why it works that way | [`docs/adr/`](docs/adr/README.md) |
| what a term means | [`docs/GLOSSARY.md`](docs/GLOSSARY.md) |
| what changed, and what each release measured | [`CHANGELOG.md`](CHANGELOG.md), [`docs/releases/`](docs/releases/README.md) |
| the longer story | [the articles](docs/articles/README.md) |
| what comes next | [`docs/ROADMAP.md`](docs/ROADMAP.md) |

CI builds the image and the template ([ADR 0008](docs/adr/0008-ci-driven-builds.md)).
Before a pull request, run `uv run python scripts/ci/run_gates.py`.

## License

[Apache-2.0](LICENSE). The icons and marks in the diagrams belong to their owners:
[`docs/assets/icons/icons.yaml`](docs/assets/icons/icons.yaml) lists the source and terms of each.
