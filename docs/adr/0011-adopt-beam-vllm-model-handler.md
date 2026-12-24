# ADR 0011 — Adopt Beam's `VLLMCompletionsModelHandler` for §9

**Status:** ACCEPTED (2026-05-20). **Amended by [ADR 0014](0014-vllm-model-client-owns-server.md)** the next day: the client starts the vLLM server itself and uses the chat endpoint. No code here ever used Beam's handler.
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0011-adopt-beam-vllm-model-handler.md)

## Context

The engines reach the LLM through the `ModelClient` Protocol ([ADR 0006](0006-generation-engine-abc.md)). Two ways to run vLLM on a Dataflow worker were open:

| | `vllm.LLM` in the worker process | vLLM's OpenAI-compatible server, as its own process |
| :-- | :-- | :-- |
| Call | Python API, lowest latency | HTTP on `localhost` |
| Structured output | `GuidedDecodingParams(json=schema)` | A field of the request |
| Start | No second process | 30 to 60 s more per worker (expected), after the weight copy |
| Who maintains it | We write the whole handler | Beam ships [`VLLMCompletionsModelHandler`](https://beam.apache.org/releases/pydoc/current/apache_beam.ml.inference.vllm_inference.html) since 2.60.0 |

Beam's [example notebook](https://github.com/apache/beam/blob/master/examples/notebooks/beam-ml/run_inference_vllm.ipynb), the [Dataflow tutorial](https://cloud.google.com/dataflow/docs/notebooks/run_inference_vllm) and a [Beam Summit 2025 talk](https://beamsummit.org/slides/2025/how-beam-serves-models-with-vllm.pdf) all take the second way. It was the documented path for vLLM on Dataflow.

## Decision

1. Serve the model with **vLLM's OpenAI-compatible server**, as a process on the worker.
2. Drive it with Beam's handler, inside a thin `VLLMModelClient`. *Replaced by ADR 0014.*
3. Ask for structured output with a JSON schema.
4. Give the server a **local path**, never a Hub name. Its command line takes both the same way. That is how [ADR 0001](0001-no-managed-gcp-services.md)'s ban on the Hugging Face Hub fits vLLM.

**What Beam's handler promised:** about 150 fewer lines to maintain. Beam would own the process, the port, the health check and the retry at start. Its batching settings (`min_batch_size`, `max_batch_size`) would come for free, and so would later GPU work in Beam.

**Why it lasted one day:** all of that serves a `PCollection` of prompts. The engines do not have one, as [ADR 0014](0014-vllm-model-client-owns-server.md) explains.

## What is still in force

| Part | Today |
| :-- | :-- |
| Server process, JSON schema, local path | In force |
| Beam's handler | Replaced by ADR 0014 |
| Schema field `extra_body.guided_json`, with the `outlines` backend | Replaced by [`response_format`](https://docs.vllm.ai/en/latest/usage/structured_outputs.html). vLLM ignores the old field. |
| A repair loop in the client (two retries through Pydantic) | Not built. The client drops an answer that does not parse, and the engine asks again. |

## Consequences

- Engine code and client code never import `vllm.LLM`.
- Each worker that needs the model pays for the server start.
- A breaking change in vLLM's server API breaks this client. The risk was accepted, because such a change would break most vLLM users too.

## Related

- Recipe: `.claude/skills/model-handler.md`.
- [ADR 0009](0009-single-flex-template-image.md): the image that carries vLLM.
- Beam's own [benchmark of Gemma 2B on a T4](https://beam.apache.org/performance/vllmgemmabatchtesla/), the baseline read at the time.
