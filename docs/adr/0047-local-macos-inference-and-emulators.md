# ADR 0047 — A local Apple Silicon stack: the production client over vllm-metal, BigQuery and GCS emulators

**Status:** ACCEPTED on an Apple M6 / 32 GB (2026-12-01) — the opt-in suite (`pytest -m "local_llm or emulator"`, 8 tests, one real-model launch per engine among them) is green on branch `vllm-local-macos`; see Acceptance.
**Evidence:** the server bake-off, [`docs/designs/2026-12-01-local-llm-server-bakeoff.md`](../designs/2026-12-01-local-llm-server-bakeoff.md) (raw results `runs/local_bakeoff/*.json`), and the emulator checks recorded under Context.
**Amends:** [ADR 0010](0010-m4-local-smoke-mlx.md) — it ruled out vLLM on Apple Silicon ("Metal support is experimental at best"); an official Metal backend now exists and passes this project's request.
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
| The reply to an uploaded load job carries no state; the Python client reads that as "not started" and re-submits. | Seeding writes rows with `insert_rows_json`. The driver-side stores that load with `load_table_from_json` (pool, stats and fan-out caches) stay off locally; they are optional by design. |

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

`scripts/local/compose.yaml` pins `ghcr.io/goccy/bigquery-emulator:0.8.1` and `fsouza/fake-gcs-server:1.56.1` (both publish `linux/arm64`), bound to loopback, state in memory. [Colima](https://github.com/abiosoft/colima) is the runtime: installed from Homebrew with no GUI and no licence step. `stack.sh up` starts both and seeds the fixture tables; `down` is a clean slate.

### D5 — tests are opt-in by marker name

Two markers, `local_llm` and `emulator`. A conftest hook skips a test carrying one unless the `-m` expression names it. The default selection, `pytest -m "not gpu and not gcp"`, names neither, so CI, the DSG copy and every other laptop are unaffected and no documented command changes. Having opted in, a missing prerequisite fails with the command to run; it does not skip.

### D6 — what is deliberately not changed

| Left alone | Why |
|---|---|
| `docker/flex_template_metadata.json` (`^(vllm\|mlx\|fake)$`) | the template refuses `vllm_local`, so the value cannot reach a Dataflow launch |
| `composer/` (`("vllm", "fake")`) | same |
| `docker/Dockerfile`, the `gpu` extra | the new `local` extra carries a darwin/arm64 marker; the image's dependency set is identical (287 packages before and after, compared from `uv export`) |
| the config catalogue and rendered `generator.yaml` | editing its prose would move `generator_defaults_digest` for every production launch |

## The four `client_type` values

```mermaid
flowchart TB
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  subgraph V["vllm — production"]
    V1["🧠 VLLMModelClient"]:::gpu --> V2["🧠 vLLM, CUDA<br/>guided JSON"]:::gpu
  end
  subgraph VL["vllm_local — this ADR"]
    L1["🧠 VLLMLocalModelClient<br/>same request"]:::gpu --> L2["🧠 vllm-metal, Metal<br/>guided JSON"]:::gpu
  end
  subgraph M["mlx — ADR 0010"]
    M1["⚙️ MLXModelClient<br/>own request"]:::cpu --> M2["🧠 mlx-lm in-process<br/>schema in the prompt"]:::gpu
  end
  subgraph F["fake — CI"]
    F1["⚪ FakeModelClient"]:::data --> F2["⚪ canned or echoed<br/>no model"]:::data
  end
```

| Value | Runs on | Server | Guided JSON | Strict run | Accepted by the Flex template |
|---|---|---|---|---|---|
| `vllm` | Dataflow L4/T4 | vLLM, owned by the client | yes | yes | yes |
| `vllm_local` | Apple Silicon | vllm-metal, owned by the same client code | yes | yes | **no** |
| `mlx` | Apple Silicon | none (in-process) | no | yes | yes (historical) |
| `fake` | anywhere | none | n/a | no | yes |

## Alternatives considered

- **vllm-mlx as the server.** Faster to install (`uv tool install`), a rich feature set, but its own CLI and its own constrained-decoding path, and it failed gates the production request needs. Measured, not assumed: see the write-up.
- **Keep `MLXModelClient` and add guided decoding to it.** That would be a second implementation of what vLLM does, maintained here, and still a different request path.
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
- `MLXModelClient` is now the weaker local path. It is left in place; retiring it is a separate decision.

## Acceptance

Falsifiable, on a set-up Mac (`scripts/local/bootstrap_macos.sh --weights`, `scripts/local/stack.sh up`):

1. `uv run pytest -m "not gpu and not gcp" -q` is green and runs none of the opt-in tests.
2. `uv run pytest -m emulator -q`: the reference SELECT and live DDL extraction read the emulator; a launch with `--client_type=fake` lands 20 rows with 20 distinct keys, an empty DLQ and a `PASSED` row in `validation_runs`.
3. `uv run pytest -m local_llm -q`: `generate_json(..., n=4)` against the real server returns 4 choices, every value matching the schema's `pattern`; a seeded request repeats; a second client binds to the running server without spawning.
4. `uv run pytest -m "local_llm or emulator" -q`: for `b1_rag` and for `b2_library`, one launch with the real model lands 20 rows, records `PASSED` with the repo-relative `model_uri`, and logs `vllm_ready` or `vllm_reuse` (a run that never reached the model fails this test).
5. `git diff master -- packages/sdfb-beam/src/sdfb_beam/handlers/vllm_client.py docker/ composer/` is empty.

## Figure provenance

The measured figures belong to the bake-off write-up and are generated by `scripts/doc/make_local_server_bakeoff_figures.py`; this ADR types no measured number of its own beyond the emulator observations in Context, which were read off the runs that established them. The two diagrams above are inline mermaid in the house classes.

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
