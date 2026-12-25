# Synthetic data generation with self-hosted LLMs (Python)

This pipeline is part of the [Dataflow synthetic data generation solution guide](../../use_cases/Synthetic_Data_Generation.md).

> [!NOTE]
> Developed at [albertols/synthetic-llm-dataflow-bigquery]({source_repo}),
> where the decision records and run reports live. This copy corresponds to
> release `{ref}` ([`{short_sha}`]({source_repo}/tree/{sha})); updates arrive
> here as ordinary pull requests.

## Deploy and run on Google Cloud

**One Dataflow job generates three related tables with an open-weight LLM on
your own GPU workers, and keeps every foreign key valid.** It reads the DDL and a
bounded sample of each source table and serves the model with vLLM on NVIDIA L4
(or T4) workers. The demo uses the fictitious
[`thelook_ecommerce`](https://console.cloud.google.com/marketplace/product/bigquery-public-data/thelook-ecommerce)
public dataset.

![Terraform copies the public thelook tables into source snapshots and a products table; one generation job reads them and writes users, orders and order_items](docs/assets/diagrams/thelook-tables.svg)

The job also writes its dead-letter rows and verdicts to `synthetic_data_quality`, and its embeddings, pools and source statistics to `synthetic_rag`. Step 6 starts a second job from the same template. It runs on CPU workers and writes the `evaluation_*` tables.

| Step | Command (from this directory) | What it does |
| :-- | :-- | :-- |
| 0 | `terraform apply` in [`terraform/synthetic-llm-dataflow-bigquery`](../../terraform/synthetic-llm-dataflow-bigquery/README.md) | Service accounts, Artifact Registry, bucket, datasets, source snapshots, landing tables with the public schemas, `config/bq_schema` tables; writes `scripts/00_set_variables.sh` |
| 1 | `./scripts/01_build_and_push_container.sh` | Builds the launcher + GPU worker image with Cloud Build |
| 2 | `./scripts/02_stage_models.sh` | Copies Gemma 4 E4B-it (or `MODEL=qwen3-4b`) and the bge-small embedder from Hugging Face (or `MODEL_SOURCE=modelscope`) to GCS, once |
| 3 | `./scripts/03_build_flex_template.sh` | Publishes the Flex Template spec |
| 4 | `./scripts/04_run_dataflow.sh [NUM_ROWS]` | Launches users → orders → order_items in one job with `config/relationships/gcp_public_fk_example.yaml` and prints `RUN_ID`; or `terraform apply -var launch_job=true` |
| 5 | `./scripts/05_verify_run.sh RUN_ID` | Row counts, PK duplicates, FK orphans and the `validation_runs` verdicts |
| 6 | `./scripts/06_run_evaluation.sh RUN_ID` | Scores the landed tables against their sources, in a CPU-only job from the same template (`sdfb_job=evaluation`). Run it when the generation job is done. See the [evaluator's README](packages/sdfb-evaluation/README.md) |

- The model repositories are public, so step 2 needs no credentials.
- **An L4 on G2 runs either model in `bfloat16`. A T4 on N1 runs only `qwen3-4b`, in `float16`.** The launch passes `gpu`, and the launcher derives the dtype from it.
- Workers use private IPs only and run as the service account that Terraform creates.
- The [Terraform README](../../terraform/synthetic-llm-dataflow-bigquery/README.md) describes the tables, the configuration files and the way of the weights to the workers.

Run the CI's checks locally:

```sh
uv sync --group dev                                  # or: pip install -r requirements.txt -r requirements-dev.txt
uv run pytest packages/sdfb-tests/tests -m "not gpu and not gcp" -q
yapf --diff -r --style yapf . && pylint --rcfile ../pylintrc .
# the evaluator is a standalone uv project with its own lock
uv run --project packages/sdfb-evaluation pytest packages/sdfb-evaluation/tests -q -m "not gcp"
```

To clean up, cancel any running job and run `terraform destroy` in the
Terraform directory.

---

