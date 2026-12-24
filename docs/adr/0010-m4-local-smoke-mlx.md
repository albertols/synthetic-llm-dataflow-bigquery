# ADR 0010 — M4 local smoke test via MLX, not DirectRunner-with-Docker

**Status:** SUPERSEDED (2026-12-02) by [ADR 0047](0047-local-macos-inference-and-emulators.md). Kept for what it explored.
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0010-m4-local-smoke-mlx.md)

## Context

A prompt change needed a test against a real LLM on an Apple Silicon Mac, without a Dataflow job each time. Three ways were compared:

| Option | Verdict then |
| :-- | :-- |
| DirectRunner with the production GPU image | Not possible. DirectRunner runs in the local Python process, not in a container. The image needs CUDA, which Apple Silicon cannot run. |
| vLLM on the Mac | Not usable each day. vLLM targets CUDA, its CPU mode was too slow, and Metal support was experimental at best. |
| A `ModelClient` over [MLX](https://github.com/ml-explore/mlx) | **Chosen.** Fast on Metal, and it reads the same safetensors files as vLLM. The engine sees the same protocol ([ADR 0006](0006-generation-engine-abc.md)). |

## Decision

An in-process client, `MLXModelClient` (`client_type=mlx`), with `mlx-lm` as an extra for Apple Silicon only. The test loop had three levels:

1. Pure Python tests with `FakeModelClient`.
2. One script with a real LLM and no Beam.
3. The whole DAG on DirectRunner with a real LLM and no Docker.

## Consequences

- One iteration took about 30 seconds. It checked the engine, Pydantic and Pandera against real model answers, not against fixed ones.
- The Mac ran Gemma 4 E4B, a weaker model than the 26B production target. Its results gave a direction, never proof of production quality.
- Only a Dataflow run could test the GPU image and vLLM. That is still true for the CUDA path.

## Why it was replaced

The judgement on the second option changed. The [server comparison](../designs/2026-12-01-local-llm-server-bakeoff.md) gave vLLM on Metal (vllm-metal) the production request, and it passed 7 of 7 gates.

The local stack now runs the production client against that server (`client_type=vllm_local`). It sends the production request with guided JSON, which the MLX path never had. The MLX client, its extra and its script are removed. Commands: [`LOCAL_STACK.md`](../LOCAL_STACK.md).
