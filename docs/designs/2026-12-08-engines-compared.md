# Four engines on five open datasets: what each keeps, what it costs, and what the judges miss

**Status:** Evidence, measured on the local stack from 2026-12-05 to 2026-12-08. **Datasets:** [open data for the loop](2026-12-04-open-data-for-the-loop.md). **Commands:** [`LOCAL_STACK.md`](../LOCAL_STACK.md) §8.

> **`b4_great` and `b2_library`'s copula are not in this tree.** They are open pull requests, and ADRs 0049 and 0053 are in them. `b3_diffusion` is here ([ADR 0052](../adr/0052-b3-tabular-diffusion-engine.md)). In this tree `b2_library` draws each column on its own. The *empirical* rows are the nearest to it, but they come from the pull request too, which samples values more finely.

## 1. What was compared

| Engine | How a row is made | Code measured |
|---|---|---|
| `b1_rag` | columns that the source ties are drawn together (ADR 0048); text from a pool the model writes once | master at `0.11.0`, 2026-12-05 |
| `b2_library`, copula | each column through its whole sorted sample, tied by a Gaussian copula; text from the same pool | [#38](https://github.com/albertols/synthetic-llm-dataflow-bigquery/pull/38) (ADR 0049), 2026-12-07 |
| `b2_library`, empirical | the same marginals, each column on its own | #38, 2026-12-07 |
| `b3_diffusion` | a small diffusion model of the whole row ([Kotelnikov et al. 2023](https://arxiv.org/abs/2209.15421)), fitted in each worker | [#43](https://github.com/albertols/synthetic-llm-dataflow-bigquery/pull/43) (ADR 0052), 2026-12-07 |
| `b4_great` | a small language model fine-tuned on rows written as sentences ([Borisov et al. 2023](https://arxiv.org/abs/2210.06280)) | [#42](https://github.com/albertols/synthetic-llm-dataflow-bigquery/pull/42) (ADR 0053), local only, 2026-12-07 |

`b1`, `b2` and `b3` share the keys, the foreign keys and the text pool. `b4` writes the columns it can parse back and leaves the rest, constants included, to `b2_library`'s samplers.

Each sweep has five seeds of 5,000 root rows: 60 cards for the payments, and 2,500 accidents. All ran on one machine, with Gemma 4 E4B for the text.

Two judges scored what landed. One is the evaluator. The other is an independent check that imports no code of the engines or the evaluator. It reads the first seed of each sweep:

- **Pairs.** A pair is *tied* when its strength in the source is at least 0.30. The strength is Spearman's rho, Cramér's V, or a rank correlation ratio for a number and a category. It is *lost* when the landed rows keep less than half of it. The check reads up to 45 columns a table, the fullest first.
- **Columns.** The distance is the total variation for a column of at most 50 values, NULL included. For others it is the Kolmogorov-Smirnov statistic plus the change in NULL share. A column is off at 0.10.
- **Utility.** A gradient-boosted model trains on 70 % of each side's rows and is scored on the other 30 % of the source ([Esteban et al. 2017](https://arxiv.org/abs/1706.02633)).
- **Rows.** Exact copies, duplicates, NULL blocks, and rules read from what the columns mean.

## 2. What a source ties together, and what each engine keeps

![Four panels, one per dataset: the share of the source's tied pairs each engine keeps; b3 keeps the most, b2 empirical keeps none](assets/engines-dependence.png)

*Over every pair, `b3_diffusion` keeps the most of what a source ties together.*

| Tied pairs lost | tied in the source | `b1_rag` | `b2`, copula | `b2`, empirical | `b3_diffusion` |
|---|---:|---:|---:|---:|---:|
| mortgage applications | 258 | 211 | 189 | 258 | 100 |
| energy certificates | 230 | 104 | 66 | 230 | 13 |
| claims, beneficiaries | 93 | 0 | 0 | 93 | 8 |

**The evaluator reads the same launches more kindly.** On the mortgages it counts `b1` losing 6.6 of 42 rank-dependent pairs and 2.6 of 25 category-dependent ones. It is right about those pairs, but it grades pairs among 20 columns only (`context/plan.py::select_pairs`, `pair_max_columns`). Its ranking favours columns with ten or more distinct values.

The mortgages tie 248 pairs of category columns, and none has both columns among those 20. For 230 of them, neither column is. Of the 40 columns in those pairs, 36 hold two to nine values. **On a wide table the evaluator's dependence figure covers a fifth of the columns, and not the fifth with the ties.**

## 3. Column by column, the engines are close

![Two panels, mortgages and housing: each engine's mean distance of a column to its source against the tied pairs it loses; the engines sit close on the first axis and far apart on the second](assets/engines-tradeoff.png)

*The pairs separate the engines, the columns do not.* On the mortgages 2 or 3 of 100 columns are off for every engine (mean distance 0.017 to 0.022). On the certificates it is 5 to 7 of 68 (`b1` 0.043, `b3` 0.058, the copula 0.064).

**Do not compare the evaluator's count of failing column metrics across engines.** On the certificates it reads 71 for `b1` and 110 for `b3`, and most of that difference is not in the data. The evaluator scores a column as text when the engine's record says that the model wrote it ([ADR 0051](../adr/0051-column-routes-on-record.md)). It planned the same table with 5 text columns for `b1`, 9 for `b2` and none for `b3`, which records no plan.

The effect also reaches the pairs. On the claims, 208 category pairs were graded for `b1` and `b3`, and 77 for `b2`.

| Comparison | Clean on |
|---|---|
| `b1` against `b3` | every table but the certificates |
| `b2` against either | the claims' beneficiaries and the mortgage applications |

So `b2`'s high `pair_trend_score` on the payments (0.970 against 0.677) does not rank it.

## 4. Telling the rows apart, and using them

![pMSE ratio per dataset and engine on a log scale; every engine sits 15 to 550 times above the value of a second source sample on the wide tables, and near 1 on the accidents' people](assets/engines-detection.png)

*Every engine is still easy to tell from its source on the wide tables.* `table.pmse_ratio` ([Snoke et al. 2018](https://doi.org/10.1111/rssa.12358)) is 15 to 32 on the claims, the mortgages and the certificates. It is 150 to 550 on the payments, and about 1 on the accidents' people, `b4` aside. `table.detection_auc` ([Lopez-Paz & Oquab 2017](https://arxiv.org/abs/1610.06545)) is 0.96 to 1.00 on the three wide tables.

A model trained on the landed rows and scored on held-out source rows:

<!-- utility:begin -->
| dataset | target | trained on the source | b1_rag | b2_library, copula | b2_library, empirical | b3_diffusion |
|---|---|---:|---:|---:|---:|---:|
| mortgages | `action_taken` | 0.968 | 0.767 | 0.659 | 0.531 | 0.905 |
| housing | `qualificaci_de_consum_d` | 0.931 | 0.561 | 0.725 | 0.491 | 0.728 |
<!-- utility:end -->

- **A lender's decision** is predicted from `b3`'s rows almost as well as from real ones.
- **A certificate's rating letter** depends on the energy figures beside it, a category tied to numbers. `b1` draws those apart. The copula and `b3` keep part of the tie.

## 5. What a launch costs

![Launch seconds per dataset and engine on a log scale: b2 is the cheapest everywhere, b1 and b3 pay for their text pool, b4 takes thousands of seconds](assets/engines-cost.png)

*`b2_library` is the cheapest launch, and `b4_great` is one to two orders of magnitude slower.* `b1` builds its text pool on the certificates and the accidents. `b4` peaked at 15 GB on the claims.

<!-- readings:begin -->
| dataset | engine | runs | launch s | peak MiB | rows landed | `detection_auc` | `pmse_ratio` | `pair_trend_score` | column metrics failing | rules broken |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| payments | b1_rag | 5 | 33 | 918 | 24,968 | 0.999 | 152.44 | 0.677 | 28.2 | 3.0 of 6 |
| payments | b2_library, copula | 5 | 20 | 761 | 25,044 | 0.908 | 552.04 | 0.970 | 22.8 | 2.0 of 4 |
| payments | b2_library, empirical | 5 | 20 | 760 | 23,808 | 0.907 | 545.16 | 0.958 | 22.8 | 2.0 of 4 |
| payments | b3_diffusion | 5 | 57 | 996 | 27,017 | 0.999 | 162.35 | 0.693 | 30.4 | 3.0 of 6 |
| claims | b1_rag | 5 | 130 | 3,594 | 2,885 | 1.000 | 18.42 | 0.921 | 168.0 | 2.0 of 5 |
| claims | b2_library, copula | 5 | 68 | 3,412 | 2,845 | 0.963 | 15.50 | 0.958 | 73.0 | 2.0 of 5 |
| claims | b2_library, empirical | 5 | 70 | 3,385 | 2,836 | 1.000 | 15.36 | 0.847 | 72.8 | 4.0 of 5 |
| claims | b3_diffusion | 5 | 141 | 3,420 | 2,935 | 1.000 | 18.43 | 0.922 | 167.0 | 4.0 of 5 |
| claims | b4_great | 2 | 9,523 | 15,180 | 49 | 0.641 | 0.55 | 0.831 | 73.0 | 2.0 of 5 |
| mortgages | b1_rag | 5 | 118 | 1,075 | 5,000 | 0.994 | 17.69 | 0.912 | 79.0 | 61.8 of 120 |
| mortgages | b2_library, copula | 5 | 30 | 1,009 | 5,000 | 0.996 | 24.79 | 0.917 | 40.8 | 38.0 of 121 |
| mortgages | b2_library, empirical | 5 | 27 | 984 | 5,000 | 0.997 | 23.66 | 0.777 | 69.8 | 68.6 of 121 |
| mortgages | b3_diffusion | 5 | 76 | 1,350 | 5,000 | 0.992 | 20.22 | 0.920 | 83.0 | 80.2 of 120 |
| accidents | b1_rag | 5 | 289 | 868 | 5,843 | 0.769 | 1.02 | 0.902 | 4.2 | 0.0 of 3 |
| accidents | b2_library, copula | 5 | 22 | 803 | 5,851 | 0.776 | 0.99 | 0.888 | 4.0 | 0.0 of 3 |
| accidents | b2_library, empirical | 5 | 22 | 810 | 5,871 | 0.950 | 0.91 | 0.699 | 4.2 | 3.0 of 3 |
| accidents | b3_diffusion | 5 | 69 | 974 | 5,888 | 0.678 | 1.69 | 0.921 | 5.0 | 2.0 of 3 |
| accidents | b4_great | 5 | 3,204 | 6,455 | 5,840 | 0.600 | 203.76 | 0.890 | 9.0 | 2.4 of 3 |
| housing | b1_rag | 5 | 381 | 902 | 5,000 | 1.000 | 23.51 | 0.886 | 71.0 | 24.8 of 63 |
| housing | b2_library, copula | 5 | 76 | 1,259 | 5,000 | 0.999 | 32.42 | 0.890 | 90.2 | 26.4 of 63 |
| housing | b2_library, empirical | 5 | 75 | 1,204 | 5,000 | 1.000 | 27.70 | 0.639 | 89.0 | 36.0 of 63 |
| housing | b3_diffusion | 5 | 96 | 1,343 | 5,000 | 0.999 | 19.43 | 0.923 | 110.4 | 31.2 of 63 |
<!-- readings:end -->

**The rules within a row rank the engines the other way round from the pairs.** On the mortgages the copula breaks 38 of 121, `b1` 61.8 and `b3` 80.2. A rule is exact ("this code determines that one"). A model that learns the joint distribution keeps the strength of the tie and still breaks the rule on a share of rows.

## 6. `b4_great` on this machine: narrow tables only

<!-- yield:begin -->
| dataset | columns the model writes | longest row, tokens | rows drawn | rows valid, per seed | outcome |
|---|---:|---:|---:|---|---|
| payments | 5 | 46 | 21,463 | 97.1% | the gate failed it: 18 of 60 cards invalid |
| claims | 29 | 291 | 55,528 | 6.5%, 0.8%, 0.1% | 95 of 5,000 beneficiaries landed; one seed timed out |
| mortgages | 64 | 616 | 12,864 | 0.0% | no valid row in 4 h; not scored |
| accidents | 8 | 100 | 56,759 | 66.0%, 84.4%, 88.5%, 85.3%, 90.2% | five seeds scored |
| housing | 55 | 665 | 1,664 | 0.0% | no valid row in 45 min; not scored |
<!-- yield:end -->

The model has 82 million parameters and 1,024 tokens of context. Its fit stops at 900 s on the CPU, because the model server holds the Apple GPU.

- **It writes valid rows up to about ten columns.** On 29 columns most sentences name a column twice (17,531 of 21,411 on the first claims seed). On 64 none parses.
- **Its launches still report success.** A table that lands 2 % of its rows logs a WARNING (`row_projection_shortfall`). Its AUC of 0.641 on the claims reads 49 rows, so it is not a result.
- **One column decides its pMSE of 204 on the accidents' people.** `positiva_droga` is NULL on 99.7 % of the source rows and `True` on the others. `b4` leaves it to `b2_library`, which calls it a constant and writes `True` in every row. The clamp is still in this tree (`b2_library/fidelity.py::enforce_value`), and #38 fixes it.

## 7. At scale

One launch of 100,000 rows of each wide table, on 2026-12-08, with the source seeded whole. The payments ran at 500 cards against the sweeps' 60. The evaluator read 30,000 rows a side (`--eval_rows 30000`), or a closed sample of 200 cards on the payments (`--eval_roots 200`). `table.pmse_ratio` grows with the rows it reads, so it is left out. `#39` is the branch of ADR 0050, merged since.

<!-- scale:begin -->
| dataset | engine | rows in the source | rows landed | launch s, sweep | launch s, large | peak MiB, sweep → large | `detection_auc` | `pair_trend_score` | rank-dependent pairs lost |
|---|---|---:|---:|---:|---:|---|---:|---:|---:|
| mortgages | b1_rag | 135,608 | 100,000 | 118 | 192 | 1,075 → 1,463 | 0.999 | 0.898 | 12 of 44 |
| housing | b1_rag | 150,950 | 100,000 | 381 | 142 | 902 → 1,053 | 1.000 | 0.893 | 0 of 70 |
| mortgages | b2_library, copula | 135,608 | 100,000 | 30 | 117 | 1,009 → 1,365 | 1.000 | 0.930 | 3 of 40 |
| housing | b2_library, copula | 150,950 | 100,000 | 76 | 242 | 1,259 → 1,148 | 1.000 | 0.870 | 0 of 70 |
| mortgages | b3_diffusion | 135,608 | 100,000 | 76 | 182 | 1,350 → 1,597 | 0.998 | 0.910 | 12 of 44 |
| housing | b3_diffusion | 150,950 | 100,000 | 96 | 290 | 1,343 → 1,306 | 1.000 | 0.929 | 1 of 70 |
| housing | b1_rag on #39 | 150,950 | 100,000 | 277 | 475 | 970 → 1,278 | 1.000 | 0.898 | 0 of 70 |
| payments | b1_rag | 250,737 | 204,903 | 33 | 58 | 918 → 1,311 | 0.999 | 0.683 | 0 of 3 |
| payments | b2_library, copula | 250,737 | 212,439 | 20 | 44 | 761 → 1,113 | 0.904 | 0.909 | 0 of 3 |
| payments | b3_diffusion | 250,737 | 226,327 | 57 | 111 | 996 → 1,344 | 0.998 | 0.716 | 0 of 3 |
<!-- scale:end -->

- **Every launch landed the 100,000 rows asked,** within eight minutes and 1.6 GB. On the mortgages, twenty times the rows cost `b1_rag` 1.6 times its launch, `b3_diffusion` 2.4 times and `b2_library` 3.9 times.
- **Do not compare the certificates' seconds,** except #39's two launches (1.7 times). The others put back the pools that their sweeps had stored (`--keep_pools`), so they were not cold.
- **The order of §2 and §4 holds.** The copula loses 3 of 40 rank-dependent pairs on the mortgages, `b1_rag` and `b3_diffusion` 12 of 44. At 5,000 rows they lost 3.0 of 38, 6.6 of 41.6 and 9.8 of 42. This is one run each, so a direction and not a result.
- **The payments** land 410 a card for `b1_rag`, 425 for the copula and 453 for `b3_diffusion`, against 439 in the source. All took under two minutes.
- **The keys hold.** `peek.py fk` finds no duplicate key and no orphan on `b3_diffusion`'s tables. One more `b1_rag` launch at 500 cards reads no orphan, and a fan-out 0.025 from the source's (total variation). Its whole tables hold 443 payments a card.

### Where size shows: the columns the model writes

![At 100,000 rows b1's street address keeps 512 values; b2 invents one a row](assets/engines-spread.png)

<!-- spread:begin -->
| column | engine | distinct in the source | distinct landed | landed rows a value | commonest value's share, source → landed |
|---|---|---:|---:|---:|---|
| `adre_a` (street address) | b1_rag | 52,861 | 512 | 195 | 0.3% → 0.2% |
| `adre_a` (street address) | b1_rag on #39 | 52,861 | 512 | 195 | 0.3% → 0.2% |
| `adre_a` (street address) | b2_library, copula | 52,861 | 100,000 | 1 | 0.3% → 0.0% |
| `numero` (house number) | b1_rag | 978 | 512 | 195 | 3.7% → 0.2% |
| `numero` (house number) | b1_rag on #39 | 978 | 408 | 245 | 3.7% → 3.9% |
| `numero` (house number) | b2_library, copula | 978 | 4,735 | 21 | 3.7% → 0.2% |
| `pis` (floor) | b1_rag | 565 | 516 | 130 | 16.2% → 16.9% |
| `pis` (floor) | b1_rag on #39 | 565 | 161 | 418 | 16.2% → 16.6% |
| `pis` (floor) | b2_library, copula | 565 | 9,814 | 7 | 16.2% → 0.3% |
| `porta` (door) | b1_rag | 510 | 514 | 125 | 24.5% → 24.6% |
| `porta` (door) | b1_rag on #39 | 510 | 120 | 537 | 24.5% → 24.6% |
| `porta` (door) | b2_library, copula | 510 | 32 | 2,015 | 24.5% → 3.3% |
| `escala` (staircase) | b1_rag | 389 | 238 | 81 | 37.5% → 37.8% |
| `escala` (staircase) | b1_rag on #39 | 389 | 51 | 381 | 37.5% → 37.6% |
| `escala` (staircase) | b2_library, copula | 389 | 107 | 183 | 37.5% → 1.7% |
| `actuacions_rehabilitacio` (renovation works) | b1_rag | 862 | 498 | 7 | 24.6% → 22.3% |
| `actuacions_rehabilitacio` (renovation works) | b1_rag on #39 | 862 | 488 | 7 | 24.6% → 22.5% |
| `actuacions_rehabilitacio` (renovation works) | b2_library, copula | 862 | 124 | 30 | 24.6% → 2.0% |
<!-- spread:end -->

- **`b1_rag` draws from a pool of at most 512 values** (`free_text.free_text_pool_max`). A street address repeats on about 195 rows, and at a million rows it would on about 1,950. A pool is uniform, so the commonest house number falls from 3.7 % to 0.2 %.
- **#39 samples short codes from the source** (`free_text.code_max_mean_len`), and the commonest share comes back. Its street address still stops at 512.
- **`b2_library` writes these columns by their shape, one value a row.** It also lands 99,164 town names against 958 in the source. Elsewhere it collapses: 32 doors against 510.
- `b3_diffusion` records no plan, so the loop cannot tell which columns its model wrote. It has no row here.

### What this machine could not do

Every failure was the emulators', after the launch had landed:

<!-- limits:begin -->
| Size | What failed |
|---|---|
| a million rows of a wide table | the GCS emulator broke the load file's resumable upload at about 1.17 GB |
| 300,000 rows | the mortgages: the same upload; the certificates: the BigQuery emulator's SQLite ran out of memory on a query over the landed table |
| 100,000 rows, evaluated whole | the export's sample query over the whole seeded source (68 to 100 columns) ran SQLite out of memory; a 30,000-row sample a side (`--eval_rows`) passes |
| 2,300 cards (1,009,974 payments landed), then 500 cards | the closed sample's join of the payments to the kept cards: the emulator ran it row by row and dropped the connection, after 18 minutes at 500 cards. Since v0.13.0 a child is read by lists of its parent's kept keys, 45 to 58 s at 500 cards |
<!-- limits:end -->

The closed sample's fix is ADR 0047 D18.

## 8. What the judges got right, and what they missed

| Finding | Evaluator | Independent check | Verdict |
|---|---|---|---|
| `b2` empirical keeps no tie | `pair_trend_score` 0.64 to 0.85 on the four tables with tied pairs; 35.8 of 42 to 73.8 of 75 rank-dependent pairs lost | every tied pair lost | **agrees** |
| `b3` keeps more pairs than `b1` on wide tables | not visible in 20 columns | 100 against 211 lost (mortgages), 13 against 104 (certificates) | **blind spot**, open |
| `b3` fails more column metrics than `b1` on the certificates | 110 against 71 | 6 against 5 columns off | **false alarm** across engines: three plans of one table |
| `b4` writes `True` over 99.7 % NULLs | `pmse_ratio` 204 fails; `detection_auc` 0.68 passes | a column off by 1.0; 4 of 9 columns off | **agrees** on pMSE; **blind spot** of the AUC, fixed in v0.13.0. scikit-learn [gives no split](https://scikit-learn.org/stable/modules/ensemble.html#categorical-features-support) to a category with one known value. The AUC reads 0.5, and 0.999 for the same column as a number |
| `b4` landed 95 of 5,000 beneficiaries | success with a warning | 1.9 % of the rows asked | **blind spot**, partly closed: a table with no row fails since v0.14.0 ([ADR 0039](../adr/0039-row-projection-before-the-graph.md)); a short one still passes |
| `b2` invents values in long code columns: one payments column lands about 88 times its source's distinct values | `column.novelty_mass` fails on 87 of 89 text-planned columns; every rule from a code to its label is broken on every row | mean distance 0.37 on the transactions (5 of 10 off), against 0.17 for `b1` and 0.19 for `b3` | **agrees**; **blind spot of the check**: its pairs leave out text columns above 50 values |
| `b3` and `b2` copy single numeric values of the reference sample (mortgages, certificates) | `field.value_memorization_lift` fails on 14 to 17 of 79 numeric columns, up to 270 for `b3` | against a fresh source sample, `b3` lands them about four times as often on the mortgages and twice on the certificates. `b2` is at that baseline. `b1` never lands one | **agrees** for `b3`; **not confirmed** for `b2`, on columns of 500 or more values |
| Orphans and fan-out of the payments at 500 cards | `not_evaluated`: it read the closed sample as a 40 % row sample | no duplicate key, no orphan (`b3`) | **blind spot**, fixed in v0.13.0. The mean fan-out ratio (0.946, a warning) is a **false alarm**: two samples of 200 cards differ by more than its 5 % band |
| No copy of a source row | `row.exact_match_rate` 0 everywhere | none on the wide tables; on the accidents' people 63 % to 69 % (`b1`, the copula, `b3`), against 85 % of held-out source rows | **agrees**: a nine-column table of codes repeats itself |

## 9. What follows

**`b1_rag`:**

1. **Ties among codes of two to nine values.** It loses 208 of 248 category pairs on the mortgages. The copula keeps 63 and `b3` keeps 148. Such codes need one draw as a group, or a copula over them.
2. **A category tied to numbers.** It loses 77 of 136 such pairs on the certificates. Numbers drawn given the category would carry the rating letter.
3. **Repeats at scale.** A pool does not grow with the rows. A pool of 1,000 in place of 512 took about twice the pool time, for the same variety per value (measured on #39).

**The evaluator, still open:**

- The loop does not forward `sdfb-eval --pair_max_columns`, and the ranking leaves codes with few values out.
- `loop.py compare` does not say when two runs were planned differently. The GUI's comparison does.
- `relationship.fanout_mean_ratio` has no noise floor for a closed sample: about 6.5 % at 200 roots a side.

**`b2_library`:** the copula wins on all five datasets, and the empirical mode wins nothing. A string column above 50 distinct values is free text by a fixed limit (`fidelity.py::_CATEGORICAL_MAX_CATEGORIES`). If it looks like an identifier, it is written by its shape (`freetext.py::_generate_fill`). `b1_rag`'s closed-vocabulary test is the cure. On #38, NULL patterns stop at 64, the likely reason for `row.null_pattern_tvd` 0.75 on the inpatient claims.

**`b3_diffusion`:** it decodes a number onto a value of the reference sample, so rare values return. A floor of ten rows, like `b1_rag`'s, would close that. It should record its plan. It breaks the order of the claims' dates on 15 % of the rows, where `b1` and `b2` derive one date from the other.

**`b4_great`:** a larger base model and a longer GPU fit. [`b5_nemo_safe_synthesizer`](2026-12-11-b5-nemo-safe-synthesizer.md) followed that path.

## 10. Provenance

```bash
uv run --no-sync python3 scripts/doc/make_engines_compared_figures.py         # the figures
uv run --no-sync python3 scripts/doc/make_engines_compared_figures.py --doc   # the tables between their markers
```

The figures and those tables come from the script's `MEASURED` block. The raw files are local (`runs/local_loop/<RUN>/scoreboard.json`, `runs/local_loop/_sweeps/`). No row of `housing_es` or `mortgages` is in this repository.

**Full text:** [this document at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-12-08-engines-compared.md).
