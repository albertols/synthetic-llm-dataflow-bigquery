---
name: nemo-engine
description: Recipe for `b5_nemo_safe_synthesizer` — where each part of the fine-tuned row model lives (pure engine, NeMo runtime, fit stage, adapters on the vLLM server), what must stay in step between the generator and the standalone `packages/sdfb-nemo`, and how to change or debug it without importing NeMo into a worker.
---

# Skill — `b5_nemo_safe_synthesizer` (ADR 0054)

NVIDIA NeMo Safe Synthesizer fine-tunes the launch's base model once per
table, in a stage of the DAG; the job's own vLLM server writes the rows
through that adapter. Decision record:
[ADR 0054](../../docs/adr/0054-b5-nemo-safe-synthesizer.md).

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55

  L["⚙️ launcher<br/>nemo/launch.py"]:::cpu -- "key, per table" --> F["🔀 FitAdapterDoFn<br/>dofns/adapters.py"]:::beam
  F -- "job.json" --> T["🧠 sdfb_nemo.train<br/>packages/sdfb-nemo"]:::gpu
  T -- "adapter + manifest" --> S[("🪣 AdapterStore<br/>nemo/store.py")]:::store
  S --> V["🧠 vLLM server<br/>--lora-modules"]:::gpu
  S -- "manifest" --> E["⚙️ engine<br/>sdfb-core, pure Python"]:::cpu
  E <-- "complete_text" --> V
```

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
| Telemetry | `sdfb_core/telemetry.py`, `engines/b5_nemo_safe_synthesizer/telemetry.py`, `sdfb_beam/dofns/telemetry.py`, `handlers/serving_meter.py` | the two optional tables beside `validation_runs` (ADR 0056): a fit's row from the files beside its adapter, a row per generation bundle, the model server's sampler. A record of the run, never a part of it: nothing there may raise into a fit or a bundle, and the manifest, `RUNTIME` and the fit key do not move for it |
| GUI | `gui/apps/web/src/features/finetuning/`, `gui/packages/contracts/src/finetuning.ts` | the FINE-TUNING section: named queries on those two tables and `validation_runs`; gains are summed, peaks are maxima, quantiles are read off summed buckets |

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
- **Whatever shapes the adapter belongs in `FitSpec`** (`artifact.py`):
  a new training setting that is not in the spec is a stale cache hit
  waiting to happen. Bump `RUNTIME` on both sides when the fit changes how
  it trains or what it writes.
- **The prompt is NeMo's, recorded in the manifest.** Do not rebuild it in
  the engine.
- **A refused record is drawn again, never repaired**; a short batch is
  logged (`nemo_sampled short=`), never padded. Reading is not repairing:
  a completion is a sequence of JSON objects, one a line or several on a
  line (`parse.py`), and an integer written `3.0` is 3.
- **A failed fit does not raise.** It leaves a failed manifest (not retried
  under that key) or nothing (retried by the next launch); the table's own
  batches then fail to the DLQ.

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
| `nemo_worker_image_unset` then `NemoRuntimeMissingError` on a worker | the main image bakes no `SDFB_NEMO_SDK_CONTAINER_IMAGE`: build `docker/nemo/Dockerfile` (RUN_PLAYBOOK §0c) |
| `nemo_fit_unfittable` | the reason says which: a record longer than the served context, a base model of no family, memory at one record an example |
| `nemo_fit_failed` twice, then `nemo_adapter_missing` | `where=` names the frames a stopped fit stood in (`silent=True`: it printed nothing for ten minutes; `timed_out=True`: past its bound); a `nemo_fit_error` before it names an error's type and frames. NeMo's own output never leaves the worker. Nothing was stored, the next launch fits again |
| a column lands never NULL, or always one value | `nemo_columns_left`: a column left as `constant` is `b2_library`'s; one value with NULLs, or with empty strings, in some rows is the model's (the profile calls the second a category) |
| `whitespace_run` among the reasons of `nemo_sampled`, `cut` close to `truncated`, one column in `broke_at` | the server lets guided records hold whitespace: it was not started with `--structured-outputs-config {"backend":"guidance","disable_any_whitespace":true}` (`nemo_guide_server` at launch; `vllm_server_args_dropped` on a worker; `vllm_worker_stack structured_outputs=`). vLLM ignores the same two words on a request. `scripts/local/guide_probe.py` shows what each backend accepts (ADR 0054 D15) |
| a table lands nothing and the job fails with `TableLandedNoRows` | `table_landed_no_rows reason=`: `no_rows:` is this table's engine (then `nemo_adapter_poor sampling=stopped` and `no_record` in `nemo_sampled` say the adapter writes nothing), `parent_empty:` is its parent's. The landing table was emptied (`landing_truncated`) so no earlier launch's rows read as this one's (ADR 0039, *Revision*) |
| one table runs for hours on one worker | `fk_fanout_planned`: `max_key_rows` and `split_keys`. A hot parent key is cut into requests of one batch since ADR 0036 D7; a launch from before it ran one request a key |
| a table is slow and comes out short | in order: `nemo_fit_cut` (the cap ended the fit; `fit_records_in_cap` is the `nemo.fit_records` that fits), `nemo_adapter_poor` (under a quarter accepted), `json_errors` and `broke_at` on `nemo_sampled` (what breaks and in which column). Then a launch with `free_text.prompt_debug: redacted` for `nemo_refused_sample` |
| rows in the DLQ as `schema.landing_type` | should not happen for a column the model writes: the engine refuses them as `landing_type:<column>`. Check `GenerationContext.landing_types` is filled (the launch needs to read the landing table) |
| the server exits at start | read `vllm_server_exited reason=…` (ERROR): the server's own words. A context longer than the base model's is capped before the start (`vllm_max_model_len_capped`, ADR 0055), so that is no longer a cause |
| the GUI's FINE-TUNING section shows nothing of a launch | `telemetry_table_skipped` at launch (the table is absent or narrower: the line ends with the `bq` command), then `telemetry_load_error` or `telemetry_error` on a worker. None of them fails a job (ADR 0056 D3) |
| `nemo_context_short` | an adapter was fitted inside a longer context than the server starts with: serve a context the card holds, which fits the table again |
| the server exits at start with adapters | the image's vLLM could not load an adapter: the fallback of ADR 0054 (merge the adapter into the base) is not built |
| `nemo_sampled short>0`, many `domain:<column>`, `invalid_json` or `unknown_column` | an adapter stopped early by `nemo.fit_seconds_cap` (`fit_stopped_by=seconds`), usually on a wide table: raise the cap, or hold completions to the record's schema with `nemo.record_guide: schema` (D13; the same adapter, no new fit) |
