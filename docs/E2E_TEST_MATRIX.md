# End-to-end test matrix for Dataflow

The runs that prove a build on Dataflow, their settings and what each must show. [`RUN_PLAYBOOK.md`](RUN_PLAYBOOK.md) says how to launch and how to read a run.

**Short of GPU capacity?** Run this set: S0, R1', R2', R3', R4', R5', R6', N1, P6, P7.

## Before you start

- **Launch** with the Composer DAG `composer/synthetic_beam_bigquery.py`, or with `run_e2e.sh` on a [personal project](../public_cloud/deploy/gcp/README.md). There, `R1'` is named `R1p`.
- **Choose the model** with `serving.model_uri`, in the environment overlay (`SDFB_MODEL_URI`) or in a config file. [`config/models.yml`](../config/models.yml) holds the model keys used below.
- **Settings that a row does not name** keep the defaults of [`config/generator.yaml`](../config/generator.yaml): 1,000 rows, `batch_size` 16, `similarity` 0.5, an empty `seed`, `client_type=vllm`.
- **Set `gpu`, and leave `vllm_dtype` unset.** The dtype follows the GPU: `t4` gives float16, `l4` gives bfloat16.
- **Set `pk_cols` and `identity_cols`** to real columns of the table.
- **Empty the landing table between runs,** or check that each `run_id` in `validation_runs` is new.

After each run:

1. Read the state of the Dataflow job with `gcloud dataflow jobs describe <job_id>`. The generation DAG does not wait for the job, so a green Airflow task proves nothing.
2. Run the three report commands ([`RUN_PLAYBOOK.md`](RUN_PLAYBOOK.md) §5).
3. Write the report with the [report prompt](../.github/prompts/end_to_end_validation_report_generation.prompt.md).

## Tier 0: without a GPU

| ID | Engine | Settings | It proves | It passes when |
| :-- | :-- | :-- | :-- | :-- |
| S0 | `b1_rag` | `client_type=fake`, `e2-standard-8`, no accelerator | the write path to BigQuery, the DLQ and the template parameters | the job is `JOB_STATE_DONE`, 1,000 rows land, `valid_count` is 1000 and `pk.duplicate` is about 0 |

Run S0 first, always.

## Tier 1: mandatory

| ID | Engine | Model | GPU | It proves |
| :-- | :-- | :-- | :-- | :-- |
| R1' | `b1_rag` | `qwen3_4b_instruct_2507` | t4 | the real vLLM server on a low-cost GPU; a failure stops the job and never falls back |
| R2' | `b1_rag` | `qwen3_4b_instruct_2507` | t4 | a repeat of R1' gives different rows, because each `run_id` gives new seeds |
| R3' | `b2_library` | `qwen3_4b_instruct_2507` | t4 | the second engine, with its NumPy sampler and model-written text; `pk.duplicate` is active |
| R4' | `b1_rag` | `gemma4_e4b` | l4 | Gemma in bfloat16; the GPU check does not stop it |

Each run must pass the eight universal checks of [`RUN_PLAYBOOK.md`](RUN_PLAYBOOK.md) §2.

## Tier 2: other models and engines

| ID | Engine | Model | GPU | It proves |
| :-- | :-- | :-- | :-- | :-- |
| R5' | `b1_rag` | `qwen2_5_7b_instruct` | l4 | a 7B model of another family, whose tokenizer has no `special_tokens_map.json` |
| R6' | `b2_library` | `qwen3_4b_instruct_2507` | l4 | the bfloat16 path of the model that R3' runs in float16 |
| R7' | `b2_library` | `gemma4_e4b` | l4 | Gemma's chat template and guided JSON with the second engine |
| R8' (optional) | `b1_rag` | `qwen2_5_7b_instruct` | l4 | a comparison of models, against the reports of R4' and R5' |

## Tier 3: other settings

Use the configuration of R1'.

| ID | Settings | What to check |
| :-- | :-- | :-- |
| P1 | `similarity=0.9` | `copy_ratio` stays below 0.3, keys stay unique and the DLQ does not grow |
| P2 | `similarity=0.1` | rows still match the schema, and `valid_count` equals `num_rows` |
| P3 | `batch_size=4` | 250 batches; a lost batch counts for its 4 rows |
| P4 | `batch_size=64` | guided JSON holds at a context of 8,192 tokens; if it does not fit, the run fails and says so |
| P5 | `num_rows=10000` | `valid_count` is 10000, and the DLQ ratio is the one of the 1,000-row runs |
| P6 | `seed=42`, run twice | columns that are not identity columns are identical in both runs; identity columns are unique; the `run_id` differs |
| P7 | `identity_cols=""`, `pk_cols` set | each key collision goes to the DLQ as `pk.duplicate` |
| P8 | `pk_cols=""` | `dlq_by_rule` has no `pk.duplicate`, and the rest passes |

## Tier 4: wrong settings

A launch now corrects three settings that used to fail on the worker ([ADR 0055](adr/0055-serving-compatibility-registry.md)). So N1 to N3 pass when the job **succeeds** with the corrected value and logs `serving_adjusted`. N4 passes when the job **fails**.

| ID | What you ask | What must happen |
| :-- | :-- | :-- |
| N1 | `gemma4_e4b` with `gpu=t4` | the DAG logs `COMPATIBILITY \| gpu t4 -> l4`, and the job runs on an L4 |
| N2 | `gemma4_e4b` with `gpu=l4` and `vllm_dtype=float16` | the launcher changes the dtype to bfloat16 |
| N3 | `qwen2_5_7b_instruct` with `gpu=t4` | the same as N1: the 7B weights do not fit a T4 |
| N4 | a model path that does not exist | the model pull fails, the job fails, and no fallback row lands |

- **The move to another GPU has not run on Composer yet.** It is an open box of ADR 0055, and N1 closes it.
- **A script chooses its own machine.** If it launches N1 or N3 on a T4, the launcher stops the job and names the GPU to pass.
- **The worker keeps its own check.** `ModelGpuIncompatibleError` stops a model that the registry does not hold, before the server starts.

## Tier 5: relational launches

You need a model in `config/relationships/` with an enforced edge. The recipe is in [`RUN_PLAYBOOK.md`](RUN_PLAYBOOK.md) §9b. If the child runs in a second job, do not empty the parent's landing table between the two.

**The role of an edge decides which log line to look for.** `fk_edge_role` names it.

| Edge | Look for |
| :-- | :-- |
| the child is generated from a parent in the same job (driving) | `fk_fanout_measured`, `fanout_bound`, and the row counts in `rows_detail` |
| a second parent that shares no column, or a parent outside the launch | `fk_key_pool_bound` |
| a second parent that shares columns with the first (conditional) | `relational_fk_edge mode=conditional` |

| ID | Settings | What to check |
| :-- | :-- | :-- |
| F1 | a parent and a child, with `fk_parent_landing` set | the `relationship_model` card shows an enforced edge; the orphan query (`RUN_PLAYBOOK.md` §8) returns 0 rows; `pk.duplicate` is active |
| F2 | F1 with 10 million rows, on a warm digest | 0 orphans, no failed pool step, `freetext_pools_warm` on each warm worker ([ADR 0033](adr/0033-pool-ladder-integrity-at-scale.md)) |
| F3 | a chain of three tables, 10 million parent rows | both children derive their row counts, `pk.duplicate` is 0 and both edges have 0 orphans ([ADR 0036](adr/0036-parent-driven-fanout-generation.md)) |
| F4 | a star and a diamond, as in [`example_star_diamond.yaml`](../config/relationships/example_star_diamond.yaml) | 0 orphans on each enforced edge, on the whole key; `fk.unmatched` is 0, or the source lacks that branch ([ADR 0037](adr/0037-multi-parent-children.md)) |
| F5 | F3 or F4, with a `pk:` that repeats in the source | the `MODEL ADJUSTED` banner, rows that land, the rule in `excluded_blocker_rules`, and `repeat_share_within_tolerance = true` (±0.05). With `--on_model_conflict=stop`, the launch refuses ([ADR 0038](adr/0038-measured-conflicts-adjust-the-model.md)) |

To check the keys of F4, use [`/e2e_fk_pk_validator`](../.github/prompts/e2e_fk_pk_validator.prompt.md).

A five-table launch on Dataflow met the acceptance of ADRs 0037 and 0038 on 2026-09-13. F3 at 10 million parent rows is still an open box of ADR 0036.

## Order

1. S0.
2. R1', R2', R3' and N4, on a T4.
3. R4' to R7', in one window of L4 capacity ([`RUN_PLAYBOOK.md`](RUN_PLAYBOOK.md) §4). N1 to N3 also run on an L4 now.
4. P1 to P8 on a T4, after Tier 1 passes. P4 and P5 are the slow ones.
5. F1 and F2, then F3 to F5.

The tiers for `b5_nemo_safe_synthesizer` (`B5S0`, `B5T4`, `B5T4w`) are in [`tiers.yaml`](../public_cloud/deploy/gcp/tiers.yaml).
