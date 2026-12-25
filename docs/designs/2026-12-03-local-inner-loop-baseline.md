# The engines' baseline on the local loop

**Status:** Evidence, measured on 2026-12-03 on an Apple M6 with 32 GB, generator 0.8.0. The engine changes that followed are measured against it.
**Backs:** [ADR 0047](../adr/0047-local-macos-inference-and-emulators.md) D11, D12 and D16, and [ADR 0048](../adr/0048-row-coherent-sampling.md). **Commands:** [`LOCAL_STACK.md`](../LOCAL_STACK.md) §8.

> **The `b1_rag` defaults moved on 2026-12-04** (ADR 0048). To reproduce its readings here, give the sweep [`config/generator.local.independent.example.yaml`](../../config/generator.local.independent.example.yaml).

## 1. What was run

Forty runs: eight sweeps of five seeds, both engines on four [skew scenarios](../LOCAL_STACK.md#skew-scenarios). Each scenario holds 24,000 real NYC taxi trips. Each run landed 5,000 rows from a reference sample of 10,000.

```bash
uv run python scripts/local/loop.py sweep --table trips --source_dataset nyc_taxi \
    --num_rows 5000 --seeds 5 --label baseline --fresh \
    --config config/generator.local.independent.example.yaml -- --client_type=fake
```

**The fake client changes no reading.** With these settings `b1_rag` asks the model nothing on these tables (`llm_route_unused`). `b2_library` writes its two text columns, both zone codes, from their shape. It used its empirical backend (`b2_backend_fallback`), for the reasons in [the backend assessment](2026-11-16-b2-library-backend-assessment.md).

## 2. Evidence

### Nearly every dependent pair is lost

![For both engines and all four scenarios, every column pair that is rank-dependent in the source, or all but one, is lost on every seed, and none is invented](assets/local-loop-baseline-dependence.png)

*Both engines lose all the pairs that the source ties together, or all but one, on every seed.* The reading is `pair.spearman_delta`, counted by `loop.py::_dependence`. This is what independent draws look like: both engines drew each column from its own profile.

### Half the rows break a rule of the source

![Share of landed rows that break three rules the source obeys: about 50 % for the ordered pair and the month, about 12 % for the NULL block, the same for both engines](assets/local-loop-baseline-rules.png)

*About half of the landed trips end before they start, for each engine, scenario and seed.*

- **Order.** Two independent draws from one range are in the wrong order half the time.
- **Month.** The file month differs from the pickup's month on 38 to 51 % of the landed rows, and on no source row.
- **NULL block.** Four columns are NULL on the same source rows. They split on about one landed row in eight.

The loop counted these rules itself at that time. They are evaluator metrics now ([ADR 0051](../adr/0051-column-routes-on-record.md) D3).

### `b1_rag` also flattens the partitions

![In the hot-days scenario the largest day partition holds 43 % of the source rows, 3 % of what b1_rag landed and 31 % of what b2_library landed](assets/local-loop-baseline-partitions.png)

*One day holds four source rows in ten. `b1_rag` lands three rows in a hundred there, and `b2_library` three in ten.* Uncoupled, `b1_rag` blends an observed instant with a jitter and a uniform draw over the range (`_fidelity.py::_blend_floats_numpy`). `b2_library` draws through the column's quantiles (`b2_library/temporal.py`).

### The numbers

Each cell is the mean of five seeds ± their sample standard deviation. A count of pairs is the mean count.

<!-- baseline-table:begin -->
| scenario | engine | rank-dependent pairs lost | association pairs lost | `table.corr_max_delta` | `table.detection_auc` | pickup after drop-off | NULL block broken | largest partition, landed / source |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `trips` | `b1_rag` | 18 of 18 | 38 of 38 | 1.004 ± 0.017 | 0.9995 ± 0.0004 | 49.8% ± 0.3 | 12.9% ± 0.5 | 3.4% ± 0.2 / 2.3% |
| `trips` | `b2_library` | 18 of 18 | 37.8 of 38 | 1.005 ± 0.020 | 0.9995 ± 0.0002 | 49.9% ± 0.9 | 13.4% ± 0.4 | 2.3% ± 0.1 / 2.3% |
| `trips_hot_days` | `b1_rag` | 17.8 of 18 | 40.2 of 42 | 0.992 ± 0.004 | 0.9997 ± 0.0001 | 49.3% ± 0.6 | 13.3% ± 0.4 | 3.3% ± 0.2 / 42.6% |
| `trips_hot_days` | `b2_library` | 17.8 of 18 | 39.6 of 42 | 1.006 ± 0.014 | 0.9995 ± 0.0001 | 49.7% ± 0.9 | 13.8% ± 0.5 | 30.9% ± 0.9 / 42.6% |
| `trips_heavy_zone` | `b1_rag` | 17 of 17 | 34.8 of 35 | 0.993 ± 0.002 | 0.9997 ± 0.0003 | 49.8% ± 0.7 | 10.1% ± 0.4 | 3.4% ± 0.1 / 2.2% |
| `trips_heavy_zone` | `b2_library` | 17 of 17 | 34.4 of 35 | 1.005 ± 0.020 | 0.9996 ± 0.0003 | 49.9% ± 0.9 | 10.5% ± 0.4 | 2.3% ± 0.1 / 2.2% |
| `trips_regime` | `b1_rag` | 37 of 37 | 57.2 of 58 | 0.997 ± 0.013 | 0.9998 ± 0.0002 | 49.8% ± 0.2 | n/a | 3.4% ± 0.1 / 2.1% |
| `trips_regime` | `b2_library` | 36.8 of 37 | 56.6 of 58 | 1.006 ± 0.022 | 0.9995 ± 0.0004 | 49.9% ± 0.8 | n/a | 2.2% ± 0.1 / 2.1% |

`trips_tiny`: 14 source rows, 5,000 rows landed by each engine.
<!-- baseline-table:end -->

Three more readings are the same in every run:

- **Invented codes.** Both zone columns fail `field.category_adherence` and `column.novelty_mass`. A string column above 50 distinct values left the categorical route. `free_text.closed_vocabulary_unseen_mass` now keeps such a list ([ADR 0048](../adr/0048-row-coherent-sampling.md) D6).
- **Detection.** A classifier separates landed rows from source rows almost perfectly. Two halves of the source read near 0.5.
- **Copying.** `row.exact_match_rate` and `row.dcr_train_holdout_share` pass. Rows assembled from real rows would fix every other line and fail these two.

`trips_tiny` was run once per engine, not swept. A correlation over 14 rows is noise.

## 3. How much a reading moves from seed to seed

<!-- noise-table:begin -->
| reading | widest spread of a cell (1 sd) | two sweeps of 5 must differ by | one run against the baseline by |
|---|---:|---:|---:|
| `table.corr_max_delta` | 0.022 | 0.064 | 0.178 |
| `table.detection_auc` | 0.0004 | 0.0011 | 0.0032 |
| pickup after drop-off | 0.9 points | 2.4 points | 6.7 points |
| file month is not the pickup's | 1.1 points | 3.2 points | 8.8 points |
| NULL block broken | 0.5 points | 1.4 points | 4.0 points |
| largest partition's share | 0.9 points | 2.5 points | 6.8 points |
| partition share distance | 0.008 | 0.024 | 0.067 |

The level is 95% for a comparison of 26 readings, one scoreboard of one table. Two sweeps of the same code on seeds that share no batch: 0 of 26 readings moved.
<!-- noise-table:end -->

- **The spread is small against the defects.** A rule broken on half the rows moves by about one percentage point. The fixes are tens of points wide.
- **One run needs about three times the difference that two sweeps need.** Use a sweep for a change you want to keep, and one run for a first look.
- **Counts of lost pairs hardly move,** so one pair kept is already outside their spread. Read them with the pair metrics.

### The level is for the whole comparison

![The chance that two sweeps of the same code show at least one reading as moved: about four in five at thirty readings when each is judged at 95 %, one in twenty when the comparison is](assets/local-loop-compare-level.png)

*Concept figure: at 95 % per reading, thirty readings usually accuse unchanged code; at 95 % per comparison, one time in twenty.* For `m` independent readings at level `α`, the chance of a false call is `1 − (1 − α)^m`. A test at `α / m` bounds it by `α` ([Dunn 1961](https://doi.org/10.1080/01621459.1961.10482090)). `scripts/local/sweeps.py::compare` does this, with [Welch's interval](https://doi.org/10.1093/biomet/34.1-2.28) for each reading.

### Neighbouring seeds

Until 2026-12-04 batch `b` drew from `seed + b`, so seed 2 replayed seed 1 one batch along. The first sweeps, on seeds 1 to 5, showed a tenth of the real spread. The baseline therefore uses seeds 1,000,003 apart. Now a batch's seed is a hash of the pair (`sdfb_core.seeding.derive_seeded_batch_seed`), and seeds can follow each other:

<!-- seeds-table:begin -->
| a batch's seed, in a launch with an explicit seed | rows the launches seeded 1 and 2 landed the same | pickup after drop-off, seeds 1 to 5 | readings moved against the baseline |
|---|---:|---:|---:|
| `seed + batch id` (until 2026-12-04) | 4,976 of 5,000 | not kept | not judged |
| a hash of the pair (now) | 0 of 5,000 | 49.8% ± 0.5 | 0 of 26 |

The baseline of that cell (`trips`, `b1_rag`), on seeds 1,000,003 apart: 49.8% ± 0.3.
<!-- seeds-table:end -->

The sweep made after the fix lies inside the baseline's spread, so the baseline stands. The same seed lands other rows than it did before the fix.

## 4. Limits

- One machine, 24,000 source rows and a sample of 10,000 of them. A larger source is in [the scale write-up](2026-12-03-local-loop-at-scale.md).
- The loop says nothing about the cost or speed of a Dataflow job.

## 5. Provenance

```bash
uv run --no-sync python3 scripts/doc/make_local_loop_figures.py           # the figures
uv run --no-sync python3 scripts/doc/make_local_loop_figures.py --table   # the tables
```

Each number is typed once, in the script's `MEASURED` block, which names the sweeps. The raw files are local (`runs/local_loop/_sweeps/<SWEEP>/sweep.json`). The data is `bigquery-public-data.new_york_taxi_trips`, from the public bucket of Google's [Analytics Lakehouse solution](https://github.com/GoogleCloudPlatform/terraform-google-analytics-lakehouse), read 2026-12-03.

**Full text:** [this document at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-12-03-local-inner-loop-baseline.md).
