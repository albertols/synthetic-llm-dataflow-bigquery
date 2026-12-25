# Personal GCP E2E deployment (`public_cloud/deploy/gcp/`)

## 1. What this is

**These scripts run the [E2E test matrix](../../../docs/E2E_TEST_MATRIX.md) on your own GCP project, on one T4 GPU, with a hard cost cap.** They change nothing in the main code: the same `docker/Dockerfile`, template metadata and pipeline package. Cloud Build replaces GitHub Actions as the build tool ([ADR 0016](../../../docs/adr/0016-personal-gcp-cloud-build.md)).

Every script takes `--dry-run`, which prints its commands instead of running them. Use it before you spend money.

## 2. Credits reality

**A free-trial account has a GPU quota of 0.** Upgrade to a paid account before a T4 run. The rest of the $300 credit (90 days) survives the upgrade, and Google charges you only when it is used up.

| Expected cost | |
| :-- | :-- |
| One T4 run (`n1-standard-8`, T4, 200 GB disk, about 30–45 min, one worker) | about $1 |
| Storage (image, about 16 GB of models, BigQuery snapshots) | $2–3 per month |
| A full campaign (section 5) | about $6–10 |

## 3. One-time setup

```bash
export PROJECT_SUFFIX=<suffix> BILLING_ACCOUNT_ID=<id>   # gcloud billing accounts list
cd public_cloud/deploy/gcp
./01_bootstrap_project.sh && ./02_iam.sh && ./03_storage_bq.sh && ./04_budget_killswitch.sh
# MANUAL: upgrade trial -> paid; request T4 quota (script 01 prints URLs).
./05_stage_models.sh && ./06_build_image.sh && ./07_build_flex_template.sh
```

Do two steps by hand. `01_bootstrap_project.sh` prints both URLs with your account and project filled in:

1. Upgrade the billing account from trial to paid at `https://console.cloud.google.com/billing/<BILLING_ACCOUNT_ID>`.
2. Request GPU quota at `https://console.cloud.google.com/iam-admin/quotas?project=<PROJECT_ID>`: `GPUs (all regions) >= 1` and `NVIDIA T4 GPUs (us-central1) >= 1`. Google usually approves a count of 1 within minutes.

**Test the kill switch before the first T4 run.** The test is free. Run `04_budget_killswitch.sh` for real first, then publish a false budget alert:

```bash
gcloud pubsub topics publish budget-alerts --project $PROJECT_ID \
  --message '{"costAmount": 99, "budgetAmount": 25}'
# wait ~30s, then confirm billing actually detached:
gcloud billing projects describe $PROJECT_ID   # billingEnabled should be false
# relink before doing anything else (see §6):
gcloud billing projects link $PROJECT_ID --billing-account $BILLING_ACCOUNT_ID
```

**Create the Kaggle secrets before `05_stage_models.sh`.** The build stops without them, even though the bge embedder can come from ModelScope:

```bash
printf '%s' '<kaggle user>' | gcloud secrets create kaggle-username --data-file=- --project $PROJECT_ID
printf '%s' '<kaggle key>'  | gcloud secrets create kaggle-key --data-file=- --project $PROJECT_ID
```

A real run of `06_build_image.sh` writes its `IMAGE_TAG` to `journal/image_tag`. The later scripts use that build, not the current commit.

Check the project with the read-only preflight:

```bash
uv run --no-sync python3 scripts/deployment_prerequisites.py --project $PROJECT_ID \
  --source-table $PROJECT_ID.synthetic_source.citibike_trips_50k --model-uri $MODEL_URI \
  --staging-bucket $DATAFLOW_BUCKET --templates-bucket $DATAFLOW_BUCKET
```

The skill [`gcp-project-ops.md`](../../../.claude/skills/gcp-project-ops.md) has the same recipe for an agent.

## 4. Cost control

| Layer | What it does |
| :-- | :-- |
| **1. Kill switch** (hard cap) | At 90% of `BUDGET_AMOUNT` (default 25 per month, in the billing account's currency) a Cloud Function detaches billing from the project. Dataflow jobs die and BigQuery and GCS writes fail until you relink (section 6) |
| **2. Alert emails** | GCP mails the billing admins at 50, 80 and 90% |
| **3. Structural caps** | One worker per tier, except R7 and R7m with four. One image kept in the registry. A lifecycle rule on `staging/` and `temp/`. Source tables copied once, not queried on each run |
| **4. Audit** | The read-only agent `gcp-po-auditor` reports spend, free tier and quota. Run it before and during a campaign |

**Budget data lags real spend by up to several hours, so the cap can overshoot.** `run_e2e.sh` cancels a job after 90 minutes, which bounds a runaway job in that gap.

Console links:

- Billing report: https://console.cloud.google.com/billing/reports?project=$PROJECT_ID
- Budgets: https://console.cloud.google.com/billing/budgets
- Quotas: https://console.cloud.google.com/iam-admin/quotas?project=$PROJECT_ID

## 5. Running the matrix

```bash
cd public_cloud/deploy/gcp
./run_e2e.sh <tier> <table>     # tables: citibike hacker_news
```

`run_e2e.sh` renders the tier from `tiers.yaml`, submits the job, polls it and journals the run in `journal/runs.jsonl`. A tier marked `expect: FAIL` that ends `JOB_STATE_DONE` counts as a failure.

| Tier | What it proves |
| :-- | :-- |
| S0 | The path from Dataflow to BigQuery on CPU, with a fake client. Run it first |
| R1p | The main case: `b1_rag`, qwen3-4b on a T4, `float16`, a real vLLM server |
| R2p | R1p again: a new salted `run_id` must give different output |
| R3p | `b2_library`: the LLM only writes free text |
| N4 | A bad `model_uri` must fail the job |
| P6 | An explicit seed. Run it **twice**: the columns other than identity are equal, identity columns stay unique, `run_id` differs |
| P7 | The primary-key check without identity columns: collisions reach the DLQ as `pk.duplicate` |
| R7, R7m | 10 million rows on four workers, with one SDK process per worker and with several. Not part of a normal campaign |

Names are safe for a shell: `R1p` is `R1'` in the matrix.

**Campaign order:** S0, R1p, R2p, R3p, N4, P6 twice, P7 on citibike, then one R1p on hacker_news. Stop at the first unexpected failure and give the artifacts to the agent `e2e-interpreter`. The skill [`gcp-e2e-run.md`](../../../.claude/skills/gcp-e2e-run.md) has the report recipe.

### `b5_nemo_safe_synthesizer` on this project (ADR 0054)

This engine fine-tunes a model inside the job. It needs a staged base model and a second worker image:

```bash
./05b_stage_nemo_model.sh       # once: SmolLM3-3B at a pinned revision, sha256 verified
./06_build_image.sh             # the main image now bakes the NeMo image's coordinate
./06b_build_nemo_image.sh       # the NeMo image, FROM the main one, under its own name
./07_build_flex_template.sh
./run_e2e.sh B5S0 citibike      # CPU: fake client and trainer, the fit branch and its gate
./run_e2e.sh B5T4 citibike      # T4: a real fit, then rows through the adapter
./run_e2e.sh B5T4w citibike     # the same launch again: nemo_fit_cached, generation only
```

| Tier | What it proves |
| :-- | :-- |
| B5S0 | The fit branch and its gate on CPU, with a fake trainer. Run it first |
| B5T4 | One real fit of SmolLM3-3B in `float16` with a 4,096-token context, then rows through the adapter. `nemo_fit_published` appears once |
| B5T4w | The same launch finds the adapter: `nemo_fit_cached`. It fits again if the bucket's lifecycle rule deleted the adapter |

**Nobody has run these three tiers.** The engine has run on L4 workers of another project ([ADR 0054](../../../docs/adr/0054-b5-nemo-safe-synthesizer.md)), never with a `float16` fit. NeMo's own recipe assumes an A100 (`a2-highgpu-1g`), which this project has no quota for.

- Image: [`DEPLOY_WORKFLOWS.md`](../../../docs/DEPLOY_WORKFLOWS.md#workflow-1-the-second-image-for-fine-tuning)
- Launch: [`NEMO_LAUNCH.md`](../../../docs/NEMO_LAUNCH.md)
- The log line that says which step failed: [`LOG_MILESTONES.md`](../../../docs/LOG_MILESTONES.md#fine-tuning-b5_nemo_safe_synthesizer)

## 6. Kill-switch recovery

1. **Confirm** what fired: `gcloud functions logs read billing-killswitch --gen2 --region us-central1 --project $PROJECT_ID --limit 20`.
2. **Audit the spend before you relink.** Use the agent `gcp-po-auditor` or the skill [`gcp-cost-audit.md`](../../../.claude/skills/gcp-cost-audit.md).
3. **In the same calendar month, raise `BUDGET_AMOUNT` and run `./04_budget_killswitch.sh` again.** The budget counts the whole month, so without this step the function detaches billing again within hours.
4. **Relink**: `gcloud billing projects link $PROJECT_ID --billing-account $BILLING_ACCOUNT_ID`.
5. **Verify** with `./01_bootstrap_project.sh`, which is safe to repeat. Then resume.

## 7. Teardown

```bash
./teardown.sh            # granular: deletes datasets, buckets, GAR repo, budget, kill-switch function; keeps the project
./teardown.sh --full     # also deletes the project (30-day recovery window)
```

- Without `--full`, three service accounts stay (`sdfb-dataflow-worker`, `sdfb-build`, `sdfb-killswitch`). Scripts 01–07 build on them again.
- **`roles/billing.admin` of the kill-switch account survives both forms,** because it is bound to the billing account, not to the project. Remove it by hand:

```bash
gcloud billing accounts remove-iam-policy-binding $BILLING_ACCOUNT_ID \
  --member "serviceAccount:sdfb-killswitch@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role roles/billing.admin
```

## 8. Lessons learned

- **A T4 needs `gpu=t4` and `vllm_max_model_len=8192`.** The qwen3-4b checkpoint ships in bf16, which a T4 cannot run, and `gpu=t4` derives `float16`. With the default `l4` the vLLM client refuses the launch. The context cap fits the KV cache into 16 GB. `tiers.yaml` sets both.
- **citibike has no primary key.** `03_storage_bq.sh` adds one to the snapshot with `GENERATE_UUID() AS trip_id`.
- **Everything stays in the US.** BigQuery cannot join across locations, and the public tables are in `US`. So `env.sh` fixes `BQ_LOCATION=US` and `REGION=us-central1`.
- **Some listings of the bge embedder omit `model.safetensors`.** `cloudbuild/stage_models.yaml` checks that each required file is present and not empty.
- **`extract_ddl.py` writes `{output_base}/{dataset}/ddl_metadata_{dataset}_{table}.json`,** not `{output_base}/{table}_ddl.json`.
