# Launch the fine-tuning engine

`b5_nemo_safe_synthesizer` fine-tunes the base model once per table, and then writes every
row with it. Use this page to launch it on Dataflow and to read what it did. The decision is
[ADR 0054](adr/0054-b5-nemo-safe-synthesizer.md), and each log line is in
[`LOG_MILESTONES.md`](LOG_MILESTONES.md#fine-tuning-b5_nemo_safe_synthesizer).

![The fit stage trains one adapter per table, and generation waits for all of them; a stored adapter skips the training](assets/diagrams/b5-fit-stage.svg)

## Before the first launch

1. Build the second worker image ([`DEPLOY_WORKFLOWS.md`](DEPLOY_WORKFLOWS.md#workflow-1-the-second-image-for-fine-tuning)).
2. Copy a base model to `gs://<bucket>/synthetic/models/<family>/<model>/<version>/`.
   `scripts/weights/nemo_bases.py` downloads the models below and checks each file.
3. Choose a private prefix for adapters. **An adapter is trained on source rows, so it is as
   private as the source.** Without a prefix, adapters go to the temp location, where a
   lifecycle rule can delete them.

| Base model | Path under `synthetic/models/` | Own context | Can serve on |
| :-- | :-- | --: | :-- |
| TinyLlama 1.1B chat | `tinyllama/1.1b-chat/v1` | 2,048 | T4, L4, A100 |
| SmolLM2 1.7B instruct | `smollm2/1.7b-instruct/v1` | 8,192 | T4, L4, A100 |
| Qwen 2.5 1.5B instruct | `qwen2.5/1.5b-instruct/v1` | 32,768 | T4, L4, A100 |
| Qwen 2.5 7B instruct | `qwen2.5/7b-instruct/v1` | 32,768 | L4, A100 |
| Mistral 7B instruct v0.3 | `mistral/7b-instruct-v0.3/v1` | 32,768 | L4, A100 |
| SmolLM3 3B | `smollm3/3b/v1` | 65,536 | T4, L4, A100 |
| Granite 3.3 2B instruct | `granite/3.3-2b-instruct/v1` | 131,072 | T4, L4, A100 |
| Llama 3.2 3B instruct | `llama32/3b-instruct/v1` | 131,072 | T4, L4, A100 |
| Qwen3 4B instruct 2507 | `qwen3/4b-instruct-2507/v1` | 262,144 | T4, L4, A100 |

"Can serve" means that the weights and a small context fit the GPU
([registry](../packages/sdfb-core/src/sdfb_core/compatibility/registry.yaml)). **Fine-tuning
is proved only for TinyLlama on an L4**, for tables of 28 to 37 columns.

NeMo finds the model family by its name in the URI: `smollm3`, `qwen`, `mistral`,
`tinyllama`, `llama32`, `smollm2`, `nemotron` or `granite`. The first name found wins, so
keep these words out of the bucket name.

## Launch

Set the DAG parameter `engine` to `b5_nemo_safe_synthesizer`, and pass a
[config file](RUN_PLAYBOOK.md#2b-launch-with-a-config-file):

```yaml
generation:
  batch_size: 256            # one batch is one sampling loop: 256 or more
serving:
  model_uri: gs://<bucket>/synthetic/models/smollm3/3b/v1/
  gpu: l4
nemo:
  adapters_uri: gs://<private bucket>/synthetic/adapters
```

**Start with one table and a few hundred rows.** This proves that vLLM in your image loads
the adapter before you pay for a whole model.

Keep `serving.vllm_max_model_len` the same between launches. It is part of the adapter's
key, so a new value trains every table again. With TinyLlama, keep `nemo.text_columns: model`:
its 2,048 tokens cannot hold a free-text pool request.

## How long it takes

The fit runs one table after another on each worker, and no row is written before all fits
end. A launch of N tables can spend up to N × `nemo.fit_seconds_cap` (3,600 seconds by
default) on them, once. A fit that the cap ends is a shorter training, not a failure.

Four launches were timed, all on L4 workers with TinyLlama and the same five tables. Read
them as four points, not as a rate:

| Launch | Fits | Generation | What took the time |
| :-- | :-- | :-- | :-- |
| 2026-12-14, one worker | 5 h 00 min, four of five cut by the cap | did not start | the fits, one after another |
| 2026-12-15, one to four workers | none, five adapters found | 8 h 02 min for 31,359 rows | two parent keys with very many children, one request each |
| 2026-12-16, one worker, then four | 2 h 02 min for two tables, both cut | 33 min for 10,690 rows; two tables landed none | the two fits: 69 % of 2 h 56 min |
| 2026-12-17, one to four workers, guided | none, five adapters found | 21 min for 20,595 rows, every table whole | launcher, the wait for an L4 and server start: 19 of 43 min |

To train less, set `nemo.fit_records` to the size of the reference sample: one pass, where
NeMo's default is 25,000 records.

## Settings that matter

| Setting | Default | What to know |
| :-- | :-- | :-- |
| `nemo.record_guide` | `schema` | The server holds each answer to one valid record. On the same five adapters, accepted records per table went from 0.00–0.93 without it to 0.78–0.997 with it. |
| `nemo.fit_seconds_cap` | `3600` | The longest fit per table. |
| `nemo.fit_records` | NeMo's own | How many records a fit reads. |
| `nemo.adapters_uri` | empty | Where adapters live between launches. Set it before a long launch. |
| `serving.vllm_max_model_len` | `8192` | Start at `4096` on a T4: training memory grows with it. |

`record_guide` is not part of the adapter's key, so a change trains nothing. A T4 trains in
float16 and keeps the adapter in float32. An L4 or an A100 trains in bfloat16.

## When it is slow or lands few rows

Read these lines in this order:

1. `nemo_fit_cut`: did the cap end the fit? It suggests a `nemo.fit_records`.
2. `nemo_adapter_poor`: is under a quarter of the records valid?
3. `nemo_sampled`: `json_errors` and `broke_at` say what breaks, and in which column.
4. `fk_fanout_planned`: does one parent key hold most of the children?
5. Then launch once with `free_text.prompt_debug: redacted` to see examples.

**To see the same facts without the logs,** create the
[two telemetry tables](DEPLOYMENT_PREREQUISITES.md#bigquery--datasets--tables) before the launch.
The GUI's FINE-TUNING section then shows each fit, its loss curve and what the model server
did ([ADR 0056](adr/0056-model-side-telemetry.md)).

**Answers full of spaces.** `whitespace_run` in `nemo_sampled` means that the server allows
white space in guided records. Check that `nemo_guide_server` was logged and that
`vllm_server_args_dropped` does not name `structured-outputs-config`. Then compare the
versions in `vllm_worker_stack`. Before vLLM 0.34, the `xgrammar` backend writes a space
after each comma, which no adapter was taught.
