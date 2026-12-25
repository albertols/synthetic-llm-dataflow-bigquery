# Row-coherent sampling: the columns of a row drawn together

**Status:** Evidence for [ADR 0048](../adr/0048-row-coherent-sampling.md), measured on the local loop. `coupled` is the default since 2026-12-04. Not run on Dataflow yet.
**Compared with:** [the baseline](2026-12-03-local-inner-loop-baseline.md). **Commands:** [`LOCAL_STACK.md`](../LOCAL_STACK.md) §8.

## 1. Evidence

Each scenario is 24,000 real NYC taxi trips, with 5,000 rows generated and scored by the evaluator offline. Both sides are sweeps of `b1_rag` over the same five seeds:

| | Settings |
|---|---|
| before | [`generator.local.independent.example.yaml`](../../config/generator.local.independent.example.yaml): each column on its own |
| after | [`generator.local.coupled.example.yaml`](../../config/generator.local.coupled.example.yaml): `row_structure: coupled`, `closed_vocabulary_unseen_mass: 0.01`, `min_value_count: 10` |

```bash
uv run python scripts/local/loop.py sweep --table trips --source_dataset nyc_taxi --num_rows 5000 --seeds 5 \
    --label coupled --fresh --config config/generator.local.coupled.example.yaml --against baseline -- --client_type=fake
```

### What it restores

![Before and after on four scenarios: the share of rank-dependent pairs lost, the share of rows with a pickup after its drop-off, and the largest day partition's share next to the source's](assets/row-structure-before-after.png)

*Coupled, `b1_rag` keeps the pairs and the rules it lost, and a hot partition stays hot.* The source itself breaks the pickup order on 0.1 % of its rows.

### What each mechanism buys

![On the trips scenario, four stages from independent draws to the full row plan: pairs lost fall at the copula, the order rule is only fixed by relations, detection only moves with the code lists](assets/row-structure-ladder.png)

*No single mechanism does it: each fixes what the one before it cannot.*

1. **The copula** restores the rank-dependent pairs. The two instants stay in the wrong order on 31 % of the rows, because their gap is minutes in a range of months.
2. **The relations** compute the drop-off as pickup plus a drawn gap. That fixes the order, and the classifier sees no change.
3. **The closed code list** stops invented zone codes. Only then does `table.detection_auc` move.

### The numbers

<!-- coupled-table:begin -->
| scenario | rank-dependent pairs lost | association pairs lost | `table.detection_auc` | pickup after drop-off | NULL block broken | largest partition, landed / source |
|---|---:|---:|---:|---:|---:|---:|
| `trips` | 18 → **1** of 18 | 38 → **11** of 38 | 0.9995 → **0.9095** | 49.8% → **0.07%** | 12.9% → **0.0%** | 3.4% → **2.5%** / 2.3% |
| `trips_hot_days` | 17.8 → **1.8** of 18 | 40.2 → **14.6** of 42 | 0.9997 → **0.9664** | 49.3% → **0.01%** | 13.3% → **0.0%** | 3.3% → **42.6%** / 42.6% |
| `trips_heavy_zone` | 17 → **1** of 17 | 34.8 → **9.6** of 35 | 0.9997 → **0.9039** | 49.8% → **0.03%** | 10.1% → **0.0%** | 3.4% → **2.6%** / 2.2% |
| `trips_regime` | 37 → **5** of 37 | 57.2 → **20** of 58 | 0.9998 → **0.9177** | 49.8% → **0.00%** | n/a → **n/a** | 3.4% → **2.4%** / 2.1% |
<!-- coupled-table:end -->

Before → **after**, each the mean of five seeds.

- **Readings that moved** beyond the seed-to-seed spread, at 95 % for the whole comparison: 23 of 26 on `trips`, `trips_hot_days` and `trips_heavy_zone`, and 26 of 31 on `trips_regime`. The copying tests did not move in any scenario. The baseline against a second sweep of itself moves 0 of 26.
- **Passing in every *after* run:** `table.pmse_ratio`, `row.null_pattern_tvd` and the copying tests.
- **Rank-dependent pairs invented,** summed over the four scenarios: 1.4, the mean of the seeds.
- **The relational launch** of three `thelook_ecommerce` tables loses 0 of 12 rank-dependent pairs, where it lost 12. Its `orders` table fails `row.near_match_rate` before and after. That is chance on a narrow table: 125 landed rows are near held-out rows and 125 near reference rows, so `row.near_match_lift` passes.

At a million generated rows, with every public trip as the source and an evaluation sample of 100,000 per side:

| | Independent | Coupled |
|---|---:|---:|
| rank-dependent pairs lost | 18 of 18 | 1 of 18 |
| pickup after drop-off | 49.9% | 0.06% |
| NULL block broken | 12.2% | 0.0% |
| `table.detection_auc` | 1.0000 | 0.9685 |
| partition share distance, whole tables | 0.236 | 0.031 |
| launch | 153 s | 247 s |
| pipeline process, peak memory | 4.5 GiB | 4.9 GiB |

### What did not move, or moved the wrong way

- **`table.detection_auc` stays above the baseline of about 0.5.** A classifier still tells the sides apart, but less surely.
- **`trips_regime` loses the most pairs,** 5 of 37. All five tie the calendar to an amount. In that scenario trips change from short and cash to long and card on one day. One correlation coefficient holds such a step only in part.
- **A linear correlation appears that the source lacks** (`pair.pearson_delta`, four pairs with `trip_distance` on `trips`). The source has data errors: trips of tens of thousands of miles with an ordinary fare. They cut its Pearson correlation of distance and fare to 0.01, while the rank correlation is 0.9. The copula pairs the extremes, so the linear correlation returns.
- **The zone columns have fewer distinct codes than the source** (`column.distinct_ratio`). The value floor drops a zone that fewer than ten source trips use. Without `min_value_count` both columns pass.
- **Ranges are still the sample's** (`column.range_coverage`): the reference sample is 10,000 rows with either setting.

## 2. How it works

ADR 0048 D2 to D6 owns the mechanism and the keys. The code is `sdfb_core/engines/joint/` (`coupling.py`, `relations.py`, `propose.py`, `normal.py`) and `sdfb_core/engines/b1_rag/_coupled.py`.

- `B1RagEngine._fit_row_plan` fits the plan once, in `setup()`. A batch draws coupled uniforms, sends each through its column's inverse CDF, then computes the derived columns.
- The batch seed alone seeds the uniforms, on a stream of their own. So a column outside the plan draws what it drew without one, and a retried batch repeats its rows.

These readings made each addition to a plain Gaussian copula necessary:

| Addition | Without it |
|---|---|
| a category scores the mean of its interval, and the fit corrects the loss | a column that is a function of another agreed with it on four rows in five |
| columns NULL on the same rows share one latent | a NULL block split on some rows |
| a number's dominant value has its own latent | a tip of zero followed cash on three rows in four, not on all |
| an unordered category is ordered along the latent it explains best | an airport fee lost its link to the pickup zone, and so to distance and fare |
| columns that are a function of others are computed | the order of two instants was wrong on 31 % of the rows |

## 3. Two more measurements

- **`generation.row_structure_llm: on` changed no row.** On the taxi table the local model gave 4 answers with 2 distinct candidates: the file month from the pickup, and from the drop-off. Both were true, and the search had found both. The search found three relations there. A second table gave the same result ([the requests document](2026-12-04-llm-requests-b1.md) §8). A wide table, where a search cannot afford every combination, is not measured.
- **`free_text.closed_vocabulary_unseen_mass` separates codes from identifiers.** The [Good-Turing estimate](https://doi.org/10.1093/biomet/40.3-4.237) is below 0.01 on the two zone columns, which become categorical. An identifier scores near 1 and keeps its route.

## 4. Limits

ADR 0048 lists the limits on tails, loose orders and the sample. Three more:

- **Two unordered categories.** A category column takes one order, along the latent it explains best. Its tie to a second, unrelated column survives only as far as that order serves it. `pair.cramers_v_delta` and `pair.nmi_delta` show the loss.
- **Wide tables.** The fit is a k-by-k correlation and its factor. It was measured at 20 columns only.
- **Cost.** At a million rows the coupled launch takes about 60 % longer on the local runner. Dataflow is not measured.

`b2_library` has none of this in this tree. Its own copula is an open pull request ([#38](https://github.com/albertols/synthetic-llm-dataflow-bigquery/pull/38)).

## 5. Provenance

```bash
uv run --no-sync python3 scripts/doc/make_local_loop_figures.py                  # every figure
uv run --no-sync python3 scripts/doc/make_local_loop_figures.py --table-coupled  # the table of §1
```

Each number is typed once in that script: `MEASURED` and `COUPLED` hold the sweeps, `LADDER` four runs on `trips`. The raw files are local (`runs/local_loop/_sweeps/<SWEEP>/sweep.json`). The seeds are 1,000,003 apart, so no two shared a batch.

**The ladder is weaker evidence:** its four stages are single runs. The two in the middle ran intermediate builds, with the copula alone and with the copula plus relations.

**Full text:** [this document at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-12-03-row-coherent-sampling.md).
