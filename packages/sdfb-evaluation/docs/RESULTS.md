# Reading an evaluation

[README](../README.md) · [CLI](CLI.md) · [Dataflow](DATAFLOW.md) ·
[Composer](COMPOSER.md) · **Results** · [GUI](../GUI.md)

**Read each `value` against its `baseline_value` and its noise, never against zero.** An evaluation writes four tables and two views, in `synthetic_data_quality` unless `--output_dataset` names another dataset.

## Tables and views

`sdfb-eval schemas --project P` prints how to create them, and `--apply` creates them. The definitions are `src/sdfb_evaluation/schemas/*.schema.json` and `views.sql`.

| Table or view | One row per | Partition, cluster |
| :-- | :-- | :-- |
| `evaluation_data_history` | event of an evaluation (`RUNNING`, `FINAL`): status, versions, generation context, family scores, counts, bytes, warnings | day on `recorded_at`; `relationship_model, engine, evaluation_id` |
| `evaluation_metrics` | metric × table × column, pair or edge | month on `evaluated_at`; `table_name, metric_id, evaluation_id` |
| `evaluation_profiles` | profile × table × column or edge × side: histograms, quantiles, top-k, shape and temporal mixes, NULL patterns, correlation and contingency tables, ROC curves | month on `evaluated_at`; `table_name, profile_kind, evaluation_id` |
| `evaluation_row_flags` | flagged row, at most `--row_flags_top_k` per check and table (`exact_copy`, `near_copy`, `nearest_record`, `detectable`) | month on `evaluated_at`, kept 180 days; `table_name, check, evaluation_id` |
| view `evaluation_latest` | evaluation: its last event, `RUNNING` or `FINAL` | |
| view `evaluation_latest_per_job` | generation job: the latest `FINAL` row that names one | |

## The registry

`evaluation_data_history` is append-only. An evaluation leaves one `RUNNING` row and one terminal row (`event = FINAL`). **A `RUNNING` row is the last recorded event, not proof that a job runs.**

| What happened | Who writes the terminal row |
| :-- | :-- |
| The run completed | the pipeline, after its metric loads |
| The command raised, or saw its job fail | the command: `FAILED` |
| A submitted job died and a Composer task was waiting for it | the task's failure callback: `FAILED` |
| Nobody saw the end | nobody: the row stays `RUNNING` until someone [closes it by hand](../../../docs/RUN_PLAYBOOK.md#a-running-row-that-never-closes) |

Two contradicting terminal rows are worse than an open one. So the command never cancels a submitted job (R93), and it reads the registry back before it appends `FAILED` (R113).

| Terminal status | When |
| :-- | :-- |
| `SUCCEEDED` | the evaluation covered each launch table, with no warning |
| `SUCCEEDED_WITH_WARNINGS` | the same, with warnings: an allowed contaminated scope, an unpinned source, a fallback |
| `PARTIAL` | a launch table or a whole block was not evaluated, a scope count did not match, or the reference panel is unverified |
| `SKIPPED` | no launch table can be evaluated by plan, for example an empty scope |
| `FAILED` | the command caught an error, or the pipeline could evaluate none of its tables |

A status describes the run, not the data: a run whose metrics fail still `SUCCEEDED`. A metric that one transform could not compute shows in `metrics_not_evaluated` and does not change the status. A `RUNNING` row older than 24 hours most likely belongs to a dead launch, because the prepared tables expire then. The GUI shows it as **Stale**.

Each registry row also says which generation it evaluated:

| Column | Read it as |
| :-- | :-- |
| `params_source` | where the generation parameters came from: `jobs_labels+logs`, `logs`, `dataflow_params`, `validation_runs` (the generation record, ADR 0044) or `manual` |
| `generation_params` | the generation's config snapshot when it wrote one, else the flat launch parameters |
| `retrieval_method` | `free_text.pool_seed_strategy` as launched, for each engine. `validation_runs.retrieval_method` is NULL for `b2_library` |
| `generator_version`, `generator_config_digest` | the generation's version `<base>-<branch>-<sha7>[-dirty]` and config digest. NULL when it wrote no record |
| `generation_job_ids` | the Dataflow jobs covered: each landed batch of a whole-model launch (`generation_job_id` is the first), else the one job. Empty when the evaluation names no job, or on rows older than the column |
| `base_run_id` | the base `B` when the target was `--run_id B`, or a batch job on the seed path. It is the batch's own `B-bNN` for `--run_id B-bNN`, and for a full lookup by `--job_id`. `run_ids` names the batches covered |

## How to read a metric row

| Column | Read it as |
| :-- | :-- |
| `value` | the metric, synthetic against source |
| `source_value`, `synthetic_value` | the statistic of each side, where the metric has one |
| `baseline_value` | `metric(R, source)`: the score of a perfect copier of the generation's reference sample R |
| `noise_floor`, or `ci_low` and `ci_high` | the difference that sampling alone produces at these row counts (`noise_floor_method` names the estimator) |
| `threshold_warn`, `threshold_fail` | the thresholds that graded this row: the catalogue's or your own |
| `status` | `pass`, `warn`, `fail`, `info` (never graded) or `not_evaluated` (the reason is in `detail`) |
| `score` | 0 to 1, higher is better |
| `method`, `sample_rate` | `exact`, `binned`, `sketch`, `sample` or `value_sampled`, and the rate |

![The same KS value is noise at 1,000 rows and an effect at a million](../../../docs/designs/assets/eval-noise-floor.png)

*Concept figure: a seeded simulation, not a measurement of a run.* The orange line is the gap between two samples of the same distribution. Below it, a difference means nothing.

Two limits on the baseline:

- It is absent when the reference holds fewer than 10 values of the column.
- For the detection metrics it is taken at n = |R| (`detail.baseline_n`), so it is a floor to read, not a matched comparison.

### Status

`scoring.status_for` applies these rules in order:

1. A missing value is `not_evaluated`.
2. A metric without thresholds is `info`. So is the orphan rate on an edge the model documents but does not enforce (R42), and the copy rate outside free text (R66).
3. Warn and fail both 0 mean integrity by construction. Any value above 0 fails, with no noise check. These are the key duplicate rates and the orphan rate on an enforced edge.
4. A value that does not reach a threshold passes. Reaching is inclusive. A `target` metric reads its distance from the target.
5. A crossing that noise explains passes, and `detail.noise_downgraded_from` keeps the original status. The score is then the score at the reference (R40).
6. Otherwise the row warns or fails.

The five lifts and the holdout share gate on `ci_low`, the cautious bound. When the input of a noise check is missing, nothing is downgraded and `detail.noise_check` says `unavailable`.

### Noise methods

| `noise_floor_method` | What it sizes | Form | Source |
| :-- | :-- | :-- | :-- |
| `ks_two_sample` | KS on two samples | `sqrt(-ln(α/2)/2) · sqrt((n+m)/(n·m))` | [Smirnov 1948](https://doi.org/10.1214/aoms/1177730256) |
| `tvd_null` | TVD between two samples of one distribution | the expected TVD under the null | normal approximation per category |
| `jsd_null` | JSD on k categories | `(k−1)(1/n+1/m)/(8 ln 2)` bits | [Treves & Panzeri 1995](https://doi.org/10.1162/neco.1995.7.2.399) |
| `fisher_z` | a difference of two correlations | `1.96·sqrt(1/(n−3)+1/(m−3))` | [Fisher 1915](https://doi.org/10.2307/2331838) |
| `mi_bias` | mutual information on an r × c table | `(r−1)(c−1)/(2n)` nats | [Treves & Panzeri 1995](https://doi.org/10.1162/neco.1995.7.2.399) |
| `wilson` | a share | interval | [Wilson 1927](https://doi.org/10.1080/01621459.1927.10502953) |
| `newcombe` | a difference of two shares | interval | [Newcombe 1998](<https://doi.org/10.1002/(SICI)1097-0258(19980430)17:8%3C873::AID-SIM779%3E3.0.CO;2-I>) |
| `delong` | an AUC | interval | [DeLong et al. 1988](https://doi.org/10.2307/2531595) |
| `rate_ratio` | a ratio of two rates | interval; the metric gates on its bound | [Clopper & Pearson 1934](https://doi.org/10.1093/biomet/26.4.404) |

### Scores and roll-ups

| `score` in the catalogue | Function |
| :-- | :-- |
| `complement` | `clip(1 − abs(v) / range_hi, 0, 1)` |
| `linear` | 1 at or inside warn, 0 at or beyond fail, linear between |
| `ratio_to_one` | as `linear`, on the distance from the target |
| `auc` | `1 − 2·max(0, v − 0.5)` |
| `none` | no score, except the value itself on a roll-up row |

A table's family score is the mean over **units**, not over rows (R11). A unit is a column, the pair group, a row-level or table-level metric, or an edge where the table is the child. The model's family score is the mean over tables, and the overall score is the mean of the families.

**A score ranks runs. It is never a verdict:** an average hides a failed primary key. `info` and `not_evaluated` rows have no score.

## Distributions, pairs and diversity

- **`column.ks` is the exact gap at the grid's edges.** Planning gets a 1,001-point quantile grid per side, and the pipeline counts each row against the union of both grids. `detail.d_lo` and `detail.d_hi` bracket the true KS.
- **`column.pit_w1` is the gated mass distance.** It is Wasserstein-1 after both sides pass through the source's CDF, so it has no unit. `column.wasserstein` is in the column's units and only `info`.
- **Planning uses BigQuery's [approximate aggregates](https://docs.cloud.google.com/bigquery/docs/reference/standard-sql/approximate_aggregate_functions).** BigQuery does not say that two runs return the same value, so two plannings can differ slightly. Metrics are deterministic for a given plan.
- **Pairs cover the `--pair_max_columns` columns with the most information,** never a key. A pair metric says nothing about other columns.
- **A column's kind comes from source statistics.** At most 1,000 distinct values is `categorical`. Above that, an average length of 20 or more is `text`. A short column is an `identifier` when at least 90 % of its values are unique, else `categorical`. A column that the generation record says a model wrote is `text` ([ADR 0051](../../../docs/adr/0051-column-routes-on-record.md)).
- **Diversity compares both sides at m = min(n_src, n_syn) rows,** because entropy and distinct counts grow with n. `row.internal_duplicate_excess` applies exact rarefaction ([Hurlbert 1971](https://doi.org/10.2307/1934145); R73, R76). Its value still depends on m, so compare runs of similar size.
- **A large column is value-sampled.** When its census does not fit its share of `--max_shuffle_gb`, the top values are always counted and the tail is sampled by value hash (R67). `method` says `value_sampled`.

### What sampled mode cannot measure

`--mode sampled` reads a salted sample of each side above `--sample_rows`. A metric that needs each row of a side is then `not_evaluated`, with the lower bound it saw in `detail` (R72):

| Metric | Needs in full |
| :-- | :-- |
| full-source match rates | the source |
| key duplicate rates | the synthetic side |
| internal duplicates | both sides |
| orphan rates and fan-out of an edge | the child and the parent side |
| `field.category_adherence`, `field.shape_adherence`, `field.substantive_copy_rate`, `column.novelty_mass` | the source |
| `column.coverage_mass`, `field.type_validity`, `column.distinct_ceiling_hit` | the synthetic side |
| `column.distinct_ratio`, `column.entropy_ratio`, `column.range_coverage` | both sides |

The other metrics are estimates over the rows read, and their noise is the sample's own.

## Privacy

**Lifts separate copying from chance.** The generator read only its sample R. The evaluator rebuilds R and an equal holdout H from one ranking of the source: ranks 1 to n, and n+1 to 2n. Chance hits R and H alike, so only copying lifts the ratio above 1.

| Metric | Asks |
| :-- | :-- |
| `row.memorization_lift`, `row.near_match_lift` | does the output reproduce records only R holds more often than records only H holds? |
| `row.exposure_lift` | the same for the first 1,024 ranks, the rows a prompt could show |
| `field.value_memorization_lift` | the same for rare values, held by fewer than 10 source rows |
| `field.pool_memorization_lift` | the same for the stored free-text pool of the run |
| `row.dcr_train_holdout_share` | is the nearest real row one the generator read? 0.5 is chance |

**These metrics need a verified panel.** The evaluator compares R's digest with the one in `validation_runs`. When they differ, or none exists, the metrics are `not_evaluated` and the run is `PARTIAL` ([CLI.md](CLI.md#a-target-exactly-one)). The nearest-neighbour metrics also need at least 2,000 rows in both R and H.

Pitfalls:

- **Two absolute rates fail by chance on a narrow table.** `row.exact_match_rate_nonkey` and `row.near_match_rate` have fixed thresholds. In a check on invented rows with two non-key columns and nothing copied, they read 1.2 % and 0.996, both `fail`. That is the safe direction and stays (R113). Read them next to their lifts.
- **An event is a distinct record, not a row.** A record reproduced a thousand times is one event. `detail` has the row counts.
- **A few hundred copies can hide in a dense domain.** The lifts see a small copy fraction only where chance hits are few.
- **`field.value_memorization_lift` fails by construction** when a generator draws from R's empirical values and no source scrub removed the rare ones ([ADR 0027](../../../docs/adr/0027-verified-wave4-operational-integrity.md)). The failure is correct: rare sample values reached the output.
- **`field.substantive_copy_rate` gates on free text only.** Numbers and dates collide with a dense source by domain size (R66).
- **Pool lifts are not corrected for the number of columns.** Each is its own test at 5 %. A pool holds at most 512 values, so its interval is wide.
- **The holdout share is blunt.** A copy fraction f moves it by f/2 (R87). So 1 % of copies moves it from 0.500 to 0.505. One record copied thousands of times widens its interval instead. For both cases, read the exact-match rates and the lifts.
- **Tables with few categorical columns** give the share a wider interval than the truth: fewer false alarms, less power.
- **`detail.sample_short` marks a privacy sample with fewer keys than asked.** The sample gives each distinct key the same chance, so it can miss a key that holds many rows.
- **`table.detection_auc` needs its interval.** Below 0.5 is noise, and a classifier also finds harmless artefacts such as rounding. Keys are never features.
- **`table.pmse_ratio` is `not_evaluated` when its ceiling lies below the fail threshold** (R33). Its null is for two independent samples, so a perfect generator reads 1, not 2 (R31).

The metrics are risk indicators, not guarantees ([Stadler et al. 2022](https://arxiv.org/abs/2011.07018); [Ganev & De Cristofaro 2023](https://arxiv.org/abs/2312.05114)).

## Relationships

- **`relationship.fanout_mean_ratio` is a ratio of row counts** and counts each child row, orphans and NULL keys included (R82). `fanout_tvd` and `fanout_w1` count matched children per parent. They can disagree on purpose.
- **Orphans follow SQL's `MATCH SIMPLE`.** A child key with a NULL part is never an orphan. A generator that nulls each foreign key has an orphan rate of 0, and `column.null_rate_delta` catches it.
- **Both key columns must be of one type family.** An `INT64` 5 and a `NUMERIC` 5 hash differently, so such an edge is `not_evaluated` with both types in the reason (R113).
- **Fewer than 10 parents on a side** make each fan-out metric `not_evaluated` (R83). The orphan rate stays.
- **A read-only parent without a source table** loses only the metrics that need the source side (R84).

## What the outputs may reveal

The evaluation tables describe the source, so three rules bound what they say about one record. In the rules, k is 10.

1. **Literals.** A top-k label shows the value itself only when two conditions hold. The source's list covers each non-NULL row with at most 50 values, and each value occurs at least k times. Everything else is `h:<8 hex>`.
2. **Keyed hashes.** Labels and source keys are keyed BLAKE2b hashes. Without `--label_key_uri` the key is random and lives for one run. A worker resolves the key, so it is never in the job graph (R68).
3. **The count rule.** A published histogram edge has at least k source records on each side of it and between it and the next one. Quantiles and pair-axis labels come from the same edges (R69, R113, R116). An exact minimum or maximum is never published. A side with fewer than k values publishes no moments (R80).

Four channels are accepted:

| # | Channel | What it can show |
| :-- | :-- | :-- |
| 1 | the adherent count of `field.range_adherence` | a source extreme, when the values are dense integers |
| 2 | the adherent count of `relationship.cardinality_adherence` | the source's smallest or largest fan-out |
| 3 | row flag keys | the synthetic row's own key in clear. For a whole-row copy that is the source row's key. The matched source key is always hashed |
| 4 | the reference panel | R and H rows in clear, under the temp location on Dataflow or in the process of a local run ([DATAFLOW.md](DATAFLOW.md#the-reference-panel-lives-under-the-temp-location)) |

**A count is not a value, so a stored count can be below k.** This applies to top-k counts under hashed labels, NULL patterns, contingency cells, calendar parts and shape mixes. It also applies to the mass outside the published edges. `length_hist` is a known exception to the extremes rule, because its two ends are the exact minimum and maximum length.

## Determinism

- **`evaluation_key` identifies the inputs:** the generation job, run ids, tables, catalogue and evaluator versions, mode and each knob that can change a value. The salts of the samples derive from it. The same plan and rows give byte-identical rows.
- **Thresholds are not in the key.** `thresholds_digest` tells two such runs apart.
- **Rows are rounded to nine significant digits before they are graded** (R89), so a stored row scored again gives its stored status. A temporal mean keeps nine digits of an epoch value, a step of about ten seconds today.

## Your own thresholds

The catalogue owns the defaults (`sdfb-eval catalogue --format md` lists them). `--thresholds_uri`, a local path or a `gs://` object, overrides them for the metrics it names:

```yaml
thresholds:
  column.ks: {warn: 0.05, fail: 0.10}
  row.coverage: {warn: 0.90, fail: 0.80}
```

- The evaluator checks the file before anything starts. A bad file is exit 2.
- Each entry names a metric that the catalogue grades, and gives both `warn` and `fail`, finite and at least 0.
- The order follows the direction: `warn <= fail` for lower-is-better and target metrics, `warn >= fail` and not both 0 for higher-is-better.
- The stored status, score, roll-ups, counts and the `--fail_on` gate all follow the override.
- The registry records `thresholds_uri` and `thresholds_digest` in `evaluation_params`.

The generator's `config/thresholds.yml` has another format. Never pass one job's file to the other.

## Report and compare

`sdfb-eval report` renders one evaluation as markdown or JSON. It explains each failing metric with the catalogue's own text.

`sdfb-eval compare --evaluation_ids A,B` puts two evaluations side by side:

- It first says what limits the comparison: another catalogue, evaluator version, mode, thresholds or generation job.
- It marks a delta `≈` inside the rows' own noise. Two scalar floors combine in quadrature, and two intervals must overlap.
- It gives the population stability index only when both histograms carry the same `edges_digest`. Otherwise it says `not comparable`.

## Two queries

Written against the schema files, not run on BigQuery. Statuses are lower case in `evaluation_metrics` and upper case in the registry.

The trend of one metric:

```sql
SELECT h.evaluated_at, h.evaluation_id, h.engine,
       m.value, m.baseline_value, m.noise_floor, m.status
FROM `<PROJECT>.synthetic_data_quality.evaluation_metrics` AS m
JOIN `<PROJECT>.synthetic_data_quality.evaluation_latest` AS h USING (evaluation_id)
WHERE h.event = 'FINAL'
  AND h.status IN ('SUCCEEDED', 'SUCCEEDED_WITH_WARNINGS')
  AND m.evaluated_at >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 90 DAY)
  AND m.table_name = 'orders' AND m.metric_id = 'column.ks' AND m.column_name = 'amount'
ORDER BY h.evaluated_at;
```

The worst columns of one evaluation:

```sql
SELECT table_name, column_name, COUNTIF(status = 'fail') AS fails,
       COUNTIF(status = 'warn') AS warns, ROUND(AVG(score), 3) AS mean_score
FROM `<PROJECT>.synthetic_data_quality.evaluation_metrics`
WHERE evaluation_id = '<EVALUATION_ID>'
  AND level IN ('field', 'column') AND column_name IS NOT NULL
GROUP BY table_name, column_name
ORDER BY fails DESC, mean_score
LIMIT 20;
```

Agents use the skill card [`.claude/skills/evaluation-framework/SKILL.md`](../../../.claude/skills/evaluation-framework/SKILL.md). The [evaluation design](../../../docs/designs/2026-07-07-evaluation-framework-design.md) has the derivations and each metric's formula.
