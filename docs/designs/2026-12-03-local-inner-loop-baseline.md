# The engines' baseline on the local loop

**Status:** EVIDENCE, five seeds per cell (second pass, 2026-12-03; the first pass was one run per cell). No engine code changes with this document. It records what `b1_rag` and `b2_library` score on the local inner loop before any change, as the reference the engine work that follows is measured against. *Since 2026-12-04 three `b1_rag` defaults have moved ([ADR 0048](../adr/0048-row-coherent-sampling.md), revision): the `b1_rag` readings here are those of [`config/generator.local.independent.example.yaml`](../../config/generator.local.independent.example.yaml), which a sweep must name to reproduce them.*
Depends on [ADR 0047](../adr/0047-local-macos-inference-and-emulators.md) D10 to D12 (the stores, the skew scenarios and the loop) and D16 (how a difference is judged) and [ADR 0041](../adr/0041-evaluation-standalone-package.md) (the evaluator whose readings these are). Commands: [`docs/LOCAL_STACK.md`](../LOCAL_STACK.md) §8. Companion: [the `b2_library` backend assessment](2026-11-16-b2-library-backend-assessment.md), which explains why `b2_library` samples with its empirical backend here.

## 1. What was run

Forty runs of `scripts/local/loop.py` on 2026-12-03: eight sweeps of five seeds, both engines on four skew scenarios. A scenario is 24,000 real NYC taxi trips chosen to be skewed in one named way; each run asks for 5,000 rows, with the reference sample at its default of 10,000. Each sweep is the baseline of its table and engine (`loop.py baseline show`).

```bash
uv run python scripts/local/loop.py sweep --table trips --source_dataset nyc_taxi \
    --num_rows 5000 --seeds 5 --label baseline --fresh -- --client_type=fake
uv run python scripts/local/loop.py baseline set <SWEEP>
```

The five seeds of a sweep share no batch of draws (§3 says why that needed care). The first pass of this document was one run per cell; one fact is kept from it and not swept: the fifth scenario, `trips_tiny` (§2, the end).

The fake client stands in for the model without changing what is measured. For `b1_rag` it is exact: at the product's defaults no column of these tables needs an LLM call (`llm_route_unused` in each launch log). `b2_library` logs no such milestone; its two zone-code columns landed as codes outside the source's list, which is its shape route (a fake client's echo of reference values would have landed source values), and no other column of these tables is text.

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  S[("🗄️ scenario<br/>24,000 real trips")]:::store --> G["🔀 launch<br/>b1_rag or b2_library"]:::beam
  G --> L[("🗄️ landed<br/>5,000 rows")]:::store
  S --> E["🔀 sdfb-eval<br/>offline"]:::beam
  L --> E
  S --> R["⚙️ row checks<br/>rules, partitions"]:::cpu
  L --> R
  E --> B[("📄 scoreboard")]:::store
  R --> B
```

## 2. Evidence

### Nearly every dependent pair is lost

![For both engines and all four scenarios, every column pair that is rank-dependent in the source, or all but one, is lost in what landed on every seed, and none is invented](assets/local-loop-baseline-dependence.png)

*Claim: on every skew scenario both engines lose every column pair the source ties together, or all but one, on every seed; and invent none.*
The evaluator grades each column pair by the gap between its correlation in the source and in what landed (`pair.spearman_delta`; the association metric, in the table below, loses all but one to three of its pairs). The digest then asks, of the pairs that are dependent in the source, how many failed. All of them did on most seeds and all but one on the rest, for both engines, and no pair that is independent in the source came out dependent. That is the reading of rows whose columns were each drawn on their own: `B1RagEngine._sample_columns` (`sdfb_core/engines/b1_rag/engine.py`) and `EmpiricalBackend.sample_columns` (`sdfb_core/engines/b2_library/backends.py`) both loop over the columns and draw each from its own profile.

### The rules of a row are broken on half the rows

![Share of landed rows that break three rules the source obeys: about 50 % for the ordered pair and the month, about 12 % for the NULL block, the same for both engines](assets/local-loop-baseline-rules.png)

*Claim: about half of the landed trips end before they start, whichever engine, scenario and seed. The spread between seeds is about one percentage point at its widest: hardly wider than the dots.*
A correlation is a summary; a rule is kept or broken row by row. `scripts/local/row_checks.py` reads three rules off the source and counts the landed rows that break each. Two independent draws from the same range are in the wrong order half the time, which is the 50 %. The month column agrees with the pickup's month on every source row and on about half the landed ones, the share two months would agree by chance. The four columns that are NULL on exactly the same source rows are NULL apart on about one landed row in eight.

### One engine also flattens the partitions

![In the hot-days scenario the largest day partition holds 43 % of the source rows, 3 % of what b1_rag landed and 31 % of what b2_library landed; the distance between the landed and the source spread over days is larger for b1_rag in every scenario](assets/local-loop-baseline-partitions.png)

*Claim: where one day holds four source rows in ten, `b1_rag` lands three in a hundred there; `b2_library` lands three in ten.*
This one is about a single column, the partition column, and it separates the engines. `b1_rag` draws a timestamp as a blend of an observed instant, a jitter as wide as a quarter of the range and a uniform draw over the range (`ColumnSampler._blend_floats_numpy`, `sdfb_core/engines/b1_rag/_fidelity.py`), which spreads a hot day over the calendar. `b2_library` draws through the column's quantiles (`sdfb_core/engines/b2_library/temporal.py`) and keeps most of it. The same difference shows in every scenario's spread, on the right.

### The numbers

Generated by `scripts/doc/make_local_loop_figures.py --table` from the same block the figures read. Each cell is the mean of five seeds ± their sample standard deviation; a count of pairs is the mean count:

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

Three more readings are the same in every one of these runs and are not charted:

- **Invented codes.** Both location columns fail `field.category_adherence` and `column.novelty_mass`: a closed list of a few hundred zone codes, held in a STRING column, lands as codes the source does not have. Above 50 distinct values a string column leaves the categorical route (`free_text.free_text_max_categories`) and is grown from its shape.
- **Detection.** A classifier tells the landed rows from the source almost perfectly (`table.detection_auc` in the table; the evaluator's own baseline for the same test on two halves of the source is near 0.5).
- **A tiny source lands the full request.** `trips_tiny` is not in the figures: a correlation over fourteen rows is noise. What it shows is a count.

## 3. How much a reading moves from seed to seed

A difference between two runs is a finding only if it is larger than what a change of seed does on its own. The sweeps measure that, and `loop.py compare` uses it ([ADR 0047](../adr/0047-local-macos-inference-and-emulators.md) D16).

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

How to read it:

- **The spread is small against the defects.** A rule broken on half the rows moves by about a percentage point from seed to seed, at most. The fixes the engine work aims at are tens of points wide: they will not be mistaken for noise, and noise will not be mistaken for them.
- **One run against the baseline needs about three times the difference two sweeps do.** That is the cost of not repeating: use `sweep --against baseline` for a change you mean to keep, `run --against baseline` for a first look.
- **Counts of pairs lost are nearly constant**, so a single pair kept is already outside their spread in most cells. Read those with the pair metrics beside them, not alone.

### The level is for the whole comparison

![The chance that two sweeps of the same code show at least one reading as moved: about four in five at thirty readings when each is judged at 95 %, one in twenty when the comparison is](assets/local-loop-compare-level.png)

*Claim: asked of thirty readings at 95 % each, unchanged code is usually accused of a change; asked of the comparison as a whole, one time in twenty.*
Ask thirty questions and accept a one-in-twenty error on each, and a wrong "yes" somewhere is the likely outcome. Formally, for `m` independent readings each tested at level `α` the chance of at least one false call is `1 − (1 − α)^m`; testing each at `α / m` bounds it by `α` whatever the dependence between the readings (the Bonferroni bound; [Dunn, *JASA* 1961](https://doi.org/10.1080/01621459.1961.10482090)). `scripts/local/sweeps.py::compare` shares its 5 % over the readings it can judge, with Welch's interval for each ([Welch, *Biometrika* 1947](https://doi.org/10.1093/biomet/34.1-2.28)), which is why the margins above are wider than twice the spread.

### Neighbouring seeds were not two samples; now any two are

The first sweeps of this pass ran seeds 1 to 5 and reported a spread a tenth of the one above. They were nearly the same run five times: with an explicit seed the pipeline drew batch `b` from `seed + b`, so seed 2 was seed 1 moved along by one batch:

| batch | 0 | 1 | 2 | … | the last, `n` |
|---|---:|---:|---:|---|---:|
| the launch seeded 1 drew it from seed | 1 | 2 | 3 | … | `n + 1` |
| the launch seeded 2 drew it from seed | 2 | 3 | 4 | … | `n + 2` |

Every seed but the first of one launch and the last of the other is in both rows. The baseline above was therefore measured on seeds 1,000,003 apart, more than any launch here has batches.

The cause is fixed in the pipeline since (2026-12-04). A batch's seed is a hash of the pair (seed, batch id), the way it already was for the pair (run id, batch id) when no seed is given (`sdfb_core.seeding.derive_seeded_batch_seed`, called by `GenerateRecordsDoFn._batch_seeds` in `sdfb_beam/dofns/generate.py`). A sweep's seeds now follow one another, and one was made on seeds 1 to 5 to check it:

<!-- seeds-table:begin -->
| a batch's seed, in a launch with an explicit seed | rows the launches seeded 1 and 2 landed the same | pickup after drop-off, seeds 1 to 5 | readings moved against the baseline |
|---|---:|---:|---:|
| `seed + batch id` (until 2026-12-04) | 4,976 of 5,000 | not kept | not judged |
| a hash of the pair (now) | 0 of 5,000 | 49.8% ± 0.5 | 0 of 26 |

The baseline of that cell (`trips`, `b1_rag`), on seeds 1,000,003 apart: 49.8% ± 0.3.
<!-- seeds-table:end -->

How to read it:

- **Two neighbouring seeds share no row any more**, and neither do any two of the sweep's five launches. A batch is one stream of draws, named by its seed; hashed, the pair (1, 1) and the pair (2, 0) are two names.
- **The baseline did not need to be measured again.** Its seeds shared no batch under the sum, which is all the hash changes for them, and the sweep made after the fix sits inside its spread on every reading judged. A launch with the seeds of a baseline sweep does land other rows today than it did then: a seed names a stream, and the streams were renamed.
- **The engines are not involved.** They take a batch's seed and draw from it as before; what changed is which seed a batch is given (`_batch_seeds`), and only when the launch names one.

## 4. What the baseline is for

Each reading has a direction, and a change to an engine is accepted on the loop when it moves the reading without moving the others the wrong way:

| Reading | Now | A fix moves it toward |
|---|---|---|
| dependent pairs lost | all, or all but one | none; and none invented |
| `table.corr_max_delta` | about 1.0 | the evaluator's baseline for the table |
| rows breaking a source rule | about 50 % (order), 38 to 51 % (month), 10 to 14 % (NULL block) | the source's own share, drawn in blue |
| largest partition's share, hot-days scenario | 3 % (`b1_rag`), 31 % (`b2_library`) | the source's 43 % |
| columns failing `field.category_adherence` | the two zone columns | none |
| the copying tests (`row.exact_match_rate`, `row.dcr_train_holdout_share`) | pass | still pass: a row put together from the source's own rows would fix every line above and fail these |

The last line is why the scoreboard prints the privacy readings next to the structure ones. A change is judged with one command, against the sweep of its table and engine:

```bash
uv run python scripts/local/loop.py sweep --table trips --source_dataset nyc_taxi --num_rows 5000 \
    --seeds 5 --fresh --label change --config <FILE> --against baseline -- --client_type=fake
```

The loop here is one machine and 24,000 source rows; the same loop at a million rows is in [the scale write-up](2026-12-03-local-loop-at-scale.md), and what it cannot say is in `docs/LOCAL_STACK.md` §8.

## 5. Acceptance

Falsifiable on a set-up Mac, with milestones and metrics that exist today:

- `uv run python scripts/local/loop.py run --table trips --source_dataset nyc_taxi --num_rows 5000 --fresh -- --client_type=fake` ends with a scoreboard whose *Dependence* block shows every source-dependent pair lost and none invented, and whose rules block lists the ordered pair, the month and the NULL block.
- The launch log of that run holds `llm_route_unused`; with `--engine b2_library` it holds `b2_backend_fallback` instead.
- `uv run pytest -m emulator -q -k "loop or scenario or stores"` is green.
- `loop.py sweep --table trips --source_dataset nyc_taxi --seeds 5 --fresh -- --client_type=fake` lands five runs that share no row, and `loop.py compare` of it with the baseline of `trips/b1_rag` prints `0 of N readings moved` (nineteen times in twenty; the run recorded in §3 is one of them).

## 6. Figure and evidence provenance

| item | file | generated by |
|---|---|---|
| the loop's stages | inline mermaid above | — |
| dependent pairs lost | `docs/designs/assets/local-loop-baseline-dependence.png` | `scripts/doc/make_local_loop_figures.py` (`MEASURED`: mean `pair.spearman_delta` counts of eight sweeps) |
| rules broken | `docs/designs/assets/local-loop-baseline-rules.png` | the same script (`MEASURED`: the rule shares, mean and spread per sweep) |
| partitions | `docs/designs/assets/local-loop-baseline-partitions.png` | the same script (`MEASURED`: partition shares and distances) |
| the tables of §2 and §3 | pasted from `make_local_loop_figures.py --table` | the same `MEASURED` block; the margins of §3 are computed by `scripts/local/sweeps.py`, the code that judges a change |
| the comparison's level (concept) | `docs/designs/assets/local-loop-compare-level.png` | the same script (`CONCEPT`: exact arithmetic, no measured number) |

Regenerate:

```bash
uv run --no-sync python3 scripts/doc/make_local_loop_figures.py           # the four figures
uv run --no-sync python3 scripts/doc/make_local_loop_figures.py --table   # the tables of §2 and §3
```

Raw evidence: `runs/local_loop/_sweeps/<SWEEP>/sweep.json` of the sweeps named in the `MEASURED` block and the scoreboards of their runs (local, gitignored). Five seeds per cell, 1,000,003 apart for the baseline (made before the batch seeds were fixed, §3) and 1 to 5 for the sweep made after.

Palette: BLUE = the source, ORANGE = a defect, as in the rest of the asset set; the script prints their OKLab separation on every run. The data is public: NYC taxi trips from `bigquery-public-data.new_york_taxi_trips`, as published in the bucket of Google's [Analytics Lakehouse solution](https://github.com/GoogleCloudPlatform/terraform-google-analytics-lakehouse) (read 2026-12-03).
