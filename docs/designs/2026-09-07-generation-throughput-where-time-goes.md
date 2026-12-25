# Where the time of a 10M-row relational job goes

**Status:** Measured on Dataflow, 2026-08-29 to 2026-09-08. Evidence for [ADR 0034](../adr/0034-generation-throughput-single-barrier-shared-engines.md), which holds the decisions (D1 to D9) and the table of the five runs.
**Job:** a parent table (C_TABLE) and its child (A_TABLE), 10M rows each, in one job. Four `n1-highmem-8` workers with a T4, model `qwen3/4b-instruct-2507`.
**Page of:** the flag `uniqueness_mode` ([§3](#3-uniqueness-one-full-row-shuffle)).

## 1. A ceiling, not a regression

| Launch | Wall time |
| :-- | --: |
| 2026-08-26, [v0.1.0](../releases/v0.1.0/report.md) | 92.9 min |
| 2026-08-29, no stored pools (cold) | 93.8 min |
| 2026-08-29, stored pools (warm) | 86.1 min |

The warm launch started no vLLM server and still took 86 minutes. So the model is not the limit.

![Phases of the cold and the warm launch: CPU generation and the uniqueness shuffle dominate both](assets/throughput-where-time-went.png)

*Stored pools remove only the 8-minute pool branch. CPU generation and the shuffle are about 70 % of both jobs. The GPU worked for about 11 of 94 minutes, and four T4s were billed for 274 GPU-minutes.*

The rows of both launches were correct. Primary keys were unique, and a full join of the 10M child rows found 0 orphans. Samples of 10,000 rows held no full-row duplicate. One foreign-key column missed its statistics check, a known cost of the joint key draw ([ADR 0031](../adr/0031-joint-fk-key-draws.md)).

### 1a. Two gaps that are easy to misread

- **27.4 minutes before `fk_key_pool_capped`** is the child waiting for its parent to be generated and loaded. The key sample itself takes about 10 s.
- **A "generation stall" of 1,078.6 s** was `DoFn.setup()` reading source values. One column has 944,582 distinct values. Over REST they arrived at about 2,900 rows per second, which took 5.5 minutes.

### 1b. After the changes

![Five runs of the same job by phase: 93.8, 76.5, 50.5, 52.5 and 56.9 minutes](assets/throughput-evolution.png)

*One shuffle in place of three halved the uniqueness phase. One Python process per vCPU then halved generation. Start-up and the cold pool branch did not change.*

The last two runs were slower for two reasons:

- **The fleet shrank** to 1 or 2 workers between the parent and the child. No run had set `initial_workers`.
- **CPU embeds** in the run of 2026-09-08: 56 embedders on the CPU made the population stage take 15.4 minutes, against 2.9 on the GPU. They also slowed the model pull to 177.6 s (52.5 s before) and the vLLM start to 598.7 s.

The reference is a vLLM start without that contention: 183 s.

**Read the 2026-09-07 pair with care.** Every read of source values failed in it (107 and 459 attempts). The service account could not open a BigQuery read session, and the fallback read a used iterator. So the checks against source values were off in those two runs. The two later runs read all 944,582 values.

## 2. Generation: one interpreter per worker

![Rows per second in 2-minute steps: the first eight minutes of the first table run at a quarter of the steady rate](assets/throughput-generation-ramp.png)

*The first table ran at about 2,500 rows per second for eight minutes, until the two added workers were ready. The steady rate was about 10,500 rows per second for the parent and 12,000 for the child.*

With `sdk_containers=single`, a worker runs one Python process with eight threads. They share one interpreter lock:

- The first batch of 10,000 rows, alone on its worker, took 4.0 s. With eight threads each batch took 26 to 29 s.
- Four interpreters served 32 billed vCPUs.
- The two added workers arrived about 4 minutes into the stage, and were ready 3 to 5 minutes later.
- `SDK failed progress reporting` in the log is the same limit: the busy process cannot answer the runner.

![Setup seconds of 32 engine instances per table](assets/throughput-setup-cost.png)

*Each thread built its own engine: 32 builds per table, 2,940 thread-seconds cold and 2,824 warm on the parent table. The median was 75 s and the maximum 444 s, where one build alone takes 18 s.*

![Rows per second with one and with eight interpreters per worker](assets/throughput-gil-ceiling.png)

*Eight interpreters per worker gave three times the rate: 31,400 rows per second at four workers, against 10,500. The hatched bar is a linear projection, not a measurement.*

With one shared engine per process (`single`), a table needed 4 builds, and the median setup fell to 26 s.

## 3. Uniqueness: one full-row shuffle

![exact shuffles full rows once, exact_chained three times, and streaming never, because it counts duplicates and lands them](../assets/diagrams/uniqueness-modes.svg)

| `uniqueness_mode` | Duplicates | When rows land | Use it for |
| :-- | :-- | :-- | :-- |
| `exact` (default) | removed, one DLQ row each | after all rows are generated | every table with its own keys |
| `exact_chained` | removed, same counts | after three shuffles | comparison with old runs |
| `streaming` | **land**, and are counted | as they are generated | a child that its parent drives, without identity columns (`driven_uniqueness_mode`) |

![Shuffle volume of the chain, measured, and of one barrier, projected](assets/throughput-shuffle-barriers.png)

*The chain moved 123 GB per job through the shuffle and took 26 of 94 minutes. One barrier is projected at about 24 GB. That number is an estimate: the later runs exported no shuffle metric.*

**Why a shuffle at all.** Two equal rows can come from two workers, so something must bring them together. A side input alone would wait for all rows too, and would copy every key to every worker. `Distinct` and a stateful `DoFn` shuffle as well.

**What `exact` shuffles.** Each row crosses once, keyed by its digest and packed as a tuple. Primary keys and identities use small groups of key and digest. The row with the smallest digest survives.

**What `streaming` gives up.** Rows land before the blocker gate runs. A run over the budget is `FAILED_BLOCKER`, and its rows are already in the table. Launch it again with `--write_disposition=overwrite`.

**Why its gate is not weaker.** The duplicates are in the table, so counting landed rows would count them twice and lower the failure ratio. The gate uses the number of distinct rows plus the duplicates, which is the number generated. A row that repeats in full counts under both `row.duplicate` and `pk.duplicate`, so the count is an upper limit.

**Identity columns are unique by construction.** Their values are a hash of the run, the batch, the row and the column. The row digest leaves them out, or a repeated row would look new.

Code: [`dofns/uniqueness.py::EnforceUniqueness`](../../packages/sdfb-beam/src/sdfb_beam/dofns/uniqueness.py), [`pipeline.py::_gate_inputs`](../../packages/sdfb-beam/src/sdfb_beam/pipeline.py).

## 4. One engine per process

Threads can share an engine: each batch has its own random generator, and the lazy caches give the same result when two threads fill them. The set of emitted values is now one per process, so it catches more repeats.

A launch with stored pools never embeds, so it loads neither `transformers` nor the 130 MB of embedder weights.

## 5. One process per vCPU

`sdk_containers=multi` is the default in `generator.yaml` and in the DAG. The personal-GCP tiers keep `single`, except `R7m`.

![single: eight threads share one Python process and one engine; multi: eight processes with one engine each; both use one vLLM server](../assets/diagrams/sdk-containers.svg)

The `multi` runs of 2026-09-07 and 2026-09-08 showed one vLLM start per worker and no CUDA out-of-memory error. In the runs of 2026-09-07 a batch of 10,000 rows took 5.6 to 6.7 s. The cost is eight engine builds per worker in place of one.

Eight embedders on the GPU beside the first start delayed it to 344 s. ADR 0034 D8 therefore allows two, and vLLM waits for them.

## 6. What these changes do not touch

- **Start-up: 15 to 16 minutes.** The template launcher takes about 10 and the worker boot about 5. Both depend on the image size and the driver install.
- **T4 memory.** The server reduced its context from 8,192 to 4,288 tokens beside an 8 GB fp16 checkpoint. One pool of 512 values took 264.9 s. Four pools in parallel took 520 to 650 s each.
- **A prompt example of the wrong length.** One column's clause gave a 28-character example for 31-character values. Its pool stopped at 14 values after 5 rounds. The log names it: `prompt_constraint_example_off_format`.
- **`b2_library` pools** are shared in a process, but not stored between runs.

## 7. Not measured yet

A cold launch with `multi`, two GPU embedders and a pinned fleet together. Expected:

| Reading | Expected |
| :-- | :-- |
| `TotalShuffleDataProcessed` per job | at most 45 GB |
| Population stage | under 3 minutes, with at most two `embedder_device` lines |
| Model pull, vLLM start | under 60 s, and 180 to 200 s with no `vllm_unfittable_wait` |
| Workers between parent and child | never fewer than at the start |
| First 2-minute step of the parent | at least half the steady rate |

## Sources

Every number is in the `MEASURED` block of [`make_throughput_figures.py`](../../scripts/doc/make_throughput_figures.py) or in the worker logs. Run ids: `2026-08-29_07_33_36-13355700596190055276` (cold), `2026-08-29_09_49_17-12681434869969021419` (warm), `2026-09-07_05_04_25-2281175974286848139` (`single`), `2026-09-07_07_33_01-10181729754686044047` (`multi`), `2026-09-07_15_53_03-5022269583842232852`, `2026-09-08_01_28_40-16766915117990408687`.
The reasons for the uniqueness modes come from the [pipeline shape design](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-07-27-ws6-pipeline-shape.md) of 2026-07-27.
**Full text:** [this page at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-09-07-generation-throughput-where-time-goes.md).
