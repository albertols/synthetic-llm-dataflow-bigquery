# ADR 0056 — A job records its adapters and their fits in BigQuery, beside `validation_runs`: a row per table, built from the adapter store and loaded best effort

**Status:** PROPOSED (2026-12-17), on `feat/fine-tuning-telemetry`. In, with tests: the `adapter_fits` table and its row, the two files a fit leaves beside its manifest, the launcher's table check, the best-effort load, the preflight's report. Decided here and not yet in: the serving rows (D8) and the GUI section that reads both (D9). Not yet run on Dataflow: nothing here has.
**Amends:** [ADR 0054](0054-b5-nemo-safe-synthesizer.md) (a fit leaves its loss curve beside its manifest, and the fit stage leaves which launch fitted the adapter; the manifest, the runtime string and the fit key are as they were).
**Keeps:** [ADR 0042](0042-self-hosted-platform-gui.md) (the GUI reads BigQuery with named `SELECT`s and nothing else) · [ADR 0044](0044-generation-record.md) (the identity columns are `validation_runs`' own) · [ADR 0001](0001-no-managed-gcp-services.md).

## Context

An engine that fine-tunes has a model side that nothing shows. For `b5_nemo_safe_synthesizer` the facts exist, in three places a reader cannot join:

| What one wants to know | Where it is today | What is wrong with that |
|---|---|---|
| an adapter's rank, modules and size | `adapter_config.json` and the weights file, in the adapter store | a bucket nobody lists, and the GUI may not read |
| how its fit went | `sdfb_manifest.json` beside it | the same; the first and last loss only |
| the loss curve | one `nemo_fit_progress` line every 30 s in the job log | kept as long as the log is, and the line names no adapter |
| which job trained it, which reused it | nowhere: `nemo_fit_published` and `nemo_fit_cached`, per job | lineage is a search across jobs' logs |

The owner's de-identified report of three five-table launches (2026-12-15 to 2026-12-17) is what made the gap visible: of the seven adapters in the store, six had their fit ended by the time cap, and telling which, by how much and under which settings took a script over three sources. Nothing was measured again here.

The GUI's rule is one sentence ([ADR 0042](0042-self-hosted-platform-gui.md) D2): it runs named read-only `SELECT`s on the project's BigQuery tables. So whatever a section about fine-tuning shows has to be in BigQuery first.

## Decision

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  N["🧠 the fit process<br/>keeps the loss curve"]:::gpu
  F["🔀 FitAdapter<br/>one fit row per table"]:::beam
  S[("🪣 adapter store<br/>manifest · curve · origin")]:::store
  G["🛡️ AwaitAdapters<br/>generation waits here"]:::beam
  B["🔀 BuildAdapterFitRow<br/>after a Reshuffle"]:::beam
  L["🔀 load, best effort<br/>one job per table"]:::beam
  T[("🗄️ adapter_fits<br/>beside validation_runs")]:::store
  U["⚪ the GUI<br/>named SELECTs"]:::data
  N --> F --> S
  F --> G
  F -.-> B
  S --> B --> L --> T --> U
```

_The dotted edge is the one that matters: the row is built off the fit's output, behind a shuffle, so the generation that waits on the fits never waits on a row._

- **D1 — Telemetry lands in BigQuery, written by the job that produced it.** The alternatives each cost something the GUI or an operator would have to carry:

  | Option | Why not |
  |---|---|
  | a log router sink that exports `SDFB_MILESTONE` lines | a sink per project, SQL that parses text, and nothing on the local stack, which has no Cloud Logging |
  | files in the bucket, read by the GUI | a second read path, against ADR 0042 D2, with its own caching and its own emulator |
  | files in the bucket, loaded by a step after the job | the same tables, plus a step somebody has to run before anything shows |

  Two tables in `synthetic_data_quality` need none of that: `config/bq_schema/` is what Terraform, the emulators and the GUI's generated types already read.

- **D2 — The tables sit beside `validation_runs` and no flag names them.** A launch already says where its `validation_runs` table is; `adapter_fits` is the table of that name in the same dataset ([`sibling_table`](../../packages/sdfb-core/src/sdfb_core/telemetry.py)). No Flex template parameter and no Composer variable is added, so a deployment gains the rows by creating a table. Its columns are flat, with JSON held as text in STRING columns as `validation_runs.config` is: a nested or repeated column is one the BigQuery emulator misreads from a file.

- **D3 — The rows are a record of the run and never a part of it.** Four guards, each with a test that breaks it on purpose:

  | What could go wrong | What happens instead |
  |---|---|
  | the table is absent, unreadable or lacks a column | the launcher builds no branch: one `telemetry_table_skipped` WARNING with the `bq mk` or `bq update` line, and the graph the job had before ([`telemetry_tables`](../../packages/sdfb-beam/src/sdfb_beam/cli/run_pipeline.py)) |
  | the load job fails at run time | a `telemetry_load_error` WARNING. The write is one `load_table_from_json` in a catch-all, not Beam's `WriteToBigQuery`: that transform raises when its load job fails, and a table's update rate ([ADR 0045](0045-whole-model-launches.md) D9) has ended jobs here before |
  | one row holds a value the table refuses | the load ignores unknown names and skips a bad row; a loss that is not a number is written as NULL |
  | a row cannot be built | a `telemetry_error` WARNING and no row; a file that cannot be read costs its own columns, and `telemetry_error` on the row names it |

  A relational job loads every table's row in one job, for the same rate limit.

- **D4 — One row per table and job, a reuse included.** `outcome` is `trained`, `reused`, `failed` or `no_model`. Because the job that finds an adapter in the store writes a row too, an adapter's lineage is `WHERE adapter_key = @key`: the job that trained it and every job that served it, each with its generator version and its config digest. A bundle that Dataflow runs again finds what its first attempt published; the origin file (D5) says the launch is the same, so that job still reads `trained`.

- **D5 — The adapter store is the source, and a fit's manifest is not touched.** A fit now leaves two more files beside its adapter:

  | File | Written by | Holds |
  |---|---|---|
  | `sdfb_fit_progress.json` | the fit process, before the manifest | at most 300 points of the loss the trainer logged (step, seconds, loss, learning rate, peak memory), the trainer's arguments, the parameter counts |
  | `sdfb_fit_host.json` | the fit stage, before it publishes | the launch, the job, the generator version, the time |

  Neither is read by anything that serves or replays an adapter. The manifest is not given a field: a manifest that stops validating is read as no manifest and the table is fitted again, an hour of GPU each. `RUNTIME`, `spec_version` and `FitSpec` are unchanged, so every adapter in a store today is found under the key it has. An adapter fitted before this record is a row all the same, with what its manifest holds and NULL where a file is missing; the seven of the report appear on the next launch as `reused`.

- **D6 — A row holds counts and shapes, never a name or a value of the table.** An adapter is trained on source rows and is as private as they are ([ADR 0054](0054-b5-nemo-safe-synthesizer.md) D10). So the row reads the weights file's header and not a weight ([safetensors](https://huggingface.co/docs/safetensors/index): eight bytes of length, then JSON naming each tensor and its shape), counts the columns the model writes and leaves their names and the prompt in the manifest, and never opens NeMo's `dataset_schema.json`, which holds source values.

- **D7 — The columns are any fine-tuning engine's.** `engine` says which one wrote the row; the adapter columns come from the two files every [PEFT](https://huggingface.co/docs/peft/package_reference/lora) adapter directory has, and `adapter_method` tells LoRA ([Hu et al., ICLR 2022](https://arxiv.org/abs/2106.09685)) from its variants by the flag that names them: rsLoRA ([Kalajdzievski, 2023](https://arxiv.org/abs/2312.03732)), which is what NeMo Safe Synthesizer trains, and DoRA ([Liu et al., ICML 2024](https://arxiv.org/abs/2402.09353)). What only one engine knows goes in `extras`. A base quantised for training, QLoRA ([Dettmers et al., NeurIPS 2023](https://arxiv.org/abs/2305.14314)), is not in an adapter's files: the engine that does it says so in `extras`.

- **D8 — Serving rows: one per generation bundle, sampled off the request path.** Decided, not yet in. `serving_telemetry` holds what the model client counted for a table (requests, seconds, tokens from the response's own `usage`) and what the engine drew (requested, drawn, valid, rejected), and, from one process per worker, what the server itself reports at [`/metrics`](https://docs.vllm.ai/en/stable/usage/metrics/): its counters and histograms are cumulative, so a difference of two scrapes is a window and no per-request stream is needed. Every number is the gain since the process's previous row, so a reader sums. A bundle's outputs commit only when it succeeds, which the sums over `nemo_sampled` log lines do not respect. The scrape and an `nvidia-smi` query run on a thread of their own, with timeouts, under one key (`serving.telemetry_sample_seconds`, `0` for none); the request path gains two clock reads.

- **D9 — The GUI gets a section, not a new way to read.** FINE-TUNING, with a sub-section per engine that fine-tunes, reads these tables and `validation_runs` through named queries. ADR 0042 stands as written.

## What was not done, and why

- **The exact job totals** (`TotalGpuTime`, vCPU hours) and Dataflow's own GPU series ([GPU metrics](https://docs.cloud.google.com/dataflow/docs/gpu/gpu-metrics)) are in the Dataflow and Cloud Monitoring APIs, which neither a worker nor the GUI reads. An operator-run export can add them to a table later.
- **GPU utilisation during a fit.** The thread that follows the fit's output is the one whose silence ends a fit after ten minutes; a probe that hung there would end a healthy one. The curve already carries the fit's peak memory.
- **A held-out loss.** It takes rows from training, so it is a decision about the fit, not about recording it.
- **Past launches.** No backfill: their adapters arrive as `reused`, and their curves stay in the job log for as long as it is kept.
- **A cancelled job** leaves no row of a stage that had not finished; a fit's row is loaded early, when its branch ends.

## Consequences

- A project that creates `adapter_fits` gets, from its next launch, one row per table: the adapter's shape, the fit's report, its curve and its lineage. A project that does not is told once per launch and runs as before.
- The fit stage reads a job id from the GCE metadata server on Dataflow (one request, one second at most), as the `validation_runs` row's stage already does.
- A relational job gains one small load job and, per table, a shuffle of one element.
- `scripts/deployment_prerequisites.py` reports the table as step 4e: missing is a SKIP with its `bq mk` line, narrower an ACTION.

## Acceptance

| Claim | Where it is held |
|---|---|
| the row's columns are the committed schema's, flat, and the identity columns have `validation_runs`' types | `tests/unit/test_telemetry_schema.py` |
| a fit of today, a fit of before the curve, a failed fit and an unreadable store each give the row described in D4 to D6 | `tests/unit/nemo/test_fit_telemetry.py` |
| a load that raises, and a row that cannot be built, cost a job a WARNING and no table | `tests/unit/nemo/test_pipeline_adapters.py` |
| a launch without the table has the graph it had | the same file, and `tests/unit/cli/test_telemetry_tables.py` |
| a real fit writes the curve, and the manifest schema did not move | `packages/sdfb-nemo/tests/test_fit.py`, `tests/unit/nemo/test_runtime_contract.py` |

Open until a launch on Dataflow: that the row of a first launch reads `trained` with its job id, and the next launch's `reused`.

## Sources

Read 2026-12-17.

- vLLM, [Production metrics](https://docs.vllm.ai/en/stable/usage/metrics/) and [Metrics design](https://docs.vllm.ai/en/stable/design/metrics/): the series names, that they are cumulative, and that `model_name` is the served model.
- Hugging Face, [PEFT LoRA configuration](https://huggingface.co/docs/peft/package_reference/lora) and the [safetensors format](https://huggingface.co/docs/safetensors/index).
- Hu et al., [LoRA: Low-Rank Adaptation of Large Language Models](https://arxiv.org/abs/2106.09685), ICLR 2022 · Kalajdzievski, [A Rank Stabilization Scaling Factor for Fine-Tuning with LoRA](https://arxiv.org/abs/2312.03732), 2023 · Liu et al., [DoRA: Weight-Decomposed Low-Rank Adaptation](https://arxiv.org/abs/2402.09353), ICML 2024 · Dettmers et al., [QLoRA: Efficient Finetuning of Quantized LLMs](https://arxiv.org/abs/2305.14314), NeurIPS 2023.
- Google Cloud, [Dataflow GPU metrics](https://docs.cloud.google.com/dataflow/docs/gpu/gpu-metrics).
