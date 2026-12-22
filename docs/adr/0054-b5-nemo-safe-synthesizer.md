# ADR 0054 — `b5_nemo_safe_synthesizer`: NVIDIA NeMo Safe Synthesizer fine-tunes a base model once per table, inside the job, and the job's own vLLM server writes the rows through that adapter

**Status:** PROPOSED (2026-12-11), on `feat/b5-nemo-safe-synthesizer`. In, and proved on the local stack with a real model: the engine, the fit runtime (`packages/sdfb-nemo`), the fit stage and its gate in the DAG, the adapter store, adapters on the model server's command line, the launcher's side and every launch surface (Composer DAG, Flex template, local loop), the worker image's Dockerfile and its build scripts. **Run on Dataflow by an operator** (four launches of one five-table relational model on L4 workers, reported 2026-12-14 to 17, read here from de-identified reports; [Acceptance](#acceptance)). **Open:** this repository's own tiers, a fit at float16, and what the last launch left (D15, *Consequences*).
**Exception to:** [ADR 0013](0013-distribution-estimator-spine.md), which forbids routing the bulk rows through per-row decoding. This engine does exactly that, opt-in. ADR 0013 stays in force for `b1_rag` and `b2_library`, and `b1_rag` stays the default.
**Keeps:** [ADR 0001](0001-no-managed-gcp-services.md) (nothing managed, no external API: training and sampling happen on the worker) · [ADR 0006](0006-generation-engine-abc.md) (the `GenerationEngine` contract, unchanged) · [`docs/MODEL_LAYOUT.md`](../MODEL_LAYOUT.md) (weights from GCS, never the Hub) · [ADR 0014](0014-vllm-model-client-owns-server.md) (the client owns the server; `ModelClient` itself is untouched) · [ADR 0031](0031-joint-fk-key-draws.md), [0036](0036-parent-driven-fanout-generation.md), [0037](0037-multi-parent-children.md), [0046](0046-driving-key-candidate-keys.md) (keys by construction) · [ADR 0034](0034-generation-throughput-single-barrier-shared-engines.md) (one server per worker, shared across SDK processes) · [ADR 0041](0041-evaluation-standalone-package.md) (the standalone-project pattern, reused for the runtime).

## Context

[NeMo Safe Synthesizer](https://github.com/NVIDIA-NeMo/Safe-Synthesizer) (NSS, Apache-2.0) writes a table as JSON lines, fine-tunes a small instruct model on them with LoRA ([Hu et al., 2021](https://arxiv.org/abs/2106.09685); rank-stabilised, [Kalajdzievski, 2023](https://arxiv.org/abs/2312.03732)), and samples new lines from the fine-tuned model. It is the method of GReaT ([Borisov et al., ICLR 2023](https://arxiv.org/abs/2210.06280)) with a production recipe: a 3B-parameter base, a context of thousands of tokens, a server for sampling.

This repository's own comparison of its engines ([`docs/designs/2026-12-08-engines-compared.md`](../designs/2026-12-08-engines-compared.md)) records what the smaller row-writing recipe does on wide tables, and that it runs on the local loop only. NSS is the first candidate that could write wide rows, and the first engine here whose GPU work is training.

Four facts about NSS 0.2.1 shape every decision below:

| Fact | Consequence |
|---|---|
| It pins its own pandas, torch, transformers and vLLM, none of which this workspace's lock holds | it cannot be imported by a worker: its own environment, called as a process |
| On import it replaces the root logger's handlers and turns telemetry on | never in the SDK harness; switches set before its first import |
| Training and generation are separate stages that meet in files: the adapter, a prompt template, a schema | train once, sample anywhere |
| It has no notion of a key, a parent or a fan-out | keys stay with this repository |

One fact about this repository shapes the rest: an engine is built once per SDK process, one process per vCPU. A fit in `setup()` would train the same table eight to twelve times on one GPU and produce a different model each time.

## Decision

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  R["🐼 reference rows<br/>driver sample"]:::data
  B[("🪣 base model<br/>GCS prefix")]:::store
  subgraph fit["❄️ fit: once per table, before any table generates"]
    F["🔀 FitAdapterDoFn<br/>store hit → skip"]:::beam
    N["🧠 sdfb-nemo process<br/>NSS trains"]:::gpu
  end
  A[("🪣 adapter store<br/>adapter + manifest")]:::store
  subgraph gen["🔥 generate: every worker"]
    S["🧠 vLLM server<br/>base + adapters"]:::gpu
    E["⚙️ b5 engine<br/>replay · parse · refuse"]:::cpu
    K["⚙️ b2_library<br/>keys · fan-out"]:::cpu
  end
  L[("🗄️ landing tables")]:::store
  R --> F --> N --> A
  B --> N
  A -. "side-input gate" .-> E
  B --> S
  A --> S
  E <--> S
  K --> E --> L
```

### D1 — NSS trains; this repository serves, parses and decides what a row is

Training is NSS's own `HuggingFaceBackend`, unmodified wherever its assumptions hold. Sampling is not NSS's: the job already owns a vLLM server ([ADR 0014](0014-vllm-model-client-owns-server.md)), and that server is started with the table's adapter as a LoRA module. The engine sends the prompt to `/v1/completions`, reads JSON lines back, and checks each record against this repository's own profile and record model.

The prompt is never written twice. The fit process leaves a manifest beside the adapter (`sdfb_manifest.json`) holding what NSS itself would send, read from the objects it trained with: the schema prompt in the family's template, the token budget, the sampling values. The engine replays the manifest and holds no copy of NSS's templates, so the two cannot drift.

### D2 — the runtime is a project of its own (`packages/sdfb-nemo`)

A standalone uv project with its own lock, excluded from the workspace, in the pattern of `packages/sdfb-evaluation` ([ADR 0041](0041-evaluation-standalone-package.md)). It pins `nemo-safe-synthesizer` exactly and depends on the training stack only: no vLLM, no PII models. It imports nothing from `sdfb_core` or `sdfb_beam`; the two sides meet in a job file, the manifest and its exit status, and tests on each side hold the shared constants equal (`tests/unit/nemo/test_runtime_contract.py`).

`sdfb_nemo.backend` subclasses NSS's backend for three things and names each override so a release that drops one fails before a fit, not during it:

| Override | Why |
|---|---|
| the example assembler is seeded | upstream shuffles unseeded: two fits of one table would differ |
| a watch | a wall-clock cap, a heartbeat line, the loss curve for the manifest |
| precision and optimizer off upstream's hardware | float16 below CUDA compute capability 8.0; PyTorch's AdamW and an explicit device map on Metal and on a CPU |

On CUDA with accelerated bfloat16 the precision and the optimizer are upstream's.

### D3 — one fit per table per launch, in the DAG, found again by content

```mermaid
flowchart TD
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  T["🧺 one trigger element"]:::beam
  C{"🗄️ manifest<br/>in the store?"}:::store
  H["⚪ cached or failed<br/>nothing trained"]:::data
  K["🔀 take the machine's<br/>fit lock, look again"]:::beam
  P["🧠 fit process"]:::gpu
  Z0["📄 exit 0<br/>adapter + manifest"]:::store
  Z2["📄 exit 2<br/>failed manifest"]:::store
  Z1["∅ anything else<br/>once more, then give up"]:::data
  T --> C
  C -- yes --> H
  C -- no --> K --> P
  P --> Z0
  P --> Z2
  P --> Z1
```

`FitAdapterDoFn` is a branch of its own with one trigger element, the shape of the free-text pool branch. It trains in `process()`, not in `setup()`: the fit is the element's work, and a retried bundle finds what the first attempt published. Dataflow retries a failed batch bundle four times and logs only "operation ongoing" for a long call ([common errors](https://docs.cloud.google.com/dataflow/docs/guides/common-errors)), so the stage logs a heartbeat and its fit is idempotent.

The key is a hash of the resolved fit spec (`FitSpec`): the reference digest, the table, the columns the model writes with their JSON kinds, the base model, the served context, the GPU profile, the `nemo` keys that shape training, a seed derived from the digest, and the runtime's version string. A repeat launch with the same inputs trains nothing. The manifest is written last and read first, so a directory without one is a fit in progress and nobody reads it.

A table whose reference sample is under NSS's minimum for a fit has no model: `b2_library` generates all of it.

### D4 — one tenant on the GPU at a time

A fit takes the whole GPU and so does the model server. Three rules keep them apart:

- **Every table is fitted before any table generates.** In a relational job the fit rows of all tables are flattened into one side input that every table's requests wait on, a table with no adapter of its own included. The Flatten is not a shuffle.
- **Fits on one machine are serial**, under a loopback-port lock: the SDK containers of a worker share a network and not a filesystem ([ADR 0034](0034-generation-throughput-single-barrier-shared-engines.md)).
- **A b5 launch builds neither the RAG population nor the pool branch.** The engine reads neither, and both would start GPU work beside a fit.

### D5 — adapters are named when the server starts, not loaded while it runs

The launcher keys every table's adapter before the job starts and the model client carries the list. The server is started with `--enable-lora --lora-modules name=path …`, and a request names its adapter in the `model` field ([vLLM, LoRA adapters](https://docs.vllm.ai/en/stable/features/lora.html)). The same page says of loading an adapter at run time that it "should not be used in production unless it is an isolated, fully trusted environment"; here it would also race across SDK processes. The four LoRA flags are the client's own, so `serving.vllm_server_args` cannot name them and a failed start is not retried without them. A server that does not list this launch's fitted adapters is not reused.

### D6 — keys are not the model's

The engine subclasses `B2LibraryEngine`. Identity and primary-key columns, foreign-key tuples, fan-out, candidate keys, constants and the types a JSON line cannot carry stay with `b2_library` and the shared helpers; the model writes the other columns of each row B.2 has already keyed. Referential integrity and key uniqueness therefore hold by construction, as for every other engine. A constant here is one value in every sampled row. A column of one value that is NULL in some rows has two states, and the model writes it: left to `b2_library`, a column NULL in 99.7 % of the campaign's source landed never NULL. This is also what the literature on relational generation does: REaLTabFormer drops key columns before modelling and assigns them afterwards ([Solatorio and Dupriez, 2023](https://arxiv.org/abs/2302.02041)).

Three parties must agree on a table's adapter key and none can ask another, so the launcher computes it once (`sdfb_beam.nemo.launch.plan_table`), with the columns in-job parent edges will claim already left out, and puts it in the table's config. An engine built later, from a context a side input has amended, reads that key and does not compute its own.

### D7 — a refused record is drawn again, and never repaired

A record that is not a JSON object with exactly the manifest's columns, that holds a value outside its column's type, domain or range, or that the table's record model rejects, is dropped and counted by reason. The engine asks for more sequences within a bound and stops; a batch that comes out short is logged as short (`nemo_sampled`) and never padded.

A completion is read as a sequence of JSON objects, and reading is not repairing. NSS teaches one record a line, which for a SentencePiece tokenizer is a line break and then a space before the next record; an adapter stopped early writes whole records with only the space between them. Each object is read where it starts, as it was written, whatever whitespace separates it from the one before or sits inside it (a record spread over lines is that record), and a stretch that does not parse costs itself and not the records after it. NSS's own reader takes a line as one record and would refuse such a line whole: on the first table this was seen on, that was two records in three.

A date or a time is read in the one notation its column's values share, because the pipeline checks a batch's values of a column together and a column of mixed notations fails as a whole, every row of the batch with it. A TIMESTAMP with an offset other than UTC's, or with `Z`, is the same instant and is written in UTC; a TIMESTAMP with no offset names no instant and is refused (`type:<column>`), as is a DATETIME with one or a DATE with a time. On the card payments one such value in a few thousand sent whole batches to the DLQ as `schema.column` before this.

One notation is read, not refused: an integer written as a float without a fraction. NSS teaches an integer column that holds NULLs as floats, so the model writes `3.0` for 3; the engine lands 3, and still refuses `3.5`. The campaign's first table with such a column lost nearly every record to `type:<column>` before this was read as the same value.

### D8 — a failed fit fails its own table

A fit that cannot succeed as asked (a record longer than the served context, a base model of no known family, the accelerator's memory) leaves a manifest that says so, and is not tried again under the same key. Any other failure, the fit's own or around it (the base model's pull, a value the row encoder refuses, the store), is tried once more and then left unstored, so the next launch fits again. Neither raises: every table of a job waits on every fit, so a raise would take a batch of ten tables with it. The table's own requests then fail in the engine and reach the DLQ as `engine_failure`.

Three things keep a failure from becoming a hang or a second failure. The fit's process group is ended whenever the fit ends, so a process it left behind cannot hold the stage's read of its output, and with it the machine's fit lock. A fit that prints nothing for ten minutes is standing still and is ended then, not at its wall-clock bound: while it trains it says where it is every thirty seconds, inside an optimizer step too. And a completion request that fails is one seed without a text, drawn again; only every request of a call failing is an error.

A fit that is ended, or dies of a fault, says where it was: the interpreter writes each thread's frames to a file when the process is asked to stop, and the stage puts the innermost ones in `nemo_fit_failed` (`where=`). The first hang the campaign met stood for forty-five minutes between its plan and its first step, held the GPU for the whole bound and left nothing to say where; its second attempt trained.

The one thing the stage raises for is a model server already answering on the machine: that is the machine's state, not the table's, and on a worker nothing can start one before the gate.

### D9 — one new seam, and `ModelClient` is untouched

`TextCompletionClient` (`complete_text`) sits beside `ModelClient` in `sdfb_core.engines.base`: one continuation of a prompt per seed, sent as written with no chat template. The vLLM client, its local subclass and the fake implement it. Requests carry `n=1` and a 63-bit seed each, fanned out up to `nemo.sequences_per_request` at once: the server batches them all the same, and seeded `n>1` is not the same thing on every vLLM release. The engine itself never trains, so no trainer interface exists in `sdfb-core`.

### D10 — offline and silent

The fit process sets `HF_HUB_OFFLINE`, `TRANSFORMERS_OFFLINE`, NSS's telemetry switch and Weights & Biases' before NSS is imported, whatever the caller's environment held. NSS's PII replacement and its own evaluation are off: the first needs a 75 GiB GPU or an external endpoint, the second loads a Hub model, and this project has its own evaluator. NSS's output stays in a file in the fit's scratch directory, which holds the training rows and is removed with them; only the fit's own event lines, which hold counts and names and no value, reach the job log. A fit that dies says where: the error's type and the frames it passed through, and its message only when this project's code raised it, since another library's message can quote the data.

### D11 — who writes free text is a setting

```mermaid
flowchart LR
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  subgraph m["text_columns: model"]
    M1["🧠 adapter writes<br/>the text with the row"]:::gpu --> M2["⚪ text agrees<br/>with its row"]:::data
  end
  subgraph p["text_columns: pool"]
    P1["🧠 base model fills<br/>a pool once"]:::gpu --> P2["🎲 drawn apart<br/>from the row"]:::cpu --> P3["🛡️ source values<br/>rejected"]:::cpu
  end
```

`model` is the default because text that agrees with its row is what a row-writing model is for. It carries no rejection of source values, which is the engine's main privacy question, so the default waited on copy readings for both modes. The local campaign took them on one table ([evidence](../designs/2026-12-11-b5-nemo-safe-synthesizer.md), §6): no product name or SKU the model wrote was a value of the source, a third of its brands were brands the source has, and a classifier told model-text rows from the source far less often than pool-text rows. The default stays `model`. That reading is a fifteen-minute fit; it is to be taken again on a long one, which is when a model starts returning what it has seen.

### D12 — nine keys, and the base model is the launch's model

`serving.model_uri` is the base NSS fine-tunes and the model the server serves; the same server answers B.2's free-text prompts on the base and row completions on an adapter. NSS picks a model's family from a name in its path, so a launch whose path names none is stopped before a worker starts.

| Key | Default | What it does |
|---|---|---|
| `nemo.adapters_uri` | empty | where adapters are kept; empty is under the job's temp location, or `output/` in a checkout |
| `nemo.text_columns` | `model` | D11 |
| `nemo.fit_records` | unset | source records the fit shows the model; unset is NSS's rule |
| `nemo.fit_seconds_cap` | 3600 | one table's fit stops here |
| `nemo.records_per_example` | unset | records per training example and per completion; unset is what the served context holds |
| `nemo.lora_rank` | 32 | the adapter's rank |
| `nemo.row_temperature` | 0.9 | sampling temperature of row completions |
| `nemo.sequences_per_request` | 64 | completions kept in flight |
| `nemo.record_guide` | `off` | D13 |

The fit is told the served context (`serving.vllm_max_model_len`) and trains inside it, since the server rejects a request whose prompt and budget exceed it.

A training step's memory grows with the length of an example, and NSS's own recipe assumes a 40 GB GPU. When `nemo.records_per_example` is unset, a fit that runs out of accelerator memory starts again with half as many records an example (`nemo_fit_shrunk`), down to one; the manifest records the number the adapter was trained with, which is also how many records a completion then holds. A number the launch set is never changed: such a fit fails and says so.

### D13 — a completion can be held to the record's schema, as a setting

With `nemo.record_guide: schema` the model server holds each completion to one record: a JSON object of the model's columns in the order it was taught, each value of its column's JSON kind or null where the column is NULLABLE, a category of the reference sample where the column has a domain, and a number inside the reference sample's range. This is vLLM's structured outputs on the completions endpoint ([vLLM, Structured Outputs](https://docs.vllm.ai/en/latest/features/structured_outputs.html)), written without optional whitespace, the form the adapter was taught. The schema is built from the checks D7 applies (`parse.record_schema`), so what the guide allows is what the engine accepts, less what a schema cannot say: the range of a decimal or a timestamp, which travel as text, and what the table's record model checks. Those still decide. The ranges are not optional: the first guided launch had the categories without them and lost nearly every record of a 67-column table to two number columns. Whether a guided record may hold whitespace is the server's own setting and not a request's: D15.

```mermaid
flowchart LR
  classDef gpu  fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef cpu  fill:#1baf7a,color:#fff,stroke:#127a55
  classDef data fill:#6b7280,color:#fff,stroke:#4b5563

  subgraph off["record_guide: off"]
    P1["⚪ prompt"]:::data --> M1["🧠 adapter<br/>writes freely"]:::gpu
    M1 --> T1["⚪ several records<br/>a completion"]:::data
    T1 --> C1["🛡️ parse, check<br/>refuse, redraw"]:::cpu
  end
  subgraph schema["record_guide: schema"]
    P2["⚪ prompt<br/>+ record schema"]:::data --> M2["🧠 adapter<br/>held to the schema"]:::gpu
    M2 --> T2["⚪ one record<br/>a completion"]:::data
    T2 --> C2["🛡️ range, record model<br/>refuse, redraw"]:::cpu
  end
```

It is `schema` by default since 2026-12-17 (D15); it was `off` until two launches on the same adapters were read side by side. NSS samples unguided unless asked (`generation.structured_generation.enabled`), and an adapter fitted long enough writes the table by itself, several records a completion: `off` is for that adapter. The guide is for the adapter that was not: a wide table, or a fit the clock cut short, whose completions are records with a category the column does not have. On the local campaign's 67-column table a fit of sixteen optimizer steps landed no row unguided and nearly every row asked when held to the schema ([evidence](../designs/2026-12-11-b5-nemo-safe-synthesizer.md)). What the guide cannot do is make the model's choice among the categories a good one: it turns a refused row into a landed row, and the evaluator's readings say what that row is worth.

A guided launch sends one request a record, so `records_per_example` times as many as an unguided one; the prompt is the same in each. It is a setting and not a fallback the engine takes by itself: a batch's rows are the first valid records in seed order, and a switch that depended on what earlier batches saw would make them depend on the order of the batches. The setting shapes sampling only, so it is not part of the adapter's key: the same adapter serves both modes.

### D14 — a refused record says why, and a launch can ask to see a few

The first relational launch on Dataflow (2026-12-15, TinyLlama, five tables, adapters found again from the launch before) landed every table and was slow for a reason its log could count and not explain: on four of five tables 82 to 92 % of the records drawn were `invalid_json`, and the fifth, the only one whose fit had ended by itself, wrote 93 % valid records. "Does not parse" is where the reading stops, not why.

What every launch now logs, with no line added:

| Where | Field | What it says |
|---|---|---|
| `nemo_sampled` (one a sampling call, as before) | `json_errors` | the JSON reader's own messages for the stretches that did not parse, the three most frequent with their counts: `{"Expecting ',' delimiter":120}` |
| | `broke_at` | the column whose value was being written when the reader stopped, the three most frequent: a column's name, never a value |
| `nemo_adapter_poor` (ERROR, once a table and worker process) | `valid_share`, `draws_per_row`, `fit_stopped_by`, `sampling` | fewer than one record in four accepted of at least 200 drawn: each row costs many draws and batches come out short (D7). `sampling=stopped` when none at all was accepted: that process asks the adapter for no more rows |
| `nemo_fit_cut` (WARNING, once a table and job, from the fit stage) | `fit_steps`, `planned_steps`, `fit_records_in_cap` | the time cap ended this adapter's fit; `fit_records_in_cap` is the `nemo.fit_records` that would have ended inside it, with a tenth to spare |

What a launch can ask for: samples of what was refused, under the key that already governs prompt logging, `free_text.prompt_debug`. At most three per kind of reason, table and worker process, so a debug launch's log grows by tens of lines, not by the hundred thousand records it refused.

```text
prompt_debug   nemo_refused_sample text=                                   level
off            (no line)
redacted       "{\"aaaaaa\":\"aaaa\",\"aaaaaa\":\"999.99\" \"aaaaaaaa\":9,"   INFO
full           "{\"status\":\"paid\",\"amount\":\"120.50\" \"quantity\":3,"   WARNING
```

`redacted` keeps where the quotes, commas, braces and line breaks are and writes every letter as `a` and every digit as `9`: enough to see a missing comma or a record spread over lines, and nothing of what the model wrote. `full` is the text, for a run on data that may be logged; the model was trained on source rows, so its text can be theirs. Each sample carries `reason`, `error`, `column` and `at`, the offset in the refused stretch the excerpt is taken around.

**Revised 2026-12-17, after two more launches.** Three things those launches could count and not explain, and one line said too often:

| Seen | Why nothing said so | Now |
|---|---|---|
| One adapter answered 8,000 requests and 7 records came back, none valid: its table landed nothing | a completion with nothing in it was neither a record drawn nor a refusal, so `drawn` stayed 0 and `nemo_adapter_poor`, which waits for 200 drawn, never fired | an empty completion is one `no_record`: drawn, refused and counted. After 200 drawn with none accepted the process says so once and asks that adapter for no more rows (`sampling=stopped`); a request the server did not answer is not a record drawn, so a server that is away stops nothing. The table then fails its gate ([ADR 0039](0039-row-projection-before-the-graph.md), *Revision*) |
| 2,462 of one table's 2,468 cut completions stopped after the same number column, in whitespace | they were counted as `truncated`, beside the records a token budget really cut | a cut completion that was writing whitespace is `whitespace_run`, and its sample starts where the record stops, not a hundred characters into the whitespace. D15 is why it happened |
| 84 refused dates and times were sampled as a well-formed shape (`9999-99-99a99:99:99+99:99`) with an empty `error` | the fault was in digits the shape hides | a sample of a value that parsed and was refused says what is wrong with it and never the value: `month out of range`, `no offset`, `a time on a DATE`, `text for an INT64 column`, `above the reference sample's range` (`parse.refusal_detail`) |
| `nemo_fit_cut`, 34 lines for five adapters | every worker process that read a manifest said it | the fit stage says it, once a table and job, for a fit it ran and for one it found in the store (`artifact.log_fit_cut`); a worker's `nemo_ready` still carries `fit_stopped_by` |

`nemo_adapter_poor` stays once a table and worker process: the processes of a Dataflow worker share a GPU and a network and no file system, so nothing short of a stage of the DAG could say it once a job.

Two refusals joined D7's list on the same evidence:

- **`landing_type:<column>`.** A STRING source column the landing table types as a DATE accepted `1996-04-00` from the model: the source contract holds it and the load does not, and eight such rows went to the DLQ as blockers. The engine now reads the landing table's types (`GenerationContext.landing_types`, the same rule as `ValidateRecordDoFn`'s `schema.landing_type`) and draws such a record again.
- **A flag is two states.** A column that is one value in some rows and an empty string in the others was a constant to b2_library's profile, so b5 left it to b2_library, which landed the one value in every row: `column.empty_rate_delta` of 0.99 on four columns of that launch. The profile now calls it a category with its empties (`fidelity.profile_column`), which makes it the model's column here, as one value or NULL already was (D6's list in `frame.py`). b2_library's own launches gain the same fix. A table with such a column has a new column plan, hence a new adapter key: its adapter is fitted again on the next launch.

### D15 — the guide is the default, and a guided launch starts its server for compact records

Two launches of the same five-table model, on the same code and up to four L4 workers, one with `record_guide: off` and one with `schema` (an operator's project, 2026-12-16 and 17). The first fitted two of its tables again and found the other three; the second found those same five adapters and fitted nothing:

![The share of the records drawn that the engine accepted, per table, guide off and schema, on the same adapters](../designs/assets/b5-nemo-guide.png)

*Held to the record's schema, an adapter that wrote nothing landed its table.* The table whose adapter had answered with empty completions landed every row, and so did its child, which had had no parent key; sequences the server wrote per landed row went from 2.72 to 1.17, and generation from 33 to 21 minutes for twice the rows. Turning the guide on cost no fit: the setting is not part of an adapter's key (D13). That is why `schema` is now the default, and `off` the choice for an adapter known to write its table.

The same launch showed what the guide still lost. On one table 22 % of the sequences ran out of tokens, 2,462 of 2,468 of them after the value of one number column, in whitespace:

```mermaid
flowchart LR
  classDef gpu  fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef cpu  fill:#1baf7a,color:#fff,stroke:#127a55
  classDef data fill:#6b7280,color:#fff,stroke:#4b5563

  subgraph before["server at its defaults"]
    N1["🧠 a number<br/>six decimals written"]:::gpu --> C1{"⚪ next token<br/>the guide allows"}:::data
    C1 -->|"a comma"| R1["⚪ the record<br/>goes on"]:::data
    C1 -->|"space, line break"| W1["🧠 whitespace<br/>until the budget"]:::gpu
    W1 --> X1["🛡️ whitespace_run<br/>drawn again"]:::cpu
  end
  subgraph after["server started by a b5 launch"]
    N2["🧠 a number<br/>any length in range"]:::gpu --> C2{"⚪ next token<br/>the guide allows"}:::data
    C2 -->|"a digit"| N2
    C2 -->|"a comma"| R2["⚪ the record<br/>goes on"]:::data
  end
```

Three facts explain it, each read where it lives:

1. **A request cannot ask for compact output.** `VLLMModelClient.complete_text` sent `disable_any_whitespace` with every guided request since D13. vLLM's backends read that setting from the server's own configuration and from nowhere else ([`backend_xgrammar.py`](https://github.com/vllm-project/vllm/blob/v0.30.0/vllm/v1/structured_output/backend_xgrammar.py) and [`backend_guidance.py`](https://github.com/vllm-project/vllm/blob/v0.30.0/vllm/v1/structured_output/backend_guidance.py), `self.vllm_config.structured_outputs_config.disable_any_whitespace`; the same lines at v0.26.0 and in 0.34). The request's field is accepted and ignored. A server at its defaults therefore lets a record hold spaces and line breaks between any two tokens.
2. **The default backend stops a number with a range at six decimals.** D13 gives every number column the reference sample's range. [xgrammar](https://github.com/mlc-ai/xgrammar) writes a range as a pattern with at most six digits after the point; [llguidance](https://github.com/guidance-ai/llguidance), vLLM's `guidance` backend, allows any number of them.
3. **The adapter was taught up to ten.** NSS writes its training records with pandas' `to_json`, whose [`double_precision`](https://pandas.pydata.org/docs/reference/api/pandas.DataFrame.to_json.html) is 10.

The likely course, then: after a sixth decimal a model that wants a seventh may write a comma, which it never saw there, or whitespace; and after a line break, where every record it was taught ends, the next record's brace is refused and whitespace is what is left. `scripts/local/guide_probe.py` asks the two libraries directly, with no model, compiling one record schema the way each vLLM release does (xgrammar 0.2.8 and llguidance 1.7.6, the releases beside vLLM 0.34 on the development machine):

| What the guide is asked to accept | xgrammar, server defaults | xgrammar, no whitespace, vLLM 0.26 and 0.30 | xgrammar, no whitespace, vLLM 0.34 | guidance, no whitespace |
|---|---|---|---|---|
| a compact record, as the adapter is taught | yes | **no** | yes | yes |
| a space after each comma and colon | yes | yes | no | no |
| a number of ten decimals | **no** | no | **no** | yes |
| whitespace after a number, then more | **yes** | no | no | no |

Only the last column accepts what the adapter was taught and refuses the run, on every release read. With xgrammar and no whitespace, vLLM before 0.34 holds a record to a space after every comma and colon, a form no adapter was taught.

**Decision.** A launch whose `nemo.record_guide` is `schema` adds one flag to its model server's command line, `--structured-outputs-config {"backend":"guidance","disable_any_whitespace":true}` (`GUIDE_SERVER_CONFIG`; `sdfb_beam.nemo.launch.serve_compact_records`, logged as `nemo_guide_server`). The request no longer carries the field that did nothing. The flag rides with those of `serving.vllm_server_args` and shares their fate ([ADR 0050](0050-llm-requests-sized-and-observable.md) D4): a server that will not start with them is started once more without, and the launch says so (`vllm_server_args_dropped`); a launch that names `structured-outputs-config` there keeps its own value. `vllm_worker_stack` now names the two libraries' releases and the setting the server starts with, which no log of that launch did. `b1_rag` and `b2_library` launches start the server they always did.

What is shown and what is not. Shown: the three facts above, each at its source, and the table, on the development machine's releases. On that machine a launch with no setting of its own started its server with `backend='guidance', disable_any_whitespace=True` and all 150 guided records of a 14-column table were accepted. **Not shown:** that the column in the operator's launch holds values of more than six decimals (its values were never read here), so fact 3 is the likely cause and not an observed one; and the fix itself on CUDA. The development machine's server did not reproduce the run under its defaults either: it wrote numbers of eight decimals there, which the xgrammar library alone refuses, so its Metal path does not hold a completion to that grammar as a CUDA server does. Whatever started the whitespace, a server that refuses whitespace cannot run on in it; the next launch's `whitespace_run` and `truncated` counts on that table are the test.

## Alternatives considered

- **Call NSS's own `generate`.** It imports its pinned vLLM in the calling process and holds the GPU beside this job's server. Rejected: one more server per worker for the same work, and no way to share it across SDK processes.
- **Fit in `setup()`,** as the other fitted engines do. Rejected in Context: one fit per SDK process.
- **Load adapters at run time.** Rejected in D5.
- **Merge the adapter into the base and serve a model per table.** It needs no LoRA support in the server and costs a full copy of the weights per table and a server restart between tables. Kept as the fallback if the worker image's vLLM cannot load NSS's adapters.
- **Install NSS into the workspace environment.** Impossible while it pins another pandas and torch than the lock.
- **Let the model write keys and repair them afterwards.** Rejected in D6: integrity would become a measurement instead of a construction.
- **Constrain decoding to the schema.** NSS offers it and warns it costs quality and time; rejection after the fact (D7) leaves the distribution alone. Left out until rejection is shown to cost too much.

## Consequences

- **A launch has a training phase before its first row.** Its length is bounded per table by `nemo.fit_seconds_cap`, and fits on one worker are serial. A cold relational launch pays one fit per table; a repeat launch pays none.
- **A fit stopped by the cap is a shorter training, not a failure.** The manifest records what stopped it and the loss it reached.
- **A launch can land fewer rows than asked** (D7), and a table can land none (D8) while its siblings land all of theirs.
- **Adapters are trained on source rows.** The store must be as private as the source, and `nemo.adapters_uri` outlives a job when set.
- **Seed sweeps share one adapter.** The fit's seed comes from the reference digest, not the launch's seed, so runs that differ only by seed sample one model: their spread is sampling spread.
- **Workers need a second environment,** hence a second, larger image, which only b5 launches pull.
- **The base model's path must name its family.** The launcher refuses one that does not, and so does the generation DAG's `route` task (`composer/sdfb_batches.py::check_nemo_base`), before the Flex launcher pulls its image.
- **Every table still waits on every fit, and fits still run one at a time on a worker.** A five-table launch on one L4 spent five hours in its fits before its first row. Gating each table on its own adapter, and spreading fits over workers, were proposed and left out: the first needs adapters loaded into a running server (D5 rules it out), the second starts a server beside a fit on one card (D4). [ADR 0055](0055-serving-compatibility-registry.md) records the reasoning; `nemo.fit_records`, `nemo.fit_seconds_cap` and `nemo.adapters_uri` are what a launch sets meanwhile.
- **Not parent-conditioned.** A child's non-key columns are sampled without reading the parent row they will sit beside.
- **A served context shorter than the fit's rejects every completion.** The fit sizes its token budget to `serving.vllm_max_model_len`. Where the client has to clamp the served context to the GPU's free memory, requests exceed it and the table fails; the remedy is a context the card holds, which is also the adapter's key, so the table is fitted again. Since [ADR 0055](0055-serving-compatibility-registry.md) the server never asks for more than the base model has (a base shorter than `serving.vllm_max_model_len`, TinyLlama's 2,048 tokens under the default 8,192, used to stop the server at its start, after every fit), the fit is told the context the server will start with, and a server started with less than an adapter was fitted in says so (`nemo_context_short`).
- **`GenerateRecordsDoFn` no longer releases a shared engine's client early.** The DoFn that built a shared engine used to tear its model client down with itself while siblings still held the engine; harmless when the model was asked once at setup, it would terminate the server under an engine that asks on every batch. The last holder releases it now, for every engine.
- **Three things about NSS are relied on and not public API:** three backend methods, the prompt builder, and the minimum-rows check. The exact pin and the tests that name them are the guard.
- **A fit the cap cut is said once a job,** by the fit stage (`nemo_fit_cut`). It is still an adapter and not a failure; the launch of 2026-12-15 is one data point that it can be a poor one (D14), and the launch of 2026-12-17 one that the guide makes it a usable one (D15).
- **What that launch left open.** (1) Why a cut fit writes records that do not parse is not shown: the next launch's `json_errors` and `broke_at` are the evidence, and `nemo.record_guide: schema` on the same adapters is the comparison that costs no fit. (2) A fit that sizes itself to end inside its cap was considered and not built: it changes what `nemo.fit_records: null` trains on and cannot be tried on CUDA from the development machine. (3) Text the model writes was copied from the source on 23 of 33 text columns (`field.substantive_copy_rate` up to 0.155; privacy 0.914 against b1_rag's 0.994 on the same tables). Refusing a free-text value the source holds, with the rejection set of [ADR 0023](0023-source-domain-pool-rejection.md), was proposed and not built (decided 2026-12-16): until it is, `nemo.text_columns: pool` is the setting for a source whose text must not come back. (4) A model column that a key column determines loses that dependence, because the model writes its columns without reading the keys beside them (one pair on that launch: dependence 1.0 in the source, 0.01 landed).
- **A guided launch's server is not the server of the other engines.** It is started with the `guidance` backend and no whitespace (D15), so every guided request it serves, the free-text pool requests of `nemo.text_columns: pool` included, is written compact. A flag the server refuses is dropped with the launch's other pass-through flags, and the records then show it (`whitespace_run`).
- **An adapter that writes nothing costs 200 draws a worker process, not a launch** (D14, revised): the process stops asking, and the table fails its gate instead of passing with no row.
- **What the launches of 2026-12-16 and 17 left open.** (1) The fit stage was 69 % of a launch that had to fit two tables again, serial on the one worker the job had while it fitted: Dataflow does not add workers for two long elements, so waiting for a launch that has two workers during its fits waits for nothing. Spreading fits needs the stage to ask for workers and has not run on CUDA from here; it is the next thing to decide, not built. (2) Privacy is still behind `b1_rag` on every table (0.916 against 0.994), in a few text columns and in two columns of opaque keys the model learns whole; the copy guard of the entry above is still not built. (3) A table whose declared key the source repeats lands its repeats on some tables and not on others (repeat share 0.51 in the source, 0.00 landed, on one table): the model writes the columns of that key without reading which rows share it. (4) The evaluator fails `relationship.fanout_mean_ratio` on two edges whose landed mean equals the mean the launch measured, for `b1_rag` as well: its source-side basis for those edges is not understood. (5) `generation.batch_size` of 256 or more, as `nemo_batch_size_small` asks, has not been timed against 16.
- **Spreading fits and gating each table on its own adapter stay left out,** with a reason to look again: that launch found all five adapters and spent no time fitting, and the launch before it had one worker for its whole fit stage, so neither would have gained a second. Look again when launches usually miss the adapter store and the fit stage is three tenths or more of a launch that had two workers or more while it ran.

## Acceptance

Closed by tests on this branch:

- The engine contract of [ADR 0006](0006-generation-engine-abc.md) on a fitted adapter; refusal by reason; a short batch counted.
- A CPU fit of a random two-layer model through the real NSS backend leaves an adapter and a manifest that validates against the engine's schema; the three refusals of D8 each leave a failed manifest.
- On DirectRunner with fakes: both fits published before the first batch of either table; a second launch fits nothing; a failed fit sends its own table to the DLQ and the other lands every row; a child's key column holds its parent's landed keys.

- In CI (`nemo.yml`): the runtime's lock is current, its environment imports nothing of the generator's, and `docker/nemo/Dockerfile` builds on a stand-in for the project's image, self-check included.
- On the local stack with a real model (2026-12-11, `scripts/local/run_local.py`, TinyLlama on Metal, the public card-payments table): the fit ran inside `FitAdapterDoFn`, the adapter was published, the local server started with it, every row asked for landed with unique keys and an empty DLQ; the same launch again found the adapter (`nemo_fit_cached`) and trained nothing.
- The local campaign (2026-12-11 and 12, on Metal, [the evidence](../designs/2026-12-11-b5-nemo-safe-synthesizer.md)): every narrow table lands every row asked, the wide ones only under `nemo.record_guide: schema`; the card payments at the other engines' size, three seeds at 60 cards, land every row with unique keys, no orphan and an empty DLQ, and are read beside the other engines' stored sweeps; both modes of D11 are read for copies.
- D14, by tests: a stretch that does not parse reports the reader's message and the column it stopped in; `nemo_sampled` names both for a client that leaves a comma out; samples are three of a kind and masked unless `full`; a cut fit reports its steps and the `fit_records` that fit the cap; a value the landing type cannot hold is refused; a flag column is the model's and may be empty.
- D14's revision and D15, by tests: an empty completion is one `no_record`, a cut completion that was writing whitespace is a `whitespace_run` and says where the record stopped; an adapter that writes nothing is said once and asked no more, and a server that does not answer stops nothing; a refused value's sample says what is wrong with it for twelve kinds of fault and never the value; a guided launch adds the server's flag, an unguided one and a client with no server do not, and a launch's own value is kept; the flag is on the command line and is dropped with the others; a cut fit is said once by the fit stage, for a fit it ran and for one it found.
- On the local stack (2026-12-17, TinyLlama on Metal, the public users table, 14 model columns): with no setting of its own the launch logged `nemo_guide_server`, its server started with `backend='guidance', disable_any_whitespace=True`, and 150 of 150 guided records were accepted; the same server flag passed by hand on the commit before gave 151 of 153.
- Reported from the third and fourth Dataflow launches (2026-12-16 and 17, the same operator's project and model): requests sized by rows ([ADR 0036](0036-parent-driven-fanout-generation.md) D7) took one table from 7 h 16 min on three keys to 5 min 49 s on four workers, and generation from 7 h 56 min to 33 min; `json_errors`, `broke_at`, `nemo_fit_cut`, `nemo_adapter_poor` and the `landing_type:` redraw were read as designed; with `record_guide: schema` all five tables landed the rows their keys were drawn for, 20,595 in 43 min with no fit, and the evaluation read fidelity 0.902 and diversity 0.783 ahead of `b1_rag` on every table and privacy 0.916 behind it on every table.
- Reported from the first Dataflow launches (2026-12-14 and 15, an operator's project, L4 workers, the image's vLLM re-locked at 0.30.0, TinyLlama): the image built, five rank-32 adapters were served over `/v1/completions`, a five-table relational model landed 31,359 rows with every `validation_runs` row passed, and the second launch found all five adapters and fitted nothing. That is items 1 and 3 below as observed there; neither has run on this project's own tiers.

Open:

1. The worker image builds, and its vLLM serves an NSS adapter (rank-stabilised LoRA) over `/v1/completions` on a CUDA machine. Read from the source of the image's vLLM release and not yet run: [`vllm/lora/peft_helper.py` at v0.26.0](https://github.com/vllm-project/vllm/blob/v0.26.0/vllm/lora/peft_helper.py) accepts `use_rslora`, drops the configuration keys it does not know (a newer PEFT writes many) and refuses only DoRA, a bias and `modules_to_save`, none of which NSS's adapter has; [`vllm/config/lora.py`](https://github.com/vllm-project/vllm/blob/v0.26.0/vllm/config/lora.py) allows every rank `nemo.lora_rank` offers.
2. A fit on CUDA at each precision: bfloat16 (L4, A100) and float16 with the adapter in float32 (T4); the memory rule of D12 (`nemo_fit_shrunk`) on a GPU that needs it.
3. A Dataflow launch on GPU workers: one table, then a relational model, with `nemo_fit_published` once per table and a second launch that fits nothing (tiers `B5S0`, `B5T4`, `B5T4w` of `public_cloud/deploy/gcp/tiers.yaml`).
