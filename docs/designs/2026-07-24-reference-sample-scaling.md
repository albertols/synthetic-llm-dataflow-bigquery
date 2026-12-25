# How many reference rows a launch needs

**Status:** Evidence for [ADR 0005](../adr/0005-live-select-reference-data.md) (2026-07-24). This page has the derivations; the ADR has the rules. [§10](#10-what-was-built) says what was built.
**Question:** should `sampling.reference_rows_limit` (10,000) grow when the source has millions of rows and the output tens of millions?
**Answer:** mostly no. Statistics that need more rows should come from a query over the full table.

## 1. The sample size follows the estimate, not the output

The error of an estimated distribution depends on the sample size `n` alone. The number of generated rows `N` is not in the formula.

`N` raises the cost of an error. A wrong p99.9, or a category that the sample missed, becomes a property of all 50M rows. So raise `n` for a named weak point, never for volume.

## 2. What the sample feeds

| Consumer | Needs | Gains from a larger `n` |
| :-- | :-- | :-- |
| Column profiles ([ADR 0013](../adr/0013-distribution-estimator-spine.md)) | frequencies, quantiles, NULL rates, shapes | **High**: all of §3 |
| Checks against the sample | a low noise floor | **High**: §6.2 |
| Fit of a statistical library | a training set | Medium, then flat (§4) |
| `rag_chunks` and the vector index | examples of each mode | Low: variety counts, not mass |
| Text pools | varied examples in the prompt | Low: a pool holds at most 512 values |
| `reference_digest` | the same rows each time | None |

## 3. What 10,000 rows give

### 3.1 Distributions (DKW bound)

The Dvoretzky–Kiefer–Wolfowitz inequality with [Massart's constant](https://doi.org/10.1214/aop/1176990746) bounds the worst error ε of a CDF. At 95 % confidence, `n ≥ ln(40) / (2ε²)`.

![The error of a sampled distribution falls with the square root of the sample size](assets/sampling-error-dkw.png)

| Error ε | Rows needed |
| --: | --: |
| 2.0 % | ~4,600 |
| **1.36 %** | **10,000 (default)** |
| 1.0 % | ~18,400 |
| 0.68 % | ~40,000 |
| 0.5 % | ~74,000 |

Half the error costs four times the rows. The bound holds per column.

### 3.2 Rare categories

A category with share `p` needs `n ≈ 3/p` rows to appear at all with 95 % probability. It needs `n ≈ 100/p` for a relative error of about 10 % on its share.

![Rare categories drop out of the sample before their share can be estimated](assets/rare-category-coverage.png)

| Share | In 10,000 rows |
| --: | :-- |
| 1 % | well estimated |
| 0.1 % | about 10 rows, ±30 % error |
| 0.01 % | may be absent, and then it is absent from **all** output |

The Good–Turing estimate ([Good 1953](https://doi.org/10.1093/biomet/40.3-4.237)) shows the risk per column: the unseen mass is about the number of values seen once, divided by `n`.

### 3.3 Tails

A sample holds `n(1 − q)` rows beyond the quantile `q`.

![The number of sample rows behind each tail quantile](assets/tail-support.png)

At 10,000 rows, p99 rests on 100 rows, p99.9 on 10 and p99.99 on 1. When an extreme matters, use 50,000 to 100,000 rows, a parametric tail or a full-table profile.

### 3.4 Segments

A segment with 1 % of the rows has 100 rows in the sample, and §3.2 applies to each estimate inside it. A stratified sample with a floor per segment is the usual answer:

```sql
SELECT * FROM `src` AS ref
QUALIFY ROW_NUMBER() OVER (
  PARTITION BY stratum_col
  ORDER BY FARM_FINGERPRINT(TO_JSON_STRING(ref))
) <= n_per_stratum
```

The launcher does not do this today.

## 4. What others do

No published method gives one row count. The common practice is to raise `n` until a fidelity metric stops improving.

- **Statistical generators** ([CTGAN](https://arxiv.org/abs/1907.00503) and its family) train on tens of thousands of rows. [More rows help less each time and cost more](https://docs.synthetic.ydata.ai/latest/synthetic_data/single_table/ctgan_example/). Fit on 10,000, 25,000 and 50,000 rows, and stop when the metric is flat.
- **LLM generators** ([GReaT](https://arxiv.org/abs/2210.06280), [CLLM](https://arxiv.org/abs/2312.12112)) use tens to hundreds of examples in a prompt. Variety helps, a larger corpus does not.
- **A limit of the method:** tabular generators [lose behaviour across rows](https://arxiv.org/pdf/2604.13125), such as sequences and velocity. No `n` corrects that.

## 5. Measure the full table, sample only for rows

BigQuery measures most profiles over all rows in one scan. The results are approximate, with no sampling error:

| Profile | [Aggregate](https://cloud.google.com/bigquery/docs/reference/standard-sql/approximate_aggregate_functions) |
| :-- | :-- |
| quantiles | `APPROX_QUANTILES` |
| frequencies | `GROUP BY` or `APPROX_TOP_COUNT` |
| distinct values | `APPROX_COUNT_DISTINCT`; a sample can never show more than `n` |
| NULL rate | `COUNTIF(col IS NULL)` |
| range | `MIN`, `MAX` |

Then the sample serves only what needs real rows: examples, embeddings, prompts and the digest. For those, 10,000 is enough.

## 6. What a larger sample cannot correct

### 6.1 Identifiers

A pool of 512 values repeats each value about 100,000 times over 50M rows. A unique column needs a keyspace `K`. The expected number of duplicate pairs is about `N²/2K`.

![Expected duplicate pairs against the size of the keyspace](assets/identifier-collisions.png)

For 50M rows and less than one duplicate, `K` must be above **1.25·10¹⁵ (~2⁵⁰)**.

### 6.2 The noise floor of a check

The sample itself is `1.36 %·√(10⁴/n)` away from the source. A fidelity threshold below about **twice that floor** tests the sample, not the generator. To prove 0.5 % you need about 74,000 rows, or full-table profiles.

Do not gate on p-values. With millions of rows, every difference is significant. Gate on the size of the effect.

### 6.3 Privacy

A bounded sample with a digest can be audited: the copying probes compare the output with a known set of rows. A larger sample exposes more real rows.

### 6.4 Behaviour across rows and tables

Sequences and foreign keys are not a sampling question. The keys come from the parent's landed rows ([ADR 0036](../adr/0036-parent-driven-fanout-generation.md)).

## 7. Limits of the launcher and of BigQuery

1. **Memory and graph size.** The launcher holds the rows and puts them into the job graph. The practical ceiling is about **50,000 to 100,000 wide rows**, before launcher memory and the [job graph limit](https://cloud.google.com/dataflow/quotas). This is an estimate, not a measurement.
2. **Query cost.** `ORDER BY FARM_FINGERPRINT(…) LIMIT n` scans and sorts the whole table on each launch. A filter on a hash band would avoid the sort, not the scan.
3. **No `TABLESAMPLE SYSTEM`.** It [samples storage blocks](https://cloud.google.com/bigquery/docs/table-sampling). A plain `LIMIT` has the same defect: on 2026-07-15, 51 % of a sample came from one load batch.
4. **The vector index** holds the first 1,024 rows of the hash order (`rag.rag_row_docs_limit`). They are a uniform sample, so rare modes are thin. `free_text.pool_seed_strategy=kcenter` picks varied examples from them.
5. **Embedding time** grows with the rows embedded, not with `n` above that limit.

## 8. Choose the sample per table

`reference_rows_limit` is one value per launch. Give a table with other needs its own launch.

| Table | Sample |
| :-- | :-- |
| Fewer than 10,000 rows | the whole table. Copying is the risk here, so read the memorization metrics |
| Most tables | 10,000 |
| Tails or rare categories that must survive | 50,000 |
| Declared segments | at least 500 rows per segment (not built) |
| More than 100,000 rows wanted | does not fit the launcher |

## 9. Rules of thumb

- Rows for a category with share `p`: `3/p` to see it, `100/p` to estimate it.
- Rows behind a quantile you care about: at least about 20.
- Thresholds: at least twice the noise floor.
- Unique values: `K > N²/2`. A pool never gives identifiers.

## 10. What was built

| Proposal | Today |
| :-- | :-- |
| Full-table profiles | `--source_stats=exact` ([ADR 0022](../adr/0022-stats-driven-generation.md)). Generation uses only its distinct counts; the profiles still come from the sample |
| Stored sample with a digest | not built |
| Sample size and segments per table | not built |
| Threshold of twice the noise floor | a rule for the operator; no code enforces it |

## Sources

Dvoretzky, Kiefer and Wolfowitz, [*Asymptotic minimax character of the sample distribution function*](https://doi.org/10.1214/aoms/1177728174) (1956). The others are linked where they are used. The figures were drawn on 2026-07-24 from the formulas above, and no script regenerates them.

Code: [`io/bq_sources.py::load_reference_rows`](../../packages/sdfb-beam/src/sdfb_beam/io/bq_sources.py).
**Full text:** [this page at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-07-24-reference-sample-scaling.md).
