# ADR 0056 — A job records its adapters, their fits and its model server in BigQuery, beside `validation_runs`

**Status:** Proposed (2026-12-17, serving rows added 2026-12-18). Built, tested, and run on the local stack with a real model. **Not run on Dataflow yet.**
**Amends:** [ADR 0054](0054-b5-nemo-safe-synthesizer.md) (a fit leaves its loss curve and its origin beside the manifest).
**Keeps:** [ADR 0042](0042-self-hosted-platform-gui.md) (the GUI reads BigQuery with named `SELECT`s only). [ADR 0044](0044-generation-record.md) (the identity columns are those of `validation_runs`). [ADR 0001](0001-no-managed-gcp-services.md).
**Evidence:** [what the first launches showed and what the sampler costs](../designs/2026-12-17-fine-tuning-telemetry.md). **Full text:** [this record before it was shortened](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/f6b782a/docs/adr/0056-model-side-telemetry.md).

## Context

An engine that fine-tunes has a model side that nothing shows. For `b5_nemo_safe_synthesizer` the facts exist, in places that a reader cannot join:

| What one wants to know | Where it was | The problem |
|---|---|---|
| an adapter's rank, modules and size | `adapter_config.json` and the weights file, in the adapter store | nobody lists that bucket, and the GUI may not read it |
| how its fit went | the manifest beside it | the same, and it holds only the first and the last loss |
| the loss curve | one `nemo_fit_progress` line every 30 s in the job log | it lives as long as the log, and the line names no adapter |
| which job trained it, and which reused it | nowhere: two log lines per job | lineage is a search across the logs of many jobs |

Three launches of five tables made the gap visible. Of the seven adapters in the store, the time cap had ended the fit of six. To find which ones, how early and under which settings took a script over three sources.

The GUI reads only BigQuery (ADR 0042 D2). So what a fine-tuning section shows must be in BigQuery first.

## Decision

![A fit's row is built from its status and its files after a shuffle, then loaded best effort; generation waits for the fits and never for a row](../assets/diagrams/telemetry-fit-rows.svg)

### D1 — The job that produced the telemetry writes it to BigQuery

| Option | Verdict |
|---|---|
| **Two tables in `synthetic_data_quality`** | **Chosen.** Terraform, the emulators and the GUI's generated types already read `config/bq_schema/` |
| A log router sink that exports the milestone lines | One sink per project, SQL that parses text, and nothing on the local stack, which has no Cloud Logging |
| Files in the bucket, read by the GUI | A second way to read, against ADR 0042 D2, with its own cache and its own emulator |
| Files in the bucket, loaded after the job | The same tables, plus a step that somebody must run |

### D2 — The tables stand beside `validation_runs`, and no flag names them

A launch already says where `validation_runs` is. `adapter_fits` and `serving_telemetry` are the tables of those names in the same dataset ([`sibling_table`](../../packages/sdfb-core/src/sdfb_core/telemetry.py)). A deployment gains the rows when it creates the tables, with no new template parameter or Composer variable.

The columns are flat, and JSON is text in a STRING column. The BigQuery emulator misreads a nested or repeated column from a file.

### D3 — The rows are a record of the run, never a part of it

Each guard has a test that breaks it on purpose:

| What can go wrong | What happens |
|---|---|
| The table is missing, unreadable or lacks a column | The launcher builds no branch. It logs one `telemetry_table_skipped` WARNING with the `bq` command |
| The load job fails | A `telemetry_load_error` WARNING |
| One row holds a value that the table refuses | The load ignores unknown names and skips a bad row. A loss that is not a number becomes NULL |
| A row cannot be built | A `telemetry_error` WARNING and no row |
| One file cannot be read | Only its columns are lost, and the row's `telemetry_error` names it |

**The load is one `load_table_from_json`, not Beam's `WriteToBigQuery`.** That transform raises when its load job fails. A table's limit on updates ([ADR 0045](0045-whole-model-launches.md) D9) has ended jobs here before. For the same limit, a relational job loads the rows of all its tables in one job.

### D4 — One row per table and job, a reuse included

`outcome` is `trained`, `reused`, `failed` or `no_model`. A job that finds an adapter in the store writes a row too. So an adapter's lineage is `WHERE adapter_key = @key`: the job that trained it and each job that served it.

Dataflow can run a bundle again, and the retry then finds what the first attempt published. The origin file (D5) says that the launch is the same, so the job still reads `trained`.

### D5 — The adapter store is the source, and the manifest does not change

| New file beside the adapter | Written by | Holds |
|---|---|---|
| `sdfb_fit_progress.json` | the fit process, before the manifest | at most 300 points (step, seconds, loss, learning rate, peak memory), the trainer's arguments, the parameter counts |
| `sdfb_fit_host.json` | the fit stage, before it publishes | the launch, the job, the generator version, the time |

**A new field in the manifest was refused.** A manifest that no longer validates reads as no manifest, and the table is fitted again, for an hour of GPU each. `RUNTIME`, `spec_version` and `FitSpec` stay too, so each adapter in a store keeps its key.

An adapter from before this record still gets a row: what its manifest holds, and NULL for a missing file. It appears on the next launch as `reused`.

### D6 — A row holds counts and shapes, never a name or a value of the table

An adapter is as private as the source rows it was trained on (ADR 0054 D10).

- The row reads the header of the weights file and no weight. A [safetensors](https://huggingface.co/docs/safetensors/index) file starts with eight bytes of length, then JSON with each tensor and its shape.
- It counts the columns that the model writes. Their names and the prompt stay in the manifest.
- It never opens NeMo's `dataset_schema.json`, which holds source values.

### D7 — The columns fit any engine that fine-tunes

`engine` says which one wrote the row. The adapter columns come from the two files that every [PEFT](https://huggingface.co/docs/peft/package_reference/lora) adapter has. `adapter_method` tells [LoRA](https://arxiv.org/abs/2106.09685) from its variants by their flags: [rsLoRA](https://arxiv.org/abs/2312.03732), which NeMo Safe Synthesizer trains, and [DoRA](https://arxiv.org/abs/2402.09353).

What only one engine knows goes in `extras`. An adapter's files do not say that its base was quantised for training ([QLoRA](https://arxiv.org/abs/2305.14314)), so such an engine must write it there.

### D8 — One serving row per generation bundle, counted on the request path and sampled off it

![Requests are counted where they are made, a thread of its own reads the server and the GPU, and the end of the bundle joins them into one row](../assets/diagrams/telemetry-serving-rows.svg)

| Reading | Taken by | Cost |
|---|---|---|
| requests, seconds, and the tokens in each answer's `usage` | the table's model client (`ServingMeter`) | two clock reads per request, one addition under a lock per batch |
| records asked for, drawn, valid, and refused by reason | the engine (`drain_sampling`) | one addition under a lock per batch |
| the server's counters and latency histograms at [`/metrics`](https://docs.vllm.ai/en/stable/usage/metrics/), its KV cache and queue, and the GPU | one `Sampler` thread, in one process per worker | one HTTP GET and one `nvidia-smi` every `serving.telemetry_sample_seconds` (15 by default) |

**Every number is a gain since the process's previous row.** vLLM's counters and histograms grow from the server's start ([metrics design](https://docs.vllm.ai/en/stable/design/metrics/)), so two scrapes give a window. A reader sums rows and takes the maximum of the peaks. Beam commits a row with the rows of its bundle, or not at all.

What a row can say:

- **Per table:** the client's counts and the engine's tally, because a request names the adapter as its model.
- **Per worker, never per table:** everything read from the server. vLLM labels its series with the base model, not with the adapter. Only the process that samples has these columns (`sampler` is true).
- **Two clocks.** Time to first token, time between tokens, queue, prefill and decode are the server's. `request_seconds_*` is the client's, with the queue included.

What no row holds:

- What the server did for a worker's other processes after the last reading, or while no process samples. A process lets go after three periods without a request.
- A closing reading that came too late, when no later bundle follows. `samples` says how many readings a row rests on.
- The requests of the stage that builds value pools, because its bundles write no row.

**The one wait.** The first design made the end of a bundle wait for nothing. On the first local launch (305 requests in 34 seconds) the last reading was old, and the histograms held 256 of the requests. A reading when the process goes idle did not help, because the row is read before it is back. So the end of a bundle now asks for one closing reading and waits **a quarter of a second at most** (`Sampler.settle`).

- It waits only when its process has no other request in flight.
- The thread of the sampler takes the reading. So a dead server costs the bundle that quarter of a second, not the timeout of the scrape.
- The scrape has a timeout of 2 s and the GPU query of 3 s. Three failures in a row switch a probe off.

`serving.telemetry_sample_seconds: 0` reads no server and starts no thread; requests are still counted. The key is part of no cache key and no fit key.

### D9 — The GUI gets a section, not a new way to read

FINE-TUNING reads the two tables and `validation_runs` through six more named queries. ADR 0042 stands as written.

- **The engine is in the address** (`/fine-tuning/$engine`). A second engine that writes these columns is a second sub-section, with no plugin layer.
- **A missing table answers as an empty one,** and the page names it. Any other error is an error.
- **Heavy JSON columns** (curve, histograms, timeline) are read only for one adapter or one job.
- **One rule for each number.** Sum a gain, take the maximum of a peak, and compute a ratio after the sums. A quantile comes from the summed buckets by [Prometheus' interpolation](https://prometheus.io/docs/prometheus/latest/querying/functions/#histogram_quantile), and the page shows its bucket. For that, a row keeps every bound of the server's buckets, the empty ones too.
- **The base model's card** has the facts of the compatibility registry ([ADR 0055](0055-serving-compatibility-registry.md)), with the repository, revision and licence. The reader's browser opens the link; no server of ours fetches it.

## What was not done, and why

| Left out | Why |
|---|---|
| The exact job totals (`TotalGpuTime`, vCPU hours) and [Dataflow's GPU series](https://docs.cloud.google.com/dataflow/docs/gpu/gpu-metrics) | They are in APIs that neither a worker nor the GUI reads. An export that an operator runs can add them later |
| GPU use during a fit | The thread that follows the fit's output also ends a silent fit after ten minutes. A probe that hangs there would end a healthy fit. The curve has the peak memory |
| A held-out loss | It takes rows from training, so it is a decision about the fit |
| Past launches | No backfill. Their adapters arrive as `reused`; their curves stay in the job log |
| Rows of a cancelled job | A stage that did not finish leaves none. A fit's row loads when its branch ends, the serving rows after generation |
| Serving rows for `b1_rag` and `b2_library` | They ask the model while value pools are built, not in a generation bundle. The same meter can serve that stage when someone needs it |
| A latency per adapter | The server has no such label. To time the first token on the client, each completion must stream, which changes the request |

## Consequences

- A project that creates the tables gets the rows from its next launch. One that does not is told once per launch.
- A relational job gains one small load job per telemetry table and, for each fitted table, a shuffle of one element.
- Each worker process gets at most one daemon thread, which ends after three periods without a request.
- The fit stage asks the metadata server for its job id: one request, one second at most.
- `scripts/local/pool_ladder.py` reads the server with the same parser, which accepts a counter with or without `_total`.
- `scripts/deployment_prerequisites.py` reports each table (step 4e).

## Acceptance

Each guard above has a test, in `test_telemetry_schema.py`, `test_fit_telemetry.py`, `test_pipeline_adapters.py`, `test_telemetry_tables.py`, `test_serving_meter.py`, `test_vllm_telemetry.py`, `test_generate_telemetry.py` and `packages/sdfb-nemo/tests/test_fit.py`.

**On the local stack** (2026-12-18, TinyLlama 1.1B on Metal, `payments.transactions`, 300 rows):

| Launch | What it wrote |
|---|---|
| 1 | `trained`: rsLoRA of rank 32, 9,011,200 of 1,109,059,584 parameters, ended by the time cap at step 30 of 313. The serving row matched the launch's `nemo_sampled` line: 305 completions, 301 valid, 4 refused, 41,758 completion tokens |
| 2 | `reused`, naming the first launch |
| 3, with the closing reading | The histograms held all 306 requests. The server's token count equalled the sum of the answers' `usage`, 41,850. The row was read 7 ms after the last answer |

**What the sampler costs:** nothing that shows. With the machine to itself, a generation with the sampler at 15 seconds wrote rows as fast as one without it. The comparison cannot see a cost under 1.6 % ([§9](../designs/2026-12-17-fine-tuning-telemetry.md#9-what-the-sampler-costs-a-generation)).

**Open until a launch on Dataflow:**

- The row of a first launch reads `trained` with its job id, and the next one `reused`.
- On an L4 worker, `nvidia-smi` and `/metrics` answer inside their timeouts.
- `batch_msec` stays what it was in the launch before.

## Sources

Read 2026-12-17 and 2026-12-18.

- vLLM, [production metrics](https://docs.vllm.ai/en/stable/usage/metrics/) and [metrics design](https://docs.vllm.ai/en/stable/design/metrics/).
- Prometheus, [`histogram_quantile`](https://prometheus.io/docs/prometheus/latest/querying/functions/#histogram_quantile) and [histograms and summaries](https://prometheus.io/docs/practices/histograms/): the error of a quantile is the width of its bucket.
- Hugging Face, [PEFT LoRA configuration](https://huggingface.co/docs/peft/package_reference/lora) and the [safetensors format](https://huggingface.co/docs/safetensors/index).
- Hu et al., [LoRA](https://arxiv.org/abs/2106.09685), ICLR 2022. Kalajdzievski, [rsLoRA](https://arxiv.org/abs/2312.03732), 2023. Liu et al., [DoRA](https://arxiv.org/abs/2402.09353), ICML 2024. Dettmers et al., [QLoRA](https://arxiv.org/abs/2305.14314), NeurIPS 2023.
- Google Cloud, [Dataflow GPU metrics](https://docs.cloud.google.com/dataflow/docs/gpu/gpu-metrics).
