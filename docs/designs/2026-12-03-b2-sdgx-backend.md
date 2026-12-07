# `b2_library` with an `sdgx` backend: what each model keeps, measured

**Status:** ACCEPTED on the local stack (Apple M6 / 32 GB, 2026-12-03). **Not run on Dataflow.** **Revised by [ADR 0049](../adr/0049-b2-sdgx-joint-model.md) on 2026-12-06:** `copula`, this repository's own Gaussian copula with the rules of a row, replaces `sdgx_copula` and is the default, and b2's marginals are no longer 11 deciles (§3's last paragraph is done). The `sdgx_copula` readings below are `sdgx`'s model as measured on 2026-12-03.
**Decision:** [ADR 0049](../adr/0049-b2-sdgx-joint-model.md) · **Before it:** [the engines' baseline on the local loop](2026-12-03-local-inner-loop-baseline.md), [the B.2 backend assessment](2026-11-16-b2-library-backend-assessment.md) · **How to run it:** [`docs/LOCAL_STACK.md`](../LOCAL_STACK.md) §8.

`b2_library` drew every column on its own. `generation.b2_backend` now lets it fit one of `sdgx`'s models on the reference rows, and use that model for one thing: how the columns of a row go together. This document shows what that buys on the local loop, what it does not, and how it works.

## 1. Evidence

Forty loop runs of `b2_library` in eight sweeps of five seeds: each `sdgx` backend on the four skew scenarios (24,000 real NYC taxi trips each, 10,000 of them the reference sample, 5,000 rows generated), each sweep judged against the baseline of its scenario when it ends. The `empirical` rows are those baselines, sweeps over the same five seeds. Three single runs complete it: each backend on one relational model, and one more with a holdout.

```bash
uv run python scripts/local/loop.py sweep --table trips --source_dataset nyc_taxi --engine b2_library --num_rows 5000 --seeds 5 \
    --label sdgx_copula --fresh --config config/generator.local.sdgx.example.yaml --against baseline -- --client_type=fake
```

![Lost pairs per scenario and backend, and the fit's cost](assets/b2-sdgx-backends.png)

*An `sdgx` model brings back most of the rank dependence `b2_library` loses on every scenario. The copula is fitted in a few seconds, the GAN in over a minute; on association between categories and bins the GAN keeps more.*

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

Each cell is the mean of five seeds. Readings that moved against the `empirical` baseline by more than the seed-to-seed spread, of the readings judged (`loop.py compare`, 95 % for the comparison as a whole), per scenario in the table's order: `sdgx_copula` 19 of 26, 18 of 26, 18 of 26, 16 of 31; `sdgx_ctgan` 16 of 26, 16 of 26, 16 of 26, 16 of 31.

Fit on `trips` (10,000 reference rows, CPU): `sdgx_copula` 5.4 s, `sdgx_ctgan` 77.1 s. Largest day of `trips_hot_days`, 42.6% of the source's rows: `empirical` 30.9%, `sdgx_copula` 30.8%, `sdgx_ctgan` 31.4%.

| relational launch (three tables, one job) | rank-dependent pairs lost | invented | `row.null_pattern_tvd` on `orders` (fails from 0.20) |
|---|---:|---:|---:|
| `empirical` | 12 of 12 | 0 | 0.263 |
| `sdgx_copula` | 0 of 12 | 0 | 0.024 |
| `sdgx_ctgan` | 12 of 12 | 1 | 0.028 |

At a million generated rows (every public trip as the source, evaluated on a uniform sample of 100,000 per side), `empirical` → **`sdgx_copula`**: rank-dependent pairs lost 18 of 18 → **7 of 18**; NULL block broken 12.2% → **0.0%**; pickup after drop-off 50.3% → **44.5%**. The launch takes 162 s → **186 s** and the pipeline's process peaks at 4.3 → **4.8 GiB**.

`orders` with a holdout, `sdgx_copula`: landed rows near a reference row 65, near a held-out row 65.
<!-- sdgx-table:end -->

![What the backend changes on trips, and what it cannot](assets/b2-sdgx-moves.png)

*Columns that are NULL together stay together under either model. An order between two columns is still broken at close to chance, and a classifier still tells landed rows from source rows: neither is a matter of how ranks are paired.*

Read together:

- **Rank dependence comes back, not all of it.** Every pair still lost under the copula is weakened, not gone, and every one has a column with few values on at least one side: a tax that is one value on almost every row, a toll that is zero on most, a month that takes two values. A randomised rank inside a run of equal values is noise the model's correlation cannot see through. The copula invented no rank pair in any run.
- **The NULL structure is exact.** The frame carries each row's NULL pattern as one category (§2), so columns NULL on the same rows are NULL on the same rows, and nested NULLs (an order not shipped has no delivery date) keep their nesting: on the relational launch `row.null_pattern_tvd` goes from failing to passing.
- **The relational launch gains the most under the copula**: all twelve pairs, timestamps that follow each other within days and are NULL on most rows (§2 says why that needed care). **The GAN recovers none of them**: 300 epochs on a few thousand rows do not find a dependence that tight.
- **Nothing about a single column moves**: the count of failing column cells is the same under every backend to within one, and the comparison does not call it moved under either. Nor does it call `table.detection_auc`, `table.pmse_ratio`, the partition readings or the copying tests moved: what an `sdgx` model changes is how the columns of a row go together, and only that. §3.
- **`sdgx_ctgan` is the costlier and the less predictable of the two.** It keeps more association on every scenario and more rank dependence on two of the four. It also takes about fifteen times as long to fit, per table and per worker process; it invented dependence the source does not have (twelve to fifteen rank pairs on `trips_hot_days` on every seed, and one to three on `trips` on most); it leaves the order of the pickup and the drop-off where `empirical` has it, at chance, where the copula at least moves it; it is not the same model twice from one seed. The copula is the one to try first.
- **`orders` fails `row.near_match_rate` under every backend**, `empirical` included: it is a narrow table of timestamps and a status. With a holdout the landed rows are as near to rows the engine never saw as to its reference rows, and `row.near_match_lift` passes (the figures' script records both counts).

## 2. How it works

```mermaid
flowchart TB
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563
  subgraph FIT["once per worker, in setup()"]
    R["⚪ reference rows"]:::data
    F["⚙️ joint frame<br/>scores, tokens,<br/>NULL pattern"]:::cpu
    M["⚙️ sdgx model<br/>copula or CTGAN"]:::cpu
    D["⚙️ its own marginals<br/>from 20,000 draws"]:::cpu
    R --> F --> M --> D
  end
  subgraph BATCH["every batch"]
    S["🎲 model sample<br/>n rows"]:::cpu
    U["⚙️ rank of each cell<br/>in the model's marginal"]:::cpu
    V["⚙️ profile inverse CDF<br/>sample_column"]:::cpu
    O["⚪ n rows"]:::data
    S --> U --> V --> O
  end
  M --> S
  D --> U
```

**The frame** (`sdgx_backend.py::joint_frame`). The model never sees a raw value:

| A column that is | enters the frame as | because |
|---|---|---|
| a number, an instant | the normal score of its mid-rank (`_normal_scores`) | only its order reaches the rows, so any increasing function will do, and this one is what both models fit best: `sdgx`'s copula fits a beta distribution per column, and on a raw amount with one extreme value the fit crowds every row into a corner |
| a category of up to 512 values | a token for its position in the profile | the model must treat it as discrete, and the way back is the profile's own order |
| NULL on some rows | no column of its own: one more column names each row's NULL pattern (`_null_patterns`) | the pattern is the thing to keep; the 64 most frequent are kept as they are |
| a key the engine overwrites, a constant, free text | nothing | the model's opinion of them would be thrown away |

A cell with no value holds the value of a row that resembles it (`_fill`): the row nearest in the complete column this one follows most closely. The first version filled it from a random row, and the relational launch showed the cost: a return date present on one row in ten kept a tenth of its tie to the order date, and the copula lost every pair the table has. The model never emits a value for those cells (the NULL pattern masks them), but it learns from all of them.

**The model.** `GaussianCopulaSynthesizerModel` or `CTGANSynthesizerModel`, fitted directly over an in-memory frame connector, on the CPU, inside a lock that seeds numpy's and torch's process-wide generators and restores them. The copula is the construction of [Patki, Wedge & Veeramachaneni, *The Synthetic Data Vault*, DSAA 2016](https://doi.org/10.1109/DSAA.2016.49); CTGAN is [Xu, Skoularidou, Cuesta-Infante & Veeramachaneni, *Modeling Tabular Data using Conditional GAN*, NeurIPS 2019](https://arxiv.org/abs/1907.00503); both as shipped in [`sdgx` 0.2.4](https://github.com/hitsz-ids/synthetic-data-generator) (Apache-2.0).

**From the model's rows to values** (`SdgxBackend._uniforms`, then `backends.py::EmpiricalBackend.sample_column`). A cell of the model's sample is replaced by its position in the model's own distribution of that column, read from 20,000 draws taken once after the fit. Inside a run of equal draws each row takes its own point, at random: the distributional transform of [Rüschendorf, *On the distributional transform, Sklar's theorem, and the empirical copula process*, J. Statist. Plann. Inference 139 (2009)](https://doi.org/10.1016/j.jspi.2009.05.030), which is what makes the result uniform for a discrete column too. The uniform then goes through the column's profile exactly as the generator's own uniform does under `empirical`. For the NULL pattern, the uniform picks a pattern at the reference rows' own shares, and each column the pattern holds NULL is NULL.

Formally, with `F̂ⱼ` the model's marginal of column `j` and `Gⱼ` the profile's: the landed value is `Gⱼ⁻¹(F̂ⱼ(xⱼ))` for the model's draw `x`. The copula of the landed rows is the model's; every marginal is `Gⱼ`, whatever `F̂ⱼ` is.

## 3. The key, value by value

`generation.b2_backend` (a file key, [ADR 0043](../adr/0043-generator-config.md); `config/generator.local.sdgx.example.yaml` turns it on locally). The first figure has one bar per value and scenario; the second, one bar per value.

| | `empirical` (default) | `sdgx_copula` | `sdgx_ctgan` |
|---|---|---|---|
| Where a row's uniforms come from | the seeded generator, one column at a time | the Gaussian copula's sample | the GAN's sample |
| Marginals, NULL rates, ranges, `similarity` | the profiles' | the profiles' | the profiles' |
| Dependence between columns | none | rank dependence; NULL patterns exact | rank dependence and some association; NULL patterns exact |
| A rule between columns (an order, a total) | broken at chance | broken at close to chance | broken at chance |
| Fit, per worker process and table | none | a few seconds | over a minute for 10,000 rows, on the CPU |
| The same rows from the same seed | yes, bit for bit | on one machine | no |
| Needs the `library` extra | no | yes | yes |
| When the fit cannot run | n/a | generated as `empirical`; `b2_backend_fallback` says why | the same |

**What does not move, and why it matters for reading a score.** `table.detection_auc` is the same under every backend, and it is close to 1. With independent columns one could not tell how much of that was the missing dependence and how much the marginals. Now one can: on these tables it is the marginals. `b2_library` interpolates a number through 11 deciles ([ADR 0022](../adr/0022-stats-driven-generation.md)), so a spike at zero, a run of round fares, and everything inside the top decile of a long-tailed amount are flattened, and a classifier needs one such column. That is the next thing to change in this engine, and it is not this change.

## 4. Limits

- **No rules.** A pickup lands after its drop-off on four rows in ten. Pairing ranks narrows that from chance only slightly: two instants minutes apart, out of two months, need more than a correlation. `b1_rag`'s row-coherent sampler ([ADR 0048](https://github.com/albertols/synthetic-llm-dataflow-bigquery/pull/37)) computes such columns instead of drawing them, and keeps more rank dependence on the same four scenarios (its design document's table); nothing of it is in `b2_library`.
- **Partition skew is the profile's.** On `trips_hot_days` the largest day gets about the share it gets under `empirical`, well short of the source's: the temporal marginal is 11 quantiles.
- **A wide table is not measured.** The frame one-hot encodes nothing itself, but CTGAN does: its network grows with the categories, and its fit with the columns. The copula's fit is one beta distribution per column and one correlation matrix.
- **Tiny sources fall back.** Under 50 reference rows nothing is fitted (`reason=nothing_to_couple`); `trips_tiny` is generated as `empirical`.
- **Free-text columns are outside it.** Their values and their NULLs come from the free-text hook, so a free-text column that is NULL with others is not kept NULL with them.
- **Sampling from the model is serialised within a process** (`sdgx` draws from process-wide generators, so each call holds the lock that seeds them). Not measured on a multi-threaded worker.
- **One fit per worker process**, each from the same seed. For the copula that is the same model on the same machine; whether two workers' BLAS agree to the last bit is not established, and for CTGAN they do not.
- **The dependency.** `sdgx` 0.2.4 is the last release (2024-12-03) and is held beside numpy 2 by an override. It emits deprecation warnings on Python 3.14 (`sre_parse`) and Pydantic 2.11 (`model_fields` on an instance). If it breaks, the engine falls back and says so.

## 5. Acceptance

Met locally on 2026-12-03:

1. With `b2_backend: empirical` the frozen golden rows and the ABC contract tests pass unchanged (`uv run python scripts/ci/run_gates.py`).
2. `test_b2_sdgx_backend.py`: both models fit and sample on Python 3.14 / numpy 2 / pandas 3, on the CPU, leave no file in the working directory, and leave the process generators where they were; on a stand-in model, a dependence in the frame reaches the rows, every marginal is the empirical backend's, and each fallback is logged.
3. On the four scenarios `sdgx_copula` loses fewer rank-dependent pairs than `empirical`, invents none, keeps the count of failing `column.*` cells within one of `empirical`'s, and passes `row.null_pattern_tvd` and the copying tests (the table above).

Open, on Dataflow ([ADR 0049](../adr/0049-b2-sdgx-joint-model.md) § Acceptance): the image built from this lock; `b2_backend_fitted` on every b2 table of a job; the fit inside a worker's start-up budget on the deployment's widest table; `pair.spearman_delta` on landed tables.

## 6. Figure and evidence provenance

Regenerate: `uv run --no-sync python3 scripts/doc/make_b2_library_figures.py` (figures; prints the palette's OKLab separation) and `… --table` (the table of §1). Palette: orange = the defect, green and purple = the two models, blue = the source or a target.

| item | file | from |
|---|---|---|
| lost pairs per scenario and backend; fit seconds | `assets/b2-sdgx-backends.png` | `SDGX`, `FIT_SECONDS` in `scripts/doc/make_b2_library_figures.py`; `empirical` from `make_local_loop_figures.MEASURED` |
| what moves on `trips` | `assets/b2-sdgx-moves.png` | the same blocks |
| the table of §1 | pasted from `--table` | `SDGX`, `MOVED`, `FAILING_CELLS`, `FIT_SECONDS`, `MILLION`, `RELATIONAL` |
| the runs | `runs/local_loop/_sweeps/<SWEEP>/` and `runs/local_loop/<RUN>/` (local, not committed) | named in the `SDGX`, `MILLION` and `RELATIONAL` blocks; `loop.py history --version feat-b2-sdgx-fit` |
| the mechanism | inline mermaid above | — |

Sources, retrieved 2026-12-03: Patki et al. 2016 (DOI above); Xu et al. 2019 (arXiv above); Rüschendorf 2009 (DOI above, metadata confirmed through Crossref); `sdgx` 0.2.4 as installed from PyPI.
