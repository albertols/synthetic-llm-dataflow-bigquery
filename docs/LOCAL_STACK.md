# Local stack

Run the whole pipeline on an Apple Silicon Mac: a real LLM, a BigQuery emulator and a GCS emulator, with no GCP account.

> The local stack is for development. It measures **correctness**, never L4 or T4 throughput. It is not in the image or in the Dataflow Solution Guides copy. The decision is [ADR 0047](adr/0047-local-macos-inference-and-emulators.md), and the one-time setup is [`MAC_SETUP_FROM_SCRATCH.md`](../MAC_SETUP_FROM_SCRATCH.md) §11.

## 1. The stack at a glance

![run_local.py runs the unchanged pipeline in one process; it asks a local vllm-metal server for guided JSON, and uses emulators of BigQuery and Cloud Storage in a Colima VM](assets/diagrams/local-stack.svg)

| What | Where | Notes |
| :-- | :-- | :-- |
| BigQuery emulator | `127.0.0.1:9050` (REST), `:9060` (gRPC) | project `sdfb-local`; `reset` and `down` discard its tables |
| GCS emulator | `127.0.0.1:4443` | bucket `sdfb-local`; discarded with the emulator |
| Run history | `127.0.0.1:9051` | a second BigQuery emulator (§8); `reset` leaves it alone |
| GUI | `127.0.0.1:8787` | reads the run history (§8) |
| Model server | `127.0.0.1:8000/v1` | a launch starts it, or you do (§6) |
| Weights | `models/qwen-2.5-7b-instruct/v1` | gitignored |
| Public data | `data/` | gitignored |
| Loop runs, ledger | `runs/local_loop/`, `runs/local_history/` | gitignored; the ledger survives a reset |

## 2. From a fresh clone

1. Install the tools, the weights (14 GiB) and the public tables (65 MB). Do this once.
2. Start the emulators and seed them.
3. Launch one table with the real LLM, then three related tables in one job.
4. Check the keys. Every `violations` cell must be `0`.

```bash
scripts/local/bootstrap_macos.sh --weights --data
scripts/local/stack.sh up
uv run python scripts/local/run_local.py --table customers
uv run python scripts/local/run_local.py --table order_items \
    --source_dataset thelook_ecommerce \
    --relationships config/relationships/gcp_public_fk_example.yaml
uv run python scripts/local/peek.py fk config/relationships/gcp_public_fk_example.yaml
```

To score what a launch landed, use the loop (§8).

## 3. Start, stop, reset

Each command is `scripts/local/stack.sh <command>`.

| Command | What it does |
| :-- | :-- |
| `up` | starts Colima if needed and the emulators, seeds them, fills the run history |
| `status` | containers, endpoints, memory, and whether one was killed for memory |
| `logs [bigquery\|gcs]` | follows the logs: every query the pipeline sends |
| `seed [flags]` | seeds again (§4) |
| `reset` | restarts the BigQuery and GCS emulators empty, then reseeds |
| `down` | stops every emulator; tables and objects are gone, the ledger stays |
| `history list \| check RUN \| publish RUN \| rebuild` | the run history (§8) |
| `gui [--dev]` | the GUI on the run history; `--dev` gives hot reload on `:5173` |
| `vm`, `resize` | the VM's size; restart the VM at the configured size (§10) |
| `stop-vm` | `down`, then stops the VM |
| `llm [flags]` | the model server in the foreground (§6) |

## 4. Data

`up` seeds the test fixtures. It also seeds the public tables if they are in `data/`. Everything else is seeded on request.

| Source dataset | Tables | Seed it with |
| :-- | :-- | :-- |
| `synthetic_source` | `customers` (10 rows), `orders` (5 rows): the test fixtures | `up` |
| `thelook_ecommerce` | `users`, `orders`, `order_items`, `products`, `inventory_items`, `distribution_centers` | `up`, `seed --public` |
| `nyc_taxi` | five skew scenarios | `seed --scenario NAME\|all` |
| `thelook_text` | `catalog`, `people`: text that the model writes | `seed --text NAME\|all` |
| `payments`, `claims`, `mortgages`, `housing_es`, `accidents_es` | open datasets, one to three tables each | `seed --open NAME\|all` |

The seed also creates the tables of `config/bq_schema/`, in `synthetic_data_quality` and `synthetic_rag`. The local config names all the stores, so a launch runs the same branches as on Dataflow. The fixtures land in `synthetic_data`, the public tables in `thelook_synthetic`, and each other dataset in `<dataset>_synthetic`. The seed also puts `products` in `thelook_synthetic`, for launches that read its keys.

**Descriptions come from the landing table.** A launch reads each `llm_prompt_constraint` there and drops the source's descriptions ([`DDL_CONTRACT_GUIDE.md`](DDL_CONTRACT_GUIDE.md)). So the seed creates the landing tables of the scenarios and open datasets empty and described. If the launch created them, they would have no constraints (`prompt_constraints_none`).

### Public tables

The tables are Google's `thelook_ecommerce` export, dated 2025-03-25. They come from the public bucket of the [Analytics Lakehouse solution](https://github.com/GoogleCloudPlatform/terraform-google-analytics-lakehouse). `public_data.py` refuses a file with another size or MD5. `users` has no `user_geom` column.

The seed loads a **closed subset**: `--users N` users (2,000 by default, about 15,000 rows) and every row they reach. It stops if a row points at a missing row. `--users 0` loads all 926,398 rows, and then the VM needs more memory (§10).

```bash
uv run python scripts/local/public_data.py fetch               # the download, once
uv run python scripts/local/public_data.py check --users 2000  # row counts and keys, no emulator
scripts/local/stack.sh seed --public --users 5000 --replace    # a larger subset
```

### Skew scenarios

Two months of `bigquery-public-data.new_york_taxi_trips.tlc_yellow_trips_2022` give one wide table that is hard to imitate. It has ordered timestamps, sums of parts, columns that are NULL together, and a closed code list. Each scenario is a seeded choice of real rows, partitioned by day on `pickup_datetime`.

| Scenario | What is skewed |
| :-- | :-- |
| `trips` | nothing added: the data's own skew |
| `trips_hot_days` | one day holds four rows in ten, and eight days hold one row |
| `trips_heavy_zone` | one pickup zone holds 40 % of the rows, and dozens of zones appear once |
| `trips_regime` | first cash and short trips, then card and long trips: the partition tells every other column |
| `trips_tiny` | fourteen rows |

```bash
uv run python scripts/local/skew_scenarios.py fetch                  # 18 MB, once
uv run python scripts/local/skew_scenarios.py check                  # size and skew, no emulator
scripts/local/stack.sh seed --scenario trips --rows 250000           # default 24,000, at most 1,114,244
```

### Text scenarios

With the default settings, a launch on the tables above never calls the model. These two scenarios do, because their landing tables hold constraints. `text_scenarios.py check` prints who writes what.

| Scenario | Rows | The model writes | The pattern sampler writes |
| :-- | --: | :-- | :-- |
| `catalog` | 29,120 `products` | `name` | `sku` |
| `people` | 30,000 `users` | `first_name`, `last_name`, `street_address`, `city` | `email` |

The first launch builds the pools, which takes minutes. Later launches on the same sample and model reuse them (`freetext_pool_store_hit`) until a reset.

### Open datasets

`open_data.py` downloads five sources once, without an account, into `data/open/<name>/`.

| Dataset | Tables | Rows kept in `data/` | What it adds | Terms |
| :-- | :-- | :-- | :-- | :-- |
| `payments` | `cards` → `transactions` | 571 cards, 250,737 payments ([IBM TabFormer](https://github.com/IBM/TabFormer), 2019) | signed amounts, many merchants, a parent and its children | Apache-2.0 |
| `claims` | `beneficiaries` → `inpatient_claims`, `outpatient_claims` | 116,352 / 66,705 / 779,537 ([CMS DE-SynPUF](https://www.cms.gov/data-research/statistics-trends-and-reports/medicare-claims-synthetic-public-use-files), Sample 1) | 35 and 74 columns, blocks of NULLs, two children of one parent | US federal, synthetic; no licence text published |
| `mortgages` | `applications` | 135,608, 100 columns ([HMDA](https://ffiec.cfpb.gov/data-browser/), Oregon 2023) | codes, "not reported" sentinels, ratios | US federal; no licence text published |
| `housing_es` | `certificates` | about 151,000, 68 columns (Catalonia energy certificates, 2024) | a letter that follows a number, a total of parts, places, real streets | [Generalitat open-use licence](https://web.gencat.cat/ca/generalitat/dades-indicadors/dades-obertes/llicencies); credit the Institut Català d'Energia with the data's date |
| `accidents_es` | `accidents` → `people` | 21,688 accidents, 51,067 people (Madrid, 2025) | a one-to-many pair of mostly categorical columns | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/legalcode.es), Ayuntamiento de Madrid |

```bash
uv run python scripts/local/open_data.py list               # datasets, terms, what is here
uv run python scripts/local/open_data.py fetch housing_es   # or: fetch all (67 MB kept)
uv run python scripts/local/open_data.py check              # rows, unique keys, orphans; no emulator
scripts/local/stack.sh seed --open housing_es
scripts/local/stack.sh seed --open all --open_rows 2000     # 2,000 rows of each root table; 0 is every row
```

- **Real rows stay on this machine.** `housing_es` holds real addresses and `mortgages` holds demographics of real applicants. Do not paste a row of either into a document, an issue or a figure.
- **The default seed is a subset** with every child row: 24,000 applications or certificates, 60 cards, 4,000 beneficiaries, 10,000 accidents.
- **Only `claims` is pinned** by size and MD5. The other files change at their source, so the tool checks their columns, keys and a minimum number of rows.
- **In a relational launch, `--num_rows` counts the root table.** 60 cards landed 22,000 to 36,000 payments in six launches. 2,500 accidents landed about 5,900 people. 5,000 cards would ask for more than two million payments, and the GCS emulator stopped during such a launch.

What `b1_rag` scores on each dataset is in [the design document](designs/2026-12-04-open-data-for-the-loop.md).

## 5. Running the pipeline

`run_local.py` calls the unchanged launcher with the emulator's tables, `FnApiRunner` and `client_type=vllm_local`. Flags after `--` go to the launcher and win.

```bash
uv run python scripts/local/run_local.py --table customers                        # real LLM
uv run python scripts/local/run_local.py --table customers --engine b2_library
uv run python scripts/local/run_local.py --table customers -- --client_type=fake  # no model
uv run python scripts/local/run_local.py --table users \
    --source_dataset thelook_ecommerce --pk_cols id
```

- A run generates 50 rows by default (`--num_rows`) and **overwrites** its landing table. `-- --write_disposition=append` keeps earlier rows.
- `--config` names another config file. A key in the file wins over its flag ([ADR 0043](adr/0043-generator-config.md)).
- A local launch has one worker. `run_local.py` refuses more (§10).

### Relational launches: `--relationships`

Give a relationship model and one of its tables. One job generates the whole connected component.

| | [`gcp_public_fk_example.yaml`](../config/relationships/gcp_public_fk_example.yaml) | [`thelook_star.yaml`](../scripts/local/relationships/thelook_star.yaml) | [`thelook_inventory.yaml`](../scripts/local/relationships/thelook_inventory.yaml) |
| :-- | :-- | :-- | :-- |
| Used by | the Solution Guides deployment | the local stack | the local stack |
| Driving edges | `users` → `orders` → `order_items` | the same, and `distribution_centers` → `products` | `distribution_centers` → `products` → `inventory_items` → `order_items`, the last 1:1 |
| Other edges into `order_items` | `users` implied, `products` external | `users` implied, `products` independent | `products` implied |
| Tables generated | 3 | 5 | 4 |
| `--num_rows` sizes | `users` | `users` | nothing: the root has `num_rows: 10` |
| `--landing_dataset` | `thelook_synthetic` (default) | `thelook_star` | `thelook_inventory` |

```bash
uv run python scripts/local/run_local.py --table order_items \
    --source_dataset thelook_ecommerce --landing_dataset thelook_star \
    --relationships scripts/local/relationships/thelook_star.yaml
uv run python scripts/local/peek.py fk scripts/local/relationships/thelook_star.yaml --dataset thelook_star
```

Give the star and inventory models their own landing dataset. Otherwise they replace `thelook_synthetic.products`, which the first model reads. `open_payments.yaml`, `open_claims.yaml` and `open_accidents_es.yaml` in the same folder cover the open datasets. No public table here has a **conditional** edge (a diamond). The edge roles are in [DESIGN §4.2](DESIGN.md#42-several-parents-every-edge-gets-a-role).

### A fine-tuned row model: `b5_nemo_safe_synthesizer`

NeMo Safe Synthesizer fine-tunes the launch's model on Metal, in its own process. The local server then serves the model with the adapter ([ADR 0054](adr/0054-b5-nemo-safe-synthesizer.md)). NeMo supports neither macOS nor Metal, so the fit uses [three overrides](../packages/sdfb-nemo/README.md) and is shorter than on a GPU.

1. Install NeMo's environment, about 1.2 GB: `uv sync --project packages/sdfb-nemo`.
2. Put a small base model in `models/`. Its path must name its family (`smollm3`, `tinyllama`, `qwen`, …).
3. Stop every model server. A fit needs the memory, and the launch stops if one answers.
4. Launch:

```bash
uv run python scripts/local/run_local.py --table transactions --source_dataset payments \
    --engine b5_nemo_safe_synthesizer --model models/tinyllama-1.1b-chat/v1 \
    --config config/generator.local.nemo.example.yaml \
    --num_rows 300 --pk_cols transaction_id
```

| Log line | Meaning |
| :-- | :-- |
| `nemo_fit_planned` | per table: the adapter's key and place, and the columns the model writes |
| `nemo_fit_begin`, `nemo_fit_progress`, `nemo_fit_done` | steps, loss, memory, and what stopped the fit (`records` or `seconds`) |
| `nemo_fit_failed` | the fit was ended: silent for ten minutes, or past its time limit. It is tried once more |
| `nemo_fit_published`, `nemo_fit_cached` | the adapter is stored; a second launch with the same sample and settings trains nothing |
| `vllm_adapters` | the server starts with every adapter of the launch |
| `nemo_sampled` | per batch: records drawn, valid, refused by reason, and rows short |

- **Context.** TinyLlama has 2,048 tokens, less than the default `serving.vllm_max_model_len` of 8,192. The fit and the server use the model's own, and the log says so (`serving_adjusted`, `nemo_fit_context_capped`, `vllm_max_model_len_capped`; [ADR 0055](adr/0055-serving-compatibility-registry.md)).
- **Record guide.** The server holds each completion to one record of the table's schema (`nemo.record_guide: schema`, the default). With `'off'`, a wide table does not land here inside a fifteen-minute fit, because every record is refused. A change of this setting does not fit again.
- **A running server keeps its settings.** One that you started with `stack.sh llm` lacks the setting for compact records (`nemo_guide_server`).
- **After a new vLLM release**, run `uv run python scripts/local/guide_probe.py`. It shows which record texts the server's two grammar libraries accept, without a model or a server.

### Putting the model in the loop

With the default settings, the public tables need **no LLM call**. Each text column grows from its shape (`freetext_pool_skipped_expandable`, `llm_route_unused`), and the server never starts. Three launches do reach the model:

- the `customers` fixture, because its config sets two free-text keys for it;
- a text scenario or an open dataset with a constraint (§4);
- any table with text after `-- --freetext_expansion=off`.

**Another model.** Download a checkpoint once, then name its directory. The server starts offline on it.

```bash
uvx --from huggingface_hub hf download google/gemma-4-E4B-it --local-dir models/gemma-4-e4b-it/v1      # 15 GiB
uv run python scripts/local/loop.py run --table catalog --source_dataset thelook_text \
    --model models/gemma-4-e4b-it/v1
```

**The real embedder.** Without `--embedder_uri`, the engine uses a hashing embedder that needs no install. A deployment uses `bge-small-en-v1.5`. It chooses the eight examples of each pool prompt. On the CPU here it takes about six seconds for 1,024 rows, in each of a cold launch's two setups. A warm launch reads the vectors back (`b1_chunks_reused`).

```bash
uvx --from huggingface_hub hf download BAAI/bge-small-en-v1.5 --local-dir models/bge-small-en-v1.5/v1  # 137 MB
uv sync --all-packages --group dev --extra local --extra embedding
uv run python scripts/local/loop.py run --table catalog --source_dataset thelook_text --fresh \
    -- --embedder_uri=models/bge-small-en-v1.5/v1
uv run python scripts/local/pool_ladder.py --table catalog --seeds --group_by category   # the examples, no launch
```

The measurements are in [the design document](designs/2026-12-04-llm-requests-b1.md) §12.

## 6. Running the model server yourself

A launch starts the server and stops it. To save the load time of each run, start it in its own terminal. The next launch logs `vllm_reuse` and leaves it running.

```bash
scripts/local/stack.sh llm                                    # Ctrl-C stops it
scripts/local/stack.sh llm --model models/gemma-4-e4b-it/v1   # other weights
scripts/local/stack.sh llm --server_args ''                   # no extra server flag
curl -s http://127.0.0.1:8000/v1/models | jq -r '.data[].id'
curl -s http://127.0.0.1:8000/metrics | grep -E '^vllm:(kv_cache_usage_perc|num_requests_waiting|num_preemptions_total)'
lsof -nP -iTCP:8000 -sTCP:LISTEN                              # who holds the port
```

> A launch reuses **any** server on port 8000 that lists its model name. Stop yours before you measure another server or other weights.

`--server_args` is `serving.vllm_server_args` ([ADR 0050](adr/0050-llm-requests-sized-and-observable.md)): `flag` or `flag=value`, without dashes. The default, `language-model-only`, serves a multimodal checkpoint for text alone. If the server exits because of these flags, a launch starts it again without them (`vllm_server_args_dropped`). This foreground command does not.

## 7. Looking inside

`peek.py` only reads. It needs no `bq`, `gsutil` or Cloud SDK. Each command is `uv run python scripts/local/peek.py <command>`.

| Question | Command |
| :-- | :-- |
| Which tables, how many rows? | `tables` |
| A table's columns, or its first rows | `schema thelook_ecommerce.users`, `head thelook_synthetic.orders -n 5` |
| Any query (50 rows at most, `--max_rows`) | `sql "SELECT status, COUNT(*) AS n FROM thelook_synthetic.orders GROUP BY status"` |
| Did the run pass? | `runs` |
| What was rejected, and why? | `dlq --run_id <run id>` |
| Are the keys intact? | `fk <model.yaml> [--dataset <landing dataset>]` |
| What is in the bucket? | `gcs ls seed/`, `gcs cat seed/thelook_ecommerce/users.jsonl` |

`fk` counts repeated primary keys and orphans per enforced edge. It exits 1 if it finds any.

### A tour of a dataset

Seed the Catalonia certificates, then compare the source with what landed:

```bash
PEEK="uv run python scripts/local/peek.py"
$PEEK schema housing_es_synthetic.certificates  # the landing table, with its descriptions
$PEEK sql "SELECT qualificaci_de_consum_d AS rating, COUNT(*) AS n,
             ROUND(AVG(energia_prim_ria_no_renovable), 1) AS kwh_m2
           FROM housing_es.certificates GROUP BY rating ORDER BY rating"
```

The mean energy use rises from A to G. Run the same query on `housing_es_synthetic` after a launch. Other relations to compare:

| Relation | Query |
| :-- | :-- |
| a total and its parts, nine rows in ten | `SELECT COUNTIF(ABS(emissions_de_co2 - (emissions_calefacci + emissions_refrigeraci + emissions_acs + IFNULL(emissions_enllumenament, 0))) < 0.5) / COUNT(*) FROM housing_es.certificates` |
| two ordered dates | `SELECT COUNTIF(clm_from_dt > clm_thru_dt) AS broken, COUNT(*) AS n FROM claims.inpatient_claims` |
| the children of a parent | `SELECT card_id, COUNT(*) AS payments, SUM(amount) AS spent FROM payments.transactions GROUP BY card_id ORDER BY payments DESC LIMIT 5` |

### Other clients

- **Python:** `bigquery.Client(project="sdfb-local", credentials=AnonymousCredentials(), client_options={"api_endpoint": "http://127.0.0.1:9050"})`. Use `to_dataframe(create_bqstorage_client=False)`.
- **`curl`:** `curl -s http://127.0.0.1:9050/bigquery/v2/projects/sdfb-local/datasets | jq -r '.datasets[].datasetReference.datasetId'`.
- **`bq`:** set `CLOUDSDK_AUTH_ACCESS_TOKEN=emulator` and pass `--api=http://127.0.0.1:9050`. This is the emulator's own recipe, **not tried here**.
- **A SQL GUI:** the emulator [ships none](https://github.com/goccy/bigquery-emulator/issues/230), and no mainstream client has a verified setup. [`bq-studio-emulator`](https://github.com/esilver/bigquery-emulator/tree/b342ec909630b3adaa41d5f623b5c6d4bffb0e18/bq-studio-emulator) worked here on 2026-12-04, at that commit. It is one author's work and not part of this project.

## 8. The inner loop: generate, evaluate, compare

`loop.py` judges a change to an engine. One command launches, evaluates offline and prints one scoreboard.

![loop.py launches, reads the source and landed rows back, scores them with sdfb-eval offline, prints a scoreboard, and keeps the run in a ledger that the run history serves to the GUI](assets/diagrams/local-loop.svg)

Each command is `uv run python scripts/local/loop.py <command>`:

```bash
run --table trips --source_dataset nyc_taxi --label baseline --fresh    # reset, seed, launch, evaluate
run --table trips --source_dataset nyc_taxi --label after --engine b2_library
run --table order_items --source_dataset thelook_ecommerce --num_rows 400 \
    --relationships config/relationships/gcp_public_fk_example.yaml     # every table it lands
eval --table trips --source_dataset nyc_taxi                            # what is already landed
sweep --table trips --source_dataset nyc_taxi --seeds 5 --fresh         # one run per seed
compare <A> <B> [--moved]                                               # two runs or two sweeps
list                                                                    # the runs with a scoreboard
show [<RUN>]                                                            # one again; default: the latest
history [--table T] [--engine E] [--version V] [--last N]               # every run kept
```

`--num_rows` is 5,000 by default. Flags after `--` go to the launcher, for example `-- --client_type=fake`. Use `--fresh` for a series of runs: it resets the emulators first and costs a few seconds.

A run leaves `runs/local_loop/<RUN>/`: `launch.log`, `fixture/` (the rows), `evaluation/`, `report.json`, `digest/real/` and `digest/oss/`, and `scoreboard.json` with `scoreboard.md`.

### Reading the scoreboard

It grades nothing. Every status is the evaluator's.

| Block | Reads | A healthy run |
| :-- | :-- | :-- |
| Dependence between columns | dependent column pairs that the landed rows lost or invented | both near 0 |
| A table's readings | `table.corr_max_delta`, `table.detection_auc`, `row.null_pattern_tvd` and the copy tests, with their baselines | `pass`, close to the baseline |
| Partitions | how the rows spread over the days, on both sides | share distance near 0 |
| Rules | rules inside a row that the source obeys, and the share of landed rows that break each | 0, or the source's own rate |
| Column metrics | the `column.*` and `field.*` metrics that fail | none |

- Only the partition block is the loop's own. The rules are evaluator metrics ([ADR 0051](adr/0051-column-routes-on-record.md) D3), so a Dataflow run has them too.
- The evaluator finds rules on at most `--detection_sample_rows` source rows, 50,000 by default. `table.rule_violation_max` is the worst rule: it warns at 0.02 and fails at 0.05.
- For a column that the model writes, the scoreboard also counts distinct and repeated values on both whole tables.

**What the loop cannot say:** the cost or speed of a Dataflow job. The reference sample is 10,000 rows, here out of 24,000. So readings that depend on the sample look better than on a warehouse table.

Both report prompts have a local variant: [evaluation](../.github/prompts/end_to_end_evaluation_report_generation.prompt.md) and [validation](../.github/prompts/end_to_end_validation_report_generation.prompt.md). `on_emulators.py <script> <arguments>` runs a `scripts/e2e/` script against the emulators.

### History: every run, linked and kept

- **The ledger is the record.** `runs/local_history/<RUN>/` holds the launch's `validation_runs` rows, the evaluator's files, and `run.json` with the seconds, the peak memory and the flags. `--no_history` leaves a run out.
- **The run history is a copy that the GUI reads.** `up` fills it with the newest 100 entries, about 12 MiB of memory each. `stack.sh history rebuild --last N` serves another number.
- **An evaluation is published only with the generation it scored.** Its registry row names the launch's run ids, `generator_version`, configuration and relationship model. Any other entry stays in the ledger. `stack.sh history check <RUN>` prints the reason. `loop.py eval` needs `--run_id` to be published.

`stack.sh gui` lists the runs, shows one, and compares 2 to 12. The GUI reads the emulator through `BQ_EMULATOR_HOST`, on loopback only ([`gui/README.md`](../gui/README.md)).

### Seeds: a sweep, a baseline, and what is noise

Two seeds do not score the same. So a difference between two single runs says nothing until it is larger than that spread.

```bash
uv run python scripts/local/loop.py sweep --table trips --source_dataset nyc_taxi \
    --seeds 5 --fresh --label baseline -- --client_type=fake
uv run python scripts/local/loop.py baseline set <SWEEP>         # the reference for (trips, b1_rag)
uv run python scripts/local/loop.py sweep --table trips --source_dataset nyc_taxi \
    --seeds 5 --fresh --label change --config <FILE> --against baseline -- --client_type=fake
```

| Verdict | When |
| :-- | :-- |
| `moved` | the difference is larger than the margin: Welch's interval for two sweeps, a prediction interval for one run against a sweep |
| `within noise` | it is not |
| `spread unknown` | neither side has a spread: two single runs, or sweeps of fewer than three seeds |

The margin is 95 % **for the whole comparison**, shared over about thirty readings (Bonferroni). Unchanged code prints `0 of 30 readings moved` nineteen times in twenty. Use five seeds a side: with three, a reading must move far to count. Seeds start at `--first_seed` (1) and are independent launches. The reference scores are in [the baseline](designs/2026-12-03-local-inner-loop-baseline.md).

### Sizing a pool request

`pool_ladder.py` builds one cold pool per setting. It shows the trade between few lists a round (more rounds) and many (more load on the server) ([ADR 0050](adr/0050-llm-requests-sized-and-observable.md)).

```bash
scripts/local/stack.sh llm --model models/gemma-4-e4b-it/v1 &       # one server for every setting
uv run python scripts/local/pool_ladder.py --table catalog --lists 4,12,18,25 \
    --model models/gemma-4-e4b-it/v1 --fresh
uv run python scripts/local/pool_ladder.py --table people --lists 4 \
    --set free_text.pool_max_sequences=72 --model models/gemma-4-e4b-it/v1 --fresh
```

| Column | Meaning |
| :-- | :-- |
| `rounds`, `seconds`, `asked`, `kept`, `yield`, `topup` | round trips, time, values asked and kept, and values added by the shape fallback |
| `kv peak`, `waiting`, `preempt` | the server's peak KV-cache use, waiting requests and preemptions |
| `distinct-2`, `similarity` | distinct word pairs over all word pairs, and mean cosine between values |

`--lists` measures rounds of exactly that width, because the probe switches off `free_text.pool_max_sequences` (24 by default). `--set free_text.pool_max_sequences=N` turns it on again. A laptop tells you about rounds, yield and variety. It does not tell you seconds or KV-cache pressure on an L4. The results are in [the design document](designs/2026-12-04-llm-requests-b1.md).

### Large tables

Above `--eval_rows` (100,000 by default), a table is **evaluated on a uniform sample and counted whole** by SQL. A relational launch is evaluated whole, unless `--eval_roots N` asks for a **closed sample**: `N` rows of each root table and every row below them.

| Flag | On | Does |
| :-- | :-- | :-- |
| `--source_rows N` | with `--fresh`: `nyc_taxi`, an open dataset | seeds `N` rows of the scenario, or of the root table (0: every row) |
| `--users N` | with `--fresh`: `thelook_ecommerce` | reloads the subset at `N` users (0: every row) |
| `--keep_pools` | with `--fresh`: any table | saves the pools and puts them back, so the model is not asked again |
| `--eval_rows N` | a single table | the evaluation sample per side (0: whole) |
| `--eval_roots N` | a relational launch | the closed sample per side (0: whole) |

```bash
uv run python scripts/local/loop.py run --table trips --source_dataset nyc_taxi --fresh \
    --source_rows 1200000 --num_rows 1000000 -- --client_type=fake     # every public trip, a million rows
uv run python scripts/local/loop.py run --table transactions --source_dataset payments \
    --relationships scripts/local/relationships/open_payments.yaml --fresh --keep_pools \
    --source_rows 0 --num_rows 2300 --eval_roots 300                   # about a million payments
```

- **A closed sample has limits.** It leaves out the tests against held-out rows for child tables, and for a root with fewer rows than twice `--reference_rows`. It refuses a table with two parents in the launch.
- **Kept pools match only their own key** (reference digest, model, column, target, settings). The scoreboard says how many came back, because such a launch is not a cold one. `pools.py save | restore | list` does the same by hand.
- **One measurement at a time.** `loop.py` and `run_local.py` take a lock for the whole machine (`~/.cache/sdfb-local/run.lock`). A second run waits, also from another worktree, and names the first.

Seconds and memory per size are in [the scale write-up](designs/2026-12-03-local-loop-at-scale.md).

### `b2_library` backends

`b2_library` draws the columns of a row through a Gaussian copula by default, and computes the columns that are a function of others (`generation.b2_backend: copula`, [ADR 0049](adr/0049-b2-sdgx-joint-model.md), revised 2026-12-06). The key is a flag (`--b2_backend`) and a config file key; a file pins it, so a measured command means what it meant. `empirical` draws every column on its own, as every release before; `sdgx_ctgan` fits `sdgx`'s GAN and needs the `library` extra (`sdgx` 0.2.4 and torch, about 0.5 GB):

```bash
uv run python scripts/local/loop.py run --table trips --source_dataset nyc_taxi --engine b2_library --fresh \
    --config config/generator.local.empirical.example.yaml -- --client_type=fake    # the way back
uv sync --all-packages --group dev --extra local --extra library
uv run python scripts/local/loop.py run --table trips --source_dataset nyc_taxi --engine b2_library --fresh \
    --config config/generator.local.sdgx.example.yaml -- --client_type=fake
grep -o "name=b2_backend_[a-z]* [^\"]*" runs/local_loop/<RUN>/launch.log    # fitted, or why not
```

`b2_backend_fitted backend=copula columns=… relations=… seconds=…` says what was fitted; `b2_backend_fallback reason=nothing_to_couple` says the table had too few reference rows for a copula, `reason=sdgx_not_installed` that the extra is missing, and the run is then an `empirical` one. `uv sync --group dev` (the default environment, and what CI installs) removes the extra again. What each backend scores on the scenarios: [`docs/designs/2026-12-03-b2-sdgx-backend.md`](designs/2026-12-03-b2-sdgx-backend.md).


## 9. Tests

```bash
uv run pytest -m "not gpu and not gcp" -q          # the default suite: no stack needed
uv run pytest -m emulator -q                       # emulators, fake client
uv run pytest -m local_llm -q                      # the real server
uv run pytest -m "local_llm or emulator" -q        # everything
```

- A test with one of these markers runs only when `-m` names it. A test with both needs both.
- If a prerequisite is missing, the test fails and prints the command to run. `bootstrap_macos.sh --data` fetches the tables they need.
- The emulator tests **reset the stack first**. Rows that you landed are gone. They do not write to your run history.
- One test reads a run through the GUI's API. It is skipped until `stack.sh gui` has installed the GUI.

## 10. Colima, Docker and the emulators' limits

Everything the emulators hold is in the VM's memory, so its size is the stack's limit.

| Variable | Default | What it sizes |
| :-- | --: | :-- |
| `SDFB_LOCAL_VM_CPUS` | 4 | CPUs |
| `SDFB_LOCAL_VM_MEMORY_GB` | 8 | memory: 60 % for the BigQuery emulator's heap, 20 % for the run history's |
| `SDFB_LOCAL_VM_DISK_GB` | 60 | disk; it can grow, not shrink |

```bash
scripts/local/stack.sh vm                                   # the size now, and the size asked for
SDFB_LOCAL_VM_MEMORY_GB=12 scripts/local/stack.sh resize    # the emulators come back empty and reseeded
docker stats --no-stream                                    # memory per container
docker logs --tail 50 sdfb-local-bigquery-1                 # the last lines, also after it stopped
docker system prune                                         # free the disk that old images use
```

The default leaves room on a 32 GB Mac for the model server (about 16 GiB) and the pipeline.

**Reset the emulator often.** It keeps the result of every query until it restarts. It slows down, and then it runs out of memory (§12). `run_local.py` and `peek.py tables` print a note when results pile up. `stack.sh reset` takes seconds.

**One worker.** `run_local.py` refuses `--direct_num_workers` above 1 and other `--direct_running_mode` values. More processes would not see the emulator shims. More threads fail in Beam's in-process runner (`Invalid PaneInfoEncoding`).

**The emulator is not BigQuery.** It is SQLite behind the BigQuery API:

| Behaviour | Consequence here |
| :-- | :-- |
| most errors are HTTP 500, also where BigQuery sends 404 or 409 | the shims limit the client's retries to 5 s |
| typed query parameters are not implemented | the GUI's server writes each parameter into the SQL as a typed literal |
| a load job misreads a nested RECORD for many strings | the run history uses row inserts |
| a load job reads its whole input into memory | the shims split a Beam load job above 64 MiB into parts of about 48 MiB; the seed loads 100,000 rows at a time |
| no `INFORMATION_SCHEMA.PARTITIONS`, no `region-…` views, no `JOBS`, no time travel | one harmless `Could not get partition count` warning per table |
| no Storage Read API | `source_values_arrow_fallback` warnings; the REST path is used |
| `APPROX_QUANTILES` returns unsorted values | keep `source_stats` at `sample`; `exact` would use wrong quantiles |
| no indexes | a join of two large tables may not finish |
| `maxLength`, `precision` and `scale` are refused | the seed creates tables without them |

A green local run is strong evidence for prompts, schemas, engines, sinks and keys. It says nothing about BigQuery's SQL edge cases, quotas or performance.

## 11. Troubleshooting

| Symptom | Cause and fix |
| :-- | :-- |
| `the BigQuery emulator does not answer …` | it is down, or was killed for memory: `stack.sh status`, then `up`. For a loop run, start again with `--fresh` |
| runs get slower, or `…is holding the results of N queries` | `stack.sh reset` |
| a run passes very fast, and no request reached the server | the run needed no LLM (§5), or it used `--client_type=fake` |
| `…: a local launch is one worker in this process` | remove the flag that asks for more workers (§10) |
| `vllm_reuse` when you expected a new server, or `Address already in use` | another server holds port 8000: `lsof -nP -iTCP:8000 -sTCP:LISTEN` |
| `no weights at models/…`, `no public tables in data/…`, `no complete NYC taxi copy…` | `scripts/local/bootstrap_macos.sh --weights` or `--data` |
| `history: kept in the ledger, not published: …` | the evaluation does not name its generation: `stack.sh history check <RUN>` |
| the GUI lists no evaluation | `stack.sh history rebuild` fills the run history again |
| `…is N bytes with MD5 …; the pinned snapshot is…` | the export changed at its source. Run `check` on the new files, then update `SNAPSHOT` in `public_data.py` or `skew_scenarios.py` |
| the Mac is short of memory | `stack.sh stop-vm`, and stop the model server |

To remove everything: `scripts/local/stack.sh stop-vm`, `colima delete`, `rm -rf data/ models/`, `brew uninstall vllm-metal colima docker docker-compose`.

## 12. Measured

Wall-clock times on an Apple M6 with 32 GB, 2026-12-02 and 03, with 2,000 seeded users. They say what to expect from the loop, not what a Dataflow job costs.

| Step | Time |
| :-- | :-- |
| `public_data.py fetch` (47 MB) | 6 s |
| `stack.sh up` with images already pulled, seeding included | 5 s |
| `customers`, the launch starts its own server | 53 s |
| `customers`, server already running (`stack.sh llm`) | 33–41 s |
| Solution Guides model, 200 users, fake client | 17 s |
| star model, 200 users, fake client | 27 s |
| inventory model, fake client | 32 s |
| Solution Guides model, 200 users, real client, defaults (no LLM call needed) | 38 s |
| the same with `--freetext_expansion=off`, 40 users / 200 users | 3 min / 6 min |
| Solution Guides model, fake client, launched over and over with no reset | 13 s for the first, 39 s for the 7th, 77 s for the 13th; the emulator ran out of memory during the 14th |
| `pytest -m emulator` (reset included) | 3 min 29 s |
| `loop.py run --fresh`, a skew scenario, 5,000 rows, fake client | 55 s: reset 5, seed 3, launch 13, export 2 to 6, evaluate 28 |
| `loop.py run --fresh`, Solution Guides model, 400 users, three tables evaluated | 50 s |
| `seed_emulators.py --scenario all` (five tables, 96,014 rows) | 40 s |

The 14 launches without a reset ran on the 2 GB VM that the stack started with.

Versions: [`goccy/bigquery-emulator`](https://github.com/goccy/bigquery-emulator) 0.8.1, [`fsouza/fake-gcs-server`](https://github.com/fsouza/fake-gcs-server) 1.56.1, [`vllm-metal`](https://github.com/vllm-project/vllm-metal) 0.34.0. Why vllm-metal: [the server comparison](designs/2026-12-01-local-llm-server-bakeoff.md).
