# ADR 0011 — Adopt Beam's `VLLMCompletionsModelHandler` for §9

**Status:** ACCEPTED (2026-05-20). **Amended by [ADR 0014](0014-vllm-model-client-owns-server.md)** the next day: the client starts the vLLM server itself and uses the chat endpoint. No code here ever used Beam's handler.
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0011-adopt-beam-vllm-model-handler.md)

## Context

The engines reach the LLM through the `ModelClient` Protocol ([ADR 0006](0006-generation-engine-abc.md)). vLLM can run in the worker process (`vllm.LLM`) or as an OpenAI-compatible server process. Beam ships a handler for the second form, [`VLLMCompletionsModelHandler`](https://beam.apache.org/releases/pydoc/current/apache_beam.ml.inference.vllm_inference.html).

## Decision

1. Serve the model with **vLLM's OpenAI-compatible server**, as a process on the worker.
2. Drive it with Beam's handler, inside a thin `VLLMModelClient`. *Replaced by ADR 0014.*
3. Ask for structured output with a JSON schema.
4. Give the server a **local path**, never a Hub name.

## What is still in force

| Part | Today |
| :-- | :-- |
| Server process, JSON schema, local path | In force |
| Beam's handler | Replaced by ADR 0014 |
| Schema field `extra_body.guided_json` | Replaced by [`response_format`](https://docs.vllm.ai/en/latest/usage/structured_outputs.html). vLLM ignores the old field. |
| A repair loop in the client | Not built. The client drops an answer that does not parse, and the engine asks again. |

## Consequences

- Engine code and client code never import `vllm.LLM`.
- Each worker that needs the model pays for the server start.
- A breaking change in vLLM's server API breaks this client.

## Related

- Recipe: `.claude/skills/model-handler.md`.
- [ADR 0009](0009-single-flex-template-image.md): the image that carries vLLM.
