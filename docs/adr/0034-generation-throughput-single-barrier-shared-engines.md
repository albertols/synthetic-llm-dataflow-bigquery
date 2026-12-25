# ADR 0034 — Generation throughput: one dedup barrier, one engine per process, a fleet that starts full (and the multi-process experiment)

**Status:** Accepted (2026-09-07). Measured on Dataflow with 10M rows per table. D4 was amended on 2026-09-07. D8 was revised and D9 was added on 2026-09-08. D9 was amended on 2026-11-13 and is not yet confirmed on a controlled re-run.
**Design:** [where the time goes](../designs/2026-09-07-generation-throughput-where-time-goes.md). **Full text:** [this record at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0034-generation-throughput-single-barrier-shared-engines.md).
**Amends:** [ADR 0019](0019-rag-population-scoped-to-consumers.md) (when the embedder loads). [ADR 0030](0030-single-job-relational-generation.md) (launch topology). [ADR 0033](0033-pool-ladder-integrity-at-scale.md) (length ceiling).
**Keeps:** every fidelity, privacy and referential-integrity rule of ADRs [0020](0020-freetext-pools-as-persisted-artifact.md), [0023](0023-source-domain-pool-rejection.md), [0031](0031-joint-fk-key-draws.md) and [0032](0032-relationships-as-config.md).

## Context

A parent and a child table of 10M rows each took 93.8 minutes with cold stores and 86.1 minutes with warm ones (2026-08-29). The warm launch never started vLLM. So the model was not the limit: the GPU worked for about 11 of the 94 minutes. A launch three days earlier took 92.9 minutes, so this was a ceiling and not a regression.

The worker logs named five other causes:

| Cause | Measured |
|---|---|
| One Python process per worker | eight threads shared one interpreter lock. A batch of 10,000 rows took 26–29 s, and four interpreters served 32 vCPUs |
| One engine per thread | 32 engine builds per table, 2,940 thread-seconds on the parent. Each build waited on locks for state that another thread already held |
| Three full-row shuffles per table | 123 GB per job, 26 of 94 minutes, with `resource exhausted` retries and a harness restart in each phase |
| A fleet that starts small | 2 workers at launch, 4 only after about 4 minutes. The first 8 minutes ran at about 2,500 rows a second, against 10,500 later |
| Source values read over REST | 944,582 values at about 2,900 rows a second, inside `DoFn.setup()` |

![Where the time of a 10M-row launch went, by phase](../designs/assets/throughput-where-time-went.png)

The [design document](../designs/2026-09-07-generation-throughput-where-time-goes.md#1a-two-gaps-that-are-easy-to-misread) explains two gaps in the first report that looked like stalls and were not.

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

**D1 — `uniqueness_mode=exact` runs one barrier.** The old chain shuffled each full row three times: by digest, by primary key and by identity. Now rows are keyed by digest once and packed as value tuples. The primary-key and identity rules are resolved from small key-only groups, passed as side inputs.

- **Same verdicts.** The DLQ entries and the counts equal those of the chain.
- **Deterministic survivor.** The row with the smallest digest survives a collision. In the chain the survivor was arbitrary.
- **Comparison.** `exact_chained` keeps the old three-step chain.
- **Driven children.** A table driven by its parent uses `driven_uniqueness_mode`, `streaming` by default.
- **Volume.** The projection is about 24 GB per job if value tuples halve the bytes of a row, and about 44 GB if they do not. The later runs exported no shuffle metric, so neither number is confirmed.

**D2 — One engine per process.** The key is engine, run, landing table and reference digest. The first DoFn builds the engine and the others wait for it. The last holder tears it down, together with its `ModelClient`. A failed build is never shared. `b2_library` gains the same way: it had paid its CTGAN fit once per thread.

**D3 — The embedder loads on first use.** A warm launch never embeds, so it imports no `transformers`, loads no weights (130 MB) and opens no CUDA context beside vLLM. The cold path does not change.

**D4 — Source values use the Storage Read API.** The query and its cap do not change. On any failure the fetch falls back to rows. The first version of that fallback was broken, and the 2026-09-07 pair showed it:

1. The worker service account could not open a read session, so the Storage attempt failed with `PermissionDenied`.
2. The fallback then reused the same row iterator, which can be read only once: `Iterator has already started`.
3. All 107 fetches of one launch and all 459 of the other failed. The source-domain rejection of ADR 0023 and the pool sizes of ADR 0033 were inactive in both.
4. The pools stored by that pair were unfiltered. The preflight of the next launch found them (`pool_source_overlap`) and rebuilt them.

The amendment of the same day has two rules. The fallback takes a **fresh** query result. A permission error disables the Storage attempt for the rest of the process (`source_values_storage_api_disabled`), so each column does not pay a failed call. The worker service account needs `roles/bigquery.readSessionUser` for the fast path.

**D5 — A large run starts at its ceiling.** `initial_workers` sets Beam's `num_workers`. An explicit Beam `--num_workers` wins.

**D6 — `sdk_containers=multi` is safe.** One process per worker starts the vLLM server: the one that binds a loopback port (`vllm_spawn_lock_acquired`). The others wait, then use that server ([ADR 0014](0014-vllm-model-client-owns-server.md)). A port works as the lock because the SDK containers of a worker share the host network, but not a file system. A process that ends leaves the server running (`vllm_server_kept_alive`), because it cannot see who else uses it.

![With single, one Python process holds one engine; with multi, there is one process per vCPU, each with its own engine; both use one vLLM server on the GPU](../assets/diagrams/sdk-containers.svg)

| `sdk_containers` | Default in |
|---|---|
| `multi` | `generator.yaml` and the generation DAG, since 2026-10-11 |
| `single` | the personal-GCP tiers (`public_cloud/deploy/gcp/tiers.yaml`), except `R7m` |

`multi` began as an opt-in experiment, because no laptop can prove it. Three launches showed one server start per worker, no CUDA out-of-memory error, and three times the row rate at four workers. The owner made it the default on 2026-10-11, before the open launch under [Consequences](#consequences) had run.

**D7 — The length ceiling covers mask-gated columns.** ADR 0033 applied it to prose only, and one 35-character column received values of 48 characters. A mask gate collapses runs of characters, so it does not see length either.

**D8 (rev. 2) — The cold population embed is bounded.** The embedders and vLLM need the same GPU, and the embedders come first:

![Each worker has one GPU: the Beam processes embed on it first, then one vLLM server uses it for the pool requests](../assets/diagrams/worker-pool.svg)

*Drawn for an L4 worker. The launches below ran on `n1-highmem-8` with a T4, which has the same layout.*

| Version | Where the population embeds | What happened with `multi` |
|---|---|---|
| Before D8 | on the GPU, in each SDK process | eight CUDA contexts per worker beside the vLLM start. vLLM waited 8 × 20 s for memory and was ready after 344 s, against 190 s with `single` |
| Rev. 1, 2026-09-07 | on the CPU | 56 embedders starved the machine. The stage took 15.4 min instead of 2.9, the model pull 177.6 s instead of 52.5, and the vLLM start 598.7 s |
| Rev. 2, 2026-09-08 | on the GPU, in at most `rag_embed_shards` groups (2) | not measured yet |

In rev. 2 the pool branch also waits for the embeds (`AwaitRagPopulation`), so vLLM starts on a free card. The launcher also sets `max_cache_memory_usage_mb` to 512 when it is unset. With Beam's default, the read side of D1 fetched its side inputs again for each bundle: 62 reads cost 60 seconds.

**D9 — A fleet sized by hand keeps its size.** The two launches after the first pair grew from 1 to 4 workers for the parent. They shrank to 1 or 2 during its load and the pool phase of the child, then started machines again. That cost about 4 minutes per job.

| `autoscaling` | Effect |
|---|---|
| `auto` (default) | pins the fleet when `initial_workers` is given |
| `fixed` | pins the fleet, and refuses to launch without `initial_workers` |
| `throughput` | leaves Dataflow's autoscaling unbounded |

*D9 amended 2026-11-13: the pin is a bounded autoscaler, not `NONE`.* A fleet of N runs `THROUGHPUT_BASED` with `max_num_workers=N` and the service option `min_num_workers=N` ([Horizontal Autoscaling](https://docs.cloud.google.com/dataflow/docs/horizontal-autoscaling)). N is the fleet that the job starts with. An explicit Beam `--autoscaling_algorithm` wins over all of it, and an explicit maximum or minimum is kept.

The reason is the teardown:

| Autoscaling | After the last stage |
|---|---|
| `NONE`, one job | *Running* for another 20 min 02 s. The service stopped only 2 of its 4 VMs, and the other two idled with their GPUs until a timeout. The chained evaluation waited too |
| `THROUGHPUT_BASED`, two jobs of the same campaign | drained in 2 min 14 s and 1 min 33 s |

- **Why a service option.** Beam 2.76 has no option for a minimum. The `min-num-workers` flag of [`gcloud dataflow jobs update-options`](https://docs.cloud.google.com/sdk/gcloud/reference/dataflow/jobs/update-options) is for streaming jobs only.
- **What the record shows.** The generation record holds `THROUGHPUT_BASED` and `max_num_workers`, but not the minimum.
- **What is open.** The evidence is one stuck launch. The next one must show two things: the pool drains from N to 0 at the end, and it never drops below N before that. If the floor holds VMs at the end, launch with `--autoscaling throughput` and accept the dips.

## Acceptance evidence

Launches of the same two tables, 10M rows each, all with `initial_workers` empty:

| | Before (R6 cold) | R7 `single` | R7 `multi` | `multi`, pools rebuilt | `multi` cold, CPU embeds (D8 rev. 1) |
|---|---|---|---|---|---|
| Wall time | 93.8 min | ≈ 76.5 min | ≈ 50.5 min | ≈ 52.5 min | 56.9 min |
| Generation, parent / child | 23.5 / 19.2 min | 21.5 / 14.9 | 10.4 / 6.7 | 12.2 / 8.9 | ≈ 6 / ≈ 11 |
| Batch of 10,000 rows | 26–29 s | 26–29 s | 5.6–6.7 s | 6.6 s | not exported |
| Dedup and load, parent / child | 14.0 / 12.2 min | 7.8 / 6.5 | 3.4 / 3.0 | 7.5 (both) | 8.2 (both) |
| Cold pool branch | 7.9 min | 10.1 | 12.9 | 9.7 | 14.2 |
| Population embed | — | — | 2.9 min | warm | 15.4 min |
| Model pull | — | — | — | 52.5 s | 177.6 s |
| vLLM start | 226 s | 190 s | 344 s | 183 s | 598.7 s |
| Engine builds per table | 32 | 4 | one per process | one per process | one per process |
| Workers | 2, then 4 | 1, then 4 | 1, 2, then 4 | 1, 4, dip to 2 | 1, 4, dip to 1 |
| Source-value fetches | read over REST | 107 of 107 failed | 459 of 459 failed | all read | all read |

- Primary keys stayed unique and no run had an orphan row. The rows of the R7 pair need the `copy_ratio` probe before they count as clean (D4).
- In the two later launches the role of D4 was still missing. The Storage attempt failed once per process, and the fallback read all 944,582 values, in 22 s on the cold launch.
- The CPU embeds explain the gap between 56.9 minutes and an estimated 45 for a cold launch.

## Consequences

- Generation uses every vCPU. The limit moves to the shuffle write and the BigQuery load.
- A pinned fleet bills all its workers through load and cleanup, which is minutes on a 10M-row run.
- **Not measured:** a cold `multi` launch with D8 rev. 2 and a pinned fleet together. The estimate is 44 to 46 minutes. The [design document](../designs/2026-09-07-generation-throughput-where-time-goes.md#7-not-measured-yet) lists the readings to expect.
- **Not changed:** the launcher's start (about 10 minutes) and the worker's boot (about 5), which depend on the image. The T4 memory still limits a pool ladder.

## Alternatives

- **[NVIDIA MPS](https://docs.cloud.google.com/dataflow/docs/gpu/use-nvidia-mps).** It shares one GPU between processes, and Google recommends it for `RunInference` with several model copies. This pipeline has one vLLM server per worker, reached over HTTP. The only other GPU users are the embedders, and D8 ends them before vLLM starts. MPS would add a control daemon and would not give the pool ladders more memory. It also forbids `sdk_containers=single`. Reconsider it if one GPU ever holds two model processes, such as two vLLM replicas for parallel ladders.
- **`max_num_workers` alone for D9.** It stops growth, not shrinkage.
