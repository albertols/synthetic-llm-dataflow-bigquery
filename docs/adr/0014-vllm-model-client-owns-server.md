# ADR 0014 — `VLLMModelClient` owns the vLLM OpenAI server (amends ADR 0011)

**Status:** ACCEPTED (2026-05-21), [amended 2026-09-19](#amendment-2026-09-19) (request shape, comparison with Beam 2.74.0).
**Amends:** [ADR 0011](0011-adopt-beam-vllm-model-handler.md). **Extended by:** [ADR 0050](0050-llm-requests-sized-and-observable.md) (request sizes, server flags). **See also:** [ADR 0055](0055-serving-compatibility-registry.md) (which GPU, dtype and context).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0014-vllm-model-client-owns-server.md)

## Context

ADR 0011 chose Beam's vLLM handler. That handler is a part of `RunInference`, which takes a `PCollection` of prompts. This pipeline has no such collection. Its rows are the data, and each prompt depends on the previous answer. The engine calls `generate_json()` from inside a DoFn and waits for the result, a bounded number of times per run ([ADR 0013](0013-distribution-estimator-spine.md)).

![The pool loop: each answer decides the next call](../assets/diagrams/pool-loop.svg)

Two more facts arrived after ADR 0011:

- **Gemma 4 `-it` writes its reasoning first.** Only the chat template can turn that off, and the completions endpoint does not apply the template.
- **Gemma 4 needs vLLM 0.21 and transformers 5.5.0 or later.**

## Decision

`VLLMModelClient` starts and stops one vLLM server per worker, and calls its **chat** endpoint.

- **Start:** on the first `generate_json()` call, not in `setup()`. A run whose pools are stored never loads a model ([ADR 0020](0020-freetext-pools-as-persisted-artifact.md)).
- **Request:** the column's JSON schema goes in `response_format`. `chat_template_kwargs={"enable_thinking": false}` goes in `extra_body`. `seed` is sent only when the caller asks, because a fixed seed with `n > 1` returns equal answers.
- **Weights:** a `gs://` path is copied to local disk once per worker.

![How the first call starts the server](../assets/diagrams/vllm-start-sequence.svg)

## Compared with Beam's `vllm_inference`

Read on 2026-09-19 from [Beam 2.74.0's source](https://github.com/apache/beam/blob/v2.74.0/sdks/python/apache_beam/ml/inference/vllm_inference.py), the version in use that day. Both start the same server from the same package. The difference is who drives it.

| | Beam handler | `VLLMModelClient` |
| :-- | :-- | :-- |
| Next prompt chosen by | The graph, before inference starts. A Beam graph has no loop. | The engine, after it reads the last answer |
| Request settings | One set per transform | Per call: schema, temperature, `top_p`, `top_k` |
| Number of calls | One per element | Bounded per free-text column |
| Server start | `load_model()`, on every worker | First real call |
| dtype check | None | Refuses bfloat16 below compute capability 8.0, and float16 for Gemma, which then writes empty output |
| GPU memory | The caller's flags. The docstring advises lower values on 16 GB. | Fits memory and context to the **free** VRAM, because the embedder shares the GPU |
| Runs without Beam | No | Yes: `sdfb-core` imports no Beam, so the same engine runs on a laptop with a fake or a local server |

**What is not a difference.** Beam has a chat handler too (`VLLMChatModelHandler`), and it passes `response_format` and `extra_body` through. So structured output and thinking control are possible there. What it cannot do is change them per call, or let an answer decide whether another call follows.

**The loop could be unrolled** into a fixed chain of `RunInference` stages, one per sampling level, with the pool as a side input. The length of that chain would be a guess before the data is seen, for each text column of each table. The real loop stops early when a column yields nothing new ([ADR 0033](0033-pool-ladder-integrity-at-scale.md)).

**Use Beam's handler when prompts are the data**: classify, summarize or extract for each element. If this pipeline ever writes one text value per row with the model, that stage should be `RunInference`. The `ModelClient` seam allows it without a change to the engines.

## Who provides vLLM's optimizations

The server implements all three, so the choice of client neither gains nor loses them. The client only decides what to send.

![The same prompt bytes hit the prefix cache, the KV cache is sized from free memory, and the grammar shapes each list](../assets/diagrams/vllm-request-path.svg)

| Technique | With Beam's handler | What this client does for it |
| :-- | :-- | :-- |
| Continuous batching ([Yu et al., 2022](https://www.usenix.org/conference/osdi22/presentation/yu)) | In-flight requests are one Beam batch | Asks for several answers per request and builds several columns at once |
| PagedAttention and the KV cache ([Kwon et al., 2023](https://arxiv.org/abs/2309.06180)) | The budget is what the flags say | Fits `--max-model-len` to the free VRAM before the start. The answers of one request share the prompt's blocks. The embedder leaves the GPU first ([ADR 0019](0019-rag-population-scoped-to-consumers.md)). |
| [Automatic prefix caching](https://docs.vllm.ai/en/latest/features/automatic_prefix_caching.html) | Hits depend on what the elements happen to share | Keeps a column's prompt identical between rounds ([ADR 0018](0018-parallel-batched-freetext-pools.md)). The strategy `kcenter_rotate` gives this up on purpose. |

**The trade:** this pipeline sends few, similar requests. It gains from the prefix cache and from several answers per request, not from wide batches. A workload per row is the opposite, and there Beam's batching across bundles is worth more.

## When a start fails

Each rule came from a run that needed it:

- **One start per worker.** Two processes start a server on one port: the loser uses the winner's server (`vllm_spawn_lost_race`). Threads of one process wait for each other. On 2026-07-16, three servers started at once on one T4, ran out of memory, and the job failed.
- **Three strikes.** After three failed starts in a row, the client stops trying and raises the remembered error (`vllm_spawn_suppressed`). On 2026-07-27, one run had repeated a start that could not succeed 52 times in 50 minutes.
- **Memory share from the free VRAM, at most 0.85** (`sdfb_core/compatibility/facts.py`). vLLM counts its share from the total memory. On 2026-07-29, its default of 0.90 went about 150 MiB over on a free T4.

## Consequences

- One call gives a JSON answer with thinking off.
- We maintain over a thousand lines that start, check and stop the server, and we must follow vLLM's flags at each release. Beam's handler would have provided most of the start and stop code.
- There are no `RunInference` metrics. The client logs milestones instead.
- CI tests use a mocked `openai` client. The CUDA path needs a Dataflow run, and the [local stack](../LOCAL_STACK.md) covers the rest.

## Amendment (2026-09-19)

- **The change from ADR 0011 was made on paper.** ADR 0013 fixed how the engines call the model, and this ADR followed. No code here ever built a Beam vLLM handler. The comparison above is a reading of Beam's source, not the lesson of a failed run.
- **The request changed.** The first version sent the schema in `extra_body.guided_json`, with a backend field. vLLM 0.10 and later reads [`response_format`](https://docs.vllm.ai/en/latest/usage/structured_outputs.html) and ignores the old fields without a word. The run of 2026-07-15 got free text back, and the client dropped every answer.
- **The start moved** from `setup()` to the first call. The checks of dtype, free memory and context came later, and so did the lock between processes.

## Related

- [ADR 0034](0034-generation-throughput-single-barrier-shared-engines.md): the lock between SDK processes.
- Recipe: `.claude/skills/model-handler.md`.
