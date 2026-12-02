# Local stack — quick guide

> **Status: ACCEPTED.** The day-to-day commands of the Apple Silicon local stack: a real LLM, a BigQuery emulator and a GCS emulator on one Mac, no GCP account. Why it is built this way: [ADR 0047](adr/0047-local-macos-inference-and-emulators.md). One-time machine setup: [`MAC_SETUP_FROM_SCRATCH.md`](../MAC_SETUP_FROM_SCRATCH.md) §11. Why vllm-metal: [the server bake-off](designs/2026-12-01-local-llm-server-bakeoff.md).
>
> Development only. It measures **correctness**, never L4/T4 throughput, and none of it ships in the image or in the Dataflow Solution Guides copy.

## 1. The stack at a glance

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599

  subgraph MAC["💻 this Mac"]
    RUN["🔀 run_local.py<br/>the pipeline, in process"]:::beam
    PEEK["⚙️ peek.py<br/>read-only"]:::cpu
    LLM["🧠 vllm-metal<br/>127.0.0.1:8000"]:::gpu
    DISK[("📄 data/ and models/<br/>gitignored")]:::store
  end
  subgraph VM["🐳 Colima VM"]
    BQ[("🗄️ BigQuery emulator<br/>127.0.0.1:9050")]:::store
    GCS[("🪣 GCS emulator<br/>127.0.0.1:4443")]:::store
  end
  RUN -- "guided JSON" --> LLM
  RUN -- "queries, load jobs" --> BQ
  RUN -- "temp files" --> GCS
  BQ -- "reads gs://" --> GCS
  PEEK --> BQ
  PEEK --> GCS
  DISK -- "seed" --> GCS
  DISK -- "weights" --> LLM
```

| What | Where | Notes |
|---|---|---|
| BigQuery emulator | `http://127.0.0.1:9050` (REST), `:9060` (gRPC) | project `sdfb-local`; state is discarded by `down` |
| GCS emulator | `http://127.0.0.1:4443` | bucket `sdfb-local`; in memory |
| Model server | `http://127.0.0.1:8000/v1` | started by a launch, or by you (§6) |
| Weights | `models/qwen-2.5-7b-instruct/v1` | downloaded once, gitignored |
| Public tables | `data/thelook_ecommerce/` | downloaded once, gitignored |

## 2. From a fresh clone

```bash
scripts/local/bootstrap_macos.sh --weights --data   # once: tools, 14 GiB of weights, 47 MB of data
scripts/local/stack.sh up                           # emulators + seed
uv run python scripts/local/run_local.py --table customers          # one table, real LLM
uv run python scripts/local/run_local.py --table order_items \
    --source_dataset thelook_ecommerce \
    --relationships config/relationships/gcp_public_fk_example.yaml  # three related tables, one job
uv run python scripts/local/peek.py fk config/relationships/gcp_public_fk_example.yaml
```

The last command prints one line per key of what landed; every `violations` cell should be `0`.

## 3. Start, stop, reset

| Command | What it does |
|---|---|
| `scripts/local/stack.sh up` | starts Colima if needed, starts both emulators, seeds them |
| `scripts/local/stack.sh status` | containers, whether each endpoint answers, memory |
| `scripts/local/stack.sh logs [bigquery\|gcs]` | follows the emulators' logs: every query the pipeline sends |
| `scripts/local/stack.sh seed [--public] [--users N] [--replace]` | seeds again (§4) |
| `scripts/local/stack.sh reset` | `down` then `up`: a clean slate, reseeded |
| `scripts/local/stack.sh down` | stops the emulators; every table and object is gone |
| `scripts/local/stack.sh stop-vm` | `down`, then stops the Colima VM |
| `scripts/local/stack.sh llm` | runs the model server in the foreground (§6) |

## 4. Data

Two sets of source tables are seeded. Neither is ever committed: the fixtures are test files already in the repo, and the public tables are downloaded to `data/` (gitignored).

| Dataset | Tables | From |
|---|---|---|
| `synthetic_source` | `customers` (10 rows), `orders` (5 rows) | the test fixtures in `packages/sdfb-tests/fixtures/` |
| `thelook_ecommerce` | `users`, `orders`, `order_items`, `products`, `inventory_items`, `distribution_centers` | Google's public `thelook_ecommerce` export |
| `thelook_synthetic` | `products` | the same catalog, where a launch that does not generate products reads their keys |
| `synthetic_data_quality` | `dlq`, `validation_runs` | the schemas a deployment provisions (`config/bq_schema/`) |

**The public tables.** The Dataflow Solution Guides deployment generates from snapshots of `bigquery-public-data.thelook_ecommerce`, which needs a GCP project to query. The same tables are published as Parquet in a bucket that needs no account, the one Google's [Analytics Lakehouse solution](https://github.com/GoogleCloudPlatform/terraform-google-analytics-lakehouse) copies from (its `public_data_bucket`, default `data-analytics-demos`; the bucket carries an Apache-2.0 `LICENSE`). `scripts/local/public_data.py` downloads six of them once and refuses a file whose size or MD5 is not the pinned one, so every clone seeds from the same bytes.

What is loaded is a **referentially closed subset**: `--users N` users spread evenly over the id range, their orders, those orders' items, and the inventory items and products those items reference. No row points at a row that was left out, composite keys included; the seed checks that before it loads anything and stops if it is not so.

```bash
uv run python scripts/local/public_data.py fetch              # the one-off download
uv run python scripts/local/public_data.py check --users 2000  # row counts and key integrity, no emulator
scripts/local/stack.sh seed --public --users 5000 --replace   # a bigger subset, replacing the loaded one
```

`up` seeds the public tables whenever they are in `data/`; `--users` defaults to 2,000 (about 15,000 rows). Keep it there unless you need more: the BigQuery emulator holds everything in a 2 GB VM (§9).

Differences from the BigQuery public tables: `users` has no `user_geom` column (the Solution Guides deployment sets it to NULL anyway), and the export is dated 2025-03-25.

## 5. Running the pipeline

`scripts/local/run_local.py` is a thin wrapper over the unchanged launcher: it fills in the emulator's tables, `--runner=FnApiRunner` and `--client_type=vllm_local`. Flags after `--` go to the launcher itself and win.

```bash
uv run python scripts/local/run_local.py --table customers                        # real LLM
uv run python scripts/local/run_local.py --table customers --engine b2_library
uv run python scripts/local/run_local.py --table customers -- --client_type=fake  # no model at all
uv run python scripts/local/run_local.py --table users \
    --source_dataset thelook_ecommerce --pk_cols id                               # one public table
```

Every run **overwrites** the tables it lands, so a second run starts where the first did (`-- --write_disposition=append` keeps earlier rows).

### Relational launches: `--relationships`

Name a relationship model and the table to generate; one job generates that table's whole connected component, children from their parents' landed keys. Three models work on the public tables. The first is the one the Solution Guides deployment launches with; the other two exist only for the local stack and live in `scripts/local/relationships/`.

**`config/relationships/gcp_public_fk_example.yaml`** — a chain, an implied edge, an external parent.

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  U["🧺 users"]:::beam -- "drives" --> O["🧺 orders"]:::beam
  O -- "drives" --> I["🧺 order_items"]:::beam
  U -. "implied" .-> I
  P[("🗄️ products<br/>already landed")]:::store -- "external" --> I
```

```bash
uv run python scripts/local/run_local.py --table order_items \
    --source_dataset thelook_ecommerce \
    --relationships config/relationships/gcp_public_fk_example.yaml
uv run python scripts/local/peek.py fk config/relationships/gcp_public_fk_example.yaml
```

**`scripts/local/relationships/thelook_star.yaml`** — five tables, two roots, an independent (star-dimension) edge.

```mermaid
flowchart LR
  classDef beam fill:#eb6834,color:#fff,stroke:#b44f26
  D["🧺 distribution_centers"]:::beam -- "drives" --> P["🧺 products"]:::beam
  U["🧺 users"]:::beam -- "drives" --> O["🧺 orders"]:::beam
  O -- "drives" --> I["🧺 order_items"]:::beam
  U -. "implied" .-> I
  P -- "independent" --> I
```

```bash
uv run python scripts/local/run_local.py --table order_items \
    --source_dataset thelook_ecommerce --landing_dataset thelook_star \
    --relationships scripts/local/relationships/thelook_star.yaml
uv run python scripts/local/peek.py fk scripts/local/relationships/thelook_star.yaml --dataset thelook_star
```

**`scripts/local/relationships/thelook_inventory.yaml`** — one chain of driving edges, the last one-to-one.

```mermaid
flowchart LR
  classDef beam fill:#eb6834,color:#fff,stroke:#b44f26
  D["🧺 distribution_centers"]:::beam -- "drives" --> P["🧺 products"]:::beam
  P -- "drives" --> V["🧺 inventory_items"]:::beam
  V -- "drives, 1:1" --> I["🧺 order_items"]:::beam
  D -. "implied" .-> V
  P -. "implied" .-> I
```

```bash
uv run python scripts/local/run_local.py --table order_items \
    --source_dataset thelook_ecommerce --landing_dataset thelook_inventory \
    --relationships scripts/local/relationships/thelook_inventory.yaml
uv run python scripts/local/peek.py fk scripts/local/relationships/thelook_inventory.yaml --dataset thelook_inventory
```

| | Solution Guides model | star | inventory |
|---|---|---|---|
| Tables generated | 3 | 5 | 4 |
| Lands in | `thelook_synthetic` | `thelook_star` | `thelook_inventory` |
| `--num_rows` sizes | `users` | `users` | nothing: the root has its own `num_rows: 10` |
| Shapes | 1:N chain, widened driving edge, implied, external | the same plus two roots and an independent edge | chained driving edges, the last 1:1 |

Not covered by the public data: a true diamond (a *conditional* edge). `config/relationships/example_star_diamond.yaml` stays the reference for that shape. The star and inventory models land in their own datasets so that they do not replace `thelook_synthetic.products`, the catalog the first model reads.

### Putting the model in the loop

With the product's defaults the public tables need **no LLM call at all**: every text column is grown from its shape (`freetext_pool_skipped_expandable` and `llm_route_unused` in the log), and the server is never started. To make the model write the text:

```bash
uv run python scripts/local/run_local.py --table order_items --num_rows 40 \
    --source_dataset thelook_ecommerce \
    --relationships config/relationships/gcp_public_fk_example.yaml \
    -- --freetext_expansion=off
```

The `customers` fixture always reaches the model: its config (`config/generator.local.fixtures.example.yaml`) sets the two free-text keys that its ten rows need.

## 6. Running the model server yourself

A launch starts the server, uses it and stops it. To watch it work, and to stop paying its load time on every run, start it yourself in a terminal of its own:

```bash
scripts/local/stack.sh llm        # foreground; Ctrl-C stops it
```

It runs the client's own command and environment, so it is the server a launch would have started. The next `run_local.py` finds it on the port, logs `vllm_reuse` instead of `vllm_ready`, and leaves it running.

| Terminal | Command | Shows |
|---|---|---|
| 1 | `scripts/local/stack.sh llm` | every request, tokens per second, errors |
| 2 | `scripts/local/stack.sh logs bigquery` | every query and load job |
| 3 | `run_local.py …` then `peek.py …` | the run, then what it landed |

```bash
curl -s http://127.0.0.1:8000/v1/models | jq -r '.data[].id'
curl -s http://127.0.0.1:8000/v1/chat/completions -H 'content-type: application/json' -d '{
  "model": "models/qwen-2.5-7b-instruct/v1",
  "messages": [{"role": "user", "content": "Three fictitious city names. Return a JSON object with one key, values."}],
  "max_tokens": 64, "temperature": 0.7,
  "response_format": {"type": "json_schema", "json_schema": {"name": "sdfb_record", "schema": {
    "type": "object", "required": ["values"],
    "properties": {"values": {"type": "array", "items": {"type": "string"}}}}}},
  "chat_template_kwargs": {"enable_thinking": false}
}' | jq -r '.choices[0].message.content'
lsof -nP -iTCP:8000 -sTCP:LISTEN     # who holds the port
```

That request has the shape the pipeline sends (`VLLMModelClient.generate_json`). One trap: **any** server on port 8000 that lists this model name is reused, without a word beyond `vllm_reuse`. Stop yours before measuring a different server or different weights.

## 7. Looking inside

`scripts/local/peek.py` is read-only and needs no `bq`, `gsutil` or Cloud SDK.

| Question | Command |
|---|---|
| What tables exist, how many rows? | `uv run python scripts/local/peek.py tables` |
| A table's columns | `… peek.py schema thelook_ecommerce.users` |
| A few rows | `… peek.py head thelook_synthetic.orders -n 5` |
| Any query | `… peek.py sql "SELECT status, COUNT(*) AS n FROM thelook_synthetic.orders GROUP BY status"` |
| Did the run pass? | `… peek.py runs` (one `validation_runs` row per table landed) |
| What was rejected, and why? | `… peek.py dlq --run_id <run id>` |
| Are the keys intact? | `… peek.py fk <model.yaml> [--dataset <landing dataset>]` |
| What is in the bucket? | `… peek.py gcs ls seed/` |
| An object's first bytes | `… peek.py gcs cat seed/thelook_ecommerce/users.jsonl` |

`fk` reads the relationship model the run used and, for every table that landed, counts the primary-key values more than one row carries and, per enforced edge, the child keys no parent row carries. It exits 1 if it finds any, so it works in a script.

The same questions with nothing but `curl`:

```bash
BQ=http://127.0.0.1:9050/bigquery/v2/projects/sdfb-local
curl -s $BQ/datasets | jq -r '.datasets[].datasetReference.datasetId'
curl -s $BQ/datasets/thelook_ecommerce/tables | jq -r '.tables[].tableReference.tableId'
curl -s $BQ/datasets/thelook_ecommerce/tables/users | jq '{numRows, columns: [.schema.fields[].name]}'
curl -s "$BQ/datasets/thelook_ecommerce/tables/users/data?maxResults=2" | jq -c '.rows[].f | map(.v)'
curl -s -X POST -H 'content-type: application/json' $BQ/queries \
  -d '{"query": "SELECT COUNT(*) FROM thelook_ecommerce.users", "useLegacySql": false}' | jq -c '.rows'

GCS=http://127.0.0.1:4443/storage/v1
curl -s $GCS/b | jq -r '.items[].name'
curl -s "$GCS/b/sdfb-local/o?prefix=seed/" | jq -r '.items[] | "\(.size)\t\(.name)"'
curl -s "$GCS/b/sdfb-local/o/seed%2Fthelook_ecommerce%2Fusers.jsonl?alt=media" | head -2
```

With the Cloud SDK installed, `bq --api http://127.0.0.1:9050 --project_id sdfb-local query "SELECT 1"` also works according to the emulator's README; nothing here needs it and it was not tried on this setup.

## 8. Tests

```bash
uv run pytest -m "not gpu and not gcp" -q          # the default suite: no stack needed
uv run pytest -m emulator -q                        # emulators, fake client, the three relational models
uv run pytest -m local_llm -q                       # the real server
uv run pytest -m "local_llm or emulator" -q         # everything
uv run pytest -m emulator -q -k relational          # one group
```

The two markers are opt-in: a test carrying one is skipped unless `-m` names it; a test carrying both needs both named, which is what `local_llm or emulator` is for. Having opted in, a missing prerequisite fails with the command to run. The relational tests need the public tables (`bootstrap_macos.sh --data`). With `stack.sh llm` running, the `local_llm` tests reuse that server.

The emulator tests **reset the stack first**, so a session always starts from fresh emulators: whatever had landed in them is discarded.

## 9. Colima, Docker and the emulators' limits

| Command | For |
|---|---|
| `colima status` / `colima list` | is the VM up, with how much CPU, memory and disk |
| `colima start --cpu 2 --memory 2 --disk 20` | what `stack.sh up` starts when no Docker runtime answers |
| `colima stop` / `colima delete` | stop the VM / remove it and its images |
| `colima ssh` | a shell in the VM |
| `docker ps` / `docker stats --no-stream` | the two containers and their memory |
| `docker-compose -f scripts/local/compose.yaml ps` | the same, by service |
| `docker logs --tail 50 sdfb-local-bigquery-1` | the emulator's last lines, also after it exited |
| `docker inspect sdfb-local-bigquery-1 --format '{{.State.Status}} oom={{.State.OOMKilled}}'` | why a container stopped |
| `docker system df` / `docker system prune` | disk used by images, and reclaiming it |

**The emulator is disposable.** The BigQuery emulator keeps every table and the result of every query until it is restarted. It slows down as they pile up and, left long enough, runs out of memory and stops (§11 has the numbers). The remedy is cheap: `scripts/local/stack.sh reset` starts it clean and reseeds in seconds. What had landed is gone; a rerun brings it back.

- `run_local.py` and `peek.py tables` print a note once enough query results have piled up.
- A stopped emulator is reported in one line (`the BigQuery emulator does not answer …`), and `stack.sh status` says whether it was killed for memory.
- For more rows than the default subset, give the VM more memory first: `colima stop && colima start --cpu 2 --memory 4 --disk 20`.

**What the emulator is not.** It is a SQLite-backed approximation, good for the path and wrong in places:

| Behaviour | Consequence here |
|---|---|
| most errors arrive as HTTP 500, also where BigQuery answers 404 or 409 | the shims cap the client's retries at 5 s; a probe fails fast instead of stalling |
| every query's result is kept, in a dataset of its own that never expires | memory and response times grow until a reset; `peek.py tables` counts them |
| no `INFORMATION_SCHEMA.PARTITIONS` | one `Could not get partition count` warning per table; harmless |
| no Storage Read API | `source_values_arrow_fallback` warnings; the REST path is used |
| `APPROX_QUANTILES` returns its values unsorted | leave `source_stats` at its default (`sample`); `exact` would profile from wrong quantiles |
| no indexes | a join of two large tables may not finish; `peek.py fk` uses a set difference for that reason |
| a table schema with `maxLength`, `precision` or `scale` is refused | the seed creates tables without them |

A green local run is strong evidence for prompts, schemas, engines, sinks and relational keys. It says nothing about BigQuery's own SQL edge cases, quotas or performance.

## 10. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `the BigQuery emulator does not answer … Start the stack` | it is down, or was killed for memory: `scripts/local/stack.sh status`, then `up` (a restart is a clean slate, reseeded) |
| runs get slower, or `note: the BigQuery emulator is holding the results of N queries` | it never frees query results: `scripts/local/stack.sh reset` |
| a run "passes" suspiciously fast and no request reached the server | the run needed no LLM (§5), or `-- --client_type=fake` was passed |
| `vllm_reuse` when you expected a fresh server | something is already serving that model name on port 8000: `lsof -nP -iTCP:8000 -sTCP:LISTEN` |
| `Address already in use` from `stack.sh llm` | the same: another server holds the port |
| `no weights at models/…` / `no public tables in data/…` | `scripts/local/bootstrap_macos.sh --weights` / `--data` |
| `…is N bytes with MD5 …; the pinned snapshot is…` | the public export was replaced upstream: check the new files with `public_data.py check`, then update `SNAPSHOT` in `scripts/local/public_data.py` |
| the Mac is short of memory | `scripts/local/stack.sh stop-vm`, and stop the model server (it holds about 16 GiB) |

Clean up everything the stack put on the machine: `scripts/local/stack.sh stop-vm`, `colima delete`, `rm -rf data/ models/`, `brew uninstall vllm-metal colima docker docker-compose`.

## 11. Measured, and where this comes from

Wall-clock times on the machine this was built on (Apple M6, 32 GB, 2026-12-02), all with 2,000 seeded users. They tell you what to expect from the loop, not what a Dataflow job costs.

| Step | Time |
|---|---|
| `public_data.py fetch` (47 MB) | 6 s |
| `stack.sh up` with images already pulled, seeding included | 5 s |
| `customers`, launch starts its own server | 53 s |
| `customers`, server already running (`stack.sh llm`) | 33–41 s |
| Solution Guides model, 200 users, fake client | 17 s |
| star model, 200 users, fake client | 27 s |
| inventory model, fake client | 32 s |
| Solution Guides model, 200 users, real client, defaults (no LLM call needed) | 38 s |
| the same with `--freetext_expansion=off`, 40 users / 200 users | 3 min / 6 min |
| Solution Guides model, fake client, launched over and over with no reset | 13 s for the first, 39 s for the 7th, 77 s for the 13th; the emulator ran out of memory during the 14th |
| `pytest -m emulator` (reset included) | 86 s |

| Source | Used for |
|---|---|
| [`GoogleCloudPlatform/terraform-google-analytics-lakehouse`](https://github.com/GoogleCloudPlatform/terraform-google-analytics-lakehouse) (`variables.tf`, `src/yaml/copy-data.yaml`), read 2026-12-02 | the public bucket and its `thelook_ecommerce` prefix |
| [`goccy/bigquery-emulator`](https://github.com/goccy/bigquery-emulator) 0.8.1, [`fsouza/fake-gcs-server`](https://github.com/fsouza/fake-gcs-server) 1.56.1 | the two emulators |
| [`vllm-project/vllm-metal`](https://github.com/vllm-project/vllm-metal) 0.34.0 | the model server |

The diagrams are inline mermaid in the repository's house classes (orange: Beam code and what it generates; blue: stores; purple: the model; green: CPU tooling).
