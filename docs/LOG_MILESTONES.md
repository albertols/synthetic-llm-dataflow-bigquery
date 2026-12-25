# Log milestones

Every step of a launch writes one line that starts with `SDFB_MILESTONE name=…`. This
page says what each line means and what to do about it. How to launch and check a run is
in [`RUN_PLAYBOOK.md`](RUN_PLAYBOOK.md).

To see which milestones a run wrote:

```bash
grep -o 'name=[a-z_]*' worker_logs.jsonl | sort | uniq -c | sort -rn
```

**W** marks a warning and **E** an error. *Launcher* lines are in the job's launcher log,
*worker* lines in its worker logs. Fields that explain themselves are left out.

## Start here when something is wrong

| What you see | Read first |
| :-- | :-- |
| The vLLM server does not start | `vllm_server_exited`: it carries the server's own reason |
| The rows ignore a new column rule | `prompt_constraints_found`, then `freetext_pool_store_hit`: a stored pool hides the rule |
| A column looks wrong | `generation_plan`: the strategy of each column |
| A table has fewer rows than asked | `row_projection_shortfall`, then `dlq_by_rule` in `validation_runs` |
| One related table is slow | `fk_fanout_planned`: the hottest key and its rows |
| Two runs differ and should not | `build_info` and `generator_defaults_mismatch`: compare the builds before the data |
| The GPU is idle | `llm_route_unused` (no column needs the model) or `freetext_pools_warm` (every pool was stored) |

## Build, config and schema

| Milestone | Meaning |
| :-- | :-- |
| `build_info` | The git commit and the generator version, `<base>-<branch>-<sha7>[-dirty]`. Launcher and workers. |
| `serving_resolved` | The model that the [registry](../packages/sdfb-core/src/sdfb_core/compatibility/registry.yaml) found, and the GPU, dtype and context of this launch. |
| `serving_adjusted` W | One line per value that the launch asked for and does not use, with the reason ([ADR 0055](adr/0055-serving-compatibility-registry.md)). |
| `vllm_dtype_resolved` | The dtype and its `source`: `derived` from the GPU, `flag` or `file`. |
| `generator_defaults_mismatch` W | The DAG folder and the image hold different `generator.yaml` files. Import the DAG and build the image from one commit. A changed comment also triggers it. |
| `generator_version_mismatch` W | Workers and launcher run different versions. Rebuild the template on the current image. |
| `generation_record_degraded` W | The launch writes no generation record. `missing_columns` prints the `bq update` to run. `schema_unreadable` means a wrong table name or a missing read role. |
| `generation_record_job_id` | Where the worker read its job id. `source=none`: no metadata answered, so `job_id` is NULL and readers match `job_name`. `not_dataflow`: a local run. |
| `status_reason_unsupported` W | `validation_runs` has no `status_reason` column, or its schema is unreadable. Rows land without a reason. |
| `ddl_live_extracted` | The launch uses the live schema from `INFORMATION_SCHEMA`. |
| `ddl_live_extract_failed` W, `ddl_loaded_from_uri` | The live read failed. The launch uses the `--ddl_uri` file, whose column rules can be old. |
| `ddl_pin_drift` W, `ddl_pin_fresh`, `ddl_pin_check_error` | The `--ddl_uri` file against the live schema. Drift: extract the file again. |
| `target_metadata_overlaid` | Column rules were read from the landing table's descriptions; `constraint_columns` counts them. |
| `target_metadata_unavailable` W | The landing table is unreadable. This run has **no** column rules. |
| `prompt_constraints_found` | The column rules in use. Compare `clause_sha12` between launches to see that an edit arrived. |
| `prompt_constraint_unknown_keys` W | A column rule holds a key that the parser does not know. |

## Source statistics and sampling

| Milestone | Meaning |
| :-- | :-- |
| `generation_plan` | Per column: strategy, NULL and empty shares, shapes, rule. |
| `source_stats_written`, `source_stats_skipped` | Statistics were stored, or already existed for this sample, profiler version and tier. |
| `source_stats_exact` | The full-table aggregate was added to the sample's statistics. |
| `source_stats_exact_failed` W | The full-table query failed. The run uses the sample's statistics. |
| `temporal_range_clamped` | The lower end of a date column was moved to ten years ago. |
| `row_structure_plan` | How the columns of a row are drawn. `fitted=False`: the table has fewer than two columns to couple ([ADR 0048](adr/0048-row-coherent-sampling.md)). |
| `categorical_value_floor` | Categories shared by fewer than `min_count` source rows were dropped. `source=sample`: only the sample was available. |
| `numeric_value_floor` | Repeated non-integer amounts were moved one step away from themselves. |
| `value_floor_skipped` W | The floor would have emptied the column, so it kept every value. |
| `short_code_column` | A column of very short text is sampled, not written by the model ([ADR 0050](adr/0050-llm-requests-sized-and-observable.md)). |
| `closed_vocabulary` | The sample shows no new values, so the column stays categorical. For a repeated identifier, declare its key or set `route: "llm"`. |
| `identifier_source_filter`, `numeric_source_filter`, `numeric_kanon_filter` | The full source domain of a column feeds the check against copied values. `_absent` or `_error`: only the sample feeds it. |
| `numeric_source_rejected` | How many number draws hit a source value. `unresolved` above 0: no free value nearby. |
| `source_values_arrow_fallback`, `source_values_storage_api_disabled` | The Storage Read API was refused, so the read is slow. Grant `roles/bigquery.readSessionUser`. If a `_source_filter_error` follows, the check against copied values is off. |
| `identity_constraint_owned` | An identity column follows its declared rule, not a UUID. |

To turn off one of the three sampling floors, use a `config_uri` file:
`generation.row_structure: independent`, `generation.min_value_count: 0` or
`free_text.closed_vocabulary_unseen_mass: null`.

## Free-text pools and RAG

| Milestone | Meaning |
| :-- | :-- |
| `freetext_pool_store_hit`, `freetext_pool_store_miss` | A stored pool was read, or the store has none for this column. |
| `freetext_pool_store_absent` W | No `--freetext_pools_table`: each worker process builds every pool again. |
| `freetext_pool_store_error` | The store is unreachable. The run builds its pools. |
| `freetext_pools_warm` | Every pool came from the store or the process. The GPU has nothing to do. |
| `pool_build_skipped` | The launcher found stored pools for this sample and model. |
| `pool_branch_setup_done`, `pool_branch_emitted` | The pool stage ran. |
| `freetext_pool_built` | One pool is ready. `yield` is values kept over values asked for. A low `yield` with many `copies` means a closed list, not text. Many `rounds` with few `lists`: raise `free_text.pool_max_sequences`. |
| `freetext_pool_skipped_expandable` | The column draws from its text shapes and needs no pool. |
| `freetext_pool_ladder_retried` W | One request failed and was sent again. A second failure stops the run. |
| `freetext_pool_format_collapse` W | Two rounds gave no value in the column's format. The shape sampler takes over. |
| `prompt_constraint_example_off_format` W | An example in a column rule breaks the column's own format. Correct the example. |
| `freetext_pool_length_clamped` | Values longer than the column were cut. |
| `freetext_pool_binary_fallback` | A column with control characters uses a template, not the model. |
| `freetext_pool_source_filter` | Every source value of the column is rejected from the pool. `_absent` or `_error`: only the sample's values are. |
| `pool_taint_rebuild` W | A stored pool held source values. It was deleted and built again. |
| `pool_taint_check_error`, `pool_taint_delete_error` | That check failed, so the pool stays. Read `copy_ratio` after the run. |
| `rag_population_skipped`, `rag_population_topup` | The store holds all the row documents, or only `rows_missing` are added. |
| `rag_row_docs_clamped` | `rag_row_docs_limit` was larger than the sample. |
| `llm_route_unused` W | No column needs the model. Plan a run on CPU workers. |

## vLLM server and GPU

| Milestone | Meaning |
| :-- | :-- |
| `model_client_setup_start`, `model_client_setup_done`, `vllm_spawn` | The client pulls the weights and starts the server. |
| `vllm_ready` | The server answers. Once per worker on a cold run, never on a warm one. |
| `vllm_server_exited` E | The server stopped before it was ready. The line quotes the server's own reason. |
| `vllm_server_args_dropped` W | The server refused `serving.vllm_server_args` and started without them. The generation record still shows the configured value. |
| `vllm_worker_stack`, `vllm_version_unverified` W | The versions in the image. The warning names a vLLM release that the registry was not checked on. |
| `vllm_max_model_len_capped` W | The model's own context is shorter than the one asked for. |
| `vllm_unfittable_wait` W | The GPU is still full. The client measures again for up to four minutes. |
| `vllm_spawn_lost_race` | Two processes started a server, and one adopted the other's. Harmless. |
| `sdk_container_topology` | `single` (one Python process per worker) or `multi` (one per vCPU). |
| `vllm_spawn_lock_acquired`, `vllm_spawn_lock_wait`, `vllm_server_kept_alive` | With `multi`, one process per worker starts the server and the others use it. Expect one `acquired` per worker. |
| `engine_shared` | `holders` generation threads share one engine build. |
| `embedder_cuda_no_room`, `embedder_cuda_oom_fallback` | The embedder runs on the CPU because the GPU is full. |
| `dofn_setup_retry` | Expect none. One means that worker setup failed and ran again. |

## Row counts

| Milestone | Meaning |
| :-- | :-- |
| `row_projection`, `row_projection_table`, `row_projection_total` | The rows this launch will generate, in total and per table ([how to read it](RUN_PLAYBOOK.md#2a-sizing-a-launch--read-the-row-projection-before-you-pay-for-it)). `basis=underivable` is excluded from the total. |
| `row_projection_warning` W | A measurement makes part of the projection doubtful. `code` names which. |
| `row_projection_shortfall` W | The table landed under 90 % of its planned valid rows. `planned` is the number to compare with, not `requested`. |
| `table_landed_no_rows` E | A table landed nothing. Its row reads `FAILED_NO_ROWS` and the job fails. `reason` starts with `no_rows:` or `parent_empty:`. |
| `landing_truncated` W, `landing_truncate_failed` E | With `overwrite`, a table that landed no row was emptied, or could not be. The second needs `roles/bigquery.dataEditor`. |

## Related tables

| Milestone | Meaning |
| :-- | :-- |
| `relationships_loaded`, `relationships_absent` | The model files that this launch read, or none: every table is generated alone. |
| `relationships_example_skipped` | Sample files in the folder were left out. |
| `relationship_model` | The [card](../config/relationships/README.md): tables, keys, enforced edges and waves. W when a related launch enforces no edge. |
| `relational_e2e`, `relational_fk_edge` | The contract that reached the workers. `mode` is `fanout`, `implied`, `conditional` or `side_input`. |
| `fk_edge_role` | The role of each edge ([DESIGN §4.2](DESIGN.md#42-several-parents-every-edge-gets-a-role)). `independent` and `external` show as `mode=side_input` on the workers. Any other mismatch is a defect. |
| `fk_edge_widened` | An edge got more columns, because a child refers to them in both tables. |
| `fk_driving_edge_defaulted` W | Several parents and no marker: the first declared edge drives. Mark another with `drives: true`. |
| `fk_edge_overlap_external` W | An edge to a table outside the launch shares columns with another edge. The last one written wins. Bring the parent into the launch. |
| `fk_fanout_measured` | Children per parent key in the source. `source=cache`: read from `fk_fanout_stats`. |
| `fk_fanout_source_orphans` W | The source child has keys that its parent lacks. A low `matched_share` means that the edge may be wrong. |
| `fk_fanout_cache_unavailable` W | `fk_fanout_stats` is unreadable. The launch measures again; nothing else changes. |
| `fk_fanout_planned` | The rows that the child's keys were drawn for. `max_key_share` shows the hottest key, `split_keys` how many were cut. `drawn_share` appears when the draw is under 90 % of the projection. |
| `relational_single_job` | The row count per table, in `rows_detail`. |
| `fanout_bound` | How the engine completes the child's key. `exact_cells=True`: draws without replacement. |
| `fanout_rows_capped` W | A key had more children than its key columns allow. Raise `--fk_candidate_cap` or correct the `pk:`. |
| `fk_candidate_request_unbounded` W | The candidate cap is too high to bound a request. Lower `--fk_candidate_cap`. |
| `fk_key_pool_bound` | Keys drawn from a pool. `weighting=uniform`: the child's sample and the parent's keys do not overlap, so check the edge. |
| `fk_key_pool_capped` W | The parent has more keys than the pool holds. The child uses the keys that were read. |
| `fk_nullable_schema_mismatch` W | A column that could stay empty is in the primary key, or is required in one schema. A key without a match goes to the DLQ. |
| `batch_unmatched` | Parent keys dropped before generation, because a conditional parent has no match. |
| `batch_start`, `batch_done` | One batch of parent keys. Dataflow can run a batch twice, so never add these lines up. `e2e_gcp_probe.py` counts each batch once. |
| `relational_closure_no_enforced_edges` W | A job of several tables has no enforced edge. Expected for a batch of unrelated tables. |

Counters in the Dataflow job: `fanout / keys_dropped_null` and
`fanout / candidates_dropped_null` count parent rows with a NULL key column; expect 0.
`fanout / keys_unmatched` counts dropped keys, and `fk.unmatched` in `dlq_by_rule` their
expected rows.

## Primary keys and the adjusted model

| Milestone | Meaning |
| :-- | :-- |
| `source_pk_measured` | The declared key, measured on the source. A share `s` of repeats becomes `s / (1 + s)` at the gate. |
| `preflight_pk_source_repeats` W | The key repeats in the source, but under the gate. It is kept, and the repeats go to the DLQ. |
| `preflight_pk_not_unique_in_sample` W | The key repeats in the sample. |
| `preflight_pk_sample_stop_deferred` W | The sample says that the key is wrong. The measurement of the full source decides. |
| `preflight_pk_capacity_below_fanout` W | The estimate says that the key is too small, and the measurement says that it is fine. The key is kept. |
| `pk_capacity_tight` W | 1 % to 20 % of rows are expected to repeat the key. Above the gate the launch stops and names the largest safe `--num_rows`. |
| `model_adjustments`, `model_adjusted` W | The launch dropped a declared key that is not unique in the source ([ADR 0038](adr/0038-measured-conflicts-adjust-the-model.md)). |
| `model_adjustment_model` W | The model that the run used, as YAML. Copy it into `config/relationships/` to keep it. |
| `model_adjustment_model_unwritten` W | The YAML could not be written to the bucket. The log has it. |
| `model_adjustment_repeat_share` | The key repeats of source and landing table. `within_tolerance=False`: the copy is not faithful. |
| `model_adjustment_descendant_rows` W | A child is sized from the distinct keys of an adjusted parent. `derived_rows` is the number to expect. |

## Whole-model launches

| Milestone | Meaning |
| :-- | :-- |
| `model_launch_plan` | The batches and their tables. `run_model.py --dry_run` prints the same. |
| `model_batch` | This job's batch, its run id and its table count. |
| `model_batch_oversized` W | One component is larger than `max_tables_per_job` and runs whole. Every launcher logs it. |
| `model_batch_count_mismatch` E | The model file or the batch size changed after the plan. Trigger the launch again. |
| `model_batches_in_sequence` W, `model_batch_failed` E | A command-line launch runs its batches one after another; one of them failed. |
| `table_override` | The model sets `source_table` or `num_rows` for this table. |
| `launch_option_unused` W | A setting that this `tables` mode does not read. Remove it. |
| `launch_prep_parallel` | Tables are prepared on several threads, so their lines mix. |
| `table_skipped` E | A table failed preflight, and its component was skipped. Its row reads `FAILED_PREFLIGHT`. |
| `model_batch_partial` W | The batch runs without the skipped tables. |
| `blocker_gate_recorded` E | A table broke the blocker gate. Its row says so, and the job runs on. |

## The local row model (`b4_great`)

| Milestone | Meaning |
| :-- | :-- |
| `great_columns_fallback` W | Columns that the model could have written and `b2_library` samples instead, with the reason for each. |
| `great_fitted` | Once per process and table: steps, seconds, loss, device, and what ended the fit (`stopped_by`). `columns=0`: no model was fitted. |
| `great_sampled` | Per request: sentences drawn, valid and rejected by reason. `short` above zero (W) is rows that the launch will not land. |
| `great_rows_refused` W | The record model refused a parsed row. This should not happen. The row is not written. |

## Fine-tuning (`b5_nemo_safe_synthesizer`)

How to launch this engine is in [`NEMO_LAUNCH.md`](NEMO_LAUNCH.md).

| Milestone | Meaning |
| :-- | :-- |
| `nemo_fit_planned` | Per table: the adapter's key, the columns the model writes, where the adapter goes. |
| `nemo_worker_image_unset` W | The image names no NeMo image. A fit fails on these workers. |
| `nemo_guide_server` | The server starts for compact guided records. |
| `nemo_fit_start`, `nemo_fit_plan` | The fit process is up; its rows, tokens per record and device. |
| `nemo_fit_begin`, `nemo_fit_progress`, `nemo_fit_done` | Steps, loss, peak memory, and what ended the fit: `records` or `seconds`. |
| `nemo_fit_published`, `nemo_fit_cached` | The adapter was stored, or found from an earlier launch. |
| `nemo_fit_cut` W | The time cap ended the fit. `fit_records_in_cap` is a `nemo.fit_records` that fits inside it. |
| `nemo_fit_shrunk` | The GPU ran out of memory. The fit started again with half the records per example. |
| `nemo_fit_context_capped` W | The fit uses the model's own, shorter context. |
| `nemo_fit_failed` E | The fit stalled (`silent=True`) or ran too long (`timed_out=True`). It is tried once more. |
| `vllm_adapters` | The server starts with every adapter of the job. |
| `nemo_context_short` E | The server's context is shorter than the adapter's. The table's rows will be refused. |
| `nemo_ready`, `nemo_adapter_missing` | The engine found its adapter, or did not. Without it the table's batches go to the DLQ. |
| `nemo_sampled` | Per batch: records drawn, valid and refused by reason. `broke_at` names the column. |
| `nemo_adapter_poor` E | Under one record in four is valid. `sampling=stopped`: none was. |
| `nemo_refused_sample` W | Examples of refused records, only with `prompt_debug`. `full` can show source text. |

## Evaluation launches

These are console lines of the evaluation launch, not milestones.

| Line | Meaning |
| :-- | :-- |
| `planning <id> (all tables): scans <s>s` | The time of all planning queries, which run side by side. Expect the slowest table's time, not the sum. |
| `planning <id> <table>: its scan failed too` | A second table failed beside the one in the error. |
| `evaluation <id>: panel staging: …` | The reference rows were written under the temp location. `(<w>s in the writes)` is the storage part. |
| `staged panel object … verified` | A worker read one of those objects. `StagedObjectError` names an object that is missing or changed. |
| `the BigQuery Storage Read API refused a read session on project …` | Tables of that project are read by paging, which is slow. Grant `roles/bigquery.readSessionUser`, or launch with `mode=sampled`. |
| `paged read of <table>: …` | The rows and pages of such a read. `TableChangedError`: something wrote to the table. Evaluate again later. |
