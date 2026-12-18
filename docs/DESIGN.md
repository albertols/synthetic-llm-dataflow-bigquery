# Design — synthetic BigQuery data with self-hosted LLMs on Dataflow

> **Status: ACCEPTED** (2026-09-19) — describes the design as built and run on
> Dataflow GPU workers. **Companions:** the [README](../README.md) (what it does,
> measured results), [`DDL_CONTRACT_GUIDE.md`](DDL_CONTRACT_GUIDE.md),
> [`DEPLOYMENT_PREREQUISITES.md`](DEPLOYMENT_PREREQUISITES.md) and
> [`MODEL_LAYOUT.md`](MODEL_LAYOUT.md) (how to operate it).
>
> **How to read a code comment.** The code cites decisions by number
> (`ADR 0036`). Each module that does so names the section of this document to
> read (`Design: docs/DESIGN.md §4 …` in its docstring), and
> [§9](#9-adr-reference-map) maps every number to its section and to the full
> decision record, which carries the alternatives that were rejected and the
> run that motivated the choice.

## 1. Architecture and the CPU/GPU split

**Claim: one Dataflow job reads a bounded sample, touches the GPU a bounded
number of times, and writes validated rows; nothing leaves the project.**

![Architecture overview](assets/architecture-overview.png)

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599

  SRC[("🗄️ source table<br/>DDL + bounded sample")]:::store
  W[("🪣 model weights<br/>GCS")]:::store
  PROF["⚙️ profile columns<br/>once, driver-side"]:::cpu
  POOL["🧠 value pools<br/>vLLM, O(1) calls"]:::gpu
  GEN["🔀 generate rows<br/>vectorized NumPy"]:::beam
  VAL["🛡️ validate<br/>3 lines of defense"]:::beam
  OUT[("🗄️ landing table")]:::store
  DLQ[("🗄️ dlq +<br/>validation_runs")]:::store

  SRC --> PROF --> POOL --> GEN --> VAL --> OUT
  W --> POOL
  VAL --> DLQ
```

- **The split is by stage, not by machine.** One homogeneous worker pool runs the
  job. Row synthesis, validation and IO are CPU work; the GPU builds free-text
  value pools and, optionally, embeddings. That is what makes the LLM cost
  independent of the row count (§2).
- **No managed AI or data-quality service** is in the serving path ([ADR 0001](adr/0001-no-managed-gcp-services.md)):
  inference runs inside the pipeline's own `DoFn`s, and validation lands in
  BigQuery tables and GCS artifacts.
- **Reference rows are a live, bounded `SELECT`** with a deterministic order
  ([ADR 0005](adr/0005-live-select-reference-data.md)), so a run is reproducible from its inputs.
- **One image serves the Flex Template launcher and the workers** ([ADR 0009](adr/0009-single-flex-template-image.md)). It
  is built in CI, never on a laptop ([ADR 0008](adr/0008-ci-driven-builds.md)), and pulled from Artifact
  Registry ([ADR 0015](adr/0015-worker-image-via-artifact-registry.md)). Launcher and workers therefore share one Python version,
  pinned once in `.python-version`.
- **One image and one template serve two jobs** ([ADR 0041](adr/0041-evaluation-standalone-package.md), amendment of 2026-10-06). The
  template's entry is a dispatcher, `docker/flex_entry.py`: without the parameter `sdfb_job` a launch is a generation launch, as
  before; `sdfb_job=evaluation` runs the evaluator (§11) when the image was built from a tree that has it.
  Both jobs run on the image's interpreter and Beam, so the evaluator's own Python and Beam pins are held equal to the
  generator's and move with them (amendment of 2026-10-13).
- All sinks use BigQuery `FILE_LOADS`: the job is batch-shaped.

Code: [`sdfb_beam/pipeline.py::build_pipeline`](../packages/sdfb-beam/src/sdfb_beam/pipeline.py).

## 2. Engines and the LLM as a distribution estimator

**Claim: the LLM is asked what values a column can take, once, and rows are
then sampled without it.** Calling a model per row would make cost grow with
the table; here it grows with the number of free-text columns ([ADR 0013](adr/0013-distribution-estimator-spine.md)).

```mermaid
flowchart TB
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  REF["🐼 reference rows"]:::data
  subgraph b1["b1_rag"]
    E1["⚙️ embed + index<br/>exact inner product"]:::cpu
    X1["⚙️ retrieve exemplars"]:::cpu
    L1["🧠 infer value pools<br/>once per column"]:::gpu
  end
  subgraph b2["b2_library"]
    F2["⚙️ fit synthesizer<br/>once per worker"]:::cpu
    L2["🧠 patch free-text<br/>columns only"]:::gpu
  end
  S["🎲 sample rows<br/>vectorized, seeded"]:::cpu

  REF --> E1 --> X1 --> L1 --> S
  REF --> F2 --> L2 --> S
```

- Both engines implement one `GenerationEngine` ABC and reach the model only
  through the `ModelClient` Protocol ([ADR 0006](adr/0006-generation-engine-abc.md)), so an engine is testable with
  no Beam, no GPU and no network. A fake client satisfies the same Protocol,
  and on an Apple Silicon Mac the production client runs over a local server
  ([ADR 0047](adr/0047-local-macos-inference-and-emulators.md)).
- **`b1_rag`** retrieves representative exemplars from an exact vector index
  to condition the model. The retrieval layer is this repository's own rather
  than `apache_beam.ml.rag` ([ADR 0017](adr/0017-custom-rag-layer-over-beam-ml-rag.md)): it needs deterministic search and a
  persisted chunk text that is byte-identical to what was embedded. The
  embedding population is scoped to the columns that consume it ([ADR 0019](adr/0019-rag-population-scoped-to-consumers.md)).
  How many reference rows become row documents is the launch knob
  `rag_row_docs_limit` (default 1,024, the former constant
  `MAX_ROW_DOC_ROWS`); the writer and the reader slice the same prefix with
  it (diagram below).
- **`b2_library`** fits a tabular backend once per worker; the model only
  fills free-text columns. It is built to wrap the open-source `sdgx`
  (CTGAN), but the locked sdgx 0.2.0 lacks the in-memory connector it needs
  and the releases that have it pin numpy<2, so every b2 table is sampled
  by the NumPy empirical backend; a once-per-process probe says so in the
  worker log (`b2_backend_fallback reason=sdgx_incompatible`).
- Each run logs one `generation_plan` line naming the strategy chosen for every
  column, so the synthesis is auditable from worker logs.
- **`b5_nemo_safe_synthesizer`** is the exception to the claim above, and it
  is opt-in ([ADR 0054](adr/0054-b5-nemo-safe-synthesizer.md)). NVIDIA NeMo
  Safe Synthesizer fine-tunes the launch's base model on a table once, in a
  stage of its own ahead of generation, and the job's vLLM server writes rows
  through that adapter; a record that does not parse into typed values is
  drawn again and never repaired. Keys, foreign keys and fan-out stay with
  `b2_library`'s code.

**The fit is a stage, not a setup.** An engine is built once per SDK process,
so a fit in `setup()` would train a table once per vCPU. Under b5 each table's
fit is a branch with one trigger element, and every table's generation waits
on all of them through a side input:

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599

  T1["🧺 orders trigger"]:::beam --> F1["🔀 orders/FitAdapter"]:::beam
  T2["🧺 items trigger"]:::beam --> F2["🔀 items/FitAdapter"]:::beam
  F1 --> N["🧠 fit process<br/>one at a time"]:::gpu
  F2 --> N
  N --> A[("🪣 adapter store")]:::store
  F1 --> G["🔀 AdapterFits<br/>Flatten, no shuffle"]:::beam
  F2 --> G
  G -. "AsList gate" .-> W1["🔀 orders/Generate"]:::beam
  G -. "AsList gate" .-> W2["🔀 items/Generate"]:::beam
  A --> S["🧠 vLLM server<br/>base + adapters"]:::gpu
  S <--> W1
  S <--> W2
```

A fit is found again by the hash of what decides it (the reference digest, the
columns the model writes, the base model, the served context, the `nemo` keys),
so a repeat launch trains nothing. A fit that fails leaves its own table's
requests to fail in the engine; the other tables land.

**Row documents: one value, two sides.** The launcher resolves
`--rag_row_docs_limit` once per table, clamped to the reference sample, and
both the `rag_chunks` population and the engine's in-worker index use
`rows[:N]`. The store is keyed by reference digest and embedder, not by N, so
the launcher checks it by content:

```mermaid
flowchart LR
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  K["⚙️ launcher<br/>N = min(rag_row_docs_limit, n)"]:::cpu
  ST[("rag_chunks<br/>digest + embedder")]:::data
  K -->|"no chunk: full<br/>rows[:N] + value chunks"| ST
  K -->|"rows[:N] all present: skip"| ST
  K -->|"some missing: topup<br/>only those rows"| ST
  ST -->|"rows[:N] by row_digest,<br/>all or nothing"| E["⚙️ b1_rag setup<br/>index of N vectors"]:::cpu
  K -->|"GenerationContext.rag_row_docs_limit"| E
```

A store written with a larger N serves a smaller one exactly; one written
with a smaller N is topped up, never mixed with local vectors. The default
(N = 1,024) reproduces the constant's behaviour. Flag modes and the milestones
each one logs: [`RUN_PLAYBOOK.md` §6e](RUN_PLAYBOOK.md#6e---rag_row_docs_limit-b1-row-documents).

Code: [`sdfb_core/engines/base.py`](../packages/sdfb-core/src/sdfb_core/engines/base.py),
[`engines/b1_rag/`](../packages/sdfb-core/src/sdfb_core/engines/b1_rag),
[`engines/b2_library/`](../packages/sdfb-core/src/sdfb_core/engines/b2_library),
[`engines/b5_nemo_safe_synthesizer/`](../packages/sdfb-core/src/sdfb_core/engines/b5_nemo_safe_synthesizer),
[`sdfb_beam/nemo/`](../packages/sdfb-beam/src/sdfb_beam/nemo),
[`dofns/adapters.py`](../packages/sdfb-beam/src/sdfb_beam/dofns/adapters.py),
[`packages/sdfb-nemo/`](../packages/sdfb-nemo).

## 3. Serving: a vLLM server owned by the engine

**Claim: each worker runs one vLLM OpenAI-compatible server, started by the
first model call and sized to the GPU it finds** ([ADR 0014](adr/0014-vllm-model-client-owns-server.md), amending [ADR 0011](adr/0011-adopt-beam-vllm-model-handler.md)).

```mermaid
sequenceDiagram
  participant D as generation DoFn (engine)
  participant C as VLLMModelClient
  participant G as GCS weights
  participant V as vLLM server (subprocess)
  D->>C: generate_json(prompt, json_schema)
  Note over C: first call only — lazy ignition, lock-serialized
  C->>G: pull the model prefix to local disk
  Note over C: check dtype against the GPU, fit memory and context to free VRAM
  C->>V: spawn vllm.entrypoints.openai.api_server
  C->>V: poll /v1/models until ready
  C->>V: chat.completions (response_format = json_schema)
  V-->>C: choices
  C-->>D: list of dicts (unparseable choices dropped)
```

- **Weights come from GCS, never a model hub** at run time; the image sets
  `HF_HUB_OFFLINE=1`. The shortlist of open-weight models is [ADR 0002](adr/0002-gemma-4-model-shortlist.md); their
  GCS layout is [`MODEL_LAYOUT.md`](MODEL_LAYOUT.md).
- **The schema travels in `response_format`** ([vLLM structured
  outputs](https://docs.vllm.ai/en/latest/usage/structured_outputs.html)), on the
  **chat** endpoint so the model's chat template applies and a thinking channel
  can be switched off per request.
- Byte-identical prompt prefixes make [vLLM automatic prefix
  caching](https://docs.vllm.ai/en/latest/features/automatic_prefix_caching.html)
  effective across the pool-building calls of one table.
- **Flags for the server's command line** that have no key of their own come
  from the config file (`serving.vllm_server_args`: a multimodal checkpoint
  served for text, which is the default, or a pinned share of the card).
  They are read and checked when the config is, and the flags the client
  owns are refused there. A server that exits at start with them is started
  once more without them, so a flag never costs a launch
  ([ADR 0050](adr/0050-llm-requests-sized-and-observable.md)).
- **What a launch serves with is decided from one registry**
  ([ADR 0055](adr/0055-serving-compatibility-registry.md)).
  [`compatibility/registry.yaml`](../packages/sdfb-core/src/sdfb_core/compatibility/registry.yaml)
  holds each GPU profile, each model family and each staged checkpoint. The
  model a launch names is kept; a dtype, a context or a GPU it cannot run
  with gives way to the nearest that works, and the launch says so
  (`serving_adjusted`). A value that works is kept, whatever the default is.

  ```mermaid
  flowchart LR
    classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
    classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
    classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
    classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55

    R[("📄 registry.yaml")]:::store
    V["⚙️ resolve"]:::cpu
    D["🔀 Composer route<br/>machine and accelerator"]:::beam
    L["🔀 launcher<br/>GPU and dtype"]:::beam
    W["🧠 model client<br/>context, then vLLM"]:::gpu
    R --> V
    V -->|generated mirror| D
    V --> L
    D --> L --> W
  ```

  The Composer DAG chooses the worker machine, so it moves the GPU from a
  generated mirror of the registry; the launcher decides the same and puts
  the GPU and the dtype that run into the config; the model client caps the
  context at the checkpoint on its own disk, since vLLM refuses a longer one.
  A server that exits is logged with its own reason at ERROR
  (`vllm_server_exited`).

### Why not `apache_beam.ml.inference.vllm_inference`

Beam ships [`VLLMCompletionsModelHandler` and
`VLLMChatModelHandler`](https://beam.apache.org/releases/pydoc/current/apache_beam.ml.inference.vllm_inference.html).
They start the same server from the `vllm` package in the worker image; what
differs is who drives it. [ADR 0011](adr/0011-adopt-beam-vllm-model-handler.md) chose them; [ADR 0014](adr/0014-vllm-model-client-owns-server.md) reversed that a day
later, before any code used them, once the engines' call pattern was fixed.

**Claim: Beam's handlers run inference over a `PCollection` of prompts; here
the prompts are decided one at a time by a loop that reads the previous
answer, and a Beam graph has no loop.**

**Beam `vllm_inference` — prompts are the data.** Every prompt exists before
inference starts, and one `inference_args` dict serves all of them.

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d

  A1["🧺 PCollection<br/>of prompts"]:::beam
  A2["🔀 RunInference<br/>vLLM ModelHandler"]:::beam
  A3["🧠 vLLM server<br/>started in load_model"]:::gpu
  A4["🧺 PCollection of<br/>PredictionResult"]:::beam
  A1 --> A2
  A2 -->|"same inference_args for every element"| A3
  A3 --> A4
```

**This pipeline — rows are the data, prompts are a loop.** The answer to one
call decides whether there is a next call and what it asks.

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599

  B1["🔀 generation DoFn<br/>engine.generate_batch"]:::beam
  B2["⚙️ pool prompt<br/>same bytes every round"]:::cpu
  B3["🧠 generate_json<br/>this column's schema"]:::gpu
  B4["🛡️ filter answer<br/>format and novelty"]:::cpu
  B5["⚙️ pool at target?"]:::cpu
  B6["🎲 sample rows<br/>NumPy, no LLM"]:::cpu
  B7[("🗄️ persisted pools")]:::store
  B1 --> B2
  B2 --> B3
  B3 --> B4
  B4 --> B5
  B5 -->|"no, ask again at the next sampling level"| B2
  B5 -->|"yes"| B6
  B5 --> B7
  B7 -->|"next run is warm, no call and no server"| B6
```

| | Beam `vllm_inference` (2.74.0) | `VLLMModelClient` |
| :-- | :-- | :-- |
| **What flows through the LLM step** | Prompts: inference is a `PTransform` between two `PCollection`s | Nothing. The `PCollection` carries row batches; the model is called from inside `generate_batch()` and returns to the caller |
| **Who decides the next prompt** | The graph: every prompt exists before inference starts | The engine: each round takes the next sampling level (`temperature`, `top_p`, `top_k`), filters the answer by format and by novelty against the source domain (§5), then decides whether to ask again |
| **Request arguments** | One `inference_args` dict per transform, applied to every element | Per call: the JSON schema of that column, and the `temperature` / `top_p` / `top_k` of that round |
| **How many calls** | One per element | A bounded number per free-text column, whatever the row count (§2) |
| **When the server starts** | In `load_model()`, on every worker running the transform | On the first real call: a table with no free-text column, or a run whose pools are already persisted, never loads a model |
| **Model location** | Passed to `--model` as given | A `gs://` prefix pulled to local disk once per worker |
| **dtype against the GPU** | Not checked | Refuses bfloat16 below compute capability 8.0, and a float16 downcast for a family that emits empty output in float16 |
| **GPU memory** | The flags the caller passes | Utilization from **free** VRAM at spawn (the embedder shares the GPU); `max-model-len` clamped to what the KV cache can hold |
| **Where the engine can run** | Needs Beam and a runner to reach the model | The engines import no Beam: the same code runs against a fake client on a laptop and vLLM on Dataflow |

What is **not** a difference: Beam's chat handler reaches the chat endpoint
too, and `response_format` or `extra_body` pass through `inference_args`
unchanged. Structured output is possible with Beam; varying it per call, or
letting an answer choose the next question, is not.

**vLLM's own optimizations are the server's, in both cases.** Continuous
batching, PagedAttention and the prefix cache are implemented by the vLLM
server that both approaches start, so this choice neither gains nor loses
them. What a client controls is what it feeds them:

```mermaid
flowchart LR
  classDef cpu fill:#1baf7a,color:#fff,stroke:#127a55
  classDef gpu fill:#7a3fd1,color:#fff,stroke:#5a2f9d

  C1["⚙️ column threads<br/>_build_free_text_pools"]:::cpu
  C2["⚙️ n choices per request<br/>_pool_llm_yield"]:::cpu
  C3["⚙️ same prompt bytes<br/>_build_pool_prompt"]:::cpu
  C4["🛡️ KV budget fitted<br/>_fit_max_model_len"]:::cpu
  S1["🧠 continuous batching<br/>vLLM scheduler"]:::gpu
  S2["🧠 prefix cache<br/>reuses prompt KV"]:::gpu
  S3["🧠 PagedAttention<br/>KV cache in blocks"]:::gpu
  C1 --> S1
  C2 --> S1
  C3 --> S2
  C4 --> S3
  S1 --> S3
  S2 --> S3
```

| Technique (server-side) | Beam `vllm_inference` | This pipeline |
| :-- | :-- | :-- |
| **Continuous batching**: the scheduler batches whatever is in flight | One Beam batch in flight: `asyncio.gather` over one request per prompt (`_async_run_inference`) | `n` independent completions per request (`_pool_llm_yield`) and several column ladders at once (`B1RagEngine._build_free_text_pools`), against one server per worker |
| **PagedAttention / KV cache**: KV memory in blocks | Budget is the flags the caller passes | Fitted before spawn from the checkpoint's geometry and **free** VRAM (`_kv_bytes_per_token`, `_fit_max_model_len`, `_clamp_max_model_len`, `_dynamic_gpu_memory_utilization`); the embedder leaves the GPU first |
| **Automatic prefix caching**: a shared prompt prefix reuses its KV blocks | Prompts are not shaped by the handler | A column's pool prompt is byte-identical across rounds and constraints are a constant suffix (`_build_pool_prompt`), so later rounds reuse the cached prompt; the opt-in `kcenter_rotate` strategy gives that up on purpose |

Beam's handler is the right tool whenever prompts *are* the data (classify,
summarize or extract from each element). If this pipeline ever generates a
free-text value per row with the model, that stage should be `RunInference`,
and the `ModelClient` seam lets it be added without touching the engines.
The price of owning the server is about a thousand lines of lifecycle code
and no `RunInference` metrics. Code:
[`sdfb_beam/handlers/vllm_client.py`](../packages/sdfb-beam/src/sdfb_beam/handlers/vllm_client.py),
[`engines/b1_rag/engine.py::_pool_llm_yield`](../packages/sdfb-core/src/sdfb_core/engines/b1_rag/engine.py).

## 4. Relational generation

**Claim: a child table is generated from its parent's landed keys, so the
parent/child ratio, the child's key uniqueness and referential integrity hold
by construction rather than by rejection.**

One Dataflow job generates a whole connected component of the relationship
model, parents first, with one vLLM server and table-tagged logs ([ADR 0030](adr/0030-single-job-relational-generation.md)).
Which tables join a launch follows from two inputs, the landing table and one
flag ([ADR 0029](adr/0029-fk-model-scenarios-and-history-mappings.md), §8). The structure is declared once in versioned YAML and never
read from a table description ([ADR 0032](adr/0032-relationships-as-config.md), which supersedes [ADR 0021](adr/0021-relational-contract-in-descriptions.md)).

### 4.1 Children from parent keys

![Parent-driven fan-out](designs/assets/fanout-generation.png)

*Left: a child's size is the parent key count times the source's
children-per-parent histogram, zero bucket included, so it is derived and not
requested. Right: inside one parent key, drawing the key-completing cells at
random collides; drawing them without replacement never does.* Formally, a
primary key that contains a foreign key is unique **within** each parent key,
so the draw is structured per parent key ([ADR 0036](adr/0036-parent-driven-fanout-generation.md)). A preflight counts the
distinct keys a model can produce against the rows asked for, including the
members bound by a foreign key ([ADR 0035](adr/0035-pk-capacity-fk-bound-members.md)). Code:
[`engines/fanout.py::FanoutPlan`](../packages/sdfb-core/src/sdfb_core/engines/fanout.py).

A key's fan-out is the first draw of the key's own seed, so the job reads it
before any engine does and sizes a child's requests by rows: keys with few
children are packed up to `generation.batch_size` rows, and a key with more
is cut into requests of that size, each for a slice of its children, spread
over the workers like any other request. The children are the same ones
either way, for every engine ([ADR 0036](adr/0036-parent-driven-fanout-generation.md) D7).
Code: [`pipeline.py::_fanout_requests`](../packages/sdfb-beam/src/sdfb_beam/pipeline.py),
[`engines/fanout.py::key_rows`](../packages/sdfb-core/src/sdfb_core/engines/fanout.py).

### 4.2 Several parents: every edge gets a role

```mermaid
flowchart TB
  classDef cpu  fill:#1baf7a,color:#fff,stroke:#127a55
  classDef data fill:#6b7280,color:#fff,stroke:#4b5563

  E["⚪ an enforced edge<br/>of a child table"]:::data
  Q0{"parent is a table<br/>outside the model?"}
  Q1{"is it the<br/>driving edge?"}
  Q2{"columns already carried<br/>by the driving key?"}
  Q3{"shares a column with<br/>the driving edge?"}
  EX["⚙️ external<br/>sampled key pool"]:::cpu
  DR["⚙️ driving<br/>child is generated from it"]:::cpu
  IM["⚙️ implied<br/>copied, moves no data"]:::cpu
  CO["⚙️ conditional<br/>candidate for that value"]:::cpu
  IN["⚙️ independent<br/>whole key tuple drawn"]:::cpu

  E --> Q0
  Q0 -->|yes| EX
  Q0 -->|no| Q1
  Q1 -->|yes| DR
  Q1 -->|no| Q2
  Q2 -->|yes| IM
  Q2 -->|no| Q3
  Q3 -->|yes| CO
  Q3 -->|no| IN
```

Stars, diamonds, trees, forests, 1:1 chains and a child that reaches both its
parent and its grandparent all generate from one declared model ([ADR 0037](adr/0037-multi-parent-children.md)).
The roles are derived from the declared columns and the model's own graph;
nothing new is declared. The driving edge is the one marked `drives: true`,
else the first declared, and the launcher says which. An `external` parent is
a dataset-qualified table that is already landed. Code:
[`contracts/relationships.py::RelationshipRegistry`](../packages/sdfb-core/src/sdfb_core/contracts/relationships.py).

![Candidate cap vs wrapping](designs/assets/multi-parent-candidate-cap.png)

*A shared value's candidate list is truncated only when its distinct candidates
outrun the cap.* Formally the list holds `min(c, M)` entries for `c` candidates
and cap `M`, so the source's tail decides and the cap is a flag. Code:
[`sdfb_beam/pipeline.py::_conditional_candidates`](../packages/sdfb-beam/src/sdfb_beam/pipeline.py).

### 4.3 Key tuples are drawn jointly

![Measured orphan rate vs the per-column bound](designs/assets/fk-orphan-rate.png)

*Drawing each column of a composite key on its own orphans more rows than not
enforcing the key at all; drawing whole observed tuples orphans none.* Where a
child draws from a key pool (an `independent` or `external` edge), it draws
**joint tuples from observed parent combinations**, weighted by iteratively
fitted marginals ([ADR 0031](adr/0031-joint-fk-key-draws.md)). An orphaned child row is a blocker: the run fails.
Code: [`engines/fk_keys.py::FkKeyPool`](../packages/sdfb-core/src/sdfb_core/engines/fk_keys.py),
[`dofns/fk_integrity.py`](../packages/sdfb-beam/src/sdfb_beam/dofns/fk_integrity.py).

### 4.4 When the source disproves the model

A full-source measurement can show that a declared primary key is not a key of
the source. The launch then drops it from the **effective** model for that run,
prints a `MODEL ADJUSTED` banner with the YAML to paste back, and carries on;
`--on_model_conflict=stop` restores the refusal, and a model that contradicts
itself always stops ([ADR 0038](adr/0038-measured-conflicts-adjust-the-model.md)). A launch also states how many rows each table
will receive and where each number came from, before the graph is built
([ADR 0039](adr/0039-row-projection-before-the-graph.md), proposed). Code:
[`contracts/model_adjustment.py`](../packages/sdfb-core/src/sdfb_core/contracts/model_adjustment.py),
[`contracts/row_projection.py`](../packages/sdfb-core/src/sdfb_core/contracts/row_projection.py).

### 4.5 Whole-model launches

**Claim: one launch generates every enabled table of a model, in batch jobs
of at most K tables that never split a component.**

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  M[("📄 model<br/>8 tables · 7 enabled")]:::store
  P["⚙️ plan_batches<br/>K = 4"]:::cpu
  subgraph B0["b00 · 3 tables"]
    A1["⚪ T_ACCOUNTS ← T_LOGINS"]:::data
    A2["⚪ T_RATES"]:::data
  end
  subgraph B1["b01 · 4 tables"]
    O1["⚪ T_ORDERS ← T_ITEMS,<br/>T_SHIPMENTS"]:::data
    O2["⚪ T_EVENTS_LOG"]:::data
  end
  X["∅ T_LEGACY<br/>enabled: false"]:::data
  M --> P
  P --> B0
  P --> B1
  P -.-> X
```

*First-fit-decreasing packs whole components: no edge crosses a batch.*
`launch.tables: all` selects the `enabled: true` tables of one model file; a
table may name its own `source_table` and `num_rows`. The planner packs whole
components first-fit-decreasing into batches of at most
`launch.max_tables_per_job` tables, and every batch's launcher plans again and
checks the count; the generation DAG's `tables=all` branch and
`scripts/launch/run_model.py` run the batches (the DAG one mapped bundle per batch, each
evaluating its own job once it is DONE; the CLI one evaluation over the landed batches), the
evaluator reading the `validation_runs` rows of the listed jobs by the launch's base run id
([ADR 0045](adr/0045-whole-model-launches.md)). Code:
[`launch/batches.py::plan_batches`](../packages/sdfb-core/src/sdfb_core/launch/batches.py),
[`launch/tables.py::source_fqn`](../packages/sdfb-core/src/sdfb_core/launch/tables.py),
[`cli/run_pipeline.py::_run_model`](../packages/sdfb-beam/src/sdfb_beam/cli/run_pipeline.py),
[`composer/sdfb_batches.py`](../composer/sdfb_batches.py).

**Claim: under a whole-model launch a table's failure is its own.**

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  subgraph B["🔀 batch job bNN · ends DONE"]
    T1["✅ T_ACCOUNTS<br/>PASSED"]:::data
    T2["⛔ T_EVENTS_LOG<br/>FAILED_PREFLIGHT<br/>skipped"]:::data
    T3["⛔ T_RATES<br/>FAILED_BLOCKER<br/>landed"]:::data
    subgraph C["one component"]
      T4["⛔ T_ORDERS<br/>FAILED_PREFLIGHT"]:::data
      T5["⛔ T_ITEMS<br/>FAILED_PREFLIGHT<br/>its parent failed"]:::data
    end
  end
  V[("🗄️ validation_runs<br/>one row per table")]:::store
  L["🛡️ fail_if_a_table_failed<br/>TABLE VERDICTS"]:::cpu
  T4 -.->|"parent → child"| T5
  B --> V --> L
```

*A failed table fails itself; a component's members fail together; the job
ends DONE.* Under `launch.tables: all` a table whose driver-side preflight
fails is skipped with the rest of its connected component inside the batch,
and the other tables launch; a tripped BLOCKER gate records its verdict
instead of failing the job. Every table's verdict lives in `validation_runs`:
`PASSED`, `FAILED_BLOCKER`, `FAILED_NO_ROWS` (it was to land rows and landed
none, or its parent did:
[ADR 0039](adr/0039-row-projection-before-the-graph.md), *Revision*) or
`FAILED_PREFLIGHT`, with the reason in `status_reason`. The generation DAG's `fail_if_a_table_failed` reads those
rows once every batch has ended and fails the run naming each table that did
not pass or has no row; the evaluation still covers every batch that reached
DONE. An explicit launch keeps failing its job
([ADR 0045](adr/0045-whole-model-launches.md#the-table-is-the-unit-of-failure-2026-10-31) D6). Code:
[`cli/run_pipeline.py::_prep_relational_specs`](../packages/sdfb-beam/src/sdfb_beam/cli/run_pipeline.py),
[`pipeline.py::_BlockerGateDoFn`](../packages/sdfb-beam/src/sdfb_beam/pipeline.py),
[`composer/sdfb_batches.py::verdict_banner`](../composer/sdfb_batches.py).

### 4.6 A tuple that drives a grandchild keeps one value per key

**Claim: a grandchild driven by a non-key tuple of its parent is driven by
one distinct tuple per key of the table that generates the tuple, in both
engines.** A grandchild fans out over the DISTINCT driving tuples its parent
offers, so a tuple sampled column by column collides and the grandchild loses
parent keys at an engine-dependent rate. The model already names such tuples
(a driving edge's `ref_cols`); traced through widened edges to the table that
generates them, each is a candidate key of that table when the source measures
it 1:1 with its primary key. The launch measures it, says `candidate_key_adopted`
or `candidate_key_rejected`, and on adoption both engines set ONE column of the
tuple from the row's dense ordinal through a keyed permutation and a banded
allocation over its observed support — never a source value, no barrier — so
distinct tuples equal landed rows. `fk_parent_key_collapse` reports, per
driving edge, the distinct keys a parent offered against how many it should
have ([ADR 0046](adr/0046-driving-key-candidate-keys.md)). Code:
[`engines/candidate_keys.py::CandidateKeyEncoder`](../packages/sdfb-core/src/sdfb_core/engines/candidate_keys.py),
[`contracts/relationships.py::RelationshipRegistry.implied_candidate_keys`](../packages/sdfb-core/src/sdfb_core/contracts/relationships.py).

## 5. Fidelity, value pools and constraints

**Claim: numeric and temporal values are drawn where the source is dense, not
uniformly across its range.**

![Inverse transform sampling through the 11-point decile vector](designs/assets/stats-inverse-cdf.png)

*Uniform-in-range sampling flattens a skewed column; sampling through its
deciles preserves the shape.* Formally this is inverse transform sampling over
a piecewise-linear CDF built from an 11-point decile vector, part of a
per-column profile measured once and persisted ([ADR 0022](adr/0022-stats-driven-generation.md)). Code:
[`engines/b1_rag/_fidelity.py::ColumnSampler`](../packages/sdfb-core/src/sdfb_core/engines/b1_rag/_fidelity.py),
[`stats/source_stats.py`](../packages/sdfb-core/src/sdfb_core/stats/source_stats.py).

- **Categoricals** use the empirical frequency table and never invent an unseen
  category; identifiers are shaped deterministically and never reach the model;
  marginal fidelity holds by construction rather than by a post-hoc fix
  ([ADR 0025](adr/0025-marginal-fidelity-by-construction.md), refined by [ADR 0026](adr/0026-measurement-first-mask-integrity.md) and verified in [ADR 0027](adr/0027-verified-wave4-operational-integrity.md)).
- **Free-text pools** are the only model output. They are built in parallel
  batches ([ADR 0018](adr/0018-parallel-batched-freetext-pools.md)), persisted and reused across runs keyed by the reference
  digest and model ([ADR 0020](adr/0020-freetext-pools-as-persisted-artifact.md)), and every candidate is rejected against the
  **full** source domain, not only the sample, so a pool cannot memorize
  ([ADR 0023](adr/0023-source-domain-pool-rejection.md)). A retry ladder keeps pools honest at scale ([ADR 0033](adr/0033-pool-ladder-integrity-at-scale.md)).
  Each ladder says in the launch log what it asked the model for and what it
  kept, and a round is sized from what the pool still misses instead of a
  fixed count, under an allowance of sequences on the server
  (`free_text.pool_max_sequences`, 24 by default since 2026-12-04;
  [ADR 0050](adr/0050-llm-requests-sized-and-observable.md), measured on the local loop in
  [the design document](designs/2026-12-04-llm-requests-b1.md)). A pool is a
  marginal: a pooled column is drawn independently of its row.
- **Per-column prompt constraints** (clauses, length bands, format masks) ride
  the DDL contract as structured templates ([ADR 0024](adr/0024-structured-prompt-constraint-templates.md)). A constraint router
  decides per column whether a constraint is satisfied by construction or must
  reach the model ([ADR 0028](adr/0028-constraint-router-relational-plan.md)). Worked examples:
  [`DDL_CONTRACT_GUIDE.md`](DDL_CONTRACT_GUIDE.md).
- **The columns of a row** are drawn together on `b1_rag`
  (`generation.row_structure: coupled`, the default since 2026-12-04): the
  same marginals, fed by one Gaussian copula fitted on the reference sample,
  with the columns that are a function of others (a gap after its base, a
  total, a calendar part, a label) computed instead of drawn, and the NULLs
  of columns that are NULL on the same rows decided once
  ([ADR 0048](adr/0048-row-coherent-sampling.md)). `independent`, every
  release before it, draws each column on its own, which keeps every column
  and no row. Measured on the local loop in
  [the design document](designs/2026-12-03-row-coherent-sampling.md); not yet
  on Dataflow.
  Code: [`engines/joint/`](../packages/sdfb-core/src/sdfb_core/engines/joint/),
  [`engines/b1_rag/_coupled.py`](../packages/sdfb-core/src/sdfb_core/engines/b1_rag/_coupled.py).

## 6. Throughput

**Claim: with the model called a bounded number of times, the job's time is CPU
generation and shuffle, not the GPU.**

![Where time went](designs/assets/throughput-where-time-went.png)

*Warming the pools removes only the pool branch; CPU generation and the
uniqueness shuffle dominate both the cold and the warm job.* That measurement
set the throughput decisions ([ADR 0034](adr/0034-generation-throughput-single-barrier-shared-engines.md)): exact uniqueness runs **one** full-row
barrier; a worker process builds one engine per table and every `DoFn`
instance shares it; and a fleet sized by hand stays that size, because
autoscaling is pinned off when the launch names its worker count. Multiple SDK
containers per worker are launchable but opt-in, because sibling processes
then race for one GPU (§3 handles that case). Code:
[`dofns/uniqueness.py`](../packages/sdfb-beam/src/sdfb_beam/dofns/uniqueness.py),
[`dofns/generate.py::GenerateRecordsDoFn`](../packages/sdfb-beam/src/sdfb_beam/dofns/generate.py).

## 7. Validation and the dead-letter queue

**Claim: no row is dropped silently; every rejection is queryable with its
reason, and the audit row lands even when the run fails.**

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599

  G["🔀 generated rows"]:::beam
  P1["🛡️ Pydantic per record<br/>+ landing types"]:::beam
  P2["🛡️ Pandera<br/>per frame"]:::beam
  P3["🛡️ uniqueness<br/>run-scoped"]:::beam
  FK["🛡️ FK integrity"]:::beam
  OK[("🗄️ landing table")]:::store
  DLQ[("🗄️ dlq<br/>day-partitioned")]:::store
  TH["🛡️ thresholds gate<br/>after the load commits"]:::cpu
  VR[("🗄️ validation_runs")]:::store

  G --> FK --> P1 --> P2 --> P3 --> OK
  FK -.->|orphan| DLQ
  P1 -.->|invalid| DLQ
  P2 -.->|invalid| DLQ
  P3 -.->|duplicate| DLQ
  OK --> TH --> VR
  DLQ --> TH
```

The record model, the dataframe schema and the BigQuery schema are all derived
from the source table's DDL, so they cannot disagree. The landing table can:
it is Terraformed on its own and may type a source STRING column as DATE,
INT64 and the like. The record line reads such a column the way BigQuery's JSON
load reads it, and a value the landing type cannot hold goes to the DLQ as
`schema.landing_type`, a BLOCKER, instead of reaching the load, where one bad
row fails the whole job:

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599

  V["COL_DATE_1 = '2847-46-81'<br/>source STRING, landing DATE"]:::beam
  P1["🛡️ record model<br/>STRING: passes"]:::beam
  LT["🛡️ landing type<br/>DATE: month 46"]:::beam
  OK[("🗄️ landing table")]:::store
  DLQ[("🗄️ dlq<br/>schema.landing_type")]:::store

  V --> P1 --> LT
  LT -->|"'2024-05-01'"| OK
  LT -.->|"'2847-46-81'"| DLQ
```

Findings carry a severity; the
observed blocker ratio is checked against a per-environment budget in
[`config/thresholds.yml`](../config/thresholds.yml). A memorization gate fails a run
on any identical real/synthetic row. Code:
[`dofns/validate_record.py`](../packages/sdfb-beam/src/sdfb_beam/dofns/validate_record.py),
[`dofns/pandera_batch.py`](../packages/sdfb-beam/src/sdfb_beam/dofns/pandera_batch.py),
[`validation/landing_type.py`](../packages/sdfb-core/src/sdfb_core/validation/landing_type.py),
[`validation/summary.py`](../packages/sdfb-core/src/sdfb_core/validation/summary.py).

### 7.1 The generation record

**Claim: a `validation_runs` row says what generated it — job, code version and
the whole resolved config — and a table without the columns still gets its
row.**

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  L["⚙️ launcher<br/>ResolvedConfig + version"]:::cpu
  W["🔀 BuildValidationRun<br/>one row per table"]:::beam
  V[("🗄️ validation_runs<br/>+ record columns")]:::store
  E["⚙️ evaluator<br/>fills its context"]:::cpu
  H[("🗄️ evaluation_data_history<br/>registry")]:::store
  G["⚙️ GUI<br/>read-only"]:::cpu

  L -->|"twelve columns,<br/>once per job"| W
  W -->|"+ job_id,<br/>worker version"| V
  V --> E
  E --> H
  H -->|"list"| G
  V -->|"Generator panel"| G
```

*The launcher writes the record once per job; the evaluator and the GUI read it
instead of logs and DAG params.* Fourteen NULLABLE columns follow the summary's
21: the Dataflow job, the launch's base run id, the worker's generator version
(`<base>-<branch>-<sha7>[-dirty]`), the launch time, five generation settings,
the relationship model's URI and digest, the config digest, and `config`, a
JSON snapshot of the resolved config. The snapshot's `values` is itself a
`--config_uri` file that resolves to the same config and the same digest. A
table without the columns, or one whose schema the launcher cannot read, gets
today's 21-column row and one `generation_record_degraded` WARNING with the
`bq update` that adds them; nothing fails
([ADR 0044](adr/0044-generation-record.md)). Code:
[`sdfb_core/record.py`](../packages/sdfb-core/src/sdfb_core/record.py),
[`sdfb_core/version.py`](../packages/sdfb-core/src/sdfb_core/version.py),
[`pipeline.py::_BuildValidationRunDoFn`](../packages/sdfb-beam/src/sdfb_beam/pipeline.py),
[`cli/run_pipeline.py::prepare_record_base`](../packages/sdfb-beam/src/sdfb_beam/cli/run_pipeline.py).

### 7.2 The adapters a job trained or reused

A launch of an engine that fine-tunes writes one more row per table, to
`adapter_fits` in the dataset `validation_runs` is in: the adapter's shape
(method, rank, modules, trained parameters), its fit's report and loss curve,
and whether this job trained the adapter or found it in the adapter store. A
reuse is a row too, so the jobs that share an `adapter_key` are the adapter's
lineage. The row carries `validation_runs`' identity columns and joins to the
config snapshot on `run_id`.

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599

  F["🔀 FitAdapter<br/>fits or finds"]:::beam
  S[("🪣 adapter store<br/>manifest · curve · origin")]:::store
  G["🔀 generation<br/>waits on the fits"]:::beam
  B["🔀 BuildAdapterFitRow<br/>behind a shuffle"]:::beam
  T[("🗄️ adapter_fits<br/>one row per table")]:::store
  F --> S
  F --> G
  F -.-> B
  S --> B -->|best-effort load| T
```

The rows are a record of the run and never a part of it. A table that is
absent or narrower is left alone, with one `telemetry_table_skipped` WARNING
that carries the `bq mk` line; a row that cannot be built or a load that fails
is a WARNING too, and the job goes on. The fit's manifest and its key are
untouched: the curve and the origin are two files beside it that nothing
serving an adapter reads
([ADR 0056](adr/0056-model-side-telemetry.md)). Code:
[`sdfb_core/telemetry.py`](../packages/sdfb-core/src/sdfb_core/telemetry.py),
[`b5_nemo_safe_synthesizer/telemetry.py`](../packages/sdfb-core/src/sdfb_core/engines/b5_nemo_safe_synthesizer/telemetry.py),
[`dofns/telemetry.py`](../packages/sdfb-beam/src/sdfb_beam/dofns/telemetry.py),
[`cli/run_pipeline.py::telemetry_tables`](../packages/sdfb-beam/src/sdfb_beam/cli/run_pipeline.py).

### 7.3 What the model server did for a table

The same launch writes, to `serving_telemetry` beside it, one row per
generation bundle and process of each table that has an adapter. Three
readings meet in it, each taken where it is cheapest.

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55

  E["⚙️ engine<br/>rows drawn, refused"]:::cpu
  C["⚙️ model client<br/>requests, seconds, tokens"]:::cpu
  V["🧠 vLLM server<br/>cumulative /metrics"]:::gpu
  P["⚙️ sampler thread<br/>one process per worker"]:::cpu
  W["🔀 finish_bundle<br/>reads memory"]:::beam
  T[("🗄️ serving_telemetry<br/>one row per bundle")]:::store
  E --> C --> V
  V -.-> P
  E --> W
  C --> W
  P --> W -->|best-effort load| T
```

| Reading | Scope | Taken |
|---|---|---|
| requests, seconds, tokens of each answer's `usage` | the table | beside each request: two clock reads |
| rows asked, drawn, valid, refused by reason | the table | at the end of each batch |
| the server's token counters and latency histograms, KV cache, queue, GPU | the worker | every `serving.telemetry_sample_seconds` on a thread of its own |

Every number is what was gained since the process's previous row, so a reader
sums rows and takes the maximum of the peaks. The server's series are the
worker's and never a table's: vLLM labels them by the served base model, not
by adapter. The end of a bundle makes no request; in a process with nothing
else in flight it waits at most a quarter of a second for the sampler's
closing reading, so the row holds what the bundle's last requests did.
`serving.telemetry_sample_seconds: 0` reads no server and starts no thread.
Code:
[`handlers/serving_meter.py`](../packages/sdfb-beam/src/sdfb_beam/handlers/serving_meter.py),
[`handlers/vllm_client.py::meter_requests`](../packages/sdfb-beam/src/sdfb_beam/handlers/vllm_client.py),
[`dofns/generate.py::finish_bundle`](../packages/sdfb-beam/src/sdfb_beam/dofns/generate.py).

## 8. Configuration

Relational structure is configuration, in
[`config/relationships/*.yaml`](../config/relationships/README.md) ([ADR 0032](adr/0032-relationships-as-config.md)).

![What each scenario generates](designs/assets/relationships-scenarios.png)

*One model, four launches: the landing table and one flag decide which tables
a launch generates and which edges draw keys.* Code:
[`contracts/relationships.py::RelationshipRegistry`](../packages/sdfb-core/src/sdfb_core/contracts/relationships.py).

![enabled vs enforced](designs/assets/relationships-flags.png)

*One panel per mode. `enabled: false` on a table removes it from the graph,
with anything that reached the model only through it. `enforced: false` on an
edge keeps the table and stops drawing keys through that edge.*

| Knob | Where | Read by |
| :-- | :-- | :-- |
| Every generator setting (flags + tunable constants) | the value lines of [`config/generator.yaml`](../config/generator.yaml) (a link to the copy packaged in [`sdfb_core/config/`](../packages/sdfb-core/src/sdfb_core/config/), whose `catalogue.yaml` renders its comments); a Composer environment's values in `composer/sdfb_env.yaml`, `relational.relationships_uri` among them (the model every launch reads by default, its 19th marker) | launcher (`--config_uri`, file wins), workers via `generator_config`, the Composer DAG's param defaults from its own copy ([ADR 0043](adr/0043-generator-config.md)); the DAG's parallel cap at parse time, `launch.max_parallel_jobs` (`generator.yaml` < `sdfb_env.yaml` < the Airflow Variable `SDFB_MAX_PARALLEL_JOBS`; [ADR 0045](adr/0045-whole-model-launches.md) D5) |
| Tables, keys, edges, `enabled` / `enforced` / `drives` | `config/relationships/*.yaml` | launcher and workers; one relationship card is logged per run |
| Which tables a launch generates, each table's source and rows | `launch.tables`, `launch.max_tables_per_job` ([`config/generator.yaml`](../config/generator.yaml)); `source_table`, `num_rows` per table (`config/relationships/*.yaml`) | launcher, the generation DAG with `tables=all`, `scripts/launch/run_model.py` (§4.5) |
| Model URI, vLLM server flags, licence | [`config/models.yml`](../config/models.yml) | nobody at runtime — a reference registry; `serving.model_uri` points at one of its entries |
| Severity budgets per environment | [`config/thresholds.yml`](../config/thresholds.yml) | thresholds gate (§7) |
| Column constraints | the table's DDL contract | constraint router (§5) |
| B.1 row documents, `rag_row_docs_limit` (default 1,024) | launch flag / DAG param | launcher (store check), population branch, `b1_rag` setup (§2) |
| GPU type, machine family, dtype | `serving.gpu` (`l4` \| `t4`; a null `serving.vllm_dtype` follows it: `bfloat16`, `float16`); the Terraform module's `gpu` variable | the Composer DAG (machine, accelerator), the launcher (dtype), launch scripts and the Flex Template job |

Every generator setting has one default value, its line in
[`config/generator.yaml`](../config/generator.yaml), one type in
`sdfb_core/config/model.py` and one explanation in `catalogue.yaml`, rendered
as the yaml's comments. A launch may pass a sparse file of the keys it pins
(`--config_uri`, a local path or `gs://`; the `config_uri` param of the Flex
Template, the generation DAG and the Terraform module).

*A key set in the file wins over the same flag, which wins over the model
default.* One panel per mode.

*Mode 1 — no `config_uri`.*

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  A["⚪ flags / params<br/>as typed"]:::data
  D["⚪ generator.yaml<br/>defaults"]:::data
  R["⚙️ flag > default"]:::cpu
  O["⚪ the namespace<br/>argparse built"]:::data
  A -->|"1st"| R
  D -->|"2nd"| R
  R --> O
```

*Mode 2 — with `config_uri`.*

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  F[("📄 file keys")]:::store
  A["⚪ flags / params"]:::data
  D["⚪ model defaults"]:::data
  R["⚙️ file > flag > default"]:::cpu
  O["⚪ resolved config<br/>+ provenance"]:::data
  W["🛡️ config_override<br/>WARNING per<br/>overridden param"]:::cpu
  F -->|"1st"| R
  A -->|"2nd"| R
  D -->|"3rd"| R
  R --> O
  R --> W
```

*Mode 3 — a Composer launch: four layers.*

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  Y[("📄 1 generator.yaml<br/>every default")]:::store
  O[("📄 2 sdfb_env.yaml<br/>workflow 3 fills it")]:::store
  T["⚪ 3 trigger values<br/>DAG params"]:::data
  F[("🪣 4 config_uri file<br/>keys it sets")]:::store
  D["⚙️ DAG<br/>launch_overrides"]:::cpu
  L["⚙️ launcher<br/>file > flag > default"]:::cpu
  Y --> D
  O --> D
  T --> D
  D -->|"keys ≠ yaml<br/>+ digest"| L
  Y -->|"image copy"| L
  F --> L
```

*A key takes the value of the highest layer that sets it.* The DAG reads
`generator.yaml` and the env overlay from its own folder and passes only the
keys whose value differs from `generator.yaml`, plus the yaml's digest; the
launcher logs `generator_defaults_mismatch` (WARNING) when that digest is not
the image's, and `vllm_dtype_resolved` with the dtype and why. A config
file's `serving.client_type`, `gpu`, `sdk_containers` and
`launcher_machine_type` also reach the machine the DAG asks for
([ADR 0043](adr/0043-generator-config.md), revision of 2026-10-26). Code:
[`config/defaults.py::load_defaults`](../packages/sdfb-core/src/sdfb_core/config/defaults.py),
[`composer/sdfb_batches.py::launch_overrides`](../composer/sdfb_batches.py).

*Without a file the launcher rebuilds the namespace argparse built on
`master`, string encodings included (`"true"`, `""`, `"8192"`), but for the
seven deliberate changes [ADR 0043](adr/0043-generator-config.md) lists. With one, the file decides every key
it sets, even against a value the Composer DAG passes; the launcher logs `config_resolved` with the count per source and one
`config_override` WARNING per typed param the file replaced.* A value of a
constant that shapes a persisted store (`source_table_stats`,
`freetext_pools`, `rag_chunks`, `fk_fanout_stats`) salts that store's key
unless it is the one the store's rows were built under, so a store built
under one value is never served under another. That value is the default
until a default moves: the first launch after it does rebuilds the stores
the key shapes ([ADR 0043](adr/0043-generator-config.md) D8 and its revision
of 2026-12-04). Code:
[`config/resolve.py::resolve`](../packages/sdfb-core/src/sdfb_core/config/resolve.py),
[`config/salt.py::settings_salt`](../packages/sdfb-core/src/sdfb_core/config/salt.py).

## 9. ADR reference map

Decision records live in the source repository. A link below opens the full
record; the section is where this document summarizes it.

<!-- adr-map:start -->
| ADR | Section | Decision record |
| :-- | :-- | :-- |
| 0001 | [§1 Architecture](#1-architecture-and-the-cpugpu-split) | [No managed GCP services in the serving path](adr/0001-no-managed-gcp-services.md) |
| 0002 | [§3 Serving](#3-serving-a-vllm-server-owned-by-the-engine) | [Open-weight model shortlist](adr/0002-gemma-4-model-shortlist.md) |
| 0003 | [§1 Architecture](#1-architecture-and-the-cpugpu-split) | [Private container registry (withdrawn)](adr/0003-jfrog-image-registry.md) |
| 0004 | [§1 Architecture](#1-architecture-and-the-cpugpu-split) | [Dataflow region](adr/0004-europe-west3-region.md) |
| 0005 | [§1 Architecture](#1-architecture-and-the-cpugpu-split) | [Live SELECT for reference rows](adr/0005-live-select-reference-data.md) |
| 0006 | [§2 Engines](#2-engines-and-the-llm-as-a-distribution-estimator) | [`GenerationEngine` ABC and `ModelClient` Protocol](adr/0006-generation-engine-abc.md) |
| 0007 | [§9 ADR reference map](#9-adr-reference-map) | [One source of truth across docs and code](adr/0007-dry-documentation-policy.md) |
| 0008 | [§1 Architecture](#1-architecture-and-the-cpugpu-split) | [Images are built in CI](adr/0008-ci-driven-builds.md) |
| 0009 | [§1 Architecture](#1-architecture-and-the-cpugpu-split) | [One image for launcher and workers](adr/0009-single-flex-template-image.md) |
| 0010 | [§2 Engines](#2-engines-and-the-llm-as-a-distribution-estimator) | [Local smoke test on Apple Silicon (superseded by 0047)](adr/0010-m4-local-smoke-mlx.md) |
| 0011 | [§3 Serving](#3-serving-a-vllm-server-owned-by-the-engine) | [Adopt Beam's vLLM handler (amended by 0014)](adr/0011-adopt-beam-vllm-model-handler.md) |
| 0012 | [§1 Architecture](#1-architecture-and-the-cpugpu-split) | [Image build under network constraints (withdrawn)](adr/0012-enterprise-image-build.md) |
| 0013 | [§2 Engines](#2-engines-and-the-llm-as-a-distribution-estimator) | [The LLM as a distribution estimator](adr/0013-distribution-estimator-spine.md) |
| 0014 | [§3 Serving](#3-serving-a-vllm-server-owned-by-the-engine) | [The model client owns the vLLM server](adr/0014-vllm-model-client-owns-server.md) |
| 0015 | [§1 Architecture](#1-architecture-and-the-cpugpu-split) | [Worker image in Artifact Registry](adr/0015-worker-image-via-artifact-registry.md) |
| 0016 | [§1 Architecture](#1-architecture-and-the-cpugpu-split) | [Images on Cloud Build](adr/0016-personal-gcp-cloud-build.md) |
| 0017 | [§2 Engines](#2-engines-and-the-llm-as-a-distribution-estimator) | [Own retrieval layer instead of `apache_beam.ml.rag`](adr/0017-custom-rag-layer-over-beam-ml-rag.md) |
| 0018 | [§5 Fidelity](#5-fidelity-value-pools-and-constraints) | [Batched, parallel free-text pool builds](adr/0018-parallel-batched-freetext-pools.md) |
| 0019 | [§2 Engines](#2-engines-and-the-llm-as-a-distribution-estimator) | [Embedding population scoped to its consumers](adr/0019-rag-population-scoped-to-consumers.md) |
| 0020 | [§5 Fidelity](#5-fidelity-value-pools-and-constraints) | [Free-text pools as a persisted artifact](adr/0020-freetext-pools-as-persisted-artifact.md) |
| 0021 | [§4 Relational generation](#4-relational-generation) | [Relational contract in column descriptions (superseded by 0032)](adr/0021-relational-contract-in-descriptions.md) |
| 0022 | [§5 Fidelity](#5-fidelity-value-pools-and-constraints) | [Source table statistics as a generation input](adr/0022-stats-driven-generation.md) |
| 0023 | [§5 Fidelity](#5-fidelity-value-pools-and-constraints) | [Pools reject against the full source domain](adr/0023-source-domain-pool-rejection.md) |
| 0024 | [§5 Fidelity](#5-fidelity-value-pools-and-constraints) | [Structured prompt-constraint templates](adr/0024-structured-prompt-constraint-templates.md) |
| 0025 | [§5 Fidelity](#5-fidelity-value-pools-and-constraints) | [Marginal fidelity by construction](adr/0025-marginal-fidelity-by-construction.md) |
| 0026 | [§5 Fidelity](#5-fidelity-value-pools-and-constraints) | [Measurement first, then mask integrity](adr/0026-measurement-first-mask-integrity.md) |
| 0027 | [§5 Fidelity](#5-fidelity-value-pools-and-constraints) | [Verification cycle and operational integrity](adr/0027-verified-wave4-operational-integrity.md) |
| 0028 | [§5 Fidelity](#5-fidelity-value-pools-and-constraints) | [Constraint router and relational plan](adr/0028-constraint-router-relational-plan.md) |
| 0029 | [§4 Relational generation](#4-relational-generation) | [Launch scenarios for a relationship model](adr/0029-fk-model-scenarios-and-history-mappings.md) |
| 0030 | [§4 Relational generation](#4-relational-generation) | [Single-job relational generation](adr/0030-single-job-relational-generation.md) |
| 0031 | [§4 Relational generation](#4-relational-generation) | [Joint foreign-key draws](adr/0031-joint-fk-key-draws.md) |
| 0032 | [§8 Configuration](#8-configuration) | [Relationships are configuration](adr/0032-relationships-as-config.md) |
| 0033 | [§5 Fidelity](#5-fidelity-value-pools-and-constraints) | [Pool-ladder integrity at scale](adr/0033-pool-ladder-integrity-at-scale.md) |
| 0034 | [§6 Throughput](#6-throughput) | [One barrier, shared engines](adr/0034-generation-throughput-single-barrier-shared-engines.md) |
| 0035 | [§4 Relational generation](#4-relational-generation) | [Key capacity counts foreign-key-bound members](adr/0035-pk-capacity-fk-bound-members.md) |
| 0036 | [§4 Relational generation](#4-relational-generation) | [Parent-driven fan-out generation](adr/0036-parent-driven-fanout-generation.md) |
| 0037 | [§4 Relational generation](#4-relational-generation) | [Multi-parent children](adr/0037-multi-parent-children.md) |
| 0038 | [§4 Relational generation](#4-relational-generation) | [Measured conflicts adjust the model](adr/0038-measured-conflicts-adjust-the-model.md) |
| 0039 | [§4 Relational generation](#4-relational-generation) | [Row projection before the graph (proposed)](adr/0039-row-projection-before-the-graph.md) |
| 0040 | [§9 ADR reference map](#9-adr-reference-map) | [Publishing this design to the Dataflow Solution Guides](adr/0040-dsg-donation-golden-source-sync.md) |
| 0041 | [§11 Evaluation (sdfb-evaluation)](#11-evaluation-sdfb-evaluation) | [Evaluation is a standalone package and a separate job](adr/0041-evaluation-standalone-package.md) |
| 0042 | [§12 Platform GUI](#12-platform-gui) | [A self-hosted GUI; managed dashboards stay out](adr/0042-self-hosted-platform-gui.md) |
| 0043 | [§8 Configuration](#8-configuration) | [Generator config: a typed model, a catalogue, file wins](adr/0043-generator-config.md) |
| 0044 | [§7 Validation and the dead-letter queue](#7-validation-and-the-dead-letter-queue) | [The generation record](adr/0044-generation-record.md) |
| 0045 | [§4 Relational generation](#4-relational-generation) | [Whole-model launches](adr/0045-whole-model-launches.md) |
| 0046 | [§4 Relational generation](#4-relational-generation) | [A driving tuple is a candidate key of its owner](adr/0046-driving-key-candidate-keys.md) |
| 0047 | [§3 Serving](#3-serving-a-vllm-server-owned-by-the-engine) | [A local Apple Silicon stack: the production client over vllm-metal, BigQuery and GCS emulators](adr/0047-local-macos-inference-and-emulators.md) |
| 0048 | [§5 Fidelity](#5-fidelity-value-pools-and-constraints) | [The columns of a row are drawn together](adr/0048-row-coherent-sampling.md) |
| 0050 | [§5 Fidelity](#5-fidelity-value-pools-and-constraints) | [What `b1_rag` asks the model is measurable, a pool round is sized from what the pool misses, and the server takes flags from the config](adr/0050-llm-requests-sized-and-observable.md) |
| 0051 | [§11 Evaluation (sdfb-evaluation)](#11-evaluation-sdfb-evaluation) | [A generation records how it produced each column, and the evaluation reads it](adr/0051-column-routes-on-record.md) |
| 0054 | [§2 Engines](#2-engines-and-the-llm-as-a-distribution-estimator) | [NeMo Safe Synthesizer fine-tunes a base model once per table, inside the job, and the job's vLLM server writes the rows (`b5_nemo_safe_synthesizer`)](adr/0054-b5-nemo-safe-synthesizer.md) |
| 0055 | [§3 Serving](#3-serving-a-vllm-server-owned-by-the-engine) | [One compatibility registry decides what a launch serves with: the model stays, and the dtype, the context and the GPU give way](adr/0055-serving-compatibility-registry.md) |
| 0056 | [§7 Validation and the dead-letter queue](#7-validation-and-the-dead-letter-queue) | [A job records its adapters and their fits in BigQuery, beside `validation_runs`: a row per table, built from the adapter store and loaded best effort](adr/0056-model-side-telemetry.md) |
<!-- adr-map:end -->

## 10. Figure provenance

Every figure is generated by a committed script and is shared with the design
document that owns it; none was drawn for this page, and this page types no
measured number of its own. Regenerate with
`uv run --no-sync python3 scripts/doc/<script>` in the source repository
(palette separation is printed on each run). Retrieved links: 2026-09-19.

| Figure | Source | Kind |
| :-- | :-- | :-- |
| `assets/architecture-overview.png` | `assets/architecture-overview.drawio` (draw.io export) | architecture |
| `designs/assets/fanout-generation.png` | `scripts/doc/make_fanout_figures.py` | concept, seeded |
| `designs/assets/multi-parent-candidate-cap.png` | `scripts/doc/make_multi_parent_figures.py` | concept |
| `designs/assets/fk-orphan-rate.png` | `scripts/doc/make_fk_integrity_figures.py` | evidence (`MEASURED` block) |
| `designs/assets/stats-inverse-cdf.png` | `scripts/doc/make_source_stats_figures.py` | concept |
| `designs/assets/throughput-where-time-went.png` | `scripts/doc/make_throughput_figures.py` | evidence (`MEASURED` block) |
| `designs/assets/relationships-scenarios.png` | `scripts/doc/make_relationships_figures.py` | concept |
| `designs/assets/relationships-flags.png` | `scripts/doc/make_relationships_figures.py` | concept, one panel per mode |
| `designs/assets/eval-levels.png`, `designs/assets/eval-noise-floor.png` | `scripts/doc/make_eval_figures.py` | concept |

## 11. Evaluation (sdfb-evaluation)

**Claim: evaluation is a separate CPU job, after generation, that scores each
unit of the synthetic data against the full source and says whether the
distance is more than sampling noise; it never gates or fails the generation
run.** *Status: built and reviewed on a laptop with invented data; launched on
a deployment from both Composer DAGs, and no launch has completed an
evaluation yet ([ADR 0041](adr/0041-evaluation-standalone-package.md), notes
of 2026-10-09 to 2026-10-11).*

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  GEN["🔀 generation job<br/>unchanged"]:::beam --> LAND[("🗄️ landing tables")]:::store
  SRC[("🗄️ source tables")]:::store --> EVAL
  LAND --> EVAL["🔀 evaluation job<br/>CPU only"]:::beam
  EVAL --> REG[("🗄️ evaluation_data_history<br/>RUNNING, then one final row")]:::store
  EVAL --> MET[("🗄️ metrics, profiles,<br/>row flags")]:::store
  REG --> CLI["⚙️ sdfb-eval report<br/>and compare"]:::cpu
  MET --> CLI
  MET --> SQL["⚪ plain SQL<br/>and a separate GUI"]:::data
```

![Seven levels, each a unit of the data](designs/assets/eval-levels.png)

*Concept figure, no data.* A metric id is `<level>.<name>`, from a single cell
up to the whole launch, in one of four families: fidelity, privacy, integrity,
diversity.

![The same KS value is noise at 1,000 rows and an effect at a million](designs/assets/eval-noise-floor.png)

*Concept figure, a seeded simulation, not a measurement of a run.* A metric
fails only when its value crosses its threshold and exceeds its own noise
floor; lifts and the holdout share gate on a confidence bound; no p-value is
reported ([ADR 0041](adr/0041-evaluation-standalone-package.md) D5).

| Decision | In one line |
| :-- | :-- |
| D1 | A standalone nested uv project, excluded from the root workspace |
| D2 | Parity with the generator by two-sided golden files, never by import |
| D3 | The reference sets R, E, H and H_E are prefixes of the generator's own row-fingerprint order |
| D4 | Fidelity against the full source, pinned by time travel; every row stores `baseline_value = metric(R, source)` |
| D5 | Status by effect size against a noise floor, at matched n |
| D6 | Literal values only for at most 50 distinct source values seen at least 10 times; otherwise keyed hashes |
| D7 | The registry is append-only events; the final row is written after the metric loads |

**On Dataflow it has no image or template of its own.** The one image,
`docker/Dockerfile`, copies the evaluator's source through a build stage that
tolerates its absence, runs it on the generator's environment (it is not
installed), and imports its entry modules at build time. The one template's
entry, `docker/flex_entry.py`, dispatches on the parameter `sdfb_job`, and
`docker/flex_template_metadata.json` declares both jobs' parameters, every
one optional. Neither package imports the other; the dispatcher is the only
file that names both.

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  T[("📄 one template<br/>one image")]:::store --> E{"⚙️ flex_entry.py<br/>reads sdfb_job"}:::cpu
  E -- "absent" --> G["🔀 generation job<br/>GPU workers"]:::beam
  E -- "evaluation" --> V["🔀 evaluation job<br/>CPU workers"]:::beam
  G -. "launched table and job id,<br/>unless run_evaluation is false" .-> V
```

The Composer DAG of the generator, where a deployment has one, chains the two
unless its `run_evaluation` parameter is false (true by default): the
evaluation is given the launched table and the relationship model, and the
job only as the launch's identity (it reads the Dataflow job for its window,
one query on the generator's `validation_runs` for the digest that verifies
the reference sample, and no job log). The standalone DAG evaluates an
already-landed run on its own by the same seed path. Both launches take a
launcher machine type, because the launch has 12 minutes in all, the image
pull included. The DAGs stay in the source repository.

Since [ADR 0044](adr/0044-generation-record.md) the evaluator reads the
generation record first: the snapshot fills the generation parameters, the
record's job id or name finds the job's own rows, and on the seed path the
record names the tables it evaluates.

Four tables in `synthetic_data_quality` (`evaluation_data_history`,
`evaluation_metrics`, `evaluation_profiles`, `evaluation_row_flags`) and two
views (`evaluation_latest`, `evaluation_latest_per_job`). One file,
`catalogue/metrics.yaml`, defines every metric; the scorer, the report and the
design document's tables all read it. The package never imports `sdfb_core`
or `sdfb_beam`. A local run executes on Beam's in-process runner
(`--runner DirectRunner`), never on Prism.

Full design, every figure and the primary sources:
[`designs/2026-07-07-evaluation-framework-design.md`](designs/2026-07-07-evaluation-framework-design.md).
How to run it: [`packages/sdfb-evaluation/README.md`](../packages/sdfb-evaluation/README.md)
(the command line, Dataflow, Composer and reading results, each in its
`docs/` page) and [`RUN_PLAYBOOK.md`](RUN_PLAYBOOK.md) "Evaluate a run".

Code: [`packages/sdfb-evaluation/src/sdfb_evaluation/`](../packages/sdfb-evaluation/src/sdfb_evaluation/) (`catalogue/`, `context/`, `beam/`, `scoring/`, `cli/`, `schemas/`).

## 12. Platform GUI

**Claim: a self-hosted app reads this project's BigQuery tables through named,
read-only, bytes-capped queries; it writes nothing, and the pipeline does not
depend on it.**

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599

  JOB["🔀 Dataflow job<br/>generate + validate"]:::beam
  BQ[("🗄️ project tables<br/>quality, evaluation,<br/>source stats")]:::store
  WEB["⚙️ browser app<br/>holds no credentials"]:::cpu
  BFF["⚙️ local BFF<br/>named queries only"]:::cpu
  CAP["🛡️ dry run<br/>+ bytes cap"]:::cpu
  MOCK[("📄 seeded mock<br/>fixtures")]:::store

  JOB -->|"FILE_LOADS"| BQ
  WEB -->|"query name<br/>+ parameters"| BFF
  BFF -->|"DATA_SOURCE=bigquery"| CAP
  CAP -->|"read-only SELECT"| BQ
  BFF -->|"DATA_SOURCE=mock"| MOCK
```

*Nothing points back from the GUI to the job: the pipeline writes its tables
as before, and the GUI only reads them.*

- **The browser never sends SQL.** It names a query and passes its
  parameters. The backend-for-frontend (BFF) holds the SQL, binds the
  parameters, dry-runs the query and caps the bytes billed (10 GiB by default).
  The UI shows the estimate. Fetched rows are cached in memory and never
  written anywhere.
- **Two data sources, one contract.** `DATA_SOURCE=bigquery` reads the
  tables. `DATA_SOURCE=mock` serves seeded fixtures that parse against the
  same types, so the app runs with no GCP access. The types are generated from
  the Python-side schemas and the metric catalogue, and CI fails when they
  drift.

```mermaid
flowchart LR
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599

  subgraph local["💻 default: local"]
    DEV["⚙️ BFF on<br/>127.0.0.1"]:::cpu
  end
  subgraph cloud["☁️ optional: Cloud Run"]
    IAP["🛡️ IAP<br/>who may open it"]:::cpu
    SVC["⚙️ same container<br/>read-only account"]:::cpu
    IAP --> SVC
  end
  BQ[("🗄️ project tables")]:::store

  DEV -->|"your ADC<br/>named SELECTs"| BQ
  SVC -->|"Data Viewer<br/>+ Job User"| BQ
```

*One panel per deployment mode. Locally, the BFF listens on `127.0.0.1` and
queries with the Application Default Credentials of whoever runs it; those may
carry more than read access, so read-only rests on the BFF running named
`SELECT`s only. On Cloud Run, Identity-Aware Proxy decides who may open the
app, and the container queries as a service account that holds only BigQuery
Data Viewer and Job User, so IAM enforces read-only as well.*

The GUI stays in the source repository. The pipeline does not depend on it,
and it is not part of the Dataflow Solution Guides copy
([ADR 0040](adr/0040-dsg-donation-golden-source-sync.md)). Managed dashboard
services (Looker, Looker Studio, Dataplex) stay out
([ADR 0001](adr/0001-no-managed-gcp-services.md)); the rule that allows this
GUI and keeps them out is [ADR 0042](adr/0042-self-hosted-platform-gui.md).
Its FINE-TUNING section reads the two telemetry tables of §7.3 the same way,
with a sub-section per engine that fine-tunes
([ADR 0056](adr/0056-model-side-telemetry.md) D9; what its numbers mean:
[the design document](designs/2026-12-17-fine-tuning-telemetry.md) §4 to §6).
Code: [`gui/apps/web/src/router.tsx`](../gui/apps/web/src/router.tsx).
