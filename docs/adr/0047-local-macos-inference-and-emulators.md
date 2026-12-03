# ADR 0047 — A local Apple Silicon stack: the production client over vllm-metal, BigQuery and GCS emulators

**Status:** ACCEPTED on an Apple M6 / 32 GB (2026-12-01; extended 2026-12-02 with D7–D9 and 2026-12-03 with D10–D12) — the opt-in suite (`pytest -m "local_llm or emulator"`, 13 tests: one real-model launch per engine, one relational launch per public-data model, one relational launch written by the model) is green on branch `vllm-local-macos`; see Acceptance.
**Evidence:** the server bake-off, [`docs/designs/2026-12-01-local-llm-server-bakeoff.md`](../designs/2026-12-01-local-llm-server-bakeoff.md) (raw results `runs/local_bakeoff/*.json`), the emulator checks recorded under Context, and the timings in [`docs/LOCAL_STACK.md`](../LOCAL_STACK.md) §12.
**Supersedes:** [ADR 0010](0010-m4-local-smoke-mlx.md) — it ruled out vLLM on Apple Silicon ("Metal support is experimental at best"); an official Metal backend now exists and passes this project's request, and the in-process MLX client ADR 0010 introduced is removed (D7).
**Companion:** [`docs/LOCAL_STACK.md`](../LOCAL_STACK.md), the day-to-day guide (commands, the three relationship models, troubleshooting).
**Extends:** [ADR 0014](0014-vllm-model-client-owns-server.md) — the client still owns its server; only the command that starts it changes.
**Keeps:** [ADR 0001](0001-no-managed-gcp-services.md) (nothing managed, nothing external: the server is local and offline) · [ADR 0008](0008-ci-driven-builds.md) (images are still built in CI; no image is built or run locally) · [ADR 0041](0041-evaluation-standalone-package.md) (`FnApiRunner`, not Prism, for an in-process run).

## Context

Until now a laptop could run the unit suite with mocks and nothing real. A real LLM call, a BigQuery read or a launch needed a Dataflow job on a GPU worker: minutes of queueing and worker start before the first line of feedback, and a GCP project to have at all. The only local real-LLM path was the in-process `MLXModelClient` (ADR 0010), which shares no request code with production: no guided decoding, the schema pasted into the prompt, `n` choices generated one after another, a lenient brace-scanning parse. A prompt or schema change that worked there said little about what vLLM would do.

Three facts made a faithful local stack possible:

1. **The production client already serves a local directory**, and its server launch is one method. `VLLMModelClient._server_command()` builds the argv; everything else (readiness poll, reuse probe, spawn lock, the chat request, the strict parse, teardown) does not care what answers on the port.
2. **vLLM now has an official Metal backend.** [vllm-metal](https://github.com/vllm-project/vllm-metal) ([announcement](https://vllm.ai/blog/2026-09-22-vllm-metal-v0-28-0), [docs](https://docs.vllm.ai/projects/vllm-metal/en/latest/)) is a platform plugin under the vLLM project: upstream's OpenAI frontend, scheduler and structured-output path, with MLX doing the tensor work. Its `vllm serve` takes upstream's flags.
3. **The pipeline's BigQuery reads all go through `google.cloud.bigquery.Client()`**, which honours `BIGQUERY_EMULATOR_HOST`; `google-cloud-storage` honours `STORAGE_EMULATOR_HOST`.

Two things stood in the way, and both were measured rather than assumed:

- **Neither Apple Silicon server supports Python 3.14**, the only Python this repository runs (vllm-metal: 3.12–3.13; [vllm-mlx](https://github.com/waybarrios/vllm-mlx): 3.10–3.13). A server cannot be a project dependency. It has to be a separate install running as a separate process, which is exactly what ADR 0014 already prescribes for production.
- **Beam's `WriteToBigQuery(FILE_LOADS)` ignores the emulator variable.** Its load jobs go through an apitools client whose base URL is a class attribute (`BigqueryV2.BASE_URL`), not an option; the request to make it configurable covers the Java SDK only ([apache/beam#28149](https://github.com/apache/beam/issues/28149)). With that attribute repointed and anonymous credentials supplied, the unchanged sink was observed to land rows in [goccy/bigquery-emulator](https://github.com/goccy/bigquery-emulator) through [fake-gcs-server](https://github.com/fsouza/fake-gcs-server) for `CREATE_NEVER`, `CREATE_IF_NEEDED` and `WRITE_TRUNCATE`.

The emulator is not BigQuery, and three of its behaviours shape the design (0.8.1):

| Observed | Consequence |
|---|---|
| "Already exists", "not found on delete" and unsupported SQL come back as HTTP 500 with reason `internalError`, which google-cloud-bigquery retries for 10 minutes per call (40 for a query job). A `create_dataset(exists_ok=True)` on an existing dataset held a script for 8 minutes. | The shims cap the client's default retry deadlines at 5 s. The pipeline's best-effort probes (`INFORMATION_SCHEMA.PARTITIONS`, absent in the emulator) then fail fast into the `except` they already have. |
| A numeric `maxLength` / `precision` / `scale` in a table schema is rejected. | Seeded tables use `derive_bq_load_schema`, the name/type/mode/description projection the pipeline's own load jobs already use. |
| The reply to an uploaded load job carries no state; the Python client reads that as "not started" and re-submits. A load job that reads `gs://` from the GCS emulator completes normally. | The fixtures are seeded with `insert_rows_json`, the public tables with load jobs from the bucket (D8). The driver-side stores that load with `load_table_from_json` (pool, stats and fan-out caches) were first left off locally; D10 turns them on by sending that one call down the route that completes. |
| It keeps every query's result, in a dataset of its own that never expires, and its Go heap had no limit: in a 2 GB VM the third relational launch was OOM-killed. With `GOMEMLIMIT` a dozen fit, each a little slower than the last; dropping the result datasets afterwards kept memory flat but not speed, and cost more than a restart. | The emulator is treated as disposable (D9): `GOMEMLIMIT` in the compose file, a reset that reseeds in seconds, a launcher note when results have piled up, and an emulator test session that starts from a reset. |
| It has no indexes: an anti join of two 70,000-row tables did not finish in ten minutes. | The key check of `peek.py fk` is a set difference (`EXCEPT DISTINCT`), two seconds on the same tables. |

## Decision

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  subgraph PROD["☁️ Dataflow worker — unchanged"]
    E1["⚙️ engine"]:::cpu --> C1["🧠 VLLMModelClient"]:::gpu
    C1 -->|"same request"| S1["🧠 vLLM server<br/>CUDA, L4 / T4"]:::gpu
    P1["🔀 pipeline<br/>DataflowRunner"]:::beam --> B1[("🗄️ BigQuery")]:::store
    P1 --> G1[("🪣 GCS")]:::store
  end

  subgraph LOCAL["💻 Apple Silicon Mac — this ADR"]
    L["📄 run_local.py<br/>installs the shims"]:::data --> P2["🔀 same pipeline<br/>FnApiRunner"]:::beam
    E2["⚙️ same engine"]:::cpu --> C2["🧠 VLLMLocalModelClient<br/>overrides the launch only"]:::gpu
    C2 -->|"same request"| S2["🧠 vllm serve<br/>vllm-metal, own Python"]:::gpu
    P2 --> B2[("🗄️ bigquery-emulator")]:::store
    P2 --> G2[("🪣 fake-gcs-server")]:::store
  end
```

### D1 — `client_type=vllm_local` is the production client with one command replaced

`VLLMLocalModelClient` (`sdfb_beam/handlers/vllm_local_client.py`) subclasses `VLLMModelClient` and overrides exactly two methods: `_server_command()` (`vllm serve <dir> --served-model-name <dir> --host --port --max-model-len --gpu-memory-utilization`) and `_spawn_server()` (the spawn environment: `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`, an `atexit` terminate). `vllm_client.py` is not edited. A unit test asserts that nothing else is overridden and that `generate_json`, the reuse probe, the readiness poll and the parse are the base class's own functions, so a local run cannot drift from production silently.

The client serves a local directory in place and refuses a `gs://` URI. The served model name is the path as given, which should be relative to the repository root: that string is recorded in `validation_runs` and keys the free-text pool cache, and an absolute path would write a home directory into both.

### D2 — the server is vllm-metal, chosen by measurement

Both candidates were driven through the production client's own `setup()` / `generate_json()` / `teardown()` by `scripts/local/bakeoff_servers.py` on the unconverted production checkpoint. vllm-metal passed every gate; vllm-mlx did not. The gates, numbers, figures and reproduce commands are in the [bake-off write-up](../designs/2026-12-01-local-llm-server-bakeoff.md), which is the place to revisit this choice when either project releases.

Beyond the gates, vllm-metal is the closer stand-in: the structured-output decoder a schema is compiled by is the one vLLM uses on Dataflow, so a schema the local server accepts or mangles is evidence about production.

### D3 — the launcher is unchanged; a wrapper redirects the process

`scripts/local/run_local.py` calls `sdfb_beam.cli.run_pipeline.main` with the same flags a Flex launch passes. Before that it calls `emulator_shims.install()`, which:

- sets `BIGQUERY_EMULATOR_HOST`, `STORAGE_EMULATOR_HOST`, `GOOGLE_CLOUD_PROJECT` and `NO_PROXY`;
- makes `google.auth.default()` return anonymous credentials;
- repoints Beam's apitools `BigqueryV2.BASE_URL`, and disables apitools' own credential discovery and the per-sink GCE-metadata lookup;
- caps the BigQuery client's retry deadlines.

The wrapper passes `--client_type=vllm_local` and `--model_uri` as **flags**, ahead of the caller's own, and the local config file pins only the emulator's tables. A key in the file would win over a flag (ADR 0043): with the client pinned there, a run asked for `--client_type=fake` silently used the real one, which is how this was found.

It **refuses any host that is not loopback HTTP**: anonymous credentials are never aimed at a real endpoint. Because it patches process state it only holds for an in-process runner, so the wrapper passes `--runner=FnApiRunner` and refuses any other (`DirectRunner` hands the pipeline to Prism in Beam 2.76; ADR 0041 records why batch runs here avoid Prism). Nothing under `packages/` imports `scripts/local/`.

### D4 — two emulators under Colima, pinned

`scripts/local/compose.yaml` pins `ghcr.io/goccy/bigquery-emulator:0.8.1` and `fsouza/fake-gcs-server:1.56.1` (both publish `linux/arm64`), bound to loopback, state in memory, and the BigQuery one with `GOMEMLIMIT` set (the Context table says why). [Colima](https://github.com/abiosoft/colima) is the runtime: installed from Homebrew with no GUI and no licence step. `stack.sh up` starts both and seeds the tables; `down` is a clean slate.

### D5 — tests are opt-in by marker name

Two markers, `local_llm` and `emulator`. A conftest hook skips a test carrying one unless the `-m` expression names it. The default selection, `pytest -m "not gpu and not gcp"`, names neither, so CI, the DSG copy and every other laptop are unaffected and no documented command changes. Having opted in, a missing prerequisite fails with the command to run; it does not skip.

### D6 — what is deliberately not changed

| Left alone | Why |
|---|---|
| `docker/flex_template_metadata.json` accepts `^(vllm\|fake)$` | the template refuses `vllm_local`, so the value cannot reach a Dataflow launch (D7 took `mlx` out of that pattern; it adds nothing to it) |
| `composer/` (`("vllm", "fake")`) | same |
| `docker/Dockerfile`, the `gpu` extra | the `local` extra carries a darwin/arm64 marker; the image's dependency set is identical (compared from `uv export`) |

### D7 — the in-process MLX client is retired

`client_type=mlx` (`MLXModelClient`, ADR 0010) is removed, with its `mlx` extra, `scripts/hello_synthetic_mlx.py` and `docs/M4_LOCAL_SMOKE.md`. It ran `mlx-lm` inside the pipeline's process with the schema pasted into the prompt: no guided decoding, `seed`, `top_p` and `top_k` accepted and ignored, `n` choices generated one after another. Nothing automated used it, it shipped in the Solution Guides copy although it could not run on Dataflow, and a green run on it said little about vLLM. `vllm_local` covers what it was for, with the production request.

Two launch surfaces change with it, and both are visible to a deployment:

| Surface | Change | Effect |
|---|---|---|
| `docker/flex_template_metadata.json` | `client_type` accepts `^(vllm\|fake)$` | a launch with `mlx` is refused by the template; before, it failed on the worker, where the dependency is not installed |
| the config reference (`catalogue.yaml`, rendered `generator.yaml`) | the `client_type` comment names `vllm`, `vllm_local`, `fake` | `generator_defaults_digest` changes once: a `generator_defaults_mismatch` WARNING if image and DAG are deployed out of step. No default value changes |

The frozen configuration goldens are not regenerated: `config_parity.REMOVED_CHOICES` takes the value out of master's list the way `ADDED_CHOICES` appends one, and a test holds both to that.

What is lost, plainly: a real-model check with no server to install, and the only local path that was shown to load Gemma 4 E4B. vllm-metal has been measured here with Qwen 2.5 7B only; Gemma 4 on it, and the stack on a 24 GB Mac, are untested.

### D8 — public relational data, fetched once and never committed

Local launches need related tables, and the ones the Solution Guides deployment uses (`bigquery-public-data.thelook_ecommerce`) cannot be queried without a GCP project. The same tables are published as Parquet in the public bucket Google's [Analytics Lakehouse solution](https://github.com/GoogleCloudPlatform/terraform-google-analytics-lakehouse) copies from, readable with no account. `scripts/local/public_data.py` downloads six of them into `data/` (gitignored), pinned by size and MD5, and `seed_emulators.py` loads a **referentially closed subset**: a deterministic sample of users with everything they reach, checked for unique keys and zero orphans, composite keys as tuples, before anything is loaded. In the pinned export all six primary keys are unique and none of the eight foreign keys has an orphan.

Three relationship models run on it. One is the deployment's own (`config/relationships/gcp_public_fk_example.yaml`); the other two exist for the local stack and live in `scripts/local/relationships/`, outside the folder whose example models ship. Each has a panel in [`docs/LOCAL_STACK.md`](../LOCAL_STACK.md) §5.

| Model | Shapes it exercises |
|---|---|
| the deployment's | 1:N chain, widened driving edge, implied edge, external parent |
| `thelook_star.yaml` | five tables and two roots in one job, an independent (star-dimension) edge |
| `thelook_inventory.yaml` | chained driving edges, the last one-to-one |

The public tables keep to their own datasets (`thelook_ecommerce`, landing in `thelook_synthetic`): the fixtures also have an `orders`. The relationship model is a launcher **flag** (`--relationships`), and the local config file no longer sets `relationships_uri`, for the reason D3 gives for the client. A true diamond (a conditional edge) is not in this data.

### D9 — the emulator is disposable, and the rest is inspectable

The BigQuery emulator's memory and response times grow with every query until it is restarted (Context). Rather than work around that inside it, the stack makes a restart cheap and visible: `stack.sh reset` reseeds in seconds, the launcher and `peek.py tables` print a note once results have piled up, a stopped emulator is reported in one line, and the emulator test session starts from a reset.

`scripts/local/peek.py` answers the daily questions with no Cloud SDK: tables, rows, any query, the latest `validation_runs`, the DLQ, bucket objects, and `fk`, which counts duplicated primary keys and orphan keys of a relationship model on what landed. `stack.sh llm` runs the server in the foreground with the client's own command and environment; the reuse probe the client inherits then makes every launch attach to it, so its log is in view and the model is loaded once.

### D10 — every provisioned table exists locally, and the stores are on

A deployment provisions six tables from `config/bq_schema/`: the DLQ and `validation_runs`, and four stores a launch reads and writes when its config names them (`rag_chunks`, `freetext_pools`, `source_table_stats`, `fk_fanout_stats`). The first version of this stack created the first two and left the stores off, because three of them are written with `Client.load_table_from_json`, an uploaded load job the emulator never finishes (Context). A local launch therefore skipped the RAG population, the pool branch and its barrier, the statistics write and the fan-out cache: the branches where a change to a store, or anything that travels with one, would show.

`seed_emulators.py` now creates every `<dataset>/<table>.schema.json` it finds, and `emulator_shims.install` replaces `load_table_from_json` with the same load job reading its rows from the GCS emulator: the rows are written to the bucket as newline-delimited JSON and `load_table_from_uri` loads them with the caller's schema and write disposition. It stays a load job, not a streamed insert, and nothing in `packages/` changes.

Both local config files name three of the four stores (pools, source statistics, fan-out statistics), and a test keeps the files and the seeded tables in step. The fourth, `rag_chunks`, is created and left to a flag (`-- --rag_chunks_table=sdfb-local.synthetic_rag.rag_chunks`). It works: a launch populates it and the next one reuses it. But every launch then writes embedding vectors and reads them back, the emulator keeps each result (Context), and with it on by default the emulator test session ran the 2 GB VM out of memory. One test names it by flag, so the branch is still exercised.

### D11 — skewed, partitioned sources are real rows, chosen

`thelook_ecommerce` gives the stack its relational shapes. It does not give it what a single wide warehouse table has: one fact stored in two columns, an ordered pair of instants, a total that is a sum of parts, columns that are NULL together, a closed code list of a few hundred values, and partitions of very unequal size. A generator can only be shown to reproduce those on a source that has them.

Inventing such a table was ruled out for the reason D8 rules out invented tables. Instead `scripts/local/skew_scenarios.py` takes two monthly files of `bigquery-public-data.new_york_taxi_trips.tlc_yellow_trips_2022`, published as Parquet in the same public bucket as D8's tables, pinned the same way, and builds each **scenario** as a seeded choice of real rows: an even sample, a few hot days, one dominant pickup zone with a tail of zones seen once, two halves of the calendar that differ in every other column, and a table of fourteen rows. No value is altered and none is made up; what changes is which trips are in the table. `seed_emulators.py --scenario NAME|all` loads them into `nyc_taxi`, each partitioned by day on `pickup_datetime` (the emulator keeps a table's partitioning, which is what a launch reads back) with its columns described.

### D12 — the inner loop evaluates offline, from what landed

The evaluator (ADR 0041) plans with BigQuery SQL the emulator answers wrongly or not at all (`APPROX_QUANTILES` unsorted, no time travel, no job metadata). It also has an offline mode that takes rows from JSON files and computes the same planning statistics exactly. `scripts/local/loop.py` joins the two halves: it launches with the unchanged launcher, reads the source and the landed rows back from the emulator into that format, runs `sdfb-eval` on them, builds the digest the evaluation report prompt reads, and prints a scoreboard. The stages are the cloud's own; only the transport between them is local.

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  L["🔀 run_local.py<br/>the launcher"]:::beam --> B[("🗄️ BigQuery emulator<br/>source, landed")]:::store
  B --> X["⚙️ loop.py export<br/>reference order"]:::cpu
  X --> F[("📄 fixture<br/>JSON rows")]:::store
  F --> E["🔀 sdfb-eval<br/>offline"]:::beam
  E --> D["⚙️ evaluation_digest.py"]:::cpu
  D --> S[("📄 scoreboard<br/>runs/local_loop")]:::store
  F --> R["⚙️ row_checks.py<br/>rules, partitions"]:::cpu
  R --> S
```

Three choices keep it honest:

- **The reference panel is the generator's sample.** The source rows are exported in the launch's own order (`load_reference_rows`), so the evaluator's first `reference_rows` rows are the rows the generator saw and the next ones are rows it never saw. Without that the copying tests would compare against the wrong rows.
- **The scoreboard grades nothing.** It prints the evaluator's readings and statuses as they are. It adds two measurements the catalogue does not hold, because they are counts, not statistics: how rows spread over the day partitions, and the share of landed rows that break a rule the source obeys within a row (`row_checks.py`: an ordered pair, columns NULL together, a value that fixes another, a calendar part of a timestamp). A rule is kept only if columns paired at random would not obey it too.
- **The rules are not the engine's.** `row_checks.py` imports no engine code, for the reason ADR 0041 gives the evaluator its own package: a generator is not judged by its own idea of a rule.

The emulator's two habits shaped the rest. Its row listing and its extract jobs answer with the rows of another dataset's table of the same name, so landed rows are read with a query. And it keeps every query result (D9), of which a whole source table is the largest: the source side of an export is read once per table content and kept under `runs/local_loop/_sources/`, keyed by row count and a checksum, and `loop.py run --fresh` resets and reseeds before a run.

## The three `client_type` values

```mermaid
flowchart TB
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  subgraph V["vllm — production"]
    V1["🧠 VLLMModelClient"]:::gpu --> V2["🧠 vLLM, CUDA<br/>guided JSON"]:::gpu
  end
  subgraph VL["vllm_local — this ADR"]
    L1["🧠 VLLMLocalModelClient<br/>same request"]:::gpu --> L2["🧠 vllm-metal, Metal<br/>guided JSON"]:::gpu
  end
  subgraph F["fake — CI"]
    F1["⚪ FakeModelClient"]:::data --> F2["⚪ canned or echoed<br/>no model"]:::data
  end
```

| Value | Runs on | Server | Guided JSON | Strict run | Accepted by the Flex template |
|---|---|---|---|---|---|
| `vllm` | Dataflow L4/T4 | vLLM, owned by the client | yes | yes | yes |
| `vllm_local` | Apple Silicon | vllm-metal, owned by the same client code | yes | yes | **no** |
| `fake` | anywhere | none | n/a | no | yes |

## Alternatives considered

- **vllm-mlx as the server.** Faster to install (`uv tool install`), a rich feature set, but its own CLI and its own constrained-decoding path, and it failed gates the production request needs. Measured, not assumed: see the write-up.
- **Keep `MLXModelClient` and add guided decoding to it.** That would be a second implementation of what vLLM does, maintained here, and still a different request path. It was first left in place beside the new client, then removed (D7).
- **Committed sample data, or a seeded generator.** Rows in git were ruled out (no data in the repository), and invented tables would not be the ones the deployment generates from.
- **Persisting the emulator's tables across restarts** (`--database`). It reloads every stored query result as well, so a restart freed nothing; an in-memory emulator that reseeds in seconds is simpler.
- **A local sink instead of shimming Beam.** `build_pipeline()` accepts any sink, and a load-job sink over `load_json_rows` was the named fallback. It was not needed: the real `WriteToBigQuery` works with the shim, and keeping the production sink in a local run is the more useful test.
- **Native emulator binaries without Docker.** Less memory, but nothing reusable in CI, and a second way to run the same thing.
- **Docker Desktop / OrbStack.** Both work with the same compose file (`stack.sh` accepts either compose command); neither can be installed unattended.

## Consequences

- A change to prompts, schemas, engines, sinks or the launcher gets real feedback in minutes on a laptop, with no GCP project.
- A Beam upgrade can break the shim. `test_beam_load_jobs_go_to_the_emulator` runs in the **default** suite and fails first.
- The local stack measures **correctness**, never throughput: a laptop's tokens per second say nothing about an L4. Capacity questions stay with [`docs/RUN_PLAYBOOK.md`](../RUN_PLAYBOOK.md).
- The inherited reuse probe binds to **any** healthy server on the port that lists the model name. On a worker that is the point (ADR 0014); on a Mac it means a server left running, or another tool serving the same directory on port 8000, is used without a word. `vllm_reuse` in the log says so.
- vllm-metal is young (0.x) and tracks a newer vLLM than the image's lock. A schema accepted locally is strong evidence, not proof, for the pinned production version; the Dataflow E2E run remains the acceptance for a release.
- Two more things to keep installed on a development Mac (Colima, vllm-metal) and 14 GiB of weights.
- There is one local real-model path, not two, and it is the production client. A Mac that cannot hold the checkpoint has the fake client and Dataflow, as before ADR 0010.
- The BigQuery emulator has to be reset now and then; landed tables do not survive that. What needs to be kept is kept by rerunning: a launch is seconds to minutes.
- With the product's defaults the public tables need no LLM call at all (every text column is grown from its shape), so a "real model" relational run proves nothing about serving unless `--freetext_expansion=off` is passed. The guide says so and the model-in-the-loop test passes it.

## Acceptance

Falsifiable, on a set-up Mac (`scripts/local/bootstrap_macos.sh --weights --data`):

1. `uv run pytest -m "not gpu and not gcp" -q` is green and runs none of the opt-in tests.
2. `uv run pytest -m emulator -q`: the reference SELECT and live DDL extraction read the emulator; a launch with `--client_type=fake` lands 20 rows with 20 distinct keys, an empty DLQ and a `PASSED` row in `validation_runs`.
3. The same command: the seeded public subset has no orphan on any of its eight foreign keys, checked by SQL in the emulator; and for each of the three relationship models one launch of `order_items` lands every table of the component, each recorded `PASSED` with an empty DLQ, with no duplicated primary key and no orphan key. The inventory model lands no stock item twice in `order_items`.
4. `uv run pytest -m local_llm -q`: `generate_json(..., n=4)` against the real server returns 4 choices, every value matching the schema's `pattern`; a seeded request repeats; a second client binds to the running server without spawning.
5. `uv run pytest -m "local_llm or emulator" -q`: for `b1_rag` and for `b2_library`, one launch with the real model lands 20 rows, records `PASSED` with the repo-relative `model_uri`, and logs `vllm_ready` or `vllm_reuse` (a run that never reached the model fails this test); and one relational launch with `--freetext_expansion=off` lands its component with keys intact and logs `freetext_pool_built`.
6. With `scripts/local/stack.sh llm` running, two consecutive launches each log `vllm_reuse`, neither starts nor stops a server, and the server answers afterwards.
7. `git diff master -- composer/ docker/Dockerfile` is empty; `vllm_client.py` differs by one docstring sentence and `docker/flex_template_metadata.json` by the `client_type` parameter (D7).
8. `uv run python scripts/local/seed_emulators.py --scenario all` loads five partitioned tables into `nyc_taxi`, and `uv run python scripts/local/skew_scenarios.py check` prints the skew each is named for.
9. A relational launch with the local config writes `source_table_stats` and `fk_fanout_stats` rows and logs `pool_branch_setup_done`; with `--rag_chunks_table` named it also writes `rag_chunks` rows (D10).
10. `uv run python scripts/local/loop.py run --table trips --source_dataset nyc_taxi --fresh` ends with a scoreboard in which the evaluator fails `table.corr_max_delta` and `table.detection_auc`, every source-dependent pair is lost and none is invented, and the rules `pickup_datetime <= dropoff_datetime` and the four columns NULL together are broken on a visible share of the landed rows: the defect the engines are known to have (the baseline in [`docs/designs/2026-12-03-local-inner-loop-baseline.md`](../designs/2026-12-03-local-inner-loop-baseline.md)).

## Figure provenance

The measured figures belong to the bake-off write-up and are generated by `scripts/doc/make_local_server_bakeoff_figures.py`; the loop's wall-clock times are in the guide (`docs/LOCAL_STACK.md` §12). This ADR types no measured number of its own beyond the emulator observations in Context, which were read off the runs that established them. The two diagrams above are inline mermaid in the house classes; the three relationship-model panels are in the guide.

| Source | Link | Retrieved |
|---|---|---|
| vllm-metal (vLLM project) | <https://github.com/vllm-project/vllm-metal> · <https://docs.vllm.ai/projects/vllm-metal/en/latest/> | 2026-12-01 |
| vllm-metal announcement | <https://vllm.ai/blog/2026-09-22-vllm-metal-v0-28-0> | 2026-12-01 |
| vllm-mlx | <https://github.com/waybarrios/vllm-mlx> | 2026-12-01 |
| vLLM structured outputs | <https://docs.vllm.ai/en/latest/usage/structured_outputs.html> | 2026-12-01 |
| goccy/bigquery-emulator | <https://github.com/goccy/bigquery-emulator> | 2026-12-01 |
| fake-gcs-server | <https://github.com/fsouza/fake-gcs-server> | 2026-12-01 |
| Colima | <https://github.com/abiosoft/colima> | 2026-12-01 |
| Beam: configurable BigQuery endpoint | <https://github.com/apache/beam/issues/28149> | 2026-12-01 |
| Qwen2.5-7B-Instruct (Apache-2.0) | <https://huggingface.co/Qwen/Qwen2.5-7B-Instruct> | 2026-12-01 |
| Analytics Lakehouse solution (the public `thelook_ecommerce` export, Apache-2.0 bucket) | <https://github.com/GoogleCloudPlatform/terraform-google-analytics-lakehouse> | 2026-12-02 |
