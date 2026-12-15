# ADR 0055 — One compatibility registry decides what a launch serves with: the model stays, and the dtype, the context and the GPU give way

**Status:** PROPOSED (2026-12-15), on `feat/b5-nemo-safe-synthesizer`. In, with tests: the registry, the resolver, the launcher's and the Composer DAG's use of it, the model client's context cap and exit reason. Proved on the local stack with a real model server: the context cap ([Acceptance](#acceptance)). Not yet run on a CUDA worker: nothing here has.
**Amends:** [ADR 0043](0043-generator-config.md) (a launch's `serving.gpu` and `serving.vllm_dtype` may be replaced by the ones its model can run with) · [ADR 0050](0050-llm-requests-sized-and-observable.md) D4 (the pass-through server flags are dropped only for an exit they can be the cause of) · [ADR 0054](0054-b5-nemo-safe-synthesizer.md) (the fit is told the context its server will start with).
**Keeps:** [ADR 0014](0014-vllm-model-client-owns-server.md) (the client owns the server) · [ADR 0001](0001-no-managed-gcp-services.md) · the adapter key of ADR 0054 (an adapter fitted before this change is found again).

## Context

A five-table `b5_nemo_safe_synthesizer` launch on Dataflow (one L4, TinyLlama as the base model, every setting at its default) fitted five adapters and then failed at its first model-server start. The server was asked for a context of 8,192 tokens, the default of `serving.vllm_max_model_len`; TinyLlama has 2,048, and vLLM refuses a `--max-model-len` above the checkpoint's own ([`_get_and_verify_max_len`](https://github.com/vllm-project/vllm/blob/main/vllm/config/model.py)).

| Phase of that job | Wall clock | Share |
|---|---:|---:|
| Launcher, GPU stockout, worker start | 15 min 24 s | 4.7 % |
| Five fits, one after another | 5 h 00 min 11 s | 91.5 % |
| First server start, three refusals, the gate, teardown | 12 min 19 s | 3.8 % |

Source: the job's own milestones, from a de-identified report of 2026-12-14. Nothing was measured again here.

The two sides of the engine read one setting differently, and neither was wrong by its own rule:

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  K["⚪ vllm_max_model_len<br/>8192, the default"]:::data
  M[("📄 TinyLlama config.json<br/>2048 positions")]:::store
  F["🧠 the fit<br/>min(8192, 2048) = 2048"]:::gpu
  S["🧠 the server command<br/>--max-model-len 8192"]:::gpu
  A[("🪣 five adapters<br/>fitted in 2048")]:::store
  X["🛡️ vLLM refuses<br/>8192 > 2048"]:::cpu
  K --> F
  K --> S
  M --> F
  F --> A
  S --> X
  M -.->|never read| S
```

The model client already read that `config.json`, for the KV-cache arithmetic that fits a context to free VRAM. It never compared the two numbers, because that arithmetic only ran when the memory share was not pinned, and a TinyLlama on an L4 has memory to spare.

The same kind of knowledge was held in six places, each for its own use:

| What is known | Where it was |
|---|---|
| a GPU profile's machine type, accelerator and driver | `composer/sdfb_batches.py` |
| the dtype a profile serves in | `sdfb_core/config/model.py` |
| Gemma cannot be served in float16, so not on a T4 | `sdfb_beam/handlers/vllm_client.py` (a check on the worker) |
| what fits a card: weights, KV cache, overhead | the same client (measured on the worker) |
| NeMo Safe Synthesizer's model families | `sdfb_core` (the engine) and a copy in the DAG helpers |
| each model's context, size and GPU | `config/models.yml` and `scripts/weights/nemo_bases.py`, which no job reads |

Each check worked. None could see the others, so a combination that cannot run was found by whichever worker met it first: here, after five hours.

## Decision

```mermaid
flowchart TB
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  R[("📄 registry.yaml<br/>GPUs · families · models")]:::store
  V["⚙️ resolve<br/>model stays, the rest gives way"]:::cpu
  G["⚙️ generated mirror<br/>in sdfb_batches.py"]:::cpu
  D["🔀 Composer route<br/>picks the machine"]:::beam
  L["🔀 launcher<br/>GPU and dtype in the config"]:::beam
  W["🧠 model client<br/>caps the context, starts vLLM"]:::gpu
  C[("📄 checkpoint on the worker<br/>config.json · tokenizer")]:::store
  R --> V
  V --> G --> D
  V --> L
  D -->|Flex launch| L
  L --> W
  C --> W
```

- **D1 — One registry, as data.** [`packages/sdfb-core/src/sdfb_core/compatibility/registry.yaml`](../../packages/sdfb-core/src/sdfb_core/compatibility/registry.yaml) holds what is known about each GPU profile (machine, accelerator, driver, memory, compute capability, dtype, cost rank), each model family (how it is found in a path, whether NeMo fine-tunes it, whether float16 is safe for it) and each staged checkpoint (path, context, weight size, KV-cache cost per token). An entry is a fact someone read off a checkpoint, a vendor page or a run, with where it came from. A tuned value nobody measured does not belong in it. `sdfb_core.compatibility` reads and checks it; `config.model`'s dtype table and the engine's family list are taken from it instead of being written again.

- **D2 — The model is the anchor.** A launch is about a model, and for `b5_nemo_safe_synthesizer` its adapters are trained on it. So the model is never replaced. What stands around it gives way. The GPU moves only when no dtype makes the model run on it; otherwise the dtype changes, which costs nothing:

  ```mermaid
  flowchart TB
    classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
    classDef data  fill:#6b7280,color:#fff,stroke:#4b5563
    classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d

    A["⚪ what the launch asks<br/>model · GPU · dtype · context"]:::data
    Q1{"🛡️ model runs<br/>on this GPU?"}:::cpu
    G["⚙️ GPU: cheapest<br/>the model runs on"]:::cpu
    Q2{"🛡️ dtype runs on<br/>model and GPU?"}:::cpu
    T["⚙️ dtype: the one<br/>both can run"]:::cpu
    Q3{"🛡️ context within<br/>the checkpoint's?"}:::cpu
    C["⚙️ context:<br/>the checkpoint's own"]:::cpu
    O["🧠 what runs"]:::gpu
    A --> Q1
    Q1 -- no --> G --> Q2
    Q1 -- yes --> Q2
    Q2 -- no --> T --> Q3
    Q2 -- yes --> Q3
    Q3 -- no --> C --> O
    Q3 -- yes --> O
  ```

  | The launch asks | It runs with | Why |
  |---|---|---|
  | Gemma 4 E4B on `t4` | `l4`, bfloat16 | float16 Gemma writes empty output ([HF discussion](https://huggingface.co/google/gemma-3-4b-it/discussions/33), [vLLM #40290](https://github.com/vllm-project/vllm/issues/40290)), and a T4 does not accelerate bfloat16 |
  | Qwen 2.5 7B on `t4` | `l4` | 14.2 GiB of weights and a minimal context do not fit the 12.8 GiB a server takes of a T4 |
  | Qwen3 4B on `t4`, `vllm_dtype: bfloat16` | `t4`, float16 | the dtype is the cheaper thing to change, and float16 is measured for Qwen |
  | Gemma on `l4`, `vllm_dtype: float16` | `l4`, bfloat16 | as the first row |
  | TinyLlama, context 8,192 | context 2,048 | the checkpoint's own; vLLM refuses a longer one |
  | Qwen3 4B on `l4`, `vllm_dtype: float16` | as asked | it works: a compatible value is kept, whatever the default is |
  | a model the registry does not hold | as asked | nothing is known against it; the worker's own checks still apply |

  Each change is one `serving_adjusted` WARNING that names the key, what was asked, what runs and why. A model that no GPU profile runs is refused before anything starts.

- **D3 — A GPU never moves down, and never further up than it must.** The profile chosen is the cheapest one the model runs on (`cost_rank`). A profile the launch asked for and that works is kept, so nobody is moved to a larger card than they chose.

- **D4 — The DAG decides the GPU too, from a generated mirror.** The worker machine and its accelerator are the Flex launch's own, built by the Composer DAG before the launcher runs. The DAG folder cannot import sdfb-core, so `composer/sdfb_batches.py` holds a block generated from the registry ([`scripts/composer/sync_compatibility.py --fix`](../../scripts/composer/sync_compatibility.py)): each profile's machine and accelerator, and for each family and model the profiles it runs on. The decisions are made once, by the resolver, and the mirror carries their results, so the DAG looks up and never computes. A test fails when the block is stale, and another runs the DAG's choice against the resolver's for every model on every profile.

- **D5 — The launcher puts what runs into the config.** Right after the config is resolved, `serving.gpu` and `serving.vllm_dtype` are replaced by the decided values. Everything downstream reads the config, so the generation record, the adapter key (which holds the GPU) and the model client all take what runs. The adjustments are kept in the record's `derived.compatibility`. A job that reaches the launcher on a cheaper card than its model runs on (an older DAG, a script) is stopped there with the GPU to pass.

- **D6 — The context is capped where the checkpoint is: on the worker.** `VLLMModelClient` caps `--max-model-len` at the checkpoint's own context on every path (pinned memory share or measured, production or the local server), and logs `vllm_max_model_len_capped`. The launcher reports the same number for a model the registry holds, and leaves `serving.vllm_max_model_len` as asked: it is part of an adapter's key, and changing it would fit every table again. The checkpoint's context is the smallest position limit in `config.json` and the tokenizer's `model_max_length`. That is the lower bound of vLLM's rule: vLLM also multiplies by a RoPE factor for some RoPE types, and which types changed between releases, while a value at or under the bound is accepted by all of them.

- **D7 — The fit is told the server's number.** NeMo reads a checkpoint's position limit and ignores its tokenizer. The fit's job file now carries the context the server will start with, so the two agree for every checkpoint and a completion is never longer than its server takes. The adapter's key is computed from the launch's settings as before. When an adapter was fitted inside a longer context than the server starts with (a card too full to hold it), the client says so (`nemo_context_short`).

- **D8 — A server that exits says why, at ERROR.** A server's own lines reach Cloud Logging at DEBUG, so the cause of this failure was invisible at the severity an operator filters on. The server's output now passes through `tee` into a file as well, and the line that names the failure is logged as `vllm_server_exited reason=…`. The `tee` processes outlive the client, as a server shared by several SDK processes may. The pass-through flags of `serving.vllm_server_args` are dropped and the server started again only when that reason names one of them, a flag the server does not take, or memory; with no reason they are dropped as before.

- **D9 — Versions are logged, not assumed.** An image built elsewhere resolves its own versions: the failing job ran a vLLM release this repository's lock does not hold. Each worker logs `vllm_worker_stack` (vLLM, torch, transformers, CUDA, the card) before its first server start, and `vllm_version_unverified` when vLLM is a release the registry's rules were not checked on. Nothing is refused for it.

## What was not done, and why

**Each table waiting only for its own adapter, and fits spread across workers.** The report that prompted this record proposed both. Two decisions of ADR 0054 stand against them:

- every table waits for every fit because a model server started beside a fit on the same GPU runs out of memory;
- the server takes every table's adapter on its command line, because SDK processes share a port and not a filesystem, so a table cannot start generating before the others' adapters exist without loading adapters into a running server.

Neither change can be tested without a CUDA worker, and the job that failed had one GPU, so spreading fits would not have shortened it. What a launch can set today: `nemo.fit_records` (one pass over the sample instead of NeMo's 25,000 records), `nemo.fit_seconds_cap`, and `nemo.adapters_uri` so a launch that fails after its fits trains nothing the next time.

**Tuned defaults per model.** The registry carries no fit budget, batch shape or sampling temperature per model: none has been measured on a GPU here. It picks only what follows from a fact.

**A fit's memory.** Whether a base model can be *fine-tuned* on a profile is not in the registry. A fit that runs out of memory already starts again with half as many records an example (ADR 0054).

## Consequences

- **A launch can run on another GPU than it asked for.** The move is upward in cost and needs quota for the new profile. It is logged by the DAG and by the launcher and kept in the generation record.
- **`serving.vllm_dtype` as given is no longer final.** An explicit float16 for Gemma, or bfloat16 on a T4, used to fail on the worker with a message; it now runs in the other dtype.
- **Two places hold the registry's decisions.** The YAML and the DAG's generated block. The block is never edited: a registry change is followed by `sync_compatibility.py --fix`, and the test suite fails until it is.
- **A new base model needs a registry entry to be decided for.** Without one a launch is served on what its own files say, as before this record.
- **A second adapter for one fit.** On a model shorter than the context asked for, two launches that ask for different contexts above it get two keys for the same fit. Accepted, so that adapters fitted before this change are found.

## Acceptance

| Claim | How it is checked | State |
|---|---|---|
| a server is never asked for more than the checkpoint holds | unit tests on both clients, pinned and measured memory | passes |
| the DAG and the launcher pick the same GPU | every registry model on every profile, both sides | passes |
| the registry says what the checkpoints say | the four checkpoints on the development machine, read from disk; the nine `nemo_bases.py` candidates, read at their pinned revisions on 2026-12-15 | passes |
| TinyLlama at the default context serves on the local stack | a `b5_nemo_safe_synthesizer` launch of `payments.transactions` through `scripts/local/loop.py` with no context flag, 2026-12-15 ([`docs/LOCAL_STACK.md`](../LOCAL_STACK.md) §5) | passes: `serving_adjusted`, `nemo_fit_context_capped` and `vllm_max_model_len_capped` logged, the server started with `--max-model-len 2048` and the adapter, completions answered, rows landed and scored. The fit was cut to 600 records to prove the path, so the run says nothing about quality |
| a relaunch of the failed job finds its five adapters | `nemo_fit_cached` for every table, on Dataflow | open: needs a GPU worker |
| the GPU move launches the right machine | a Gemma launch asked for `t4`, on Composer | open: needs Composer |

## Sources

- vLLM, how a model's maximum context is derived and checked: [`vllm/config/model.py`](https://github.com/vllm-project/vllm/blob/main/vllm/config/model.py), `_get_and_verify_max_len` (read at 0.34.0, 2026-12-15).
- Google Cloud, [Dataflow support for GPUs](https://docs.cloud.google.com/dataflow/docs/gpu/gpu-support) and [GPU machine types](https://docs.cloud.google.com/compute/docs/gpus): accelerator names and the machines they attach to (read 2026-12-11).
- Gemma in float16: [`google/gemma-3-4b-it` discussion 33](https://huggingface.co/google/gemma-3-4b-it/discussions/33), [vLLM issue 40290](https://github.com/vllm-project/vllm/issues/40290).
- Each checkpoint's `config.json` and `tokenizer_config.json`, at the revision [`scripts/weights/nemo_bases.py`](../../scripts/weights/nemo_bases.py) pins.
