# ADR 0047 — A local Apple Silicon stack: the production client over vllm-metal, BigQuery and GCS emulators

**Status:** Accepted on Apple Silicon (2026-12-01; D7 to D9 on 2026-12-02, D10 to D16 on 2026-12-03, D17 and D18 after it).
**Guide:** [`docs/LOCAL_STACK.md`](../LOCAL_STACK.md) has every command. **Full text:** [this record at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0047-local-macos-inference-and-emulators.md).
**Evidence:** [the server comparison](../designs/2026-12-01-local-llm-server-bakeoff.md), [the loop's baseline](../designs/2026-12-03-local-inner-loop-baseline.md), [a million rows](../designs/2026-12-03-local-loop-at-scale.md), [the open datasets](../designs/2026-12-04-open-data-for-the-loop.md).
**Supersedes:** [ADR 0010](0010-m4-local-smoke-mlx.md) (the in-process MLX client).
**Extends:** [ADR 0014](0014-vllm-model-client-owns-server.md): the client still owns its server; only the start command changes.
**Keeps:** [ADR 0001](0001-no-managed-gcp-services.md). [ADR 0008](0008-ci-driven-builds.md). [ADR 0041](0041-evaluation-standalone-package.md).

## Context

A real model call, a BigQuery read or a launch needed a Dataflow job and a GCP project. The first line of feedback came after minutes of queueing and worker start.

The one local model client (ADR 0010) sent another request than production. It had no guided decoding: it pasted the schema into the prompt, wrote the `n` choices one after another and parsed leniently. So a green run said little about vLLM.

Three facts made a faithful local stack possible:

1. **The production client already serves a local directory,** and one method builds its server command. The readiness check, the request and the parse do not care what answers on the port.
2. **vLLM has an official Metal backend,** [vllm-metal](https://github.com/vllm-project/vllm-metal) ([announcement](https://vllm.ai/blog/2026-09-22-vllm-metal-v0-28-0)). ADR 0010 had ruled vLLM out on a Mac, because Metal support was experimental then.
3. **The BigQuery and GCS clients accept the address of an emulator.**

Two obstacles were measured, not assumed:

- **No Apple Silicon server supports Python 3.14,** the only Python of this repository. vllm-metal takes 3.12 and 3.13, and vllm-mlx takes 3.10 to 3.13. So the server cannot be a dependency. It is a separate install and a separate process, as ADR 0014 already asks for in production.
- **Beam's load jobs ignore the emulator's address.** Their base URL is a class attribute, not an option, and the request to change that covers the Java SDK only ([Beam issue 28149](https://github.com/apache/beam/issues/28149)). With the attribute redirected, the unchanged `WriteToBigQuery` landed rows for `CREATE_NEVER`, `CREATE_IF_NEEDED` and `WRITE_TRUNCATE`.

## Decision

The local run uses the production pipeline, launcher and model client. Three things around them change:

![run_local.py runs the unchanged pipeline in one process against a local vllm-metal server and two emulators](../assets/diagrams/local-stack.svg)

| | Dataflow | Mac |
|---|---|---|
| Model server | vLLM on CUDA | vllm-metal, in its own Python |
| Runner | `DataflowRunner` | `FnApiRunner` |
| Storage | BigQuery, GCS | [bigquery-emulator](https://github.com/goccy/bigquery-emulator), [fake-gcs-server](https://github.com/fsouza/fake-gcs-server) |

### The stack

**D1 — `client_type=vllm_local` is the production client with one command replaced.** It overrides `_server_command()` and `_spawn_server()`, and a test fails if it overrides more. So a local run cannot drift from production in silence. The client serves a local directory and refuses `gs://`. Give the model path relative to the repository. That path goes into `validation_runs` and into the pool store's key, so an absolute one would write a home directory into both.

**D2 — The server is vllm-metal, chosen by measurement.** Both candidates got the request of a production worker, through the production client's own code and on the unconverted checkpoint:

| Gate | vllm-metal 0.34.0 | vllm-mlx 0.6.0, in both of its modes |
|---|---|---|
| Loads the checkpoint offline, lists the served name, stops on SIGTERM | passes | passes |
| Both JSON schemas accepted | passes | fails: a regex with a look-ahead gives HTTP 500, and every `NUMERIC` column has one |
| `n=4` returns four choices | passes | fails: returns one |
| Seed, `top_p` and `top_k` accepted | passes | fails: no answer to test it on |
| Four threads at once | passes | fails: HTTP 503, or a timeout with continuous batching |
| **Passed** | **7 of 7** | **3 of 7** |

There is a second reason beyond the gates. vllm-metal compiles a JSON schema with the same decoder as production. So a schema that it accepts, or changes, is evidence about production. [The write-up](../designs/2026-12-01-local-llm-server-bakeoff.md) has the numbers and the commands. Repeat it when either project releases.

**D3 — The launcher is unchanged.** `scripts/local/run_local.py` points the process at the emulators, then calls the launcher.

- **It refuses a host that is not loopback,** so its anonymous credentials never reach a real endpoint.
- **It refuses any runner but `FnApiRunner`.** The redirect is state of one process. In Beam 2.76 `DirectRunner` hands the pipeline to Prism, another process.
- **It passes the client and the model as flags, not in the config file.** A key in the file wins over a flag ([ADR 0043](0043-generator-config.md)). With the client in the file, a run that asked for `--client_type=fake` used the real model with no signal.
- **Nothing in `packages/` imports `scripts/local/`.**

**D4 — Two emulators under Colima, pinned** in `scripts/local/compose.yaml`, on loopback. A restart is a clean slate. [Colima](https://github.com/abiosoft/colima) installs from Homebrew, with no GUI and no licence step.

**D5 — Tests are opt-in by marker name.** A `local_llm` or `emulator` test runs only when `-m` names its marker. So CI and every documented command stay as they were. After you opt in, a missing prerequisite fails and names the command to run; it does not skip.

**D6 — The production surfaces refuse `vllm_local`.** The Flex Template and the DAG accept `vllm` and `fake` only, so the value cannot reach Dataflow. The image's dependencies do not change.

**D7 — The in-process MLX client is retired.** `client_type=mlx`, its extra and its script are removed. The client accepted `seed`, `top_p` and `top_k` and ignored them, and nothing automated used it. Three effects:

- A launch with `mlx` is now refused by the template. Before, it failed on the worker.
- `generator_defaults_digest` changed once, because a comment in the config reference changed. No default value moved.
- **What is lost:** a real-model check with no server to install. A Mac that cannot hold a checkpoint uses the fake client.

**D9 — The emulator is disposable.** It keeps the result of every query in a dataset that never expires. In a 2 GiB VM the third relational launch was killed for memory. With a limit on its Go heap a dozen fit, each a little slower than the last. To drop the stored results kept the memory flat but not the speed, and cost more than a restart. So the stack makes a restart cheap: `stack.sh reset` reseeds in seconds. The launcher says when results have piled up, and `peek.py` reads what landed.

**D10 — Every provisioned table exists locally, and the stores are on.** The pipeline writes six tables: the DLQ, `validation_runs` and four stores. The first version left the stores off, because the emulator never finishes an uploaded load job. So local launches skipped the RAG population, the pool branch and the fan-out cache, where a change to a store would show. Now the wrapper sends those rows through the GCS emulator. It is still a load job, and `packages/` does not change.

**D14 — The stack sizes the VM:** 4 CPU, 8 GiB, 60 GiB. Colima's default is 2 CPU and 2 GiB, and with it a full test session ran out of memory one time in four. Eight is what a 32 GB Mac has left beside the model server's 16 GiB and the pipeline's process. With that room, `rag_chunks` could be on by default too. In the small VM its embedding vectors had filled the memory.

### The data

| | Source | What it adds |
|---|---|---|
| D8 | the public `thelook_ecommerce` tables | relational shapes: chains, two roots, one-to-one |
| D11 | public New York taxi trips, chosen but never altered | skewed, partitioned tables with rules inside a row |
| D17 | card payments, insurance claims, mortgages, Catalan energy certificates, Madrid accidents | wide rows, NULL blocks, signed amounts, real street text |

**D8 — Public relational data is fetched once and never committed.** Google's [Analytics Lakehouse solution](https://github.com/GoogleCloudPlatform/terraform-google-analytics-lakehouse) publishes these tables as Parquet, readable with no account. Files are pinned by size and MD5. The seed takes a sample of users and everything they reach. Before the load it checks that keys are unique and that no row is an orphan. A true diamond (a conditional edge, [ADR 0037](0037-multi-parent-children.md)) is not in this data.

**D11 — Skewed sources are real rows, chosen.** The relational tables lack what a wide warehouse table has:

- one fact in two columns, or a total that is a sum of parts
- an ordered pair of instants, or columns that are NULL together
- partitions of very unequal size

A generator can only be shown to keep these on a source that has them. An invented table was ruled out, because no deployment generates from one. So each scenario is a seeded choice of real trips. There is an even sample, a few hot days, one dominant zone, two halves of a calendar that differ, and a table of fourteen rows.

**D17 — Each open source has its terms on record.** The first tables were one retailer and one taxi fleet.

- **Terms:** `open_data.py list` prints each licence and attribution. Two US federal sources publish no licence text, and the list says so.
- **Real rows of `housing_es` and `mortgages` stay in `data/`.** They hold building addresses and coarse demographics of real applicants. Documents show aggregates, and tests use invented rows.
- **A pin where a file never changes, a floor where it can.** A slice of a live portal is not the same bytes twice. It is checked by its columns, its keys and a minimum number of rows. A reading names the day it was fetched.
- **Keys are derived the same way every time** where a source has none. A card, for example, is its user and its index.
- **The landing tables are created empty and described,** because a launch reads its constraints from them.
- **The local relationship models live in `scripts/local/relationships/`,** because those in `config/relationships/` ship.

### The loop

![loop.py launches, reads the source and landed rows back, scores them with sdfb-eval offline, prints a scoreboard, and keeps the run in a ledger that the run history serves to the GUI](../assets/diagrams/local-loop.svg)

#### D12 — The inner loop evaluates offline, from what landed

The emulator cannot answer the evaluator's planning SQL: `APPROX_QUANTILES` comes back unsorted, and there is no time travel or job metadata. The evaluator also has an offline mode that reads JSON files and computes the same statistics exactly. `scripts/local/loop.py` launches, exports both sides, runs `sdfb-eval` on the files and prints a scoreboard. Three choices keep the scores comparable with the cloud's:

- **The source is exported in the launch's own order.** The first rows are then the ones the generator saw, and the next ones are rows it never saw. In another order the copying tests would compare with the wrong rows.
- **The scoreboard grades nothing.** Every status is the evaluator's. The loop adds one count of its own: how rows spread over the day partitions.
- **The evaluator finds the rules inside a row,** and imports no engine code. A generator is not judged by its own idea of a rule. The loop counted these rules itself until [ADR 0051](0051-column-routes-on-record.md) D3 made them metrics.

#### D13 — Every run is kept with the generation it scored

A run used to leave only a scoreboard. `--fresh` deleted the launch's `validation_runs` row, so nothing tied a score to the code that made the rows.

- **The folder `runs/local_history/<RUN>/` is the record.** An emulator that keeps every query result cannot be one.
- **A second emulator serves the record to the GUI.** `reset` never touches it, and it is rebuilt from the folder when it starts empty.
- **`history.py publish` refuses an evaluation that does not name its launch,** and says why.
- **The GUI's queries and its read-only rule do not change** ([ADR 0042](0042-self-hosted-platform-gui.md)). It reads the emulator on loopback, with no credentials.

#### D15 — At a million rows, load in parts, evaluate a sample, count the whole

The emulator reads the whole input of a load job into memory before it writes a row. A million source rows sit in it without trouble. A million landed rows are one staged object, and they took more heap than the VM had. The emulator was killed.

| Step | Before | Now |
|---|---|---|
| Seed a source table | one load job | 100,000 rows per job |
| Land the generated rows | one load job | a job above 64 MiB goes in parts of 48 MiB |
| Evaluate | both whole tables in memory | above `--eval_rows` each side is a uniform sample |
| Row counts, partition spread | from the rows read | counted by SQL on the whole tables |

**The gate was whether the emulator can carry a million rows at all.** It can: every size passed, with the emulator [under half of the VM's memory](../designs/2026-12-03-local-loop-at-scale.md). So neither fallback was built. (The wide tables of D17 [reach a limit much earlier](../designs/2026-12-08-engines-compared.md).) Their order stays: files for landed rows first, then PostgreSQL if the source side blocks. Two things reopen the question: the emulator is killed at the VM size a Mac can afford, or one stage takes over thirty minutes.

#### D16 — A difference is judged against the seed-to-seed spread

Two seeds of the same code do not score the same. The first `compare` printed the difference and left the reader to judge it.

- **A baseline is a sweep of several seeds,** with a mean and a standard deviation per reading.
- **The margin** is [Welch's interval](https://doi.org/10.1093/biomet/34.1-2.28) with [Satterthwaite's degrees of freedom](https://doi.org/10.2307/3002019). One run against a sweep gets a prediction interval.
- **The 5 % error is for the whole comparison,** shared over some thirty readings ([Dunn 1961](https://doi.org/10.1080/01621459.1961.10482090)). At 95 % per reading, unchanged code would show a moved reading about four times in five. Now `moved` accuses it wrongly at most one time in twenty. The cost is a wider margin per reading. The defects this loop looks for are large enough for that.
- **Fewer than three seeds give no verdict.** Two seeds that agree by chance would make every later difference look real.

**Revised 2026-12-04: any two seeds are independent launches.** A batch's seed was the launch seed plus the batch id, so nearby seeds replayed each other's rows. The first sweeps, on seeds 1 to 5, showed a tenth of the real spread. The first answer was to put the baseline's seeds 1,000,003 apart. The fix is in the pipeline: a batch's seed is now a hash of the launch seed and the batch id. The same seed therefore lands other rows than before that date.

#### D18 — A large relational launch is evaluated on a closed sample

Rows sampled table by table lose the parents that their children point at. So D15 evaluated a relational launch whole, and the Mac's memory was its limit.

- **`--eval_roots N` keeps N rows of each root table and every row under them.** The files mark the tables as closed. Without the mark, the evaluator read the true counts as a sample rate and left out orphans and fan-out.
- **A child table gets no reference-against-held-out test,** because its kept rows are not the launch's sample of that table.
- **It refuses a table with two parents in the launch.** Such a launch is evaluated whole.
- **`--keep_pools` keeps the free-text pools across a reset.** The scoreboard says so, because the launch time is then not a cold launch's. Pools stay under `runs/`: they hold values that a model wrote from a source's rows.
- **A lock lets one measurement run at a time.** Several git worktrees share one stack, and a `--fresh` run resets it under the others.

### What the emulator does differently

| Behaviour (0.8.1) | What the stack does |
|---|---|
| it answers a plain error with HTTP 500, which the client retries for 10 minutes; one `create_dataset` on an existing dataset took 8 minutes | caps the retries at 5 seconds |
| it refuses `maxLength`, `precision` and `scale` in a schema | seeds tables without them |
| it answers an uploaded load job with no state, so the client sends it again | loads from the GCS emulator (D10) |
| it has no index: an anti join of two tables of 70,000 rows did not end in ten minutes | `peek.py fk` uses `EXCEPT DISTINCT`, two seconds on the same tables |
| a join to a subquery also runs row by row: 220,000 payments took 18 minutes, then the connection dropped (2026-12-08) | `--eval_roots` reads by lists of keys, and keeps the exact key tuples in Python |
| it misreads a nested field from a load job | inserts the history row by row |
| its row listing returns the rows of a table with the same name in another dataset | reads landed rows with a query |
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
- vllm-metal is young and follows a newer vLLM than the image. A schema accepted here is strong evidence, not proof. A Dataflow run still accepts a release.
- The client uses any healthy server on its port that lists the model. On a worker that is the point (ADR 0014). On a Mac, a server you forgot is used without a question; `vllm_reuse` in the log says so.
- A Beam upgrade can break the redirect of the load jobs. A test in the default suite fails first.
- At default settings the public `thelook_ecommerce` tables need no model call, because their text grows from its shape. Pass `--freetext_expansion=off` to reach the model.
- A sampled evaluation has the sample's own margin. A rare row is seen only by the counts over the whole tables.
- The run history is on one machine and is not shared.
- The stack costs two more installs (Colima and vllm-metal) and 14 GiB of weights.

## Alternatives

- **vllm-mlx as the server.** It installs with one command and has many features. But it has its own guided decoding, and it failed the gates of D2.
- **Guided decoding inside the MLX client.** It would be a second copy of what vLLM does, and still another request than production's. The client first stayed beside the new one, then D7 removed it.
- **Sample data in git, or a seeded generator.** The repository holds no data, and an invented table is not one a deployment generates from.
- **A local sink in place of Beam's.** It was the fallback if the redirect failed. The production sink works with the redirect, so the local run tests it.
- **PostgreSQL as a second source and sink.** It adds an IO that the deployment does not have, and six read paths to keep in step.
- **Emulator tables kept on disk.** It reloads every stored query result too, so a restart would free nothing.
- **The history in the work emulator, or a GUI page that reads the folder.** The first is reset before each `--fresh` run. The second is another data path for the GUI.
- **Emulators without Docker.** They need less memory, but CI could not reuse them.
- **Docker Desktop or OrbStack.** Both work with the same compose file. Neither can be installed unattended.

## Acceptance

`uv run pytest -m "local_llm or emulator" -q` passes on a Mac that `bootstrap_macos.sh --weights --data` set up. It covers a real-model launch per engine, relational launches with no orphan key, the run history and the GUI. The default `pytest` command runs none of these tests. [`docs/LOCAL_STACK.md`](../LOCAL_STACK.md) §9 lists them, and §12 has the measured times.

Open:

- [ ] D18 on the running stack: the lock, and pools found again after a reset. Unit tests cover both. A closed sample has run there since ([the engines compared](../designs/2026-12-08-engines-compared.md)).
- [ ] The stack on a 24 GB Mac.
