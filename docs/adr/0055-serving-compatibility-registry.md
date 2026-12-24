# ADR 0055 — One compatibility registry decides what a launch serves with: the model stays, and the dtype, the context and the GPU give way

**Status:** Proposed (2026-12-15). Built, tested, and run on the local stack with a real server. Not run on a CUDA worker or on Composer yet.
**Amends:** [ADR 0043](0043-generator-config.md) (a launch may replace `serving.gpu` and `serving.vllm_dtype`). [ADR 0050](0050-llm-requests-sized-and-observable.md) D4 (when the server flags are dropped). [ADR 0054](0054-b5-nemo-safe-synthesizer.md) (the context of a fit).
**Keeps:** [ADR 0014](0014-vllm-model-client-owns-server.md). [ADR 0001](0001-no-managed-gcp-services.md).
**Full text:** [this record at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0055-serving-compatibility-registry.md).

## Context

A launch on one L4 fitted five adapters for five hours, then failed at its first server start. The server was asked for 8,192 tokens of context, the default. TinyLlama has 2,048, and vLLM [refuses a longer context](https://github.com/vllm-project/vllm/blob/main/vllm/config/model.py) than the checkpoint's own.

| Phase of that job | Time | Share |
|---|---:|---:|
| Launcher, GPU stockout, worker start | 15 min 24 s | 4.7 % |
| Five fits, one after another | 5 h 00 min 11 s | 91.5 % |
| First server start, three refusals, teardown | 12 min 19 s | 3.8 % |

*Read from the job's own milestones (2026-12-14). Nothing was measured again here.*

Neither side was wrong by its own rule. The fit took the smaller of the two numbers, 2,048. The server's command took the setting, 8,192. The model client did read the checkpoint's `config.json`, but only to fit a context into the free GPU memory. It never compared the two numbers.

The facts needed to see this were in six places, each with its own check:

| What is known | Where it was |
|---|---|
| a GPU profile's machine, accelerator and driver | the DAG helpers |
| the dtype a profile serves in | the config model |
| Gemma cannot be served in float16 | the model client, on the worker |
| what fits a card | the model client, measured on the worker |
| the model families of NSS | the engine, and a copy in the DAG helpers |
| each model's context, size and GPU | `config/models.yml` and a weights script, which no job reads |

Each check worked. None could see the others. So the first worker that met a bad combination found it, here after five hours.

## Decision

The model stays. The dtype, the context and the GPU give way.

| The launch asks | It runs with | Why |
|---|---|---|
| Gemma 4 E4B on `t4` | `l4`, bfloat16 | float16 Gemma writes empty output ([discussion](https://huggingface.co/google/gemma-3-4b-it/discussions/33), [vLLM issue 40290](https://github.com/vllm-project/vllm/issues/40290)), and a T4 does not accelerate bfloat16 |
| Gemma on `l4`, float16 | `l4`, bfloat16 | the same |
| Qwen 2.5 7B on `t4` | `l4` | 14.2 GiB of weights do not fit the 12.8 GiB a server takes of a T4 |
| Qwen3 4B on `t4`, bfloat16 | `t4`, float16 | the dtype is cheaper to change than the GPU, and float16 is measured for Qwen |
| TinyLlama, context 8,192 | context 2,048 | the checkpoint's own limit |
| Qwen3 4B on `l4`, float16 | as asked | it works, so it is kept, whatever the default is |
| a model that is not in the registry | as asked | nothing is known against it; the worker's own checks still apply |

- **D1 — One registry, as data.** [`registry.yaml`](../../packages/sdfb-core/src/sdfb_core/compatibility/registry.yaml) holds the facts about each GPU profile (`l4`, `t4`, `a100`), model family and staged checkpoint, each with its source. A tuned value that nobody measured does not belong in it.
- **D2 — The model is the anchor.** A launch is about a model, and a b5 launch trains its adapters on it. The dtype changes first, because that costs nothing. The GPU moves only when no dtype makes the model run on it. Each change logs one `serving_adjusted` WARNING: what was asked, what runs and why. A model that no profile can run is refused before anything starts.
- **D3 — A GPU never moves down, and never further up than it must.** The new profile is the cheapest one that the model runs on. A profile that works is kept, so nobody pays for a larger card than they chose.
- **D4 — The DAG decides the GPU too, from a generated mirror.** The DAG builds the machine before the launcher runs, and it cannot import `sdfb-core`. So `composer/sdfb_batches.py` holds a generated block. It carries the resolver's results, so the DAG looks up and never computes. After a registry edit, run `scripts/composer/sync_compatibility.py --fix`. One test fails when the block is stale. Another compares the DAG's choice with the resolver's, for every model on every profile.
- **D5 — The launcher puts what runs into the config.** The generation record, the adapter key and the client then read the same values. The changes are in the record's `derived.compatibility`. A job that reaches the launcher on too small a card (an older DAG, a script) stops there and names the GPU to pass.
- **D6 — The context is capped on the worker,** where the checkpoint is (`vllm_max_model_len_capped`).
  - The limit is the smaller of the position limit in `config.json` and the tokenizer's `model_max_length`. That is the lower bound of vLLM's own rule. vLLM also multiplies by a RoPE factor for some types, and which types changed between releases. Every release accepts a value at or under the bound.
  - `serving.vllm_max_model_len` stays as asked, because it is part of an adapter's key. A change would fit every table again.
- **D7 — The fit is told the server's number.** NSS reads the position limit and ignores the tokenizer's, so the job file now carries the context. An adapter fitted in a longer context than the server starts with logs `nemo_context_short`. That happens when a card is too full.
- **D8 — A server that exits says why, at ERROR** (`vllm_server_exited reason=…`). A server's own lines reach Cloud Logging at DEBUG, so nobody who filters on errors could see the cause of this failure. The flags of `serving.vllm_server_args` are dropped only when the reason names one of them, an unknown flag or memory, or when there is no reason.
- **D9 — Versions are logged, not assumed.** An image built elsewhere resolves its own versions: the failed job ran a vLLM release that this repository's lock does not hold. `vllm_worker_stack` names the releases on the worker. `vllm_version_unverified` says that the registry was not checked on that vLLM. Nothing is refused for it.

## Consequences

- **A launch can run on a more expensive GPU than it asked for,** and needs quota for it. The DAG and the launcher both log it.
- An explicit `serving.vllm_dtype` is no longer final. Float16 for Gemma, or bfloat16 on a T4, used to fail on the worker with a message. It now runs in the other dtype.
- A new model is served on what its own files say until it has a registry entry.
- Two launches that ask for different contexts above the model's own get two adapter keys for the same fit. This keeps the adapters fitted earlier.
- The registry says whether a model can be served on a GPU, not whether it can be fine-tuned there. A fit that runs out of memory already starts again with half the records per example (ADR 0054).

## Alternatives

**A gate per table, and fits spread over workers.** Both were proposed after the failed launch. Two decisions of ADR 0054 stand against them:

- A model server that starts beside a fit on the same GPU runs out of memory, so every table waits for every fit (D4).
- The server takes every adapter on its command line, so no table can start before the others' adapters exist (D5).

Neither can be tested without a CUDA worker. The failed job had one GPU, so spreading would not have helped. What a launch can set today is `nemo.fit_records`, `nemo.fit_seconds_cap` and `nemo.adapters_uri`. With the last one, a launch that fails after its fits trains nothing the next time.

**Tuned defaults per model:** a fit budget, a batch shape, a temperature. None has been measured on a GPU here, and the registry holds only what follows from a fact.

## Acceptance

| Claim | State |
|---|---|
| a server is never asked for more context than the checkpoint has | passes (unit tests, both clients) |
| the DAG and the launcher pick the same GPU, for every model and profile | passes |
| the registry says what the checkpoints say | passes (read on 2026-12-15: four checkpoints on disk, nine candidates of [`nemo_bases.py`](../../scripts/weights/nemo_bases.py) at their pinned revisions) |
| TinyLlama at the default context serves on the local stack | passes (2026-12-15); the fit was cut to 600 records, so the run says nothing about quality |
| a relaunch of the failed job finds its five adapters | open: needs a GPU worker |
| a Gemma launch asked for `t4` starts an L4 machine | open: needs Composer |

**Sources for the GPU profiles** (read 2026-12-11): [Dataflow support for GPUs](https://docs.cloud.google.com/dataflow/docs/gpu/gpu-support) and [Compute Engine GPU machine types](https://docs.cloud.google.com/compute/docs/gpus).
