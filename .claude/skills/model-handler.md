---
name: model-handler
description: Recipe for the vLLM-backed `ModelClient` — how the engines reach a self-hosted vLLM server from inside a Beam `DoFn` without importing vLLM, and why this is NOT `RunInference` with a Beam `ModelHandler` (ADR 0014). Load when wiring vLLM, adding a model family, or debugging structured-output, dtype or VRAM behavior.
---

# Skill — `ModelClient` and the engine-owned vLLM server

**The engines never import `vllm`.** They call
`ModelClient.generate_json(prompt, json_schema)`. On Dataflow `VLLMModelClient`
implements that Protocol and **owns the vLLM OpenAI-compatible server on the
worker** ([ADR 0014](../../docs/adr/0014-vllm-model-client-owns-server.md),
amending [ADR 0011](../../docs/adr/0011-adopt-beam-vllm-model-handler.md)).

![The model client starts one vLLM server on the first call: it pulls the weights, checks dtype and memory, waits until the server is ready, and then sends the request](../../docs/assets/diagrams/vllm-start-sequence.svg)

## Why not `RunInference` / `apache_beam.ml.inference.vllm_inference`

Beam ships `VLLMCompletionsModelHandler` and `VLLMChatModelHandler`. ADR 0011
adopted them and ADR 0014 reversed that:

- **Call shape.** A `ModelHandler` runs inference over a `PCollection` of
  prompts. `b1_rag` and `b2_library` call the LLM **O(1) times per run** for value
  pools, never per row (ADR 0013). There is no `PCollection` of prompts to batch.
- **Per-call schema.** `inference_args` are fixed per `RunInference` transform;
  the JSON schema here changes with every call.
- **What the client adds** (each from a failed run, cited at the code site):
  - the weights pull from GCS, and a start on the first call only
  - a guard of dtype against the GPU's compute capability
  - `gpu-memory-utilization` from free VRAM, and `max-model-len` clamped before spawn
  - one server shared by sibling SDK processes (`_PortMutex`, ref-counted teardown)
  - a budget of spawn failures

`RunInference` and `ModelHandler` are used **nowhere** in this repository.

## Files

- `packages/sdfb-core/src/sdfb_core/engines/base.py` — the `ModelClient` Protocol.
- `packages/sdfb-beam/src/sdfb_beam/handlers/vllm_client.py` — `VLLMModelClient`.
- `packages/sdfb-beam/src/sdfb_beam/handlers/fake_client.py` — fixture-driven test impl (laptop).
- `packages/sdfb-beam/src/sdfb_beam/handlers/vllm_local_client.py` — `VLLMLocalModelClient`: the same client over a local vllm-metal server, Apple Silicon development ([ADR 0047](../../docs/adr/0047-local-macos-inference-and-emulators.md)).
- `packages/sdfb-beam/src/sdfb_beam/cli/run_pipeline.py` — `build_model_client()` (`--client_type` ∈ `vllm | vllm_local | fake`).
- `config/models.yml` — GCS URI, `vllm_server_kwargs`, licence per model.

## The request — structured outputs on the chat endpoint

```python
client.chat.completions.create(
    model=served_model_name,                 # == local_model_dir
    messages=[{"role": "user", "content": prompt}],
    n=n, temperature=temperature, max_tokens=max_tokens,
    response_format={"type": "json_schema",
                     "json_schema": {"name": "sdfb_record", "schema": json_schema}},
    extra_body={"chat_template_kwargs": {"enable_thinking": False}},
)
```

- **`response_format`, not `guided_json`.** vLLM ≥ 0.10 reads the schema from
  the OpenAI-standard field. The legacy `extra_body={"guided_json": …}` is
  silently ignored: free-form text, every choice dropped.
- **Chat, not completions.** Only the chat endpoint applies the model's chat
  template, so that `enable_thinking: False` suppresses a thinking channel. b5 is
  the exception: `complete_text` continues a raw prompt through its adapter.
- **`n > 1` is not diversity.** Under structured outputs the choices come back
  identical. Ask for one completion carrying an array of values.
- **`seed`** is sent only when the caller passes one; **`top_p` / `top_k`**
  override a `generation_config.json` that pins the nucleus (`top_k` travels in
  `extra_body`).

REFs: [vLLM structured outputs](https://docs.vllm.ai/en/latest/usage/structured_outputs.html) ·
[vLLM OpenAI-compatible server](https://docs.vllm.ai/en/latest/serving/openai_compatible_server.html) ·
[Beam `vllm_inference`](https://beam.apache.org/releases/pydoc/current/apache_beam.ml.inference.vllm_inference.html) (evaluated, not used)

## Model load — from GCS, never the Hub

The client pulls the `gs://` prefix into `local_model_dir` with the
**`google-cloud-storage` Python client**, then starts the server on that path. Do
not use `gsutil`: it would add an apt repository to the image. A bare local path
skips the pull. `HF_HUB_OFFLINE=1` and `TRANSFORMERS_OFFLINE=1` in `docker/Dockerfile`
make an accidental Hub call fail fast. Layout: [`docs/MODEL_LAYOUT.md`](../../docs/MODEL_LAYOUT.md).

## dtype and VRAM

- What a model can be served with is the compatibility registry's
  (`sdfb_core/compatibility/registry.yaml`, ADR 0055). Write a rule about a GPU,
  a dtype or a context there, never in the client. The launcher and the Composer
  DAG replace what the model cannot run with before a worker starts
  (`serving_adjusted`). The checks below are the last line.
- Qwen ships bf16 checkpoints; a T4 (compute capability 7.5) needs
  `vllm_dtype=float16`. The client refuses bf16 on a GPU below 8.0. **It also
  refuses float16 for Gemma-family checkpoints**, which would emit empty output.
- `max-model-len` passes two caps. First the checkpoint's own context
  (`vllm_max_model_len_capped`), because vLLM refuses a longer one. Then, with
  `gpu-memory-utilization` derived from **free** VRAM at spawn, what the KV cache
  can hold. A length that does not fit raises a transient error, so that the
  engine's retry ladder waits (ADR 0033).
- A server that exits leaves its own reason at ERROR (`vllm_server_exited`). Its
  output goes through `tee` into a file (`_start_server`), never through a pipe
  read by a thread: the server may outlive the process that started it.

## Testing

`VLLMModelClient` is CUDA-only, so the default tests use mocks. Import every heavy
dependency (`vllm`, `openai`, `google.cloud.storage`) inside a method, never at
module load. Mark a test that needs a GPU worker `@pytest.mark.gpu`. On a Mac,
`@pytest.mark.local_llm` tests the same client against a real vllm-metal server.
