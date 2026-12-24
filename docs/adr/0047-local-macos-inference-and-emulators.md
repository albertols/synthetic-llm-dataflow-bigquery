# ADR 0047 — A local Apple Silicon stack: the production client over vllm-metal, BigQuery and GCS emulators

**Status:** Accepted on Apple Silicon (2026-12-01; D10 to D16 on 2026-12-03, D17 and D18 after it).
**Guide:** [`docs/LOCAL_STACK.md`](../LOCAL_STACK.md) has every command. **Full text:** [this record at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0047-local-macos-inference-and-emulators.md).
**Evidence:** [the server comparison](../designs/2026-12-01-local-llm-server-bakeoff.md), [the loop's baseline](../designs/2026-12-03-local-inner-loop-baseline.md), [a million rows](../designs/2026-12-03-local-loop-at-scale.md), [the open datasets](../designs/2026-12-04-open-data-for-the-loop.md).
**Supersedes:** [ADR 0010](0010-m4-local-smoke-mlx.md) (the in-process MLX client).
**Extends:** [ADR 0014](0014-vllm-model-client-owns-server.md): the client still owns its server; only the start command changes.
**Keeps:** [ADR 0001](0001-no-managed-gcp-services.md). [ADR 0008](0008-ci-driven-builds.md). [ADR 0041](0041-evaluation-standalone-package.md).

## Context

A real model call, a BigQuery read or a launch needed a Dataflow job and a GCP project. The one local model client sent another request than production, so a green run said little about vLLM.

Two facts made a faithful local stack possible. vLLM has an official Metal backend, [vllm-metal](https://github.com/vllm-project/vllm-metal). The BigQuery and GCS clients accept the address of an emulator.

## Decision

The local run uses the production pipeline, launcher and model client. Three things around them change:

![run_local.py runs the unchanged pipeline in one process against a local vllm-metal server and two emulators](../assets/diagrams/local-stack.svg)

| | Dataflow | Mac |
|---|---|---|
| Model server | vLLM on CUDA | vllm-metal, in its own Python |
| Runner | `DataflowRunner` | `FnApiRunner` |
| Storage | BigQuery, GCS | [bigquery-emulator](https://github.com/goccy/bigquery-emulator), [fake-gcs-server](https://github.com/fsouza/fake-gcs-server) |

### The stack

- **D1 — `client_type=vllm_local` is the production client with one command replaced.** It overrides `_server_command()` and `_spawn_server()`, and a test fails if it overrides more. It serves a local directory and refuses `gs://`. Give the model path relative to the repository: the path goes into `validation_runs` and into the pool store's key.
- **D2 — The server is vllm-metal, chosen by measurement.** It passed every gate of the production request, and vllm-mlx did not. It compiles a JSON schema with the same decoder as production.
- **D3 — The launcher is unchanged.** `scripts/local/run_local.py` points the process at the emulators, then calls the launcher. It refuses a host that is not loopback, and any runner but `FnApiRunner`. It passes the client and the model as flags, so a caller can replace them. Nothing in `packages/` imports `scripts/local/`.
- **D4 — Two emulators under Colima, pinned** in `scripts/local/compose.yaml`, on loopback, with their state in memory.
- **D5 — Tests are opt-in by marker name.** A `local_llm` or `emulator` test runs only when `-m` names its marker. Then a missing prerequisite fails; it does not skip.
- **D6 — The production surfaces refuse `vllm_local`.** The Flex Template and the DAG accept `vllm` and `fake` only. The image's dependencies do not change.
- **D7 — The in-process MLX client is retired.** `client_type=mlx`, its extra and its script are removed. A Mac that cannot hold a checkpoint uses the fake client.
- **D9 — The emulator is disposable.** It keeps the result of every query, so it slows down and fills its memory. `stack.sh reset` restarts and reseeds it in seconds. `peek.py` reads what landed.
- **D10 — Every provisioned table exists locally, and the stores are on.** The emulator never finishes an uploaded load job, so the wrapper sends those rows through the GCS emulator.
- **D14 — The stack sizes the VM:** 4 CPU, 8 GiB, 60 GiB. With 2 GiB, a test session ran out of memory one time in four.

### The data

| | Source | What it adds |
|---|---|---|
| D8 | the public `thelook_ecommerce` tables | relational shapes: chains, two roots, one-to-one |
| D11 | public New York taxi trips, chosen but never altered | skewed, partitioned tables with rules inside a row |
| D17 | card payments, insurance claims, mortgages, Catalan energy certificates, Madrid accidents | wide rows, NULL blocks, signed amounts, real street text |

- **D8 — Public relational data is fetched once and never committed.** Files are pinned by size and MD5. The seed is a subset with no orphan key.
- **D11 — Skewed sources are real rows, chosen.** An invented table would not be one that a deployment generates from.
- **D17 — Each open source has its terms on record.** `open_data.py list` prints its licence and attribution. Two sources publish no licence text, and the list says so. A live source is not the same bytes twice, so a reading names the day it was fetched. Real rows of `housing_es` and `mortgages` stay in `data/`: documents show aggregates, and tests use invented rows. The landing tables are created empty and described, because a launch reads its constraints from them. The local relationship models live in `scripts/local/relationships/`, because those in `config/relationships/` ship.

### The loop

- **D12 — The inner loop evaluates offline, from what landed.** The emulator cannot answer the evaluator's planning SQL. `scripts/local/loop.py` launches, exports both sides, runs `sdfb-eval` on the files and prints a scoreboard. The source is exported in the launch's own order, so the copying tests compare with the rows the generator saw. The scoreboard grades nothing: every status is the evaluator's.
- **D13 — Every run is kept with the generation it scored.** The folder `runs/local_history/<RUN>/` is the record. A second emulator serves it to the GUI. `history.py publish` refuses an evaluation that does not name its launch.
- **D15 — At a million rows, load in parts, evaluate a sample, count the whole.** The emulator holds a whole load job in memory, so a job above 64 MiB goes in parts of 48 MiB. Above `--eval_rows` each side is a uniform sample. Row counts and partition spread come from the whole tables. A file sink and PostgreSQL were the fallbacks; neither was needed. Two things reopen the question: the emulator is killed at the VM size a Mac can afford, or one stage takes over thirty minutes.
- **D16 — A difference is judged against the seed-to-seed spread.** A baseline is a sweep of several seeds. `compare` uses [Welch's interval](https://doi.org/10.1093/biomet/34.1-2.28) with [Satterthwaite's degrees of freedom](https://doi.org/10.2307/3002019). It shares the 5 % error over all readings ([Dunn 1961](https://doi.org/10.1080/01621459.1961.10482090)). So `moved` wrongly accuses unchanged code at most one time in twenty. Fewer than three seeds give no verdict. A batch's seed is a hash of the launch seed and the batch id: when it was their sum, nearby seeds replayed each other's rows.
- **D18 — A large relational launch is evaluated on a closed sample.** `--eval_roots N` keeps N rows of each root table and every row under them. It refuses a table with two parents in the launch. `--keep_pools` keeps the free-text pools across a reset, and the scoreboard says so. A lock lets one measurement run at a time.

### What the emulator does differently

| Behaviour (0.8.1) | What the stack does |
|---|---|
| it answers a plain error with HTTP 500, which the client retries for 10 minutes | caps the retries at 5 seconds |
| it refuses `maxLength`, `precision` and `scale` in a schema | seeds tables without them |
| it has no index, so a join is slow | `peek.py fk` uses `EXCEPT DISTINCT`; `--eval_roots` reads by lists of keys |
| it misreads a nested field from a load job | inserts the history row by row |
| it has no typed query parameters | the GUI writes typed literals, in emulator mode only |

## The three `client_type` values

| Value | Runs on | Server | Guided JSON | Accepted by the Flex Template |
|---|---|---|---|---|
| `vllm` | Dataflow, L4 or T4 | vLLM, owned by the client | yes | yes |
| `vllm_local` | Apple Silicon | vllm-metal, owned by the same client code | yes | no |
| `fake` | anywhere | none | — | yes |

## Consequences

- A change to a prompt, an engine or the launcher gets real feedback in minutes, with no GCP project.
- The stack measures correctness, never throughput: a laptop says nothing about an L4 or a T4.
- vllm-metal follows a newer vLLM than the image. A schema accepted here is strong evidence, not proof. A Dataflow run still accepts a release.
- The client uses any healthy server on its port that lists the model. A server you forgot is used without a question; `vllm_reuse` in the log says so.
- A Beam upgrade can break the redirect of the load jobs. A test in the default suite fails first.
- At default settings the public tables need no model call. Pass `--freetext_expansion=off` to reach the model.
- The run history is on one machine and is not shared.

## Alternatives

- **Guided decoding inside the MLX client.** It would be a second copy of what vLLM does.
- **A local sink in place of Beam's.** The production sink works with the redirect ([Beam issue 28149](https://github.com/apache/beam/issues/28149) is why it needs one), so the local run tests it.
- **Emulator tables kept on disk.** It reloads every stored query result too, so a restart would free nothing.

## Acceptance

`uv run pytest -m "local_llm or emulator" -q` passes on a Mac that `bootstrap_macos.sh --weights --data` set up. It covers a real-model launch per engine, relational launches with no orphan key, the run history and the GUI. The default `pytest` command runs none of these tests. [`docs/LOCAL_STACK.md`](../LOCAL_STACK.md) §9 lists them, and §12 has the measured times.
