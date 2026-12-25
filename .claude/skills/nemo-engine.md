---
name: nemo-engine
description: Recipe for `b5_nemo_safe_synthesizer` — where each part of the fine-tuned row model lives (pure engine, NeMo runtime, fit stage, adapters on the vLLM server), what must stay in step between the generator and the standalone `packages/sdfb-nemo`, and how to change or debug it without importing NeMo into a worker.
---

# Skill — `b5_nemo_safe_synthesizer` (ADR 0054)

**NVIDIA NeMo Safe Synthesizer fine-tunes the launch's base model once per table,
in a stage of the DAG.** The job's own vLLM server then writes the rows through
that adapter. Decision record:
[ADR 0054](../../docs/adr/0054-b5-nemo-safe-synthesizer.md).

![The fit stage starts one NeMo process per table on the worker, stores the adapter and its manifest, and generation waits until every fit has ended](../../docs/assets/diagrams/b5-fit-stage.svg)

## Where things live

| Part | Path | Knows about |
|---|---|---|
| Engine | `packages/sdfb-core/src/sdfb_core/engines/b5_nemo_safe_synthesizer/` | `frame.py` which columns the model writes and their JSON kinds; `artifact.py` the fit spec, its key, the manifest; `parse.py` refusal by reason; `engine.py` the sampling loop over `B2LibraryEngine` |
| Launch side | `packages/sdfb-beam/src/sdfb_beam/nemo/launch.py` | preflight, the adapter root, one key per table, the adapters handed to the model client, the worker image |
| Fit stage | `packages/sdfb-beam/src/sdfb_beam/dofns/adapters.py` | store hit → skip; the machine-wide fit lock; publish; never raises on a failed fit |
| Trainer | `packages/sdfb-beam/src/sdfb_beam/nemo/trainer.py` | runs `python -m sdfb_nemo.train` with `$SDFB_NEMO_PYTHON`, forwards its `nemo_fit_*` lines |
| Store | `packages/sdfb-beam/src/sdfb_beam/nemo/store.py` | manifest written last, read first; `ServedAdapters` for the server |
| Runtime | `packages/sdfb-nemo/` (standalone, own lock) | NeMo itself: `backend.py` the three overrides, `fit.py` the fit and the manifest, `train.py` the exit statuses |
| Serving | `handlers/vllm_client.py`, `vllm_local_client.py`, `fake_client.py` | `complete_text`, `--lora-modules` at server start |
| Image | `docker/nemo/Dockerfile` | the main image plus `/opt/sdfb-nemo/.venv` |
| Telemetry | `sdfb_core/telemetry.py`, `engines/b5_nemo_safe_synthesizer/telemetry.py`, `sdfb_beam/dofns/telemetry.py`, `handlers/serving_meter.py` | the two optional tables beside `validation_runs` (ADR 0056): a row per fit, a row per generation bundle, the sampler of the model server |
| GUI | `gui/apps/web/src/features/finetuning/`, `gui/packages/contracts/src/finetuning.ts` | the FINE-TUNING section: gains are summed, peaks are maxima, quantiles are read off summed buckets |

## Rules that keep it working

- **Never import `nemo_safe_synthesizer` outside `packages/sdfb-nemo`.** It
  pins another pandas, torch and transformers and replaces the root
  logger's handlers. The two sides meet in a job file, the manifest and an
  exit status.
- **Never fit in an engine's `setup()`.** An engine is built once per SDK
  process. The fit is a stage, gated ahead of every table's generation.
- **The adapter's key is computed once, by the launcher** (`plan_table`), and
  carried in `GenerationContext.adapter_key`. The engine reads it; it does
  not recompute it from a context a side input has amended.
- **Whatever shapes the adapter belongs in `FitSpec`** (`artifact.py`).
  Without it, a new training setting finds a stale adapter. Bump `RUNTIME` on
  both sides when the fit changes how it trains or what it writes.
- **The prompt is NeMo's, recorded in the manifest.** Do not rebuild it in
  the engine.
- **A refused record is drawn again, never repaired.** A short batch is logged
  (`nemo_sampled short=`), never padded. Reading is not repairing: `parse.py`
  accepts several JSON objects on one line, and reads an integer `3.0` as 3.
- **A failed fit does not raise.** It leaves a failed manifest, which is not
  retried under that key, or nothing, which the next launch retries. The table's
  own batches then fail to the DLQ.

- **Telemetry never raises into a fit or a bundle.** It does not change the
  manifest, `RUNTIME` or the fit key either (ADR 0056).

## What the two sides must agree on

`packages/sdfb-tests/tests/unit/nemo/test_runtime_contract.py` holds these
equal without importing the runtime:

| Shared | Generator | Runtime |
|---|---|---|
| manifest schema | `AdapterManifest` | `src/sdfb_nemo/manifest.schema.json` (regenerate from the model when it changes) |
| `RUNTIME` string | `artifact.RUNTIME` | `sdfb_nemo.RUNTIME` |
| model families | `artifact.BASE_FAMILIES` | `sdfb_nemo.FAMILIES` (checked against NeMo there) |
| manifest file name | `MANIFEST_NAME` | `fit.MANIFEST_NAME` |
| exit statuses | `trainer.FITTED`, `UNFITTABLE` | `train.FITTED`, `UNFITTABLE` |
| minimum rows | `frame.MIN_ROWS` | NeMo's `dataset.size` check, read in `tests/test_fit.py` |

## Commands

```bash
uv run pytest packages/sdfb-tests/tests/unit/nemo packages/sdfb-tests/tests/unit/engines/test_b5_nemo.py -q
uv run --project packages/sdfb-nemo --frozen pytest packages/sdfb-nemo/tests -q    # a real CPU fit; not in run_gates.py
uvx uv@0.11.15 lock --project packages/sdfb-nemo                                    # after editing its pyproject
uv run python scripts/local/run_local.py --table transactions --source_dataset payments \
    --engine b5_nemo_safe_synthesizer --model models/tinyllama-1.1b-chat/v1 \
    --config config/generator.local.nemo.example.yaml --num_rows 300 \
    --pk_cols transaction_id                                                        # a real launch on a Mac
```

## Bumping NeMo Safe Synthesizer

1. Change the exact pin in `packages/sdfb-nemo/pyproject.toml` and
   `sdfb_nemo.NEMO_VERSION`; lock with `uvx uv@0.11.15 lock --project packages/sdfb-nemo`.
2. Run the runtime's tests: `check_overrides`, the family list and the
   minimum-rows test each fail when upstream moved what this code relies on.
3. Bump `RUNTIME` on both sides if the prompt, the adapter's shape or the
   training recipe changed: every adapter is then fitted again.
4. Rebuild the NeMo image; its build imports the stack and checks the same.

## Reading a failed launch

| Symptom | Look at |
|---|---|
| `nemo_worker_image_unset` then `NemoRuntimeMissingError` on a worker | the main image bakes no `SDFB_NEMO_SDK_CONTAINER_IMAGE`: build `docker/nemo/Dockerfile` ([the second image](../../docs/DEPLOY_WORKFLOWS.md#workflow-1-the-second-image-for-fine-tuning)) |
| `nemo_fit_unfittable` | the reason says which: a record longer than the served context, a base model of no family, memory at one record an example |
| `nemo_fit_failed` twice, then `nemo_adapter_missing` | `where=` names the frames a stopped fit stood in. `silent=True`: it printed nothing for ten minutes. `timed_out=True`: past its bound. A `nemo_fit_error` before it names an error's type and frames. NeMo's own output never leaves the worker. Nothing was stored, so the next launch fits again |
| a column lands never NULL, or always one value | `nemo_columns_left`: a column left as `constant` is `b2_library`'s. One value with NULLs or empty strings in some rows is the model's |
| `whitespace_run` among the reasons of `nemo_sampled`, `cut` close to `truncated`, one column in `broke_at` | the server lets guided records hold whitespace. It started without `--structured-outputs-config {"backend":"guidance","disable_any_whitespace":true}`. Look at `nemo_guide_server` at launch, and at `vllm_server_args_dropped` and `vllm_worker_stack structured_outputs=` on a worker. vLLM ignores the same two words on a request. `scripts/local/guide_probe.py` shows what each backend accepts (ADR 0054 D15) |
| a table lands nothing and the job fails with `TableLandedNoRows` | `table_landed_no_rows reason=`. `parent_empty:` is the parent's failure. `no_rows:` is this table's engine: then `nemo_adapter_poor sampling=stopped` and `no_record` in `nemo_sampled` say that the adapter writes nothing. The job emptied the landing table (`landing_truncated`), so that no earlier rows read as this launch's (ADR 0039, *Revision*) |
| one table runs for hours on one worker | `fk_fanout_planned`: `max_key_rows` and `split_keys`. A hot parent key is cut into requests of one batch since ADR 0036 D7; a launch from before it ran one request a key |
| a table is slow and comes out short | in order: `nemo_fit_cut` (the cap ended the fit; `fit_records_in_cap` is the `nemo.fit_records` that fits), `nemo_adapter_poor` (under a quarter accepted), then `json_errors` and `broke_at` on `nemo_sampled` (what breaks, in which column). Then a launch with `free_text.prompt_debug: redacted` for `nemo_refused_sample` |
| rows in the DLQ as `schema.landing_type` | should not happen for a column the model writes: the engine refuses them as `landing_type:<column>`. Check `GenerationContext.landing_types` is filled (the launch needs to read the landing table) |
| the server exits at start | read `vllm_server_exited reason=…` (ERROR): the server's own words. A context longer than the base model's is not a cause: the client caps it before the start (`vllm_max_model_len_capped`, ADR 0055) |
| `nemo_context_short` | an adapter was fitted inside a longer context than the server starts with: serve a context the card holds, which fits the table again |
| the server exits at start with adapters | the image's vLLM could not load an adapter: the fallback of ADR 0054 (merge the adapter into the base) is not built |
| `nemo_sampled short>0`, many `domain:<column>`, `invalid_json` or `unknown_column` | an adapter stopped early by `nemo.fit_seconds_cap` (`fit_stopped_by=seconds`), usually on a wide table. Raise the cap, or hold completions to the record's schema with `nemo.record_guide: schema` (D13; the same adapter, no new fit) |
| the GUI's FINE-TUNING section shows nothing of a launch | `telemetry_table_skipped` at launch: the table is missing or lacks a column, and the line ends with the `bq` command. Then `telemetry_load_error` or `telemetry_error` on a worker. None of them fails a job (ADR 0056 D3) |

To launch the engine, read [`NEMO_LAUNCH.md`](../../docs/NEMO_LAUNCH.md). Every log line of a fit is in [`LOG_MILESTONES.md`](../../docs/LOG_MILESTONES.md#fine-tuning-b5_nemo_safe_synthesizer).
