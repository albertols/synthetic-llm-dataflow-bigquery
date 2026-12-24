---
title: "LLM and Statistical Synthetic Data with Dataflow — Part 3: the common runtime — one worker pool, a CPU/GPU split, and vLLM inside the DoFn"
series_index: 3
sources:
  - docs/adr/0014-vllm-model-client-owns-server.md
  - docs/adr/0018-parallel-batched-freetext-pools.md
  - docs/adr/0019-rag-population-scoped-to-consumers.md
  - docs/adr/0020-freetext-pools-as-persisted-artifact.md
  - docs/adr/0028-constraint-router-relational-plan.md
  - docs/adr/0030-single-job-relational-generation.md
  - docs/adr/0033-pool-ladder-integrity-at-scale.md
  - docs/adr/0034-generation-throughput-single-barrier-shared-engines.md
  - docs/adr/0050-llm-requests-sized-and-observable.md
  - docs/adr/0055-serving-compatibility-registry.md
  - docs/designs/2026-09-07-generation-throughput-where-time-goes.md
  - docs/RUN_PLAYBOOK.md
  - config/models.yml
  - packages/sdfb-core/src/sdfb_core/compatibility/registry.yaml
  - packages/sdfb-beam/src/sdfb_beam/handlers/vllm_client.py
figures:
  - docs/assets/diagrams/worker-pool.svg
  - docs/assets/diagrams/run-sequence.svg
  - docs/designs/assets/throughput-where-time-went.png
  - docs/designs/assets/vllm-serving-gpu-minutes.png
  - docs/assets/diagrams/vllm-start-sequence.svg
  - docs/designs/assets/ws5-cost-anatomy.png
  - docs/designs/assets/vllm-serving-engine-stats.png
  - docs/designs/assets/vllm-serving-kv-budget.png
  - docs/assets/diagrams/pool-checks.svg
  - docs/assets/diagrams/sdk-containers.svg
  - docs/designs/assets/throughput-gil-ceiling.png
  - docs/designs/assets/throughput-setup-cost.png
  - docs/designs/assets/throughput-evolution.png
  - docs/designs/assets/vllm-serving-ignition.png
  - docs/designs/assets/ws6-run-timeline.png
  - docs/designs/assets/throughput-shuffle-barriers.png
  - docs/assets/diagrams/vllm-request-path.svg
medium_url: null
status: Draft
synced_at_commit: 0c15757
---

# LLM and Statistical Synthetic Data with Dataflow — Part 3: the common runtime — one worker pool, a CPU/GPU split, and vLLM inside the DoFn

*Self-hosted LLM generation on Apache Beam, Dataflow and BigQuery. This is Part 3
of the series behind the Apache Beam Summit 2025 session "Building Banking
Synthetic Data for a Lakehouse with Gemma".*

[Part 2](02-type-system-freetext-resolution.md) ended with what looks like a paradox. A
relational run with 10M rows per table billed four T4s for 93 minutes. It used the LLM for
about eight of them. This part is about the machine behind that shape. It has one Dataflow worker
pool, a split between CPU and GPU, and a vLLM server *inside* a Beam DoFn. I
also tell how the same job went from 94 minutes to 50, on the same fleet, without a change on
the GPU side.

The short version: **the GPU works at the start of each worker and then stops. The rest is
CPU, Dataflow Shuffle and BigQuery.** Three things halved the job: more interpreters per worker, fewer
shuffle barriers per table, and a fleet that starts full.

As in Part 2, **the run showed** marks a measurement from a named run, and **the code now** says what
exists because of it. **Concept** marks a figure that teaches. This article is about `b1_rag` and
`b2_library`. The opt-in third engine, which fine-tunes a model that writes every
row, uses the GPU all the way through.

## One worker pool, split by stage

*One pool of identical GPU workers runs every stage. The GPU works at the start of each
worker, and the runner decides how many processes use the CPU:*

![Each identical worker has Beam processes that run every stage, one vLLM server that they share, and one NVIDIA L4 GPU that is idle after the pools](../assets/diagrams/worker-pool.svg)

A Dataflow batch job has one worker pool. So the question is not which machines have a
GPU. It is which stages use it, and for how long:

- **The LLM runs O(1) times per column.** The job builds a pool of values once, stores it, and
  draws from it. Cell-by-cell generation is four orders of magnitude slower
  ([Yang et al. 2025](https://arxiv.org/abs/2507.19334)).
- **Everything per row is NumPy.** That covers numbers, categories, identifiers and foreign
  keys.
- **The embedder picks eight example values per column,** once per pool build.

So the GPU has two jobs, both before the first row: embed the reference values, and run the
pool requests. On a warm run it has none.

*The launcher decides, the GPU writes the pools, the CPU generates and validates, and
BigQuery loads:*

![The launcher reads the sample and plans; the GPU embeds and writes pool values only when nothing is stored; the worker CPU generates, checks and loads the rows](../assets/diagrams/run-sequence.svg)

The launcher needs no GPU. It reads the sample, profiles the columns and plans the
routes. When no column needs the LLM, the workers log `llm_route_unused`, and a CPU-only pool can
serve the next run. Child tables repeat the worker half in the same job, from the landed keys
of their parents. All the tables share one boot and one vLLM server per worker.

*A warm run saves only the 8-minute pool phase. CPU generation and the shuffle barriers
are about 70 % of both jobs. The GPU served the pools for about 11 of the cold job's
94 minutes:*

![Where time went](../designs/assets/throughput-where-time-went.png)

**The run showed** this on a pair from 2026-08-29: a cold relational run with 10M rows
per table, and a warm one right after it. Both were clean, with 0 orphans in 10M child rows. The
cold run took 93.8 minutes. The warm one never started vLLM and still took 86.

*The GPU was busy for 11 of the 274 minutes billed cold, and 0 of 272 warm. The
LLM cost is O(1) per column, and the GPU bill is O(wall time):*

![GPU busy vs billed](../designs/assets/vllm-serving-gpu-minutes.png)

The trade-off is plain: one pool bills the GPU during the CPU phases. A second, CPU-only
job for generation would pay the 15-minute launch again. So we
[deferred it](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/master/docs/adr/0030-single-job-relational-generation.md) and
made the CPU side faster instead.

## vLLM inside the DoFn: a server the client owns

Beam has vLLM model handlers for `RunInference`
([documentation](https://beam.apache.org/releases/pydoc/current/apache_beam.ml.inference.vllm_inference.html)).
This pipeline started with them and
[moved away](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/master/docs/adr/0014-vllm-model-client-owns-server.md) because of its shape. `RunInference`
transforms a `PCollection` of prompts, and this pipeline has none. Its engines
call the model **synchronously**, inside `DoFn.setup()`, a few times per column. So a
`VLLMModelClient` owns a vLLM server as a subprocess and talks to it over loopback HTTP. The
useful parts of vLLM are all still there.

*The first model call on a worker copies the weights and starts one vLLM server. Every later
call uses that server. A run with stored pools never gets here:*

![The client looks for a ready server; if there is none, it copies the weights, checks the GPU, starts the server and waits; then it sends the chat request](../assets/diagrams/vllm-start-sequence.svg)

The start of the server is where the engineering is:

- **Lazy.** The first real LLM call starts it. A run with no LLM column never pays.
- **Serialized twice.** A lock admits one starter per process, and a mutex on a loopback port
  admits one per worker. The others poll the server and use it (`vllm_reuse`).
- **Measured.** The client reads the model's configuration and the free GPU memory. From
  them it sets the memory share, at most 0.85, and the context length
  (`vllm_max_model_len_clamped`). If not even 4,096 tokens fit, it waits 20 s and measures again, up to
  twelve times (`vllm_unfittable_wait`).
- **Refused early.** A model that a GPU cannot serve raises `ModelGpuIncompatibleError` before the
  start. After three failed starts in a row, the process stops trying.
- **A lost race is a reuse.** If the port is taken by a healthy server, the client
  uses that server (`vllm_spawn_lost_race`).
- **Counted.** With one process per worker, the last client to leave stops the server. With several, no
  client can see the others, so the server stays up until the VM goes
  (`vllm_server_kept_alive`).
- **Local only.** The server binds `127.0.0.1:8000`. The weights come from Cloud Storage to
  local SSD, once per worker. No prompt leaves the VM.

Each bullet comes from a failure. The most expensive one has a figure:

*In the first 1M-row run, workers built the same pools 108 times, 36 per
column, for 19.1 GPU-hours of identical LLM service. The last pool finished at minute 64 of 68:*

![Cost anatomy](../designs/assets/ws5-cost-anatomy.png)

**The run showed** that each process rebuilt the pools, and autoscaling kept adding processes. A
later run, on 2026-07-26, added a retry cascade. Three starts raced for one port in 72
seconds. The losers crashed `setup()`, and Dataflow retried in the *same* process. The
retry's embedder found 2.8 MiB free on the card. The result was 4 failed starts, 11 setup retries and
12 out-of-memory errors.

**The code now** stores the pools per reference digest, and no generate bundle starts before
they are readable (`AwaitFreeTextPools`). The embedder uses the GPU only if 512 MiB is free.

## What the engine does with a request

A request is one chat completion with a JSON schema, several lists per call, and pinned sampling
parameters. We pin them because the checkpoint's `generation_config.json` had silently set
`top_k=20, top_p=0.8`. That made the model repeat its examples at every temperature.

vLLM serves a request in two phases:

- **Prefill** reads the prompt into the KV cache. Its cost is the length of the prompt.
- **Decode** writes one token per step for each sequence. vLLM batches all the sequences in
  flight into each step, so tokens per second grow with concurrency.

The prompt of a column is byte-identical in every round. vLLM's
[automatic prefix caching](https://docs.vllm.ai/en/stable/design/prefix_caching/) therefore serves
every round after the first from the cache.

*With 28 requests in flight, one T4 sustained 225 to 294 generated tokens/s. The KV cache
never passed 38 %, and the prefix cache hit rate rose from 74 % to 94 % in ten minutes:*

![vLLM engine stats](../designs/assets/vllm-serving-engine-stats.png)

**The run showed** three things. These are vLLM's own statistics from one worker of a three-table run
on 2026-08-22:

- **The prompts are paid once.** The first window read 228 prompt tokens/s, and no later
  one passed 21. After that, a round costs its decode time.
- **Concurrency makes it affordable.** 28 requests gave about 250 tokens/s, and four gave
  about 75. So the ladders of a job run together.
- **The prefix is shared across columns too.** An earlier prompt named the column in its *first*
  sentence, so columns could not share the cache. Now the static part comes first.

In that run each ladder asked for four lists per round. Today a round asks for as many as the pool still needs,
and a worker's ladders share an allowance of 24 sequences
([ADR 0050](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/master/docs/adr/0050-llm-requests-sized-and-observable.md)). On a laptop, 72
sequences overfilled the KV cache and saved no time. The right number for an L4 is still to be measured.

What is the KV budget? PagedAttention ([Kwon et al. 2023](https://arxiv.org/abs/2309.06180)) stores
the cache in fixed-size blocks. Free memory therefore turns linearly into tokens of context, and the client can
do the arithmetic before it starts the server:

*Every GiB that another process holds at the start costs about 7,300 tokens of
context. On a free T4, Qwen3-4B in fp16 fits its 8,192-token request:*

![KV budget](../designs/assets/vllm-serving-kv-budget.png)

**Concept, with one measured marker.** On the left is the memory of a free T4: the 0.85 cap, the
weights, vLLM's own overhead, and the rest for KV. That overhead measured about 0.94 GiB, and the client budgets 1.25.
At 144 KiB per token, about 30k tokens fit. vLLM's startup line agrees with 29,344.
On the right, the marker is the cold run above. Embedders still held part of the card, so
the client lowered 8,192 to 4,288. A 4-bit checkpoint would move this figure most, because it
takes about 5 GB off the weights.

## Guardrails on the LLM route

A hallucination here is not a wrong fact, because nobody asks this LLM for facts. It is an
**off-format value** or a **copy of a real value**. The second is the extraction risk of
[Carlini et al. 2021](https://arxiv.org/abs/2012.07805). Deterministic code catches
both, and no LLM judges another.

*Two rails bound what the decoder can write and what the pool can hold. Every
candidate passes the same stations in order:*

![The decoder can only write the JSON schema and the pattern; then each value is cut to the width, checked for format and checked against the source before it enters the pool](../assets/diagrams/pool-checks.svg)

- **The decoder rail** is vLLM's structured output
  ([Willard & Louf 2023](https://arxiv.org/abs/2307.09702),
  [xgrammar](https://arxiv.org/abs/2411.15100)). It compiles the JSON schema, and the column's
  `pattern`, into a mask for every decode step. In one measured run, columns with a pattern gave no
  off-format value. The same intent in prose leaked twelve.
- **The pipeline rail** is the rejection set. It holds the sample, the column's source domain up to
  1M distinct values, and the examples of the constraint.

After the rails, each generated row passes the checks for foreign keys, records, batches and
uniqueness. The blocker gate then compares the share of rejects with a budget. The job does not
count landed copies: a probe after the run does (`freetext.copy_fraction`). The stations of the
pool are in Part 2.

## Parallelism: cores, threads, processes, and one GIL

This section halved the job, and it starts with Python. Dataflow starts one SDK process per
vCPU by default. We had pinned one per worker, because each process ran its own setup: its own weights, vLLM
start and embedding. That fixed the GPU and created a ceiling: eight threads on one
[GIL](https://docs.python.org/3/glossary.html#term-global-interpreter-lock).

*`single` runs one interpreter per worker. `multi` runs one per vCPU, and a port mutex lets
one of them start the vLLM server that all of them share:*

![With single, one Python process holds one engine; with multi, there is one process per vCPU, each with its own engine; both use one vLLM server on the GPU](../assets/diagrams/sdk-containers.svg)

*One interpreter per worker bounded generation. Eight measured 3× the fleet
rate at four workers. The hatched bar is the linear 8× projection:*

![GIL ceiling](../designs/assets/throughput-gil-ceiling.png)

**The run showed** a batch of 10k rows at 26 to 29 s with eight threads, and 4 s alone. The fleet
reached about 10.5k rows/s. On 2026-09-07 the same job with `sdk_containers=multi` took 5.6 to 6.7 s
per batch. It reached 31.4k rows/s in the one interval with four workers up. Each worker started
vLLM exactly once. `multi` is now the default.

*Thirty-two engine builds per table, from four workers with eight threads each, cost 2,940
thread-seconds. One build alone costs 18 seconds:*

![Setup cost](../designs/assets/throughput-setup-cost.png)

**The run showed** that every DoFn instance built its own engine, with its index, pools and source
domains. **The code now** builds one engine per process and shares it (`engine_shared holders=8`). With
one process per worker, a table needs 4 builds instead of 32. With `multi`, it needs eight per
worker.

NVIDIA MPS would let several processes share one GPU context. We did not adopt it, because one
vLLM server per card already serves every process over HTTP.

## Starting full, staying full

*Five runs of one job: 93.8, 76.5, 50.5, 52.5 and 56.9 minutes. One shuffle barrier instead of
three halved the deduplication, and more processes halved the generation. Then the
autoscaler and CPU embedding gave minutes back:*

![Evolution](../designs/assets/throughput-evolution.png)

**The run showed** two problems. With no initial size, Dataflow's
[autoscaler](https://docs.cloud.google.com/dataflow/docs/horizontal-autoscaling) starts small. It also drops workers
while the parent loads and the child's pools build. One table ran its first eight minutes at a
quarter of its steady rate. And on 09-08, 56 embedders on the CPUs starved the copy of the model
and the start of vLLM.

*The same 7.5 GB checkpoint started in 183 s on a free card and in 599 s beside 56 CPU embedders:*

![Ignition](../designs/assets/vllm-serving-ignition.png)

**The code now** has two parameters for the fleet:

- **`initial_workers`** starts a scale run at its worker ceiling.
- **`autoscaling`** is `auto`, `throughput` or `fixed`. `auto` turns the autoscaler off when
  `initial_workers` is set. `fixed` refuses to launch without it.

The price is a full fleet during the load, which is minutes on a 10M-row run. The embedding also stays
on the GPU, in at most two processes per job, and the pools wait for it.

## After the GPU: uniqueness, the DLQ, and load jobs

*Only 26 of 53 minutes generated rows. Each idle band is a wave of workers that builds pools
again. Nothing landed until the barrier released:*

![WS6 run timeline](../designs/assets/ws6-run-timeline.png)

**The run showed** the missing pool store again, and something structural. The uniqueness check used three
`GroupByKey`s over full rows. In a batch job, a `GroupByKey` gives no output until all its
input has arrived.

*One barrier instead of three: six full-row passes per table become two. The shuffle goes
from 123 GB measured to a projected 24 GB per job:*

![Shuffle barriers](../designs/assets/throughput-shuffle-barriers.png)

**The code now** has three modes:

| `uniqueness_mode` | Barrier | Duplicates |
|---|---|---|
| `exact` (default) | one full-row shuffle; keys resolved from side inputs | removed, and sent to the DLQ |
| `exact_chained` | the old chain of three | the same result with about 3× the shuffle; for comparison only |
| `streaming` | none: rows land as they are generated | they land; the job counts them for the gate |

Child tables default to `streaming`: the generator makes their keys unique, and the job
measures it. On the measured pair, the
chain took 26 of 94 minutes. The single barrier halved that phase on the next run.

Two conventions never changed:

- **The DLQ.** Every check sends its rejects to a **tagged output** with the rule, the error
  and the row. The gate runs *after* the load jobs commit, so a failed run still has its summary row.
- **Load jobs, never streaming inserts.** They are cheaper for a batch. And you can delete the rows
  at once, which a streaming buffer does not allow.

## Accelerators, models, machine types, dtypes

A registry holds what each GPU can serve
([ADR 0055](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/master/docs/adr/0055-serving-compatibility-registry.md)). The launcher never
replaces your model. If the model cannot run as asked, the precision, the context or the GPU changes, and the
launch says so (`serving_adjusted`).

| `gpu` | Machine and card | Compute capability | Precision | Notes |
|---|---|---|---|---|
| `l4` (default) | `g2-standard-8`, NVIDIA L4, 22.5 GiB | 8.9 | bf16 | serves Qwen and Gemma |
| `t4` | `n1-standard-8`, NVIDIA T4, 15 GiB | 7.5 | fp16 | every cloud GPU measurement in this article; no Gemma |
| `a100` | `a2-highgpu-1g`, NVIDIA A100, 40 GiB | 8.0 | bf16 | fine-tuning for the third engine |

- **Precision follows the card.** bf16 needs compute capability 8.0. Qwen is safe in fp16, so a T4
  serves it. Gemma writes empty output in fp16, and its attention heads exceed a T4's shared
  memory. Quantization does not change that.
- **Context is capped.** Qwen3-4B's full context would need a 36 GiB KV cache. The default is
  8,192 tokens.
- **Weights never come from a hub.** The container sets `HF_HUB_OFFLINE=1`.
- **One image, two roles.** The Flex Template launcher and the workers run the same container, with
  Beam 2.76.0 and vLLM 0.26.0. Dataflow installs the GPU driver.
- **Machine size is CPU headroom.** `g2-standard-4` and `-8` both have one L4. The larger one
  helps the CPU stages.

## Optimizations assessed — and where each one sits

*What we adopted acts in three places of a request: the prefix, the memory and the grammar.
The table has the rest. Each technique that we declined has a trigger to look again:*

![A prompt with the same bytes every round goes through a prefill with a prefix cache, a KV cache sized from free GPU memory, and a decode with a grammar and batched lists](../assets/diagrams/vllm-request-path.svg)

| Technique | Here | Verdict, or the trigger to look again |
|---|---|---|
| Automatic prefix caching | hit rate 74 to 94 % | adopted: keep the static part of the prompt first |
| Structured outputs | no off-format value with a pattern | adopted |
| PagedAttention, continuous batching | the KV cache peaked at 38 % | used, not tuned |
| Memory share and context from free memory | the start survives a shared card | adopted, in our client |
| [LMCache](https://docs.lmcache.ai/) (KV cache outside the GPU) | the active KV cache fits the card | not adopted; when the prefixes of many tables exceed it |
| [TurboQuant](https://arxiv.org/abs/2504.19874) (approximate vector search) | exact search costs seconds per job | not adopted; at 50k vectors per query |
| [NVIDIA MPS](https://docs.cloud.google.com/dataflow/docs/gpu/use-nvidia-mps) | one server per card | not adopted; with a second model per card |
| 4-bit AWQ checkpoint | about 5 GB less weights on a T4 | next |
| n-gram [speculative decoding](https://docs.vllm.ai/en/latest/features/speculative_decoding.html) | lists of similar strings repeat tokens | untested, and worth a run |
| FP8 KV cache | needs an L4-class card | when the budget binds |
| LoRA adapters | the third engine serves its fine-tuned adapters this way | adopted for that engine only |
| Chunked or split prefill, tensor parallel | short prompts and one card | no pressure |

## Observability and SLOs — what to watch (a proposal)

The project has no serving dashboard. These signals already exist in the worker logs and in BigQuery, and a
serving SLO could use them:

| Signal | Source today | Candidate SLO on a T4 |
|---|---|---|
| time to start vLLM | `model_client_setup_start` to `vllm_ready` | ≤ 200 s on a free card |
| cost of a pool | `freetext_pool_built seconds=` | p95 ≤ 300 s for 512 values |
| prefix hits, KV use, waiting requests | vLLM's log line and `/metrics` | hits ≥ 80 % after round 2, KV < 50 %, none waiting |
| GPU busy over billed | `TotalGpuTime` against the pool spans | 0 when warm |
| generate rate, engine builds | `batch_done`, `engine_shared` | first interval within 2× of the steady rate |
| fleet shape | workers that start late | none with a fixed fleet |
| duplicates and orphans | `validation_runs.dlq_by_rule` | the gate already checks duplicates |

To turn these into alerts, export log-based metrics to Cloud Monitoring, or scrape `/metrics`.

## What carries to your next pipeline

If you put an open-weight model on Dataflow, take this checklist:

- **Throughput** is a CPU question until the GPU is full. Decide what runs per element and what runs O(1).
  Then decide the processes per worker. Then build heavy state once per process.
- **Latency** is decode length divided by the gain from batching. Keep the static part of the prompt
  first. Ask for lists, not items.
- **Cost** is wall time times the card. Do the GPU work first, skip it on a warm run, and compare busy
  with billed time. Below 10 % busy, a faster GPU does not help.
- **Correctness under retries** is what nobody plans for. A retry lands in the same process. Every
  resource on the GPU needs a count, a reuse check and a measured budget.
- **If your workload is inference per element, use `RunInference`.** Beam's handlers batch per bundle, and
  that is the right shape for a classifier or a judge.

### Two more lessons

| The run showed | The code now |
|---|---|
| 3 starts raced for one port; 4 failures, 11 setup retries, 12 out-of-memory errors | a lost race is a reuse, and three failures in a row stop the attempts |
| 56 CPU embedders, 599 s to start vLLM | two embedding processes per job, and the pools wait for them |

## What to remember

1. **One pool, split by stage.** The GPU works before the first row. The rest is CPU, Shuffle and
   BigQuery.
2. **The client owns the vLLM server.** The engineering is in how it starts, shares and stops.
3. **The pools are bound by decode.** The cache makes later rounds cheap, and concurrency makes
   decode affordable.
4. **The GIL was the ceiling.** Eight interpreters per worker tripled the rate.
5. **Start full and stay full.**
6. **One barrier, tagged rejects, load jobs.**
7. **Precision follows the card,** and context follows free memory.

## Where this goes next

[Part 4](04-b1-rag-deep-dive.md) opens the retrieval of `b1_rag`: the embedder, the chunks, exact
search, and why the examples are typical values and not lookalikes. Part 8 returns to these numbers with the
fidelity math.

Would you place one of these knobs differently? Say so in the comments. Three experiments are open: n-gram
speculative decoding, the 4-bit checkpoint, and an L4 campaign.

## References

**Serving and decoding**

- Kwon et al. — *Efficient
  Memory Management for Large Language Model Serving with
  PagedAttention*, SOSP 2023 — [arXiv 2309.06180](https://arxiv.org/abs/2309.06180).
- vLLM — [automatic prefix caching: design](https://docs.vllm.ai/en/stable/design/prefix_caching/)
  · [structured outputs](https://docs.vllm.ai/en/latest/features/structured_outputs.html)
  · [speculative decoding](https://docs.vllm.ai/en/latest/features/speculative_decoding.html).
- Willard & Louf — *Efficient Guided Generation for Large Language
  Models*, 2023 — [arXiv 2307.09702](https://arxiv.org/abs/2307.09702);
  Dong, Chen, Guo et al. — *XGrammar: Flexible and Efficient Structured
  Generation Engine for Large Language Models*, 2024 —
  [arXiv 2411.15100](https://arxiv.org/abs/2411.15100).
- LMCache — [documentation](https://docs.lmcache.ai/). Zandieh, Daliri,
  Hadian, Mirrokni — *TurboQuant: Online Vector Quantization with
  Near-optimal Distortion Rate*, 2025 —
  [arXiv 2504.19874](https://arxiv.org/abs/2504.19874).
- Python — [global interpreter lock](https://docs.python.org/3/glossary.html#term-global-interpreter-lock).

**Apache Beam and Dataflow**

- Apache Beam — [ML inference in Beam pipelines](https://beam.apache.org/documentation/ml/about-ml/)
  · [vLLM model handlers](https://beam.apache.org/releases/pydoc/current/apache_beam.ml.inference.vllm_inference.html)
  · [Google BigQuery I/O connector](https://beam.apache.org/documentation/io/built-in/google-bigquery/)
  (load jobs vs streaming inserts) · [side inputs](https://beam.apache.org/documentation/programming-guide/#side-inputs).
- Dataflow — [Run a pipeline with GPUs](https://docs.cloud.google.com/dataflow/docs/gpu/use-gpus)
  · [Run ML inference by using vLLM on GPUs](https://docs.cloud.google.com/dataflow/docs/notebooks/run_inference_vllm)
- Dataflow — [NVIDIA Multi-Process Service](https://docs.cloud.google.com/dataflow/docs/gpu/use-nvidia-mps)
  · [Troubleshoot out-of-memory errors](https://docs.cloud.google.com/dataflow/docs/guides/troubleshoot-oom)
  (`no_use_multiple_sdk_containers`) · [Dataflow Portable Runner](https://docs.cloud.google.com/dataflow/docs/runner-v2)
  · [Horizontal autoscaling](https://docs.cloud.google.com/dataflow/docs/horizontal-autoscaling).

**The LLM side of tabular synthesis (Parts 1–2)**

- Borisov et al. — GReaT, ICLR 2023 — [arXiv 2210.06280](https://arxiv.org/abs/2210.06280).
  Nguyen et al. — FASTGEN, 2025 — [arXiv 2507.15839](https://arxiv.org/abs/2507.15839).
  Yang et al. 2025 — [arXiv 2507.19334](https://arxiv.org/abs/2507.19334).
  Sidorenko 2025 — [arXiv 2505.02659](https://arxiv.org/abs/2505.02659).
  Carlini et al. — USENIX Security 2021 — [arXiv 2012.07805](https://arxiv.org/abs/2012.07805).
- FAISS — [facebookresearch/faiss](https://github.com/facebookresearch/faiss);
  Douze et al. 2024 — [arXiv 2401.08281](https://arxiv.org/abs/2401.08281).
  BGE — [`BAAI/bge-small-en-v1.5`](https://huggingface.co/BAAI/bge-small-en-v1.5).

---

*Provenance (dropped on Medium): sources and figures are in the front-matter. Claims about the
code were verified at commit `0c15757`. The measurements come from the runs named with them. The
numbers of a generated figure are typed once, in the `MEASURED` block of its `scripts/doc/`
script. The Apache Beam firefly mascot in the draw.io figures is © the
Apache Software Foundation (beam.apache.org/community/mascot/, retrieved 2026-09-01, ASF
trademark) and identifies Apache Beam. The GCP product icons are Google's official diagram set.
External links retrieved 2026-09-15.*
