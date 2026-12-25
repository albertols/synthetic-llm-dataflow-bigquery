# `b2_library` with an `sdgx` backend: what each model keeps, measured

**Status:** Accepted on the local stack (Apple M6, 32 GB, 2026-12-03). Not run on Dataflow. **Revised on 2026-12-06** by [ADR 0049](../adr/0049-b2-sdgx-joint-model.md#revision-2026-12-06-the-copula-is-our-own-and-the-default): this repository's own `copula` replaces `sdgx_copula` and is the default, and the marginals are no longer 11 deciles. The readings below are those of `sdgx`'s own models.
**Before it:** [the baseline of the local loop](2026-12-03-local-inner-loop-baseline.md), [the backend assessment](2026-11-16-b2-library-backend-assessment.md). **Run it:** [`LOCAL_STACK.md`](../LOCAL_STACK.md#b2_library-backends). **Full text:** [this document before it was shortened](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/e136210138927a47bbc912933ac8be9edec90c04/docs/designs/2026-12-03-b2-sdgx-backend.md).

`b2_library` drew every column on its own. A fitted `sdgx` model now decides one thing: how the columns of a row go together. This document shows what that brings, what it does not, and how it works.

## 1. Evidence

Each `sdgx` backend ran on four skew scenarios with five seeds, 40 runs in all. A scenario holds 24,000 real NYC taxi trips. 10,000 of them are the reference sample, and each run generates 5,000 rows. The `empirical` rows are the baseline, on the same seeds. Three single runs complete it: one per backend on a relational model, and one with a holdout.

```bash
uv run python scripts/local/loop.py sweep --table trips --source_dataset nyc_taxi --engine b2_library --num_rows 5000 --seeds 5 \
    --label sdgx_ctgan --fresh --config config/generator.local.sdgx.example.yaml --against baseline -- --client_type=fake
```

![Lost pairs per scenario and backend, and the fit's cost](assets/b2-sdgx-backends.png)

*An `sdgx` model brings back most of the rank dependence on every scenario. The copula fits in seconds, the GAN in over a minute. The GAN keeps more association between categories and bins.*

<!-- sdgx-table:begin -->
| scenario | `b2_backend` | rank-dependent pairs lost | invented | association pairs lost | invented | NULL block broken | pickup after drop-off | month is not the pickup's | failing column cells | `table.detection_auc` |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `trips` | `empirical` | 18 of 18 | 0 | 37.8 of 38 | 0 | 13.4% | 49.9% | 49.5% | 36.8 | 0.9995 |
| `trips` | `sdgx_copula` | 2.4 of 18 | 0 | 26.6 of 38 | 0 | 0.0% | 41.4% | 20.4% | 36.6 | 0.9992 |
| `trips` | `sdgx_ctgan` | 7.8 of 18 | 1.4 | 17 of 38 | 2.2 | 0.0% | 50.4% | 15.8% | 37.6 | 0.9993 |
| `trips_hot_days` | `empirical` | 17.8 of 18 | 0 | 39.6 of 42 | 0 | 13.8% | 49.7% | 38.0% | 42.6 | 0.9995 |
| `trips_hot_days` | `sdgx_copula` | 2.8 of 18 | 0 | 28.2 of 42 | 0 | 0.0% | 38.5% | 19.2% | 42.8 | 0.9995 |
| `trips_hot_days` | `sdgx_ctgan` | 7 of 18 | 13.8 | 17.6 of 42 | 5.8 | 0.0% | 49.3% | 13.6% | 42.2 | 0.9996 |
| `trips_heavy_zone` | `empirical` | 17 of 17 | 0 | 34.4 of 35 | 0 | 10.5% | 49.9% | 49.5% | 41.8 | 0.9996 |
| `trips_heavy_zone` | `sdgx_copula` | 7 of 17 | 0 | 24.2 of 35 | 0 | 0.0% | 43.9% | 20.5% | 42.6 | 0.9996 |
| `trips_heavy_zone` | `sdgx_ctgan` | 5 of 17 | 0 | 15.2 of 35 | 2.6 | 0.0% | 49.7% | 14.1% | 42.2 | 0.9994 |
| `trips_regime` | `empirical` | 36.8 of 37 | 0 | 56.6 of 58 | 0 | n/a | 49.9% | 49.8% | 38.2 | 0.9995 |
| `trips_regime` | `sdgx_copula` | 6.2 of 37 | 0 | 38.2 of 58 | 0 | n/a | 45.4% | 20.8% | 38.2 | 0.9993 |
| `trips_regime` | `sdgx_ctgan` | 2.8 of 37 | 0 | 16.4 of 58 | 0 | n/a | 50.3% | 9.7% | 38.2 | 0.9994 |

Each cell is the mean of five seeds.

| readings that moved against `empirical` | `trips` | `trips_hot_days` | `trips_heavy_zone` | `trips_regime` |
|---|---:|---:|---:|---:|
| `sdgx_copula` | 19 of 26 | 18 of 26 | 18 of 26 | 16 of 31 |
| `sdgx_ctgan` | 16 of 26 | 16 of 26 | 16 of 26 | 16 of 31 |

`loop.py compare` counts a reading that moved by more than the seed-to-seed spread, at 95 % for the whole comparison.

Fit on `trips` (10,000 reference rows, CPU): `sdgx_copula` 5.4 s, `sdgx_ctgan` 77.1 s. Largest day of `trips_hot_days`, 42.6% of the source's rows: `empirical` 30.9%, `sdgx_copula` 30.8%, `sdgx_ctgan` 31.4%.

| relational launch (three tables, one job) | rank-dependent pairs lost | invented | `row.null_pattern_tvd` on `orders` (fails from 0.20) |
|---|---:|---:|---:|
| `empirical` | 12 of 12 | 0 | 0.263 |
| `sdgx_copula` | 0 of 12 | 0 | 0.024 |
| `sdgx_ctgan` | 12 of 12 | 1 | 0.028 |

| a million rows (every public trip as the source, evaluated on 100,000 per side) | rank-dependent pairs lost | NULL block broken | pickup after drop-off | launch | peak memory |
|---|---:|---:|---:|---:|---:|
| `empirical` | 18 of 18 | 12.2% | 50.3% | 162 s | 4.3 GiB |
| `sdgx_copula` | 7 of 18 | 0.0% | 44.5% | 186 s | 4.8 GiB |

`orders` with a holdout, `sdgx_copula`: landed rows near a reference row 65, near a held-out row 65.
<!-- sdgx-table:end -->

![What the backend changes on trips, and what it cannot](assets/b2-sdgx-moves.png)

*Columns that are NULL together stay together under both models. The order of two instants still breaks close to chance, and a classifier still tells landed rows from source rows.*

What the readings say:

- **Rank dependence comes back, but not all of it.** Every pair that the copula still loses is weakened, not gone. Each has a column with few values on at least one side. Examples are a tax with one value on almost every row, and a month with two values. A random rank inside a run of equal values is noise that the correlation cannot see through. The copula invented no rank pair in any run.
- **The NULL structure is exact.** The frame carries each row's NULL pattern as one category (§2). Nested NULLs stay nested too: an order that has not shipped has no delivery date.
- **The relational launch gains the most under the copula**, with all twelve pairs back. **The GAN recovers none of them.** 300 epochs on a few thousand rows do not find a dependence that tight.
- **No single column moves.** The count of failing column cells stays within one of `empirical`'s. `table.detection_auc`, `table.pmse_ratio`, the partition readings and the copying tests do not move either.
- **`sdgx_ctgan` costs more and is less predictable.** It keeps more association on every scenario, and more rank dependence on two of four. But it has four costs:
  - Its fit takes about fifteen times as long, per table and per worker process.
  - It invents dependence: twelve to fifteen rank pairs on `trips_hot_days` on every seed, and one to three on `trips` on most.
  - It leaves the order of pickup and drop-off at chance.
  - One seed does not give the same model twice.
- **`orders` fails `row.near_match_rate` under every backend.** It is a narrow table of timestamps and a status. With a holdout, landed rows are as near to rows the engine never saw as to its reference rows, and `row.near_match_lift` passes.

## 2. How it works

![Once per worker the reference rows become a frame, the model is fitted, and its marginals are read; every batch turns the model's sample into ranks and the ranks into the profiles' values](../assets/diagrams/b2-model-ranks.svg)

**The frame** (`sdgx_backend.py::joint_frame`). The model never sees a raw value:

| A column that is | enters the frame as | because |
|---|---|---|
| a number or an instant | the normal score of its mid-rank | only its order reaches the rows. `sdgx`'s copula fits a beta distribution per column, and one extreme raw amount pushes every row into a corner |
| a category of up to 512 values | a token for its position in the profile | the model must treat it as discrete |
| NULL on some rows | no column of its own: one more column names each row's NULL pattern | the pattern is the thing to keep. The 64 most frequent stay as they are |
| a key that the engine overwrites, a constant, free text | nothing | the model's opinion would be thrown away |

**A missing cell takes the value of a similar row** (`_fill`). The engine takes the complete column that this one follows most closely, and picks the nearest row in it. The first version used a random row, and the relational launch showed the cost. A return date present on one row in ten kept a tenth of its tie to the order date. The copula then lost every pair of the table. The NULL pattern masks these cells in the output, but the model learns from all of them.

**The model.** `GaussianCopulaSynthesizerModel` ([Patki et al. 2016](https://doi.org/10.1109/DSAA.2016.49)) or `CTGANSynthesizerModel` ([Xu et al. 2019](https://arxiv.org/abs/1907.00503)), as shipped in [`sdgx` 0.2.4](https://github.com/hitsz-ids/synthetic-data-generator) (Apache 2.0). It is fitted in memory, on the CPU. A lock seeds the process-wide generators of numpy and torch, and restores them.

**From the model's rows to values.** A cell of the sample becomes its position in the model's own distribution of the column, read from 20,000 draws after the fit. In a run of equal draws each row takes its own random point. This is the distributional transform of [Rüschendorf 2009](https://doi.org/10.1016/j.jspi.2009.05.030), and it keeps the result uniform for a discrete column too. The uniform then goes through the column's profile. For the NULL pattern, it picks a pattern at the reference rows' own shares.

Formally, let `F̂ⱼ` be the model's marginal of column `j`, and `Gⱼ` the profile's. The landed value is `Gⱼ⁻¹(F̂ⱼ(xⱼ))` for the model's draw `x`. So the copula of the landed rows is the model's, and every marginal is `Gⱼ`, whatever `F̂ⱼ` is.

## 3. The key, value by value

The key as it was measured. For today's values see [ADR 0049](../adr/0049-b2-sdgx-joint-model.md).

| | `empirical` (then the default) | `sdgx_copula` | `sdgx_ctgan` |
|---|---|---|---|
| Source of a row's uniforms | the seeded generator, one column at a time | the copula's sample | the GAN's sample |
| Marginals, NULL rates, ranges, `similarity` | the profiles' | the profiles' | the profiles' |
| Dependence between columns | none | rank dependence, exact NULL patterns | rank dependence and some association, exact NULL patterns |
| A rule between columns | broken at chance | broken close to chance | broken at chance |
| Fit, per worker process and table | none | a few seconds | over a minute for 10,000 rows, on the CPU |
| Same rows from the same seed | yes, bit for bit | on one machine | no |
| Needs the `library` extra | no | yes | yes |
| When the fit cannot run | n/a | drawn as `empirical`, and `b2_backend_fallback` says why | the same |

**What `table.detection_auc` told us.** It is close to 1 under every backend. With independent columns, nobody could tell how much came from the missing dependence and how much from the marginals. Now it is clear: on these tables it is the marginals. A number was interpolated through 11 deciles, which flattens a spike at zero, a run of round fares and the top of a long tail. A classifier needs one such column. The revision of ADR 0049 changed that (its R3).

## 4. Limits

- **No rules.** A pickup lands after its drop-off on four rows in ten. Two instants minutes apart, in a range of two months, need more than a correlation. The `copula` of the revision computes such columns.
- **Partition skew was the profile's.** The largest day of `trips_hot_days` got about its share under `empirical`, well under the source's.
- **A wide table was not measured.** CTGAN encodes each category as an input, so its network grows with the categories and its fit with the columns.
- **Small sources fall back.** Under 50 reference rows no `sdgx` model is fitted (`reason=nothing_to_couple`). `trips_tiny` is drawn as `empirical`.
- **Free text is outside the model.** Its NULLs come from the free-text hook, so they do not follow the NULLs of other columns.
- **Draws are serialised within a process**, by the lock above. Not measured on a worker with several threads.
- **One fit per worker process**, from one seed. The copula gives the same model on the same machine. Nobody has checked that two workers' BLAS agree to the last bit. For CTGAN two fits differ.
- **The dependency.** `sdgx` 0.2.4 is the last release (2024-12-03), and an override holds it beside numpy 2. It logs deprecation warnings on Python 3.14 and Pydantic 2.11.

## 5. Acceptance

Met on the local stack on 2026-12-03:

1. Under `empirical`, the golden rows and the ABC contract tests pass unchanged.
2. `test_b2_sdgx_backend.py`: both models fit and sample on the CPU, leave no file, and leave the process generators as they were. On a stand-in model, a dependence in the frame reaches the rows, and each fallback is logged.
3. On the four scenarios, `sdgx_copula` loses fewer rank-dependent pairs than `empirical` and invents none. The failing `column.*` cells stay within one, and `row.null_pattern_tvd` and the copying tests pass.

What is open on Dataflow is in [ADR 0049](../adr/0049-b2-sdgx-joint-model.md#acceptance).

## 6. Provenance

`uv run --no-sync python3 scripts/doc/make_b2_library_figures.py` draws the figures. With `--table` it prints the table of §1.

| Item | From |
|---|---|
| `assets/b2-sdgx-backends.png`, `assets/b2-sdgx-moves.png` | `SDGX` and `FIT_SECONDS` in the script; `empirical` from `make_local_loop_figures.MEASURED` |
| the table of §1 | also `MOVED`, `FAILING_CELLS`, `MILLION` and `RELATIONAL` |
| the runs | `runs/local_loop/` (local, not committed). `loop.py history --version feat-b2-sdgx-fit` lists them |
