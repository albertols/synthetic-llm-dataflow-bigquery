# ADR 0014 — `VLLMModelClient` owns the vLLM OpenAI server (amends ADR 0011)

**Status:** ACCEPTED (2026-05-21), amended 2026-09-19 (request shape, comparison with Beam 2.74.0).
**Amends:** [ADR 0011](0011-adopt-beam-vllm-model-handler.md). **Extended by:** [ADR 0050](0050-llm-requests-sized-and-observable.md) (request sizes, server flags). **See also:** [ADR 0055](0055-serving-compatibility-registry.md) (which GPU, dtype and context).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0014-vllm-model-client-owns-server.md)

## Context

Beam's `RunInference` takes a `PCollection` of prompts. This pipeline has no such collection. Its rows are the data, and each prompt depends on the previous answer.

![The pool loop: each answer decides the next call](../assets/diagrams/pool-loop.svg)

## Decision

`VLLMModelClient` starts and stops one vLLM server per worker, and calls its **chat** endpoint.

- **Start:** on the first `generate_json()` call, not in `setup()`. A run whose pools are stored never loads a model ([ADR 0020](0020-freetext-pools-as-persisted-artifact.md)).
- **Request:** the column's JSON schema goes in `response_format`. `chat_template_kwargs={"enable_thinking": false}` goes in `extra_body`. `seed` is sent only when the caller asks, because a fixed seed with `n > 1` returns equal answers.
- **Weights:** a `gs://` path is copied to local disk once per worker.

![How the first call starts the server](../assets/diagrams/vllm-start-sequence.svg)

## Compared with Beam's `vllm_inference`

Read from [Beam 2.74.0's source](https://github.com/apache/beam/blob/v2.74.0/sdks/python/apache_beam/ml/inference/vllm_inference.py). Both start the same server.

| | Beam handler | `VLLMModelClient` |
| :-- | :-- | :-- |
| Next prompt chosen by | The graph, before inference starts | The engine, after it reads the last answer |
| Request settings | One set per transform | Per call: schema, temperature, `top_p`, `top_k` |
| Number of calls | One per element | Bounded per free-text column |
| Server start | `load_model()`, on every worker | First real call |
| GPU checks | The caller's flags | Refuses a dtype the GPU cannot run, and fits memory and context to the free VRAM |
| Runs without Beam | No | Yes: `sdfb-core` imports no Beam |

**Use Beam's handler when prompts are the data**: classify, summarize or extract for each element.

## Who provides vLLM's optimizations

The server implements all three. The client only decides what to send.

| Technique | What this client does for it |
| :-- | :-- |
| Continuous batching ([Yu et al., 2022](https://www.usenix.org/conference/osdi22/presentation/yu)) | Asks for several answers per request and builds several columns at once |
| PagedAttention and the KV cache ([Kwon et al., 2023](https://arxiv.org/abs/2309.06180)) | Fits `--max-model-len` to the free VRAM. The embedder leaves the GPU first ([ADR 0019](0019-rag-population-scoped-to-consumers.md)). |
| [Automatic prefix caching](https://docs.vllm.ai/en/latest/features/automatic_prefix_caching.html) | Keeps a column's prompt identical between rounds ([ADR 0018](0018-parallel-batched-freetext-pools.md)) |

## When a start fails

- Two processes start a server on one port: the loser uses the winner's server (`vllm_spawn_lost_race`).
- After three failed starts in a row, the client stops trying and raises the remembered error (`vllm_spawn_suppressed`).
- GPU memory share comes from the free VRAM, with a cap (`sdfb_core/compatibility/facts.py`).

## Consequences

- One call gives a JSON answer with thinking off.
- We maintain over a thousand lines that start, check and stop the server, and we must follow vLLM's flags at each release.
- There are no `RunInference` metrics. The client logs milestones instead.
- CI tests use a mocked `openai` client. The CUDA path needs a Dataflow run, and the [local stack](../LOCAL_STACK.md) covers the rest.

## Related

- [ADR 0034](0034-generation-throughput-single-barrier-shared-engines.md): the lock between SDK processes.
- Recipe: `.claude/skills/model-handler.md`.
