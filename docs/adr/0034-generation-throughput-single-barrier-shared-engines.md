# ADR 0034 — Generation throughput: one dedup barrier, one engine per process, a fleet that starts full (and the multi-process experiment)

**Status:** Accepted (2026-09-07). Measured on Dataflow with 10M rows per table. D8 was revised on 2026-09-08. D9 was amended on 2026-11-13 and is not yet confirmed on a controlled re-run.
**Design:** [where the time goes](../designs/2026-09-07-generation-throughput-where-time-goes.md). **Full text:** [this record at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0034-generation-throughput-single-barrier-shared-engines.md).
**Amends:** [ADR 0019](0019-rag-population-scoped-to-consumers.md) (when the embedder loads). [ADR 0030](0030-single-job-relational-generation.md) (launch topology). [ADR 0033](0033-pool-ladder-integrity-at-scale.md) (length ceiling).
**Keeps:** every fidelity, privacy and referential-integrity rule of ADRs [0020](0020-freetext-pools-as-persisted-artifact.md), [0023](0023-source-domain-pool-rejection.md), [0031](0031-joint-fk-key-draws.md) and [0032](0032-relationships-as-config.md).

## Context

A parent and a child table of 10M rows each took 93.8 minutes with cold stores and 86.1 minutes with warm ones. So the model was not the limit. The worker logs named five other causes:

| Cause | Measured |
|---|---|
| One Python process per worker | a batch of 10,000 rows took 26–29 s; four interpreters served 32 vCPUs |
| One engine per thread | 32 engine builds per table |
| Three full-row shuffles per table | 123 GB per job, 26 of 94 minutes |
| A fleet that starts small | 2 workers at launch, 4 only after about 4 minutes |
| Source values read over REST | 944,582 values at about 2,900 rows a second |

![Where the time of a 10M-row launch went, by phase](../designs/assets/throughput-where-time-went.png)

## Decision

| | Decision | Setting or milestone |
|---|---|---|
| D1 | Rows cross **one** full-row shuffle | `uniqueness_mode` |
| D2 | One engine per worker process, shared by its threads | `engine_shared` |
| D3 | The embedder loads on first use | `embedder_device` |
| D4 | Source values are read through the BigQuery Storage Read API | `source_values_arrow_fallback` |
| D5 | A large run starts at its worker ceiling | `initial_workers` |
| D6 | One SDK process per vCPU is safe to launch | `sdk_containers` |
| D7 | The length ceiling also applies to mask-gated columns | `freetext_pool_length_clamped` |
| D8 | At most two processes embed the cold RAG population | `rag_embed_shards` |
| D9 | A fleet sized by hand keeps its size | `autoscaling` |

**D1 — `uniqueness_mode=exact` runs one barrier.** Rows are keyed by digest and packed as value tuples. The primary-key and identity rules are resolved from small key-only groups, passed as side inputs. The survivor of a collision is the row with the smallest digest, so the result is deterministic. `exact_chained` keeps the old three-step chain for comparison. A table driven by its parent uses `driven_uniqueness_mode`, `streaming` by default.

**D2 — One engine per process.** The key is engine, run, landing table and reference digest. The first DoFn builds the engine and the others wait for it. The last holder tears it down, together with its `ModelClient`. A failed build is never shared.

**D3 — The embedder loads on first use.** A warm launch never embeds, so it loads no weights and opens no CUDA context beside vLLM.

**D4 — Source values use the Storage Read API.** On any failure the fetch falls back to rows, with a **fresh** query result, because a row iterator can be read only once. A permission error disables the Storage attempt for the rest of the process (`source_values_storage_api_disabled`). The worker service account needs `roles/bigquery.readSessionUser`.

**D5 — A large run starts at its ceiling.** `initial_workers` sets Beam's `num_workers`. An explicit Beam `--num_workers` wins.

**D6 — `sdk_containers=multi` is safe.** One process per worker starts the vLLM server: the one that binds a loopback port (`vllm_spawn_lock_acquired`). The others wait, then use that server ([ADR 0014](0014-vllm-model-client-owns-server.md)). A process that ends leaves the server running (`vllm_server_kept_alive`), because it cannot see who else uses it.

![With single, one Python process holds one engine; with multi, there is one process per vCPU, each with its own engine; both use one vLLM server on the GPU](../assets/diagrams/sdk-containers.svg)

| `sdk_containers` | Default in |
|---|---|
| `multi` | `generator.yaml` and the generation DAG, since 2026-10-11 |
| `single` | the personal-GCP tiers (`public_cloud/deploy/gcp/tiers.yaml`), except `R7m` |

**D7 — The length ceiling covers mask-gated columns.** ADR 0033 applied it to prose only, and one 35-character column received values of 48 characters.

**D8 (rev. 2) — The cold population embed is bounded.** Rev. 1 moved the embeds to the CPU. That starved the model pull and the vLLM start on the same machine. Rev. 2 keeps them on the GPU, in at most `rag_embed_shards` groups (2). The pool branch waits for them (`AwaitRagPopulation`), so vLLM starts on a free card. The launcher also sets `max_cache_memory_usage_mb` to 512 when it is unset.

**D9 — A fleet sized by hand keeps its size.** Without this rule the autoscaler shrank a fleet of 4 to 1 or 2 workers between the parent and the child table. That cost about 4 minutes per job.

| `autoscaling` | Effect |
|---|---|
| `auto` (default) | pins the fleet when `initial_workers` is given |
| `fixed` | pins the fleet, and refuses to launch without `initial_workers` |
| `throughput` | leaves Dataflow's autoscaling unbounded |

*D9 amended 2026-11-13: the pin is a bounded autoscaler, not `NONE`.* A fleet of N runs `THROUGHPUT_BASED` with `max_num_workers=N` and the service option `min_num_workers=N` ([Horizontal Autoscaling](https://docs.cloud.google.com/dataflow/docs/horizontal-autoscaling)). An explicit Beam `--autoscaling_algorithm` wins over all of it.

The reason is the teardown. One job on `NONE` stayed *Running* for 20 min 02 s after its last stage, because the service stopped only 2 of its 4 VMs. Two autoscaled jobs ended in 2 min 14 s and 1 min 33 s. This is one launch. The next one must show two things: the pool drains from N to 0 at the end, and it never drops below N before that. If the floor holds VMs at the end, launch with `--autoscaling throughput`.

## Acceptance evidence

Launches of the same two tables, 10M rows each, all with `initial_workers` empty:

| | Before (R6 cold) | R7 `single` | R7 `multi` | `multi`, pools rebuilt | `multi` cold, CPU embeds (D8 rev. 1) |
|---|---|---|---|---|---|
| Wall time | 93.8 min | ≈ 76.5 min | ≈ 50.5 min | ≈ 52.5 min | 56.9 min |
| Generation, parent / child | 23.5 / 19.2 min | 21.5 / 14.9 | 10.4 / 6.7 | 12.2 / 8.9 | ≈ 6 / ≈ 11 |
| Batch of 10,000 rows | 26–29 s | 26–29 s | 5.6–6.7 s | 6.6 s | not exported |
| Dedup and load, parent / child | 14.0 / 12.2 min | 7.8 / 6.5 | 3.4 / 3.0 | 7.5 (both) | 8.2 (both) |
| Population embed | — | — | 2.9 min | warm | 15.4 min |
| vLLM start | 226 s | 190 s | 344 s | 183 s | 598.7 s |
| Engine builds per table | 32 | 4 | one per process | one per process | one per process |

Primary keys stayed unique and no run had an orphan row. Every source-value fetch of the two R7 launches failed. The amended D4 fixed it, and the two later launches read every value.

## Consequences

- Generation uses every vCPU. The limit moves to the shuffle write and the BigQuery load.
- A pinned fleet bills all its workers through load and cleanup, which is minutes on a 10M-row run.
- Not measured: a cold `multi` launch with D8 rev. 2 and a pinned fleet together.
- Not changed: the launcher's start and the worker's boot, and the T4 memory that limits a pool ladder.

## Alternatives

- **NVIDIA MPS.** It shares one GPU between processes and [Google recommends it](https://docs.cloud.google.com/dataflow/docs/gpu/use-nvidia-mps) for `RunInference` with several model copies. This pipeline has one vLLM server per worker, reached over HTTP, so MPS has nothing to share. Reconsider it if one GPU ever holds two model processes.
- **`max_num_workers` alone for D9.** It stops growth, not shrinkage.
