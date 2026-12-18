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
    LOOP["⚙️ loop.py<br/>run, sweep, compare"]:::cpu
    GUI["⚙️ GUI<br/>127.0.0.1:8787"]:::cpu
    LLM["🧠 vllm-metal<br/>127.0.0.1:8000"]:::gpu
    DISK[("📄 data/ and models/<br/>gitignored")]:::store
    LEDGER[("📄 runs/local_history/<br/>the ledger")]:::store
  end
  subgraph VM["🐳 Colima VM"]
    BQ[("🗄️ BigQuery emulator<br/>127.0.0.1:9050")]:::store
    GCS[("🪣 GCS emulator<br/>127.0.0.1:4443")]:::store
    HIST[("🗄️ run history<br/>127.0.0.1:9051")]:::store
  end
  RUN -- "guided JSON" --> LLM
  RUN -- "queries, load jobs" --> BQ
  RUN -- "temp files" --> GCS
  BQ -- "reads gs://" --> GCS
  PEEK --> BQ
  PEEK --> GCS
  DISK -- "seed" --> GCS
  DISK -- "weights" --> LLM
  LOOP --> RUN
  LOOP -- "each run" --> LEDGER
  LEDGER -- "publish" --> HIST
  GUI -- "read-only" --> HIST
```

| What | Where | Notes |
|---|---|---|
| BigQuery emulator | `http://127.0.0.1:9050` (REST), `:9060` (gRPC) | project `sdfb-local`; state is discarded by `reset` and `down` |
| GCS emulator | `http://127.0.0.1:4443` | bucket `sdfb-local`; objects on the VM's disk, discarded with the emulator |
| Run history | `http://127.0.0.1:9051` | a second BigQuery emulator: every loop run's generation record and evaluation (§8). `reset` leaves it alone |
| GUI | `http://127.0.0.1:8787` | `stack.sh gui`: the platform GUI reading the run history (§8) |
| The VM | 4 CPU, 8 GiB, 60 GiB disk | `stack.sh vm` shows it; `SDFB_LOCAL_VM_*` change it (§10) |
| Model server | `http://127.0.0.1:8000/v1` | started by a launch, or by you (§6) |
| Weights | `models/qwen-2.5-7b-instruct/v1` | downloaded once, gitignored |
| Public tables | `data/thelook_ecommerce/`, `data/nyc_taxi/` | downloaded once, gitignored |
| Loop runs | `runs/local_loop/<RUN>/` | one folder per `loop.py run` (§8), gitignored |
| Ledger | `runs/local_history/<RUN>/` | what each run produced, kept across resets (§8), gitignored |

## 2. From a fresh clone

```bash
scripts/local/bootstrap_macos.sh --weights --data   # once: tools, 14 GiB of weights, 65 MB of data
scripts/local/stack.sh up                           # emulators + seed
uv run python scripts/local/run_local.py --table customers          # one table, real LLM
uv run python scripts/local/run_local.py --table order_items \
    --source_dataset thelook_ecommerce \
    --relationships config/relationships/gcp_public_fk_example.yaml  # three related tables, one job
uv run python scripts/local/peek.py fk config/relationships/gcp_public_fk_example.yaml
```

The last command prints one line per key of what landed; every `violations` cell should be `0`.

To judge what a launch landed, not only whether it landed, use the loop (§8):

```bash
scripts/local/stack.sh seed --scenario trips        # a skewed, partitioned source table (§4)
uv run python scripts/local/loop.py run --table trips --source_dataset nyc_taxi --label baseline
```

## 3. Start, stop, reset

| Command | What it does |
|---|---|
| `scripts/local/stack.sh up` | starts Colima if needed, starts the emulators, seeds them, fills the run history from its ledger |
| `scripts/local/stack.sh status` | containers, whether each endpoint answers, memory, whether one was killed for memory, the VM's size |
| `scripts/local/stack.sh logs [bigquery\|gcs]` | follows the emulators' logs: every query the pipeline sends |
| `scripts/local/stack.sh seed [--public] [--users N] [--scenario NAME\|all] [--replace]` | seeds again (§4) |
| `scripts/local/stack.sh reset` | restarts the BigQuery and GCS emulators: a clean slate, reseeded. The run history keeps running |
| `scripts/local/stack.sh down` | stops every emulator; every table and object is gone (the ledger on disk is not: `up` serves it again) |
| `scripts/local/stack.sh history list\|check RUN\|publish RUN\|rebuild` | the run history (§8) |
| `scripts/local/stack.sh gui [--dev]` | the GUI on the run history, at `http://127.0.0.1:8787` (`--dev`: hot reload, at `:5173`) |
| `scripts/local/stack.sh vm` | the VM's size against the size asked for |
| `scripts/local/stack.sh resize` | restarts the Colima VM at the configured size; the emulators come back empty and reseeded |
| `scripts/local/stack.sh stop-vm` | `down`, then stops the Colima VM |
| `scripts/local/stack.sh llm` | runs the model server in the foreground (§6) |

## 4. Data

Three sets of source tables can be seeded. None is ever committed: the fixtures are test files already in the repo, and the public tables are downloaded to `data/` (gitignored).

| Dataset | Tables | From |
|---|---|---|
| `synthetic_source` | `customers` (10 rows), `orders` (5 rows) | the test fixtures in `packages/sdfb-tests/fixtures/` |
| `thelook_ecommerce` | `users`, `orders`, `order_items`, `products`, `inventory_items`, `distribution_centers` | Google's public `thelook_ecommerce` export |
| `thelook_synthetic` | `products` | the same catalog, where a launch that does not generate products reads their keys |
| `nyc_taxi` | `trips`, `trips_hot_days`, `trips_heavy_zone`, `trips_regime`, `trips_tiny` | skew scenarios over Google's public NYC taxi export, on request (`--scenario`) |
| `payments`, `claims`, `mortgages`, `housing_es`, `accidents_es` | one to three tables each (below) | five open datasets, on request (`--open`): card payments, insurance claims, mortgage applications and two Spanish public registers |
| `synthetic_data_quality` | `dlq`, `validation_runs`, `fk_fanout_stats` | the schemas a deployment provisions (`config/bq_schema/`) |
| `synthetic_rag` | `freetext_pools`, `rag_chunks`, `source_table_stats` | the same: the stores a launch reads and writes |

**The public tables.** The Dataflow Solution Guides deployment generates from snapshots of `bigquery-public-data.thelook_ecommerce`, which needs a GCP project to query. The same tables are published as Parquet in a bucket that needs no account, the one Google's [Analytics Lakehouse solution](https://github.com/GoogleCloudPlatform/terraform-google-analytics-lakehouse) copies from (its `public_data_bucket`, default `data-analytics-demos`; the bucket carries an Apache-2.0 `LICENSE`). `scripts/local/public_data.py` downloads six of them once and refuses a file whose size or MD5 is not the pinned one, so every clone seeds from the same bytes.

What is loaded is a **referentially closed subset**: `--users N` users spread evenly over the id range, their orders, those orders' items, and the inventory items and products those items reference. No row points at a row that was left out, composite keys included; the seed checks that before it loads anything and stops if it is not so.

```bash
uv run python scripts/local/public_data.py fetch              # the one-off download
uv run python scripts/local/public_data.py check --users 2000  # row counts and key integrity, no emulator
scripts/local/stack.sh seed --public --users 5000 --replace   # a bigger subset, replacing the loaded one
```

`up` seeds the public tables whenever they are in `data/`; `--users` defaults to 2,000 (about 15,000 rows). `--users 0` loads every row (926,398 over the six tables); the BigQuery emulator holds everything in memory, so size the VM for it (§10).

Differences from the BigQuery public tables: `users` has no `user_geom` column (the Solution Guides deployment sets it to NULL anyway), and the export is dated 2025-03-25.

**The stores.** Every table under `config/bq_schema/` is created, and the local config files name all four stores, so a local launch runs the branches a Dataflow launch runs: the free-text pool branch and its barrier, the source statistics, the fan-out cache and the RAG population branch. They are written with a load job the emulator cannot finish as uploaded; the shims send its rows through the GCS emulator instead ([ADR 0047](adr/0047-local-macos-inference-and-emulators.md) D10). The RAG chunk store used to be off locally: on the 2 GB VM the stack started with, writing and reading back the embedding vectors ran a test session out of memory. At the size `stack.sh` now asks for it is on (§10, §12).

### Skew scenarios: one wide table, skewed on purpose

`thelook_ecommerce` has keys and relationships. It has little of what makes a wide warehouse table hard to imitate, so a second public table supplies that: two months of `bigquery-public-data.new_york_taxi_trips.tlc_yellow_trips_2022`, published as Parquet in the same public bucket. Inside one row it holds:

| Shape | In the taxi table |
|---|---|
| one fact stored twice | `pickup_datetime` and `data_file_month` |
| an ordered pair | `pickup_datetime` is not after `dropoff_datetime` |
| a sum of parts, nearly | `total_amount` is the other amounts added up, plus a surcharge the table has no column for |
| columns NULL together | `passenger_count`, `rate_code`, `store_and_fwd_flag`, `airport_fee`, on the rows whose `payment_type` is 0 |
| a closed code list | `pickup_location_id`: a few hundred codes in a STRING column |
| a value given another | `tip_amount` is zero on every cash trip |

A **scenario** is a seeded choice of those rows, never an invented one. Each is a table of `nyc_taxi`, partitioned by day on `pickup_datetime`, with described columns. The seed step also provisions its landing table (`nyc_taxi_synthetic`) empty and described: that is where a launch reads descriptions from (see the text scenarios below).

| Scenario | What is skewed |
|---|---|
| `trips` | nothing added: an even sample, the data's own skew |
| `trips_hot_days` | rows per day fall as a Zipf law: one day holds four rows in ten, eight days hold a single row |
| `trips_heavy_zone` | one pickup zone holds 40 % of the rows, and dozens of zones appear once |
| `trips_regime` | the first half of the calendar is cash and short trips, the second card and long trips: the partition tells every other column |
| `trips_tiny` | fourteen rows |

```bash
uv run python scripts/local/skew_scenarios.py fetch     # the one-off download, 18 MB
uv run python scripts/local/skew_scenarios.py check     # each scenario's size and skew, no emulator
scripts/local/stack.sh seed --scenario all              # or --scenario trips_hot_days
```

`up` does not seed the scenarios: seed the one you are working on, or let `loop.py run --fresh` do it.

**A scenario at another size.** Each scenario is 24,000 rows by default. `--rows N` rebuilds it at `N`, up to every trip in the two public files (1,114,244); a scenario whose rule limits what it can pick (the two regimes, the hot days) gives as many as that rule can supply.

```bash
scripts/local/stack.sh seed --scenario trips --rows 250000       # replaces the 24,000-row table
uv run python scripts/local/loop.py run --table trips --source_dataset nyc_taxi \
    --fresh --source_rows 1200000 --num_rows 1000000 -- --client_type=fake   # the whole run, seeded for it
```

### Text scenarios: columns the model writes

At the product's defaults no launch on the tables above calls the model: the taxi tables hold numbers, codes and instants, and the text of `thelook_ecommerce` is grown from its shape. The pool ladder, the constraint router and the model's proposals run where a column description carries an `llm_prompt_constraint` ([`DDL_CONTRACT_GUIDE.md`](DDL_CONTRACT_GUIDE.md)). Two scenarios supply that, built from the `thelook_ecommerce` files already on disk:

| Scenario (`thelook_text`) | Rows | The model writes | The router samples | Also |
|---|---:|---|---|---|
| `catalog` | every `products` row (29,120) | `name` | `sku`, from its pattern | `cost` is never above `retail_price`, with a gap as wide as the amounts |
| `people` | 30,000 `users` rows | `first_name`, `last_name`, `street_address`, `city`: four ladders at once | `email`, from its pattern | in the source the city fixes the state and the email is built from the names |

```bash
scripts/local/stack.sh seed --text all                  # or --text catalog
uv run python scripts/local/text_scenarios.py check     # sizes, and who writes what
uv run python scripts/local/loop.py run --table catalog --source_dataset thelook_text --label first
```

**Descriptions are read from the landing table.** A launch takes its column descriptions, and so every constraint, from the LANDING table, and strips the source's (`run_pipeline.py::overlay_target_metadata`: a source's prose belongs to another team). A deployment provisions that table, described, before its first launch. Left to `create_if_not_exists`, the first launch creates it with no description and the log says `prompt_constraints_none`. So the seed step provisions `thelook_text_synthetic.<scenario>` (and `nyc_taxi_synthetic.<scenario>`) empty and described; the log of a launch then says `target_metadata_overlaid` and `prompt_constraints_found`.

The first launch of a text scenario builds its pools, which takes minutes with a real model on a laptop; the pools are stored, and later launches on the same sample and model read them (`freetext_pool_store_hit`) until the emulators are reset.
### Open datasets: a bank, an insurer, two Spanish registers

The catalogue and the taxi fleet are one retailer and one wide table. `scripts/local/open_data.py` adds five sources with the shapes a bank, an insurer or a public register has. Each is downloaded once, without an account, into `data/open/<name>/` as one Parquet file a table, with a `manifest.json` that says where the rows came from and when.

| Dataset | Tables | A row is | Rows kept in `data/` | What it adds | Terms |
|---|---|---|---|---|---|
| `payments` | `cards` → `transactions` | a synthetic card payment | 571 cards, 250,737 payments (2019, the first 300 users of [IBM TabFormer](https://github.com/IBM/TabFormer)) | signed amounts, a long tail of merchants, a parent and its children | Apache-2.0 |
| `claims` | `beneficiaries` → `inpatient_claims`, `outpatient_claims` | a synthetic Medicare beneficiary, a claim | 116,352 / 66,705 / 779,537 ([CMS DE-SynPUF](https://www.cms.gov/data-research/statistics-trends-and-reports/medicare-claims-synthetic-public-use-files), Sample 1) | rows of 35 and 74 columns with blocks of NULLs, ordered dates, two children of one parent | US federal public-use file, synthetic; no licence text published |
| `mortgages` | `applications` | a US mortgage application | 135,608, 100 columns ([HMDA](https://ffiec.cfpb.gov/data-browser/), Oregon 2023) | codes, "not reported" sentinels, ratios of other columns | US federal public data; no licence text published |
| `housing_es` | `certificates` | the energy certificate of a dwelling in Catalonia | about 151,000, 68 columns (registered in 2024) | letters that follow a number without being decided by it, a total that is the sum of its parts on nine rows in ten, a place hierarchy, real street text | [Generalitat open-use licence](https://web.gencat.cat/ca/generalitat/dades-indicadors/dades-obertes/llicencies); credit the Institut Català d'Energia with the data's date |
| `accidents_es` | `accidents` → `people` | a traffic accident in the city of Madrid, a person involved | 21,688 accidents, 51,067 people (2025) | a one-to-many pair of mostly categorical columns | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/legalcode.es), Ayuntamiento de Madrid |

```bash
uv run python scripts/local/open_data.py list                 # every dataset, its terms and attribution, whether it is here
uv run python scripts/local/open_data.py fetch housing_es     # the one-off download (fetch all: two and a half minutes here, 67 MB kept)
uv run python scripts/local/open_data.py check                # row counts, unique keys, no orphan foreign key; no emulator
scripts/local/stack.sh seed --open housing_es                 # source dataset `housing_es`, described landing dataset `housing_es_synthetic`
scripts/local/stack.sh seed --open all --open_rows 2000       # every dataset, 2,000 rows of each root table
```

**What is loaded** is a subset cut from each dataset's root table (`cards`, `beneficiaries`, `applications`, `certificates`, `accidents`), evenly across its keys, with every row of the other tables that hangs from those: 24,000 applications or certificates, 60 cards (about 26,000 payments), 4,000 beneficiaries, 10,000 accidents. `--open_rows N` takes `N` root rows instead, and `0` every row.

**The landing tables are provisioned empty and described**, as a deployment's Terraform does: a launch reads its column descriptions, and so every `llm_prompt_constraint`, from the landing table. The street name of a certificate and the place of an accident are routed to the model; postal codes and keys carry a pattern.

**Real rows stay on this machine.** `housing_es` holds real building addresses and `mortgages` coarse demographics of real applicants. They are in `data/` (gitignored) and in the emulator, and nowhere else: the tests use invented rows, and no row of either may be pasted into a document, an issue or a figure.

**A file that never changes is pinned** by size and MD5 (`claims`). A slice of a stream (`payments`) or of a live portal (the other three) is not the same bytes on every download, so it is recorded in the manifest and checked instead: its columns, its keys, and a floor on its rows below which the answer is refused and nothing is written.

The three pairs launch as a relational model, kept under `scripts/local/relationships/` because they are no part of the product's image:

```bash
uv run python scripts/local/loop.py run --table certificates --source_dataset housing_es --fresh
uv run python scripts/local/loop.py run --table people --source_dataset accidents_es --num_rows 2500 --fresh \
    --relationships scripts/local/relationships/open_accidents_es.yaml
uv run python scripts/local/loop.py run --table transactions --source_dataset payments --num_rows 60 --fresh \
    --relationships scripts/local/relationships/open_payments.yaml
```

**In a relational launch `--num_rows` counts the root table**, and the children follow from the source's own fan-out: 60 cards landed 22,000 to 36,000 payments in six launches, 2,500 accidents about 5,900 people, 5,000 beneficiaries about 2,900 inpatient and 34,000 outpatient claims. Asking for 5,000 cards asks for more than two million payments, which the GCS emulator does not survive (it stopped answering part of the way through, and the stack had to be reset).

**What each table is made of, and what `b1_rag` scores on it before any change** (five seeds a dataset, the three pairs checked with `peek.py fk`): [`docs/designs/2026-12-04-open-data-for-the-loop.md`](designs/2026-12-04-open-data-for-the-loop.md).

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

### A fine-tuned row model: `b5_nemo_safe_synthesizer`

The engine of [ADR 0054](adr/0054-b5-nemo-safe-synthesizer.md) runs here end
to end: NeMo Safe Synthesizer fine-tunes the launch's model on Metal, in a
process of its own, and the local server then serves the model with the
adapter. Development only, like the rest of the stack: NeMo supports neither
macOS nor Metal, the fit here runs with three overrides
(`packages/sdfb-nemo/README.md`), and a fit on this machine is a fraction of
the one a GPU gives.

Once:

```bash
uv sync --project packages/sdfb-nemo          # NeMo's own environment, about 1.2 GB
```

and a base model small enough to train on this machine, in `models/`, under a
directory whose name holds its family (`smollm3`, `tinyllama`, `qwen`, ...).

Then a launch names the engine, the model and the engine's config file:

```bash
uv run python scripts/local/run_local.py --table transactions --source_dataset payments \
    --engine b5_nemo_safe_synthesizer --model models/tinyllama-1.1b-chat/v1 \
    --config config/generator.local.nemo.example.yaml \
    --num_rows 300 --pk_cols transaction_id
```

TinyLlama's own context is 2,048 tokens, under the default
`serving.vllm_max_model_len` of 8,192: the server is started with the model's,
the fit trains inside it, and the launch says so (`serving_adjusted`,
`nemo_fit_context_capped`, `vllm_max_model_len_capped`;
[ADR 0055](adr/0055-serving-compatibility-registry.md)). A model with a longer
context (SmolLM3) takes the default. With `--relationships` every table of the
component is fitted before any generates, one fit at a time, and
`scripts/local/loop.py run … --engine b5_nemo_safe_synthesizer --model <dir>`
adds the evaluation and the scoreboard (§8).

What happens, in the launch's own log:

| Milestone | Meaning |
|---|---|
| `nemo_fit_planned` | per table: the adapter's key, the columns the model writes, where the adapter will be |
| `nemo_fit_begin` … `nemo_fit_progress` … `nemo_fit_done` | the fit: steps, loss, memory, what stopped it (`records` or `seconds`) |
| `nemo_fit_failed` | a fit that was ended (`silent=True`: nothing printed for ten minutes; `timed_out=True`: past its bound), with `where=` the frames it stood in; it is tried once more |
| `nemo_fit_published` / `nemo_fit_cached` | the adapter is in `output/adapters/`; a second launch on the same sample and settings trains nothing |
| `vllm_adapters` | the server starts with every fitted adapter of the launch |
| `nemo_sampled` | per batch: sequences asked, records drawn, valid, refused by reason, rows short |

**What the launch recorded.** The same launch writes one `adapter_fits` row
for the table and one `serving_telemetry` row per generation bundle
([ADR 0056](adr/0056-model-side-telemetry.md)); a `telemetry_loaded` line
names each load.

```bash
uv run python scripts/local/peek.py head synthetic_data_quality.adapter_fits -n 3
uv run python scripts/local/peek.py head synthetic_data_quality.serving_telemetry -n 3
```

After a `loop.py run` (§8) the GUI's FINE-TUNING tab shows them
(`scripts/local/stack.sh gui`): the adapter and what it sits on, its loss
curve with the steps a time cap left unrun, every launch that trained or
reused it, and what the model server did, with its latency quantiles. A
second launch on the same sample reads `reused` and names the first. On a Mac
the GPU columns are NULL (there is no `nvidia-smi`), and
`serving.telemetry_sample_seconds: 0` in the config file takes the sampler
out. What the first launches showed, and what the sampler costs a generation:
[the design document](designs/2026-12-17-fine-tuning-telemetry.md).

No model server may be running when a fit starts (`scripts/local/stack.sh`
shows one): a fit needs the machine's memory to itself, and the launch stops
with that message.

The server holds each completion to one record of the table's schema
(`nemo.record_guide: schema`, the default since 2026-12-17), and a guided
launch starts its server for compact records (`nemo_guide_server`;
[ADR 0054](adr/0054-b5-nemo-safe-synthesizer.md) D13, D15). Without it
(`record_guide: 'off'`) a wide table does not land on this machine inside a
fifteen-minute fit: its adapter writes records with categories its columns
do not have, and every one is refused. Changing the setting fits nothing:
the launch finds the adapter it already stored.

What a guide lets a model write is the server's grammar library's business,
and it differs by library and by vLLM release. One command asks the two
libraries directly, with no model and no server, in the local server's own
Python:

```bash
uv run python scripts/local/guide_probe.py     # compact, spaced, ten decimals, a whitespace run: accepted or refused
```

Read it before changing the setting a guided launch starts its server with,
and after a new vLLM release. A server left running in a terminal
(`stack.sh llm`) was started without that setting, and a launch that finds
it uses it as it is.

### Putting the model in the loop

With the product's defaults the public tables need **no LLM call at all**: every text column is grown from its shape (`freetext_pool_skipped_expandable` and `llm_route_unused` in the log), and the server is never started. To make the model write the text:

```bash
uv run python scripts/local/run_local.py --table order_items --num_rows 40 \
    --source_dataset thelook_ecommerce \
    --relationships config/relationships/gcp_public_fk_example.yaml \
    -- --freetext_expansion=off
```

The `customers` fixture always reaches the model: its config (`config/generator.local.fixtures.example.yaml`) sets the two free-text keys that its ten rows need. The text scenarios (§4) reach it the way a deployment's tables do, through the constraints in their descriptions.

**Another model.** A flag after `--` wins over the launcher's own, so `-- --model_uri=<directory>` runs a launch, a loop run or a sweep on other weights. The directory is a checkpoint downloaded once, like the default one:

```bash
uvx --from huggingface_hub hf download google/gemma-4-E4B-it --local-dir models/gemma-4-e4b-it/v1      # 15 GiB
uvx --from huggingface_hub hf download BAAI/bge-small-en-v1.5 --local-dir models/bge-small-en-v1.5/v1  # the embedder, 137 MB
uv run python scripts/local/loop.py run --table catalog --source_dataset thelook_text \
    -- --model_uri=models/gemma-4-e4b-it/v1
```

Nothing reaches for a model hub at run time: the server is started offline on the directory it is given.

**The real embedder.** Without `--embedder_uri` the engine places a column's values with the hashing embedder, which needs nothing installed. A deployment sets `bge-small-en-v1.5`; locally that takes the `embedding` extra (faiss, torch, transformers) and the directory downloaded above:

```bash
uv sync --all-packages --group dev --extra local --extra embedding
uv run python scripts/local/loop.py run --table catalog --source_dataset thelook_text --fresh \
    -- --model_uri=models/gemma-4-e4b-it/v1 --embedder_uri=models/bge-small-en-v1.5/v1
uv run python scripts/local/pool_ladder.py --table catalog --seeds --group_by category   # no launch: which examples would seed each prompt
```

It runs on CPU here: about six seconds for the 1,024 row documents, in each of a cold launch's two setups; a warm launch reads the vectors back from `synthetic_rag.rag_chunks` (`b1_chunks_reused`). The embedder's one job is choosing the eight examples that seed each pool prompt, with `--pool_seed_strategy` (`centroid`, `kcenter`, `kcenter_rotate`); what was measured of both is in [the design document](designs/2026-12-04-llm-requests-b1.md) §12. On macOS torch and faiss each bring an OpenMP runtime and the second to load used to abort the launch; `run_local.py` sets `KMP_DUPLICATE_LIB_OK` for it.

## 6. Running the model server yourself

A launch starts the server, uses it and stops it. To watch it work, and to stop paying its load time on every run, start it yourself in a terminal of its own:

```bash
scripts/local/stack.sh llm        # foreground; Ctrl-C stops it
```

It runs the client's own command and environment, so it is the server a launch would have started. The next `run_local.py` finds it on the port, logs `vllm_reuse` instead of `vllm_ready`, and leaves it running.

```bash
scripts/local/stack.sh llm --model models/gemma-4-e4b-it/v1                    # other weights
scripts/local/stack.sh llm --model models/gemma-4-e4b-it/v1 --server_args ''   # with no server flag
curl -s http://127.0.0.1:8000/metrics | grep -E '^vllm:(kv_cache_usage_perc|num_requests_waiting|num_preemptions_total)'
```

`--server_args` is the launch's `serving.vllm_server_args` ([ADR 0050](adr/0050-llm-requests-sized-and-observable.md)): flags for the server's command line, written `flag` or `flag=value` without the dashes. Its default is the config's, `language-model-only`: a multimodal checkpoint is served for text alone, and a text-only one ignores the flag. A launch that starts the server itself and sees it exit with the flags starts it once more without them (`vllm_server_args_dropped` in its log); this foreground command does not, and shows the server's own error. The server exposes vLLM's own metrics at `/metrics`, under the names a CUDA server uses.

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

### A tour of a dataset

The same five steps read any seeded dataset. For the Catalonia certificates (`stack.sh seed --open housing_es` first):

```bash
PEEK="uv run python scripts/local/peek.py"
$PEEK tables                                    # every dataset and table, with its rows
$PEEK schema housing_es.certificates            # 68 columns and their types
$PEEK schema housing_es_synthetic.certificates  # the landing table: the same columns, described
$PEEK head housing_es.certificates -n 3
$PEEK sql "SELECT qualificaci_de_consum_d AS rating, COUNT(*) AS n,
             ROUND(AVG(energia_prim_ria_no_renovable), 1) AS kwh_m2
           FROM housing_es.certificates GROUP BY rating ORDER BY rating"
```

| To see | Query |
|---|---|
| a letter that follows a number (`housing_es`) | the query above: the mean energy use rises from A to G, and the bands overlap because the scale depends on the kind of building |
| a total and its parts (`housing_es`): nine rows in ten | `SELECT COUNTIF(ABS(emissions_de_co2 - (emissions_calefacci + emissions_refrigeraci + emissions_acs + IFNULL(emissions_enllumenament, 0))) < 0.5) / COUNT(*) FROM housing_es.certificates` |
| an order between two dates (`claims`) | `SELECT COUNTIF(clm_from_dt > clm_thru_dt) AS broken, COUNT(*) AS n FROM claims.inpatient_claims` |
| the children of a parent (`payments`) | `SELECT card_id, COUNT(*) AS payments, SUM(amount) AS spent FROM payments.transactions GROUP BY card_id ORDER BY payments DESC LIMIT 5` |
| a child with no parent (any pair) | `… peek.py fk scripts/local/relationships/open_accidents_es.yaml --dataset accidents_es` |
| what landed beside its source | the same query with `housing_es_synthetic` in place of `housing_es`, after a launch |

`peek.py sql` prints at most 50 rows (`--max_rows`). The emulator runs GoogleSQL on SQLite: it has `INFORMATION_SCHEMA.TABLES` and `COLUMNS` per dataset, and no `region-…` views, no `JOBS` and no time travel.

### With `bq`, a notebook, or a GUI

**`bq`** needs the Cloud SDK and insists on a Google sign-in, which the emulator neither has nor checks. A placeholder token gets past it; this is the recipe of the emulator's own test harness, **not tried on this setup** (no Cloud SDK here):

```bash
export CLOUDSDK_AUTH_ACCESS_TOKEN=emulator CLOUDSDK_CORE_DISABLE_PROMPTS=1
bq --api=http://127.0.0.1:9050 --project_id=sdfb-local --headless query --use_legacy_sql=false \
    'SELECT COUNT(*) FROM housing_es.certificates'
bq --api=http://127.0.0.1:9050 --project_id=sdfb-local ls
```

**Python or a notebook** needs nothing beyond the project's own environment. Anonymous credentials, and only ever against this machine:

```python
from google.auth.credentials import AnonymousCredentials
from google.cloud import bigquery

client = bigquery.Client(
    project="sdfb-local",
    credentials=AnonymousCredentials(),
    client_options={"api_endpoint": "http://127.0.0.1:9050"})
frame = client.query(
    "SELECT distrito, COUNT(*) AS n FROM accidents_es.accidents GROUP BY distrito"
).to_dataframe(create_bqstorage_client=False)   # the REST path; the Storage API is gRPC without TLS
```

**A GUI.** The emulator's project ships no interface and recommends no client ([its open request](https://github.com/goccy/bigquery-emulator/issues/230)), and no mainstream client has a verified setup against it: DBeaver, DataGrip, Beekeeper Studio, Harlequin and Metabase insist on a Google sign-in, browse through region-scoped `INFORMATION_SCHEMA` views the emulator does not have, or require TLS.

One small web workbench built for this emulator exists: [`bq-studio-emulator`](https://github.com/esilver/bigquery-emulator/tree/b342ec909630b3adaa41d5f623b5c6d4bffb0e18/bq-studio-emulator), MIT-licensed, the work of one author, inside a fork of the emulator. **It is not part of this project and nothing here depends on it.** Tried here on 2026-12-04, at that commit, with Node 22: it listed the datasets and tables, showed a schema, previewed a table and ran a query.

```bash
git clone https://github.com/esilver/bigquery-emulator bq-studio && cd bq-studio
git checkout b342ec909630b3adaa41d5f623b5c6d4bffb0e18 && cd bq-studio-emulator
BQ_PROJECT_ID=sdfb-local BQ_DEFAULT_TARGET=sqlite \
  BQ_SQLITE_EMULATOR_URL=http://127.0.0.1:9050 BQ_DUCKDB_EMULATOR_URL=http://127.0.0.1:9050 \
  node server.js          # then http://127.0.0.1:5177 (port 9051 instead: the run history)
```

| Before running it | What was read at that commit |
|---|---|
| what it runs | `server.js`, 790 lines on Node's built-in modules: no dependency to install, no child process |
| where it listens and connects | loopback, and the emulator address given above |
| what it touches | it serves its own page files and writes nothing to disk; its CSV loader writes to the emulator, which `stack.sh reset` undoes |
| what leaves the machine | the page asks Google's font service for its fonts; nothing else |

A client that knows this project's tables is the GUI of §8 (`stack.sh gui`), on the run history. A general SQL console of this project's own is not built.

## 8. The inner loop: generate, evaluate, compare

`scripts/local/loop.py` is the loop a change to an engine is judged in. One command launches, reads back what landed, runs the standalone evaluator on it offline, builds the digest the evaluation prompt reads, and prints one scoreboard.

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  L["🔀 run_local.py<br/>launch"]:::beam --> B[("🗄️ emulator<br/>source, landed")]:::store
  B --> X["⚙️ export<br/>reference order"]:::cpu
  X --> E["🔀 sdfb-eval<br/>offline"]:::beam
  E --> D["⚙️ digest"]:::cpu
  D --> S[("📄 scoreboard")]:::store
  X --> R["⚙️ row checks"]:::cpu
  R --> S
```

```bash
uv run python scripts/local/loop.py run --table trips --source_dataset nyc_taxi \
    --num_rows 5000 --label baseline --fresh                 # reset, seed, launch, evaluate
uv run python scripts/local/loop.py run --table trips --source_dataset nyc_taxi \
    --num_rows 5000 --label after --engine b2_library        # the same question of the other engine
uv run python scripts/local/loop.py run --table order_items --source_dataset thelook_ecommerce \
    --relationships config/relationships/gcp_public_fk_example.yaml --num_rows 400   # every table it lands
uv run python scripts/local/loop.py list
uv run python scripts/local/loop.py compare <A> <B>          # two runs or sweeps, side by side
uv run python scripts/local/loop.py show [<RUN>]             # one again (default: the latest)
uv run python scripts/local/loop.py eval --table trips --source_dataset nyc_taxi   # what is already landed
uv run python scripts/local/loop.py sweep --table trips --source_dataset nyc_taxi --seeds 5 --fresh   # one run per seed
uv run python scripts/local/loop.py history                  # every run kept: code, configuration, score, cost
scripts/local/stack.sh gui                                   # the same history in the GUI
```

Flags after `--` go to the launcher, as with `run_local.py`: `-- --client_type=fake`, `-- --seed=7`, `-- --freetext_expansion=off`.

Each run leaves a folder, `runs/local_loop/<RUN>/` (gitignored):

| File | What it is |
|---|---|
| `launch.log` | the launch's whole output, `SDFB_MILESTONE` lines included |
| `fixture/` | the source and the landed rows as the evaluator's offline format; the source in the launch's reference order |
| `evaluation/`, `report.json` | the evaluator's rows (`sdfb-eval run`, `sdfb-eval report --format json`) |
| `digest/real/`, `digest/oss/` | `scripts/e2e/evaluation_digest.py`'s evidence pack, the second one aliased |
| `scoreboard.json`, `scoreboard.md` | what `run` printed, with each step's seconds and the emulator's peak memory |

and an entry in the ledger, `runs/local_history/<RUN>/` (below).

**Reading the scoreboard.** It grades nothing; every status is the evaluator's.

| Block | Reads | A healthy run |
|---|---|---|
| Dependence between columns | of the column pairs that depend on each other in the source, how many the landed rows lost, and how many it invented | lost and invented near 0 |
| the readings of a table | `table.corr_max_delta`, `table.detection_auc`, `row.null_pattern_tvd`, the copying tests, each with the evaluator's baseline | `pass`, close to the baseline |
| Partitions | how the rows spread over the days of the partition column, both sides | share distance near 0, the largest partition as large as the source's |
| Rules | within-row rules the source obeys (an ordered pair, columns NULL together, a value that fixes another, a calendar part of a timestamp), and the share of landed rows that break each: the evaluator's `pair.rule_violation_rate` rows | 0, or the source's own exception rate (the row's baseline) |
| Column metrics | the `column.*` and `field.*` metrics that fail, with their columns | none |

The partition block is the loop's own (`scripts/local/row_checks.py`): a count the evaluator's catalogue does not hold. The rules are the evaluator's ([ADR 0051](adr/0051-column-routes-on-record.md) D3), so a Dataflow run's evaluation has them too: discovered on a simple random sample of at most `--detection_sample_rows` source rows (50,000 by default; every row of a smaller table), counted on as many landed rows, over the content columns (no key column). A rule is listed only when columns paired at random would not obey it too; the scoreboard's lines and reading names are the ones the loop's own count had, so sweeps kept from before compare line by line. `table.rule_violation_max` is the worst rule, graded (warn at 0.02, fail at 0.05).

**Long series of runs.** The emulator keeps every query result (§10). The loop reads the source side of an export once per table content and keeps it in `runs/local_loop/_sources/`; `--fresh` resets the stack and reseeds the source before the launch, which costs a few seconds and is the way to run a dozen in a row. A run prints the emulator's own note when results have piled up.

**What it cannot say.** What a Dataflow job costs or how fast its GPU workers are: rows per second here are this Mac's, with the fake client unless a run says otherwise, and are for comparing one local run with another. The reference sample is the same 10,000 rows a deployment takes, here out of 24,000 by default: readings limited by the sample look better than they will on a warehouse table.

Both report prompts have a local variant that starts from a loop run: [`end_to_end_evaluation_report_generation`](../.github/prompts/end_to_end_evaluation_report_generation.prompt.md) and [`end_to_end_validation_report_generation`](../.github/prompts/end_to_end_validation_report_generation.prompt.md). The validation scripts under `scripts/e2e/` build their own clients; `scripts/local/on_emulators.py <script> <its arguments>` runs one against the emulators.

### History: every run, linked and kept

The emulator a run used is reset by the next `--fresh`, and with it the `validation_runs` row the launch wrote: the only record of which code and configuration generated the rows. So the loop keeps it, and makes the evaluation point at it.

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  L["🔀 launch"]:::beam --> V[("🗄️ validation_runs<br/>work emulator")]:::store
  V -- "the launch's rows" --> E["🔀 sdfb-eval<br/>offline"]:::beam
  E --> G[("📄 ledger<br/>runs/local_history")]:::store
  V --> G
  G -- "publish:<br/>linked or refused" --> H[("🗄️ run history<br/>127.0.0.1:9051")]:::store
  H --> U["⚙️ GUI<br/>stack.sh gui"]:::cpu
  G --> T["⚙️ loop.py history"]:::cpu
```

- **The launch travels with the evaluation.** The loop reads the launch's `validation_runs` rows and hands them to the evaluator in its fixture. The evaluation's registry row then carries the launch's `base_run_id`, each table's own `run_id`, the `generator_version` (which names the branch and commit), the configuration digest and snapshot, and the relationship model; each table's reference panel is verified against the digest the launch recorded.
- **The ledger is the record.** `runs/local_history/<RUN>/` holds the launch's rows, the evaluator's files as written, and `run.json`: what BigQuery does not record (seconds per step, rows per second, the emulator's peak memory, the flags). A launch that fits adapters also wrote `adapter_fits` and `serving_telemetry` rows ([ADR 0056](adr/0056-model-side-telemetry.md)); the ledger keeps them beside its `validation_runs` rows, `generation/<table>.jsonl`.
- **The run history is a serving copy.** A second BigQuery emulator holds `validation_runs`, the two telemetry tables and the four `evaluation_*` tables. A history started before the telemetry tables existed gains them at the first publish that has such rows. `stack.sh reset` and `--fresh` do not touch it, and `stack.sh up` fills it from the ledger when it starts empty: the newest 100 entries, each of which costs the emulator about 12 MiB of memory. The ledger keeps every run and `loop.py history` reads all of them; `stack.sh history rebuild --last N` serves another window to the GUI, more with a larger VM (§10). A rebuild restarts the history's emulator first: the emulator does not give back the memory of a table it dropped, and rebuilt in place a full window does not finish.
- **An evaluation is published only with the generation it scored.** An entry whose evaluation does not name its launch's runs stays in the ledger and is refused, with the reason (`stack.sh history check <RUN>`). `loop.py eval` on rows that were already landed is such a run unless it is given `--run_id`.

```bash
uv run python scripts/local/loop.py history [--table T] [--engine E] [--version BRANCH_OR_COMMIT] [--last N]
scripts/local/stack.sh gui            # http://127.0.0.1:8787: list, run view, compare, fine-tuning
scripts/local/stack.sh history check <RUN>
```

`loop.py history` prints one line per run: engine, `generator_version` without its base (branch and commit), configuration digest, seed, rows landed, status, overall score, rank-dependent pairs lost, rows per second, launch seconds and peak memory. The GUI shows the same runs as evaluations: the list with its score-over-time chart and its filters by generator version, branch and configuration digest; a run's own page with its generation record; and compare, 2 to 12 side by side with the configuration keys that differ. `--no_history` leaves a run out of both.

The GUI reads the history through `BQ_EMULATOR_HOST` (loopback only, no credentials). Against an emulator its server writes each query parameter into the SQL as a typed literal, because this emulator does not implement typed query parameters; against BigQuery nothing changes ([`gui/README.md`](../gui/README.md)).

### Seeds: a sweep, a baseline, and what is noise

One run is one seed, and two seeds do not score the same. A difference between two single runs says nothing until it is larger than that spread.

```bash
uv run python scripts/local/loop.py sweep --table trips --source_dataset nyc_taxi \
    --seeds 5 --fresh --label baseline -- --client_type=fake     # five seeds, one run each
uv run python scripts/local/loop.py baseline set <SWEEP>         # the reference for (trips, b1_rag)
uv run python scripts/local/loop.py sweep --table trips --source_dataset nyc_taxi \
    --seeds 5 --fresh --label change --config <FILE> --against baseline -- --client_type=fake
                                                                 # a change, over five seeds: what moved
uv run python scripts/local/loop.py run --table trips --source_dataset nyc_taxi \
    --fresh --against baseline -- --client_type=fake             # one run against it: a wider margin
uv run python scripts/local/loop.py compare <SWEEP_A> <SWEEP_B> [--moved]
```

A sweep keeps a mean and a sample standard deviation per reading (`runs/local_loop/_sweeps/<SWEEP>/sweep.json`).

**Its seeds follow one another** from `--first_seed` (1 by default): 1, 2, 3 and so on. Any two seeds are independent launches, because the pipeline derives a batch's seed from the pair (seed, batch id) (`sdfb_core.seeding.derive_seeded_batch_seed`). It used to add the two, and `--seed 2` then landed the rows of `--seed 1` one batch along; the baseline's sweeps were made before that was fixed, on seeds 1,000,003 apart for that reason ([the baseline](designs/2026-12-03-local-inner-loop-baseline.md) §3 has both measurements). `compare` takes runs or sweeps and gives each reading a verdict:

| Verdict | When |
|---|---|
| `moved` | the difference exceeds the margin: Welch's interval for two sweeps, a prediction interval for one run against a sweep |
| `within noise` | it does not |
| `spread unknown` | neither side has a spread: two single runs, or sweeps of fewer than three seeds |

The margin's level is 95 % **for the comparison as a whole**, shared out over the readings judged (Bonferroni). A scoreboard has some thirty readings; at 95 % each, one or two would be called moved between two sweeps of the same code. As it is, `0 of 30 readings moved` is what unchanged code prints nineteen times in twenty, and a reading that is called moved has cleared a stricter bar than its own 95 %. Five seeds a side is the size the margins were sized for: with three, a reading has to move a long way to clear them.

Two single runs are still printed side by side, with no verdict.

### Sizing a pool request

A free-text pool is filled by a ladder of round trips. Each asks for `free_text.pool_parallel_choices` completions ("lists") of `pool_values_per_call` values, and `freetext_pool_built` says in every launch log what that cost: `rounds`, `asked`, `llm_values` (kept) and `yield` (kept over asked). `pool_ladder.py` measures the trade between few lists a round (many rounds) and many (more sequences in flight on the server at once), one cold pool build per setting:

```bash
scripts/local/stack.sh llm --model models/gemma-4-e4b-it/v1 &       # one server for every setting
uv run python scripts/local/pool_ladder.py --table catalog --lists 4,12,18,25 \
    --model models/gemma-4-e4b-it/v1 --fresh
uv run python scripts/local/pool_ladder.py --table people --lists 4 \
    --set free_text.pool_max_sequences=72 --model models/gemma-4-e4b-it/v1 --fresh
```

| Column | From | Reads |
|---|---|---|
| `rounds`, `seconds`, `asked`, `kept`, `yield`, `topup` | the launch log | round trips, seconds to fill, values asked and kept, values the shape fallback added when the model fell short |
| `kv peak`, `waiting`, `preempt` | the server's `/metrics`, once a second | peak KV-cache usage, peak requests waiting, preemptions |
| `distinct-2`, `similarity` | the pool that landed | distinct word pairs over all word pairs; mean cosine between values |

`--lists` measures rounds of exactly that width: the probe switches off the allowance that sizes a round, which is on by default (`free_text.pool_max_sequences: 24`). `--set section.key=value` adds a key to every launch, and `--set free_text.pool_max_sequences=N` puts an allowance back: a round is then sized from what the pool still misses instead of a fixed count, and the lists of all the ladders running at once stay under that number (ADR 0050 D3). `--fresh` resets the emulators first: the BigQuery emulator keeps every query result, and a few dozen launches into one it stops answering.

What a laptop says: rounds, yield and variety, which belong to the model and the prompt, and the shape of the trade. What it does not: seconds and KV-cache pressure on an L4. What was measured here is in [the design document](designs/2026-12-04-llm-requests-b1.md).

### Large tables

The evaluator's offline mode holds both sides in memory, and the emulator keeps every result it returns. So above `--eval_rows` (100,000 by default) a table is **evaluated on a sample and counted whole**:

- each side goes to the evaluator as a uniform sample of that many rows. The source's is the first rows in the launch's own row-hash order, so the reference sample and its holdout are still its first rows; the evaluation says it was sampled, with the tables' true counts and the rate;
- the partition spread is counted over both whole tables by SQL, and printed beside the sample's readings.

A relational launch is never sampled table by table: the rows would lose the parents their children point at. Its tables go to the evaluator whole, so its size is bounded by the evaluator's memory, unless `--eval_roots N` asks for a **closed sample**: `N` rows of each root table a side (the first in the launch's own ranking) and every row that hangs from them. Orphans and fan-out read as on the whole tables. What a closed sample cannot give is the reference panel of a child table (its kept rows are not the launch's sample of that table), so the tests that compare the reference sample with held-out rows are left out for child tables, and for a root that kept fewer rows than twice `--reference_rows`; the evaluation says so. A table with two parents in the launch is refused.

```bash
uv run python scripts/local/loop.py run --table trips --source_dataset nyc_taxi --fresh \
    --source_rows 1200000 --num_rows 1000000 -- --client_type=fake     # every public trip, a million generated
uv run python scripts/local/loop.py run --table order_items --source_dataset thelook_ecommerce \
    --relationships config/relationships/gcp_public_fk_example.yaml --fresh \
    --users 20000 --num_rows 20000 -- --client_type=fake              # the public tables at 20,000 users
uv run python scripts/local/loop.py run --table transactions --source_dataset payments \
    --relationships scripts/local/relationships/open_payments.yaml --fresh --keep_pools \
    --source_rows 0 --num_rows 2300 --eval_roots 300                  # every card seeded, about a million payments, 300 cards a side evaluated
```

| Flag | With `--fresh`, on | Does |
|---|---|---|
| `--source_rows N` | a skew scenario (`nyc_taxi`) | rebuilds the scenario at `N` rows, up to every trip in the two public files |
| `--users N` | the public tables (`thelook_ecommerce`) | reloads the referentially closed subset at `N` users; 0 is every row |
| `--source_rows N` | an open dataset | seeds `N` rows of its root table and what hangs from them; 0 is every row |
| `--eval_rows N` | any single table | the evaluation sample per side (0: always whole) |
| `--eval_roots N` | a relational launch | a closed sample of `N` root rows a side (0: whole) |
| `--keep_pools` | any table | saves the free-text pools before the reset and puts them back after it |

**Pools across a reset.** A reset empties the pool store, so the next launch asks the model for every pool again. `--keep_pools` (or `scripts/local/pools.py save | restore | list`) keeps them under `runs/local_loop/_pools/` and loads back the ones the fresh store lacks. A pool is found only under its own key (reference digest, model, column, target, settings), so a launch whose source or settings differ builds its own. The scoreboard says how many were put back: such a launch is not a cold one.

**Text a model wrote, at scale.** A pool is a fixed number of values whatever the rows asked for, and the evaluator reads a sample. So for each column the launch's record routes to the model, the scoreboard counts both whole tables by SQL: the distinct values in the source and landed, the landed rows that share a value on average, and the share of the most frequent one. The launch's pools go to the evaluator with the rows (`freetext_pools` in the fixture), so `field.pool_memorization_lift` is evaluated locally as on BigQuery.

**One measurement at a time.** `loop.py` and `run_local.py` take a machine-wide lock (`~/.cache/sdfb-local/run.lock`, `scripts/local/runlock.py`) for as long as they use the stack. A second run, from this checkout or from another git worktree, waits and says for whom; the steps a run starts itself do not wait for it.

Each run's scoreboard and ledger entry record the seconds of every step, the emulator's peak memory and the peak memory of the pipeline's and the evaluator's processes. What the emulators carry, rung by rung, and why a million rows needed loads in parts, is in [the scale write-up](designs/2026-12-03-local-loop-at-scale.md); the headline numbers are in §12.

## 9. Tests

```bash
uv run pytest -m "not gpu and not gcp" -q          # the default suite: no stack needed
uv run pytest -m emulator -q                        # emulators, fake client: relational models, stores, one loop run and its history
uv run pytest -m local_llm -q                       # the real server
uv run pytest -m "local_llm or emulator" -q         # everything
uv run pytest -m emulator -q -k relational          # one group
```

The two markers are opt-in: a test carrying one is skipped unless `-m` names it; a test carrying both needs both named, which is what `local_llm or emulator` is for. Having opted in, a missing prerequisite fails with the command to run. The relational tests need the public tables, and the scenario and loop tests the taxi files (`bootstrap_macos.sh --data` fetches both); the loop test also runs the standalone evaluator, with `uv run --project packages/sdfb-evaluation`. With `stack.sh llm` running, the `local_llm` tests reuse that server.

The emulator tests **reset the stack first**, so a session always starts from fresh emulators: whatever had landed in them is discarded. A session resets it a second time before the scenario and loop tests: the emulator keeps every result of the relational launches before them, and on the 2 GB VM the stack started with, one full session in four ran out of memory there (§10). The loop test keeps its ledger in a temporary folder and publishes to the work emulator: it never writes to your run history. One test then starts the GUI's server on that emulator and reads the run back through its API (the list, the generation record, a metric over time, a comparison of two evaluations); it is skipped where the GUI was never installed (`scripts/local/stack.sh gui` installs it).

## 10. Colima, Docker and the emulators' limits

| Command | For |
|---|---|
| `colima status` / `colima list` | is the VM up, with how much CPU, memory and disk |
| `colima start --cpu 4 --memory 8 --disk 60` | what `stack.sh up` starts when no Docker runtime answers |
| `colima stop` / `colima delete` | stop the VM / remove it and its images |
| `colima ssh` | a shell in the VM |
| `docker ps` / `docker stats --no-stream` | the three containers and their memory |
| `docker-compose -f scripts/local/compose.yaml ps` | the same, by service |
| `docker logs --tail 50 sdfb-local-bigquery-1` | the emulator's last lines, also after it exited |
| `docker inspect sdfb-local-bigquery-1 --format '{{.State.Status}} oom={{.State.OOMKilled}}'` | why a container stopped |
| `docker system df` / `docker system prune` | disk used by images, and reclaiming it |

**The VM's size.** Everything the emulators hold is in the VM's memory, so its size is the stack's ceiling.

| Variable | Default | What it sizes |
|---|---:|---|
| `SDFB_LOCAL_VM_CPUS` | 4 | the VM's CPUs |
| `SDFB_LOCAL_VM_MEMORY_GB` | 8 | its memory. The BigQuery emulator's Go heap is asked to stay under 60 % of it, the run history's under 20 % |
| `SDFB_LOCAL_VM_DISK_GB` | 60 | its disk (images, and the GCS emulator's objects). A disk can be grown, not shrunk |

```bash
scripts/local/stack.sh vm                                   # the VM as it is, against what is asked for
scripts/local/stack.sh resize                               # restart it at that size (emulators come back empty, reseeded)
SDFB_LOCAL_VM_MEMORY_GB=12 scripts/local/stack.sh resize    # a larger one, for a large relational source
```

The default leaves room on a 32 GB Mac for the model server (about 16 GiB) and the pipeline's own process. A VM that an earlier version started at 2 GB keeps that size until `resize`: `stack.sh vm` and `status` say so.

**The emulator is disposable.** The BigQuery emulator keeps every table and the result of every query until it is restarted. It slows down as they pile up and, left long enough, runs out of memory and stops (§12 has the numbers). The remedy is cheap: `scripts/local/stack.sh reset` starts it clean and reseeds in seconds. What had landed is gone; a rerun brings it back.

- `run_local.py` and `peek.py tables` print a note once enough query results have piled up.
- A stopped emulator is reported in one line (`the BigQuery emulator does not answer …`), and `stack.sh status` says whether it was killed for memory.
- A loop run records the emulator's peak memory (`loop.py history`, column `mem MiB`): the number to watch before asking for more rows.
- The run history is a separate emulator, so a reset of the work emulator never costs it; it is itself rebuilt from the ledger whenever it starts empty.

**One worker.** A local launch runs in one process with one worker (`FnApiRunner`, in memory). `run_local.py` refuses `--direct_num_workers` above 1 and the other `--direct_running_mode`s: more processes would not see the emulator shims, and with more threads Beam's in-process runner fails on this pipeline (`Invalid PaneInfoEncoding`, on both engines, after taking more than 10 GiB). What one worker does is in [the scale write-up](designs/2026-12-03-local-loop-at-scale.md) §6: a million rows generated and landed in under three minutes.

**What the emulator is not.** It is a SQLite-backed approximation, good for the path and wrong in places:

| Behaviour | Consequence here |
|---|---|
| most errors arrive as HTTP 500, also where BigQuery answers 404 or 409 | the shims cap the client's retries at 5 s; a probe fails fast instead of stalling |
| every query's result is kept, in a dataset of its own that never expires | memory and response times grow until a reset; `peek.py tables` counts them |
| typed query parameters are not implemented (a NULL loses its type, an array is always of strings, a number must be sent as text) | the GUI's server writes each parameter into the SQL as a typed literal when it reads an emulator; the pipeline's own queries use none that fail |
| a load job misreads a nested RECORD field for many ordinary strings | the run history is filled by row inserts, which read them right |
| a load job's whole input is read into memory before a row is written | one million landed rows are one 500 MB object and more heap than the VM has: the shims hand the emulator a Beam load job larger than 64 MiB in parts of about 48 MiB, and the seed loads 100,000 rows at a time |
| no `INFORMATION_SCHEMA.PARTITIONS` | one `Could not get partition count` warning per table; harmless |
| no Storage Read API | `source_values_arrow_fallback` warnings; the REST path is used |
| `APPROX_QUANTILES` returns its values unsorted | leave `source_stats` at its default (`sample`); `exact` would profile from wrong quantiles |
| no indexes | a join of two large tables may not finish; `peek.py fk` uses a set difference for that reason |
| a table schema with `maxLength`, `precision` or `scale` is refused | the seed creates tables without them |

A green local run is strong evidence for prompts, schemas, engines, sinks and relational keys. It says nothing about BigQuery's own SQL edge cases, quotas or performance.

## 11. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `the BigQuery emulator does not answer … Start the stack` | it is down, or was killed for memory: `scripts/local/stack.sh status`, then `up` (a restart is a clean slate, reseeded) |
| runs get slower, or `note: the BigQuery emulator is holding the results of N queries` | it never frees query results: `scripts/local/stack.sh reset` |
| a run "passes" suspiciously fast and no request reached the server | the run needed no LLM (§5), or `-- --client_type=fake` was passed |
| `…: a local launch is one worker in this process` | a flag asked the in-process runner for more workers; drop it (§10) |
| `vllm_reuse` when you expected a fresh server | something is already serving that model name on port 8000: `lsof -nP -iTCP:8000 -sTCP:LISTEN` |
| `Address already in use` from `stack.sh llm` | the same: another server holds the port |
| `no weights at models/…` / `no public tables in data/…` / `no complete NYC taxi copy…` | `scripts/local/bootstrap_macos.sh --weights` / `--data` |
| a loop run stops with `the BigQuery emulator does not answer` halfway | it ran out of memory reading tables back: rerun with `--fresh` (§8); `stack.sh vm` shows whether the VM is the size asked for |
| `history: kept in the ledger, not published: …` | the evaluation does not name the generation it scored; the reason follows. `stack.sh history check <RUN>` repeats it |
| the GUI lists no evaluation | the run history is empty or was restarted: `scripts/local/stack.sh history rebuild` fills it from the ledger |
| `…is N bytes with MD5 …; the pinned snapshot is…` | the public export was replaced upstream: check the new files (`public_data.py check`, `skew_scenarios.py check`), then update the file's entry in `SNAPSHOT`, in `scripts/local/public_data.py` or `skew_scenarios.py` |
| the Mac is short of memory | `scripts/local/stack.sh stop-vm`, and stop the model server (it holds about 16 GiB) |

Clean up everything the stack put on the machine: `scripts/local/stack.sh stop-vm`, `colima delete`, `rm -rf data/ models/`, `brew uninstall vllm-metal colima docker docker-compose`.

## 12. Measured, and where this comes from

Wall-clock times on the machine this was built on (Apple M6, 32 GB, 2026-12-02 and 03), all with 2,000 seeded users. They tell you what to expect from the loop, not what a Dataflow job costs. Two write-ups carry the rest and are not repeated here: [the scale ladder](designs/2026-12-03-local-loop-at-scale.md) (24,000 rows to a million, a relational launch on every row of the public tables, seconds and memory per stage) and [the baseline](designs/2026-12-03-local-inner-loop-baseline.md) (what each engine scores over five seeds, and how much a reading moves from seed to seed).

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
| `pytest -m emulator` (reset included; three relational models, the stores, one loop run) | 3 min 29 s |
| `loop.py run --fresh`, a skew scenario, 5,000 rows, fake client: reset 5 s, seed 3 s, launch 13 s, export 2 to 6 s, evaluate 28 s | 55 s |
| `loop.py run --fresh`, Solution Guides model, 400 users, three tables evaluated | 50 s |
| `seed_emulators.py --scenario all` (five tables, 96,014 rows) | 40 s |

| Source | Used for |
|---|---|
| [`GoogleCloudPlatform/terraform-google-analytics-lakehouse`](https://github.com/GoogleCloudPlatform/terraform-google-analytics-lakehouse) (`variables.tf`, `src/yaml/copy-data.yaml`), read 2026-12-02 | the public bucket and its `thelook_ecommerce` prefix |
| [`goccy/bigquery-emulator`](https://github.com/goccy/bigquery-emulator) 0.8.1, [`fsouza/fake-gcs-server`](https://github.com/fsouza/fake-gcs-server) 1.56.1 | the emulators (the BigQuery one runs twice: the work instance and the run history) |
| [`vllm-project/vllm-metal`](https://github.com/vllm-project/vllm-metal) 0.34.0 | the model server |

The diagrams are inline mermaid in the repository's house classes (orange: Beam code and what it generates; blue: stores; purple: the model; green: CPU tooling).
