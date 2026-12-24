# ADR 0055 — One compatibility registry decides what a launch serves with: the model stays, and the dtype, the context and the GPU give way

**Status:** Proposed (2026-12-15). Built, tested, and run on the local stack with a real server. Not run on a CUDA worker or on Composer yet.
**Amends:** [ADR 0043](0043-generator-config.md) (a launch may replace `serving.gpu` and `serving.vllm_dtype`). [ADR 0050](0050-llm-requests-sized-and-observable.md) D4 (when the server flags are dropped). [ADR 0054](0054-b5-nemo-safe-synthesizer.md) (the context of a fit).
**Keeps:** [ADR 0014](0014-vllm-model-client-owns-server.md). [ADR 0001](0001-no-managed-gcp-services.md).
**Full text:** [this record at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0055-serving-compatibility-registry.md).

## Context

A launch on one L4 fitted five adapters for five hours, then failed at its first server start. The server was asked for 8,192 tokens of context, the default. TinyLlama has 2,048, and vLLM [refuses a longer context](https://github.com/vllm-project/vllm/blob/main/vllm/config/model.py) than the checkpoint's own.

The facts needed to see this were in six places, each with its own check. None could see the others. So the first worker that met a bad combination found it.

## Decision

The model stays. The dtype, the context and the GPU give way.

| The launch asks | It runs with | Why |
|---|---|---|
| Gemma 4 E4B on `t4` | `l4`, bfloat16 | [float16 Gemma writes empty output](https://huggingface.co/google/gemma-3-4b-it/discussions/33), and a T4 does not accelerate bfloat16 |
| Gemma on `l4`, float16 | `l4`, bfloat16 | the same |
| Qwen 2.5 7B on `t4` | `l4` | 14.2 GiB of weights do not fit the 12.8 GiB a server takes of a T4 |
| Qwen3 4B on `t4`, bfloat16 | `t4`, float16 | the dtype is cheaper to change than the GPU |
| TinyLlama, context 8,192 | context 2,048 | the checkpoint's own limit |
| Qwen3 4B on `l4`, float16 | as asked | it works, so it is kept |
| a model that is not in the registry | as asked | nothing is known against it |

- **D1 — One registry, as data.** [`registry.yaml`](../../packages/sdfb-core/src/sdfb_core/compatibility/registry.yaml) holds the facts about each GPU profile (`l4`, `t4`, `a100`), model family and staged checkpoint, each with its source. A tuned value that nobody measured does not belong in it.
- **D2 — The model is the anchor.** The dtype changes first, because that costs nothing. The GPU moves only when no dtype makes the model run on it. Each change logs one `serving_adjusted` WARNING: what was asked, what runs and why. A model that no profile can run is refused before anything starts.
- **D3 — A GPU never moves down, and never further up than it must.** The new profile is the cheapest one that the model runs on.
- **D4 — The DAG decides the GPU too, from a generated mirror.** The DAG builds the machine before the launcher runs, and it cannot import `sdfb-core`. So `composer/sdfb_batches.py` holds a generated block. After a registry edit, run `scripts/composer/sync_compatibility.py --fix`. A test fails when the block is stale.
- **D5 — The launcher puts what runs into the config.** The generation record, the adapter key and the client then read the same values. The changes are in the record's `derived.compatibility`. A job that reaches the launcher on too small a card stops there and names the GPU to pass.
- **D6 — The context is capped on the worker,** where the checkpoint is (`vllm_max_model_len_capped`). The limit is the smaller of the position limit in `config.json` and the tokenizer's `model_max_length`. `serving.vllm_max_model_len` stays as asked, because it is part of an adapter's key.
- **D7 — The fit is told the server's number.** NSS ignores the tokenizer's limit, so the job file now carries the context. An adapter fitted in a longer context than the server starts with logs `nemo_context_short`.
- **D8 — A server that exits says why, at ERROR** (`vllm_server_exited reason=…`). The flags of `serving.vllm_server_args` are dropped only when the reason names one of them, an unknown flag or memory, or when there is no reason.
- **D9 — Versions are logged, not assumed.** `vllm_worker_stack` names the releases on the worker. `vllm_version_unverified` says that the registry was not checked on that vLLM. Nothing is refused for it.

## Consequences

- **A launch can run on a more expensive GPU than it asked for,** and needs quota for it. The DAG and the launcher both log it.
- An explicit `serving.vllm_dtype` is no longer final.
- A new model is served on what its own files say until it has a registry entry.
- Two launches that ask for different contexts above the model's own get two adapter keys for the same fit. This keeps the adapters fitted earlier.
- The registry says whether a model can be served on a GPU, not whether it can be fine-tuned there.

## Alternatives

- **A gate per table, and fits spread over workers.** ADR 0054 D4 and D5 stand against both. The failed job had one GPU, so spreading would not have helped.
- **Tuned defaults per model.** None has been measured on a GPU here.

## Acceptance

| Claim | State |
|---|---|
| a server is never asked for more context than the checkpoint has | passes (unit tests, both clients) |
| the DAG and the launcher pick the same GPU, for every model and profile | passes |
| the registry says what the checkpoints say | passes (read on 2026-12-15) |
| TinyLlama at the default context serves on the local stack | passes (2026-12-15); the fit was cut to 600 records, so the run says nothing about quality |
| a relaunch of the failed job finds its five adapters | open: needs a GPU worker |
| a Gemma launch asked for `t4` starts an L4 machine | open: needs Composer |
