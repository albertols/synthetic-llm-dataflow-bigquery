# ADR 0010 — M4 local smoke test via MLX, not DirectRunner-with-Docker

**Status:** SUPERSEDED (2026-12-02) by [ADR 0047](0047-local-macos-inference-and-emulators.md).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0010-m4-local-smoke-mlx.md)

This ADR tested the pipeline on a Mac with an in-process MLX client (`client_type=mlx`). The client is removed. The local stack replaced it: `client_type=vllm_local` runs the production client against a vllm-metal server.

- Commands: [`LOCAL_STACK.md`](../LOCAL_STACK.md).
- Why the choice changed: [the server comparison](../designs/2026-12-01-local-llm-server-bakeoff.md).
