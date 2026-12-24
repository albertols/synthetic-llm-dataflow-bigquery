# The local loop at a million rows: what the BigQuery emulator carries

**Status:** Evidence, measured on 2026-12-03 on an Apple M6 with 32 GB and a Colima VM of 8 GiB.
**Backs:** [ADR 0047](../adr/0047-local-macos-inference-and-emulators.md) D14 and D15. **Commands:** [`LOCAL_STACK.md`](../LOCAL_STACK.md) §8 and §10.

## 1. The answer

**The BigQuery emulator carries a million rows, as source and as sink, at less than half of the VM's memory.** So the local loop runs the production path unchanged: the reference `SELECT`, the live DDL, load jobs and `validation_runs`. The two fallbacks, files for landed rows and PostgreSQL as a second store, were not built. ADR 0047 D15 says what would reopen the question.

Rows per second here are one process on a laptop. They compare one local run with another, and say nothing about Dataflow.

## 2. Evidence: the ladder

Each rung is one `loop.py run --fresh`: reset, seed, launch, read back, evaluate, score.

```bash
uv run python scripts/local/loop.py run --table trips --source_dataset nyc_taxi \
    --fresh --source_rows 1200000 --num_rows 1000000 --label ladder -- --client_type=fake --seed=7
```

The single-table source is the `trips` scenario. Its two public files hold 1,114,244 trips, which is the top rung. The relational source is `thelook_ecommerce` (§5). The fake client changes no row here, because no column of these tables needs the model. One rung runs the real model with free-text expansion off, so that the launch does ask it.

![Seconds per stage, by rung](assets/local-scale-ladder-seconds.png)

*A million generated rows take about seven minutes, and nine with the real model. The launch is the longest stage of a single-table rung, the evaluator of a relational one.*

![Peak memory, by rung](assets/local-scale-ladder-memory.png)

*From 100,000 rows to a million, the emulator's peak does not grow and stays under a quarter of the VM. The largest holder is the pipeline's process, or the evaluator on a relational launch. Both run on the Mac, not in the VM.*

<!-- ladder-table:begin -->
| rung | engine | source rows in the emulator | generated | evaluated per side | seed | launch | export | evaluate | end to end |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 24k → 5k | `b1_rag` | 24,000 | 5,000 | whole | 8 s | 12 s | 2 s | 28 s | 51 s |
| 100k → 100k | `b1_rag` | 100,000 | 100,000 | whole | 12 s | 24 s | 15 s | 94 s | 2 min 25 s |
| 250k → 250k | `b1_rag` | 250,000 | 250,000 | 100,000 / 100,000 | 21 s | 43 s | 32 s | 96 s | 3 min 11 s |
| 1.1M → 1M | `b1_rag` | 1,114,244 | 1,000,000 | 100,000 / 100,000 | 72 s | 153 s | 89 s | 97 s | 6 min 50 s |
| 1.1M → 1M · b2_library | `b2_library` | 1,114,244 | 1,000,000 | 100,000 / 100,000 | 72 s | 162 s | 90 s | 98 s | 7 min 02 s |
| 1.1M → 1M · real model | `b1_rag` | 1,114,244 | 1,000,000 | 100,000 / 100,000 | 71 s | 296 s | 90 s | 94 s | 9 min 11 s |
| relational · 20k users | `b1_rag` | 138,874 | 81,676 | whole | 16 s | 45 s | 12 s | 87 s | 2 min 40 s |
| relational · every user | `b1_rag` | 926,398 | 406,406 | whole | 43 s | 93 s | 42 s | 229 s | 6 min 47 s |

| rung | BigQuery emulator | share of the VM | pipeline process | evaluator process | rows generated per second |
|---|---:|---:|---:|---:|---:|
| 24k → 5k | 0.9 GiB | 12% | 0.6 GiB | 1.2 GiB | 407 |
| 100k → 100k | 1.8 GiB | 24% | 1.0 GiB | 3.1 GiB | 4,202 |
| 250k → 250k | 1.8 GiB | 24% | 1.7 GiB | 3.2 GiB | 5,869 |
| 1.1M → 1M | 1.7 GiB | 23% | 4.5 GiB | 3.2 GiB | 6,536 |
| 1.1M → 1M · b2_library | 1.6 GiB | 20% | 4.3 GiB | 2.9 GiB | 6,161 |
| 1.1M → 1M · real model | 1.7 GiB | 22% | 4.1 GiB | 3.2 GiB | 3,384 |
| relational · 20k users | 2.0 GiB | 26% | 1.7 GiB | 2.7 GiB | 1,815 |
| relational · every user | 3.3 GiB | 43% | 2.3 GiB | 5.4 GiB | 4,365 |

With the real model: the server answered after 16 s and the two pools took 94 s (246 values) and 130 s (260 values). While the launch ran, the Mac's free memory fell to 17% and its swap in use rose from 3.8 to 10.2 GiB.
<!-- ladder-table:end -->

- **Seeding, landing and export grow with the rows. Evaluation does not:** above `--eval_rows` it reads 100,000 rows per side (§4).
- **Export is two sorts** of a whole table by row hash, on an engine with no index. The source side is read once and kept (`runs/local_loop/_sources/`). The first export of the million-row source took about 45 s more than the table shows.
- **The largest single input sets the emulator's memory,** a load part or a sample read back, not the size of the table.
- **`FnApiRunner` holds a bundle's rows in one process.** That is the local runner's cost, not the engine's.
- **The two engines cost the same.** Their million-row rungs differ by seconds.
- **With the real model the Mac runs short of memory.** The model server adds about 16 GiB. Close other applications for such a run. This is why the VM's default is 8 GiB and not more.

## 3. Where it broke

The first attempt at the top rung ended with the emulator killed for memory, while the rows were landing. The emulator reads the whole input of a load job into memory. A million landed rows are one object of half a gigabyte, and decoding it took more heap than the VM had.

| Change, all outside `packages/` | Where |
|---|---|
| a load job above 64 MiB runs as parts of about 48 MiB, one after another | `emulator_shims.py::_split_large_beam_loads` |
| the seed loads 100,000 rows at a time | `seed_emulators.py::load_table` |
| the VM starts with 8 GiB, not Colima's 2, and the emulator's heap limit follows the VM | `stack.sh` |

The first part keeps the caller's write disposition and the others append. The last part carries the caller's job id, which is the job Beam waits for. Smaller jobs and other formats pass unchanged.

**A limit to watch:** while Beam uploads that object, the GCS emulator holds several copies of it in memory. At these sizes they fit in the VM. Look there first if a staged object grows past a gigabyte.

## 4. Evaluate a sample, count the whole

The flags are in [`LOCAL_STACK.md`](../LOCAL_STACK.md#large-tables). What matters for a reading:

- **The sample is uniform and in the launch's own order.** A launch ranks the source by a row hash and takes the first rows as its reference sample. The evaluation takes the first `--eval_rows` rows of the same order. So the copying tests still compare with the rows the generator saw.
- **The evaluation says that it was sampled.** It carries the true row counts and the rate, and its noise floor follows the rows it read.
- **What 100,000 rows can say.** The error of an empirical CDF is at most `sqrt(ln(2/α) / 2n)` with probability `1 − α` ([Massart 1990](https://doi.org/10.1214/aop/1176990746)). That is under half a percentage point per side at 95 % ([curve](assets/sampling-error-dkw.png)).
- **What a sample cannot say** is anything about a rare row: a day with a handful of rows, or a duplicate key. The loop counts rows and days on the whole tables.

A VM of 12 GiB suits a large relational source evaluated whole with the fake client. It leaves no room for the model server at the top rungs.

## 5. A relational launch at volume

Both relational rungs launch `order_items` with `config/relationships/gcp_public_fk_example.yaml`. One job generates `users`, `orders` and `order_items`, and reads the keys of the landed `products`.

- **The keys hold.** `table.pk_duplicate_rate` and `relationship.orphan_rate` are zero on both rungs, in three tables and on three edges. The evaluator read every row.
- **The Mac's memory for the evaluator is the bound,** not the emulator. The evaluator reads three tables per side into one process. `--eval_roots` was built later for larger launches: a sample that keeps keys together (ADR 0047 D18).

## 6. Throughput on the local runner

Launch time only: 250,000 rows from a source of 250,000, one launch after another on one emulator. The repeated default measures how much the emulator slows down by itself.

<!-- options-table:begin -->
| launch option | engine | launch | pipeline process | ended |
|---|---|---:|---:|---|
| default | `b1_rag` | 43 s | 1.7 GiB | landed |
| `--direct_num_workers=4 --direct_running_mode=multi_threading` | `b1_rag` | 98 s | 10.8 GiB | **failed** |
| `--uniqueness_mode=streaming` | `b1_rag` | 50 s | 0.8 GiB | landed |
| default, again | `b1_rag` | 54 s | 1.7 GiB | landed |
| default | `b2_library` | 56 s | 1.6 GiB | landed |
| `--direct_num_workers=4 --direct_running_mode=multi_threading` | `b2_library` | 77 s | 10.2 GiB | **failed** |
| `--uniqueness_mode=streaming` | `b2_library` | 55 s | 0.8 GiB | landed |
| default, again | `b2_library` | 61 s | 1.6 GiB | landed |
<!-- options-table:end -->

- **More threads fail** with `Invalid PaneInfoEncoding`, on both engines, after more than ten gigabytes. More processes cannot work, because the emulator shims patch one process. `run_local.py` refuses both.
- **`--uniqueness_mode=streaming` halves the pipeline's memory.** The time stays within the drift between two default launches. It lands duplicates that the default removes ([ADR 0034](../adr/0034-generation-throughput-single-barrier-shared-engines.md)), so it is not the local default.

## 7. Provenance

```bash
uv run --no-sync python3 scripts/doc/make_local_scale_figures.py           # the two figures
uv run --no-sync python3 scripts/doc/make_local_scale_figures.py --table   # the tables of §2 and §6
```

Each number is typed once, in the script's `MEASURED` block, from the scoreboards of the runs it names (`runs/local_loop/<RUN>/scoreboard.json`, local). The emulators were [`goccy/bigquery-emulator`](https://github.com/goccy/bigquery-emulator) 0.8.1 and [`fsouza/fake-gcs-server`](https://github.com/fsouza/fake-gcs-server) 1.56.1.

**Full text:** [this document at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-12-03-local-loop-at-scale.md).
