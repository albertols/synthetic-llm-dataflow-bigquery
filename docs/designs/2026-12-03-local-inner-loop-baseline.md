# The engines' baseline on the local loop

**Status:** EVIDENCE. No engine code changes with this document. It records what `b1_rag` and `b2_library` score on the local inner loop before any change, as the reference the engine work that follows is measured against.
Depends on [ADR 0047](../adr/0047-local-macos-inference-and-emulators.md) D10 to D12 (the stores, the skew scenarios and the loop) and [ADR 0041](../adr/0041-evaluation-standalone-package.md) (the evaluator whose readings these are). Commands: [`docs/LOCAL_STACK.md`](../LOCAL_STACK.md) §8. Companion: [the `b2_library` backend assessment](2026-11-16-b2-library-backend-assessment.md), which explains why `b2_library` samples with its empirical backend here.

## 1. What was run

Twelve runs of `scripts/local/loop.py` on 2026-12-03: both engines on the five skew scenarios, and one relational launch each on `thelook_ecommerce`. A scenario is 24,000 real NYC taxi trips chosen to be skewed in one named way; each run asks for 5,000 rows, with the reference sample at its default of 10,000.

```bash
uv run python scripts/local/loop.py run --table trips --source_dataset nyc_taxi \
    --num_rows 5000 --label baseline --fresh -- --client_type=fake
```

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

### Every dependent pair is lost

![For both engines and all four scenarios, every column pair that is rank-dependent in the source is lost in what landed, and none is invented](assets/local-loop-baseline-dependence.png)

*Claim: on every skew scenario both engines lose every column pair the source ties together.*
The evaluator grades each column pair by the gap between its correlation in the source and in what landed (`pair.spearman_delta`; the association metrics agree, in the table below). The digest then asks, of the pairs that are dependent in the source, how many failed. All of them did, for both engines, and no pair that is independent in the source came out dependent. That is the reading of rows whose columns were each drawn on their own: `B1RagEngine._sample_columns` (`sdfb_core/engines/b1_rag/engine.py`) and `EmpiricalBackend.sample_columns` (`sdfb_core/engines/b2_library/backends.py`) both loop over the columns and draw each from its own profile.

### The rules of a row are broken on half the rows

![Share of landed rows that break three rules the source obeys: about 50 % for the ordered pair and the month, about 12 % for the NULL block, the same for both engines](assets/local-loop-baseline-rules.png)

*Claim: about half of the landed trips end before they start, whichever engine and whichever scenario.*
A correlation is a summary; a rule is kept or broken row by row. `scripts/local/row_checks.py` reads three rules off the source and counts the landed rows that break each. Two independent draws from the same range are in the wrong order half the time, which is the 50 %. The month column agrees with the pickup's month on every source row and on about half the landed ones, the share two months would agree by chance. The four columns that are NULL on exactly the same source rows are NULL apart on about one landed row in eight.

### One engine also flattens the partitions

![In the hot-days scenario the largest day partition holds 43 % of the source rows, 3 % of what b1_rag landed and 31 % of what b2_library landed; the distance between the landed and the source spread over days is larger for b1_rag in every scenario](assets/local-loop-baseline-partitions.png)

*Claim: where one day holds four source rows in ten, `b1_rag` lands three in a hundred there; `b2_library` lands three in ten.*
This one is about a single column, the partition column, and it separates the engines. `b1_rag` draws a timestamp as a blend of an observed instant, a jitter as wide as a quarter of the range and a uniform draw over the range (`ColumnSampler._blend_floats_numpy`, `sdfb_core/engines/b1_rag/_fidelity.py`), which spreads a hot day over the calendar. `b2_library` draws through the column's quantiles (`sdfb_core/engines/b2_library/temporal.py`) and keeps most of it. The same difference shows in every scenario's spread, on the right.

### The numbers

Generated by `scripts/doc/make_local_loop_figures.py --table` from the same block the figures read:

| scenario | engine | rank-dependent pairs lost | association pairs lost | `table.corr_max_delta` | `table.detection_auc` | pickup after drop-off | NULL block broken | largest partition, landed / source |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `trips` | `b1_rag` | 18 of 18 | 38 of 38 | 0.999 | 0.9993 | 50.7% | 12.4% | 3.4% / 2.3% |
| `trips` | `b2_library` | 18 of 18 | 38 of 38 | 1.011 | 0.9991 | 49.7% | 13.9% | 2.3% / 2.3% |
| `trips_hot_days` | `b1_rag` | 18 of 18 | 41 of 42 | 0.987 | 0.9996 | 50.8% | 12.6% | 3.1% / 42.6% |
| `trips_hot_days` | `b2_library` | 18 of 18 | 41 of 42 | 0.999 | 0.9996 | 50.1% | 13.8% | 30.8% / 42.6% |
| `trips_heavy_zone` | `b1_rag` | 17 of 17 | 34 of 35 | 0.977 | 0.9998 | 49.9% | 9.7% | 3.4% / 2.2% |
| `trips_heavy_zone` | `b2_library` | 17 of 17 | 35 of 35 | 0.996 | 0.9994 | 49.3% | 10.3% | 2.3% / 2.2% |
| `trips_regime` | `b1_rag` | 37 of 37 | 57 of 58 | 1.004 | 0.9997 | 49.5% | n/a | 3.4% / 2.1% |
| `trips_regime` | `b2_library` | 37 of 37 | 57 of 58 | 0.993 | 0.9999 | 49.2% | n/a | 2.1% / 2.1% |

`trips_tiny`: 14 source rows, 5,000 rows landed by each engine.

Three more readings are the same in every one of these runs and are not charted:

- **Invented codes.** Both location columns fail `field.category_adherence` and `column.novelty_mass`: a closed list of a few hundred zone codes, held in a STRING column, lands as codes the source does not have. Above 50 distinct values a string column leaves the categorical route (`free_text.free_text_max_categories`) and is grown from its shape.
- **Detection.** A classifier tells the landed rows from the source almost perfectly (`table.detection_auc` in the table; the evaluator's own baseline for the same test on two halves of the source is near 0.5).
- **A tiny source lands the full request.** `trips_tiny` is not in the figures: a correlation over fourteen rows is noise. What it shows is a count.

## 3. What the baseline is for

Each reading has a direction, and a change to an engine is accepted on the loop when it moves the reading without moving the others the wrong way:

| Reading | Now | A fix moves it toward |
|---|---|---|
| dependent pairs lost | all of them | none; and none invented |
| `table.corr_max_delta` | about 1.0 | the evaluator's baseline for the table |
| rows breaking a source rule | 50 % (order, month), about 12 % (NULL block) | the source's own share, drawn in blue |
| largest partition's share, hot-days scenario | 3 % (`b1_rag`), 31 % (`b2_library`) | the source's 43 % |
| columns failing `field.category_adherence` | the two zone columns | none |
| the copying tests (`row.exact_match_rate`, `row.dcr_train_holdout_share`) | pass | still pass: a row put together from the source's own rows would fix every line above and fail these |

The last line is why the scoreboard prints the privacy readings next to the structure ones. The loop is one machine and 24,000 rows; what it cannot say is in `docs/LOCAL_STACK.md` §8.

## 4. Acceptance

Falsifiable on a set-up Mac, with milestones and metrics that exist today:

- `uv run python scripts/local/loop.py run --table trips --source_dataset nyc_taxi --num_rows 5000 --fresh -- --client_type=fake` ends with a scoreboard whose *Dependence* block shows every source-dependent pair lost and none invented, and whose rules block lists the ordered pair, the month and the NULL block.
- The launch log of that run holds `llm_route_unused`; with `--engine b2_library` it holds `b2_backend_fallback` instead.
- `uv run pytest -m emulator -q -k "loop or scenario or stores"` is green.

## 5. Figure and evidence provenance

| item | file | generated by |
|---|---|---|
| the loop's stages | inline mermaid above | — |
| dependent pairs lost | `docs/designs/assets/local-loop-baseline-dependence.png` | `scripts/doc/make_local_loop_figures.py` (`MEASURED`: `pair.spearman_delta` counts of eight runs) |
| rules broken | `docs/designs/assets/local-loop-baseline-rules.png` | the same script (`MEASURED`: the rule shares of eight runs) |
| partitions | `docs/designs/assets/local-loop-baseline-partitions.png` | the same script (`MEASURED`: partition shares and distances) |
| the table of §2 | pasted from `make_local_loop_figures.py --table` | the same `MEASURED` block |

Regenerate:

```bash
uv run --no-sync python3 scripts/doc/make_local_loop_figures.py           # the three figures
uv run --no-sync python3 scripts/doc/make_local_loop_figures.py --table   # the table of §2
```

Raw evidence: `runs/local_loop/<RUN>/scoreboard.json` of the runs named in the `MEASURED` block (local, gitignored). One run per cell with the launch's own seed, so a repeat moves the shares in their second decimal; the counts of pairs lost did not vary between the trial run and the run recorded here.

Palette: BLUE = the source, ORANGE = a defect, as in the rest of the asset set; the script prints their OKLab separation on every run. The data is public: NYC taxi trips from `bigquery-public-data.new_york_taxi_trips`, as published in the bucket of Google's [Analytics Lakehouse solution](https://github.com/GoogleCloudPlatform/terraform-google-analytics-lakehouse) (read 2026-12-03).
