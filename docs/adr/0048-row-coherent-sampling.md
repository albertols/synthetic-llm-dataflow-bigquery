# ADR 0048 — The columns of a row are drawn together (`generation.row_structure`)

**Status:** Accepted on the local loop (2026-12-03). The default since 2026-12-04 ([revision](#revision-2026-12-04-the-three-keys-are-the-defaults)). Not run on Dataflow yet: that run decides whether the default stays.
**Evidence:** [readings before and after](../designs/2026-12-03-row-coherent-sampling.md), [the baseline](../designs/2026-12-03-local-inner-loop-baseline.md). **Full text:** [this record at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0048-row-coherent-sampling.md).
**Extends:** [ADR 0013](0013-distribution-estimator-spine.md) (joint draws; the model is still called O(1) times per run). [ADR 0025](0025-marginal-fidelity-by-construction.md) (its marginals stay, except the temporal one, D4). [ADR 0026](0026-measurement-first-mask-integrity.md) (its value floor now also covers categories and decimals).
**Keeps:** no reference row is replayed ([ADR 0023](0023-source-domain-pool-rejection.md)), and key columns are not touched ([ADR 0036](0036-parent-driven-fanout-generation.md)).

## Context

`b1_rag` drew each column on its own. On every table measured, 86 % to 100 % of the source's dependent column pairs were lost and none was invented. That is the mark of independent draws. The strongest lost pairs were definitions, not tendencies: one instant stored at three granularities, one amount in two units, a code and its group. The local loop showed the same on public data. A pickup landed after its drop-off on half the rows. Four columns that are NULL together were split on one row in eight.

Three more defects sat beside it. A fix that only couples columns would not touch them:

- **Timestamps were spread over their whole range.** Half of each draw was uniform. A day with four source rows in ten landed three in a hundred.
- **Invented codes replaced code lists of more than 50 values.** Such a column left the categorical route and was grown from its shape.
- **Rare values came back as they were,** also a category that one source row holds.

What published work says (read 2026-12-02):

| Finding | Source |
|---|---|
| Learned generators keep no functional dependency: CTGAN, TVAE and CTAB-GAN+ kept 0 of 136 and 0 of 32 | [Umesh et al. 2024](https://arxiv.org/abs/2409.17684) |
| To generate the independent columns and rebuild the others from rules does work | [Umesh et al. 2025](https://arxiv.org/abs/2507.19211) |
| Rules alone do not restore correlation: rule consistency rose 26 to 43 points, and correlation similarity fell | [TabKG 2026](https://arxiv.org/abs/2605.26823) |
| A copula restores correlation at low cost: 0.939 on pair trends against 0.872 for CTGAN, fitted in under a second | [NPGC 2026](https://arxiv.org/abs/2604.04195) |
| A language model can propose dependencies in a constant number of calls, but the data must check them | TabKG, [PromptBN 2025](https://arxiv.org/abs/2511.00574) |

So correlation and rules are two separate mechanisms, and this record needs both. The results on language models all used a hosted model.

## Decision

![Before and after on four scenarios: the share of dependent pairs lost, of rows with a pickup after its drop-off, and the largest day partition beside the source's](../designs/assets/row-structure-before-after.png)

| | Key | Default |
|---|---|---|
| D1 to D4 | `generation.row_structure` | `coupled` |
| D5 | `generation.row_structure_llm` | `off` |
| D6 | `free_text.closed_vocabulary_unseen_mass` | `0.01` |
| D6 | `generation.min_value_count` | `10` |

### D1 — One key turns it on (revised: on by default)

`independent` draws each column on its own, as before. `coupled` fits a row plan in `setup()`. It is a file key, with no flag. It shipped off, because it changes every row of `b1_rag` and its evidence came from a laptop. The revision below made it the default.

### D2 — A Gaussian copula over the engine's own marginals

A joint distribution is its marginals plus a copula ([Nelsen 2006](https://doi.org/10.1007/0-387-28678-0)). The engine keeps its marginals and draws correlated uniforms for them ([Patki et al. 2016](https://doi.org/10.1109/DSAA.2016.49)). Each uniform then goes through the inverse CDF that its column already had. Four details make it work on warehouse tables:

| Detail | Why |
|---|---|
| a category scores the mean of its interval, and the fit corrects the loss ([Olsson et al. 1982](https://doi.org/10.1007/BF02294164)) | a discrete column varies less than the normal behind it. Uncorrected, a column that is a function of another agreed with it on four rows in five |
| columns NULL on the same rows share one latent | they are then NULL together by construction, not by correlation |
| the dominant value of a number has its own latent | "no tip on a cash trip" and "the tip follows the fare" are two facts |
| an unordered category is ordered along the latent it explains best ([optimal scaling](https://www.wiley.com/en-us/shop/general-introductory-statistics/nonlinear-multivariate-analysis-p-9780471926207)) | an order by frequency moves with nothing |

The fitted state is a matrix and each column's own sample. No row is kept, so none can come back.

### D3 — Columns that are a function of others are computed, not drawn

A copula keeps how strongly two columns move together. It cannot keep a rule. Two instants a few minutes apart, in a range of months, correlate to six decimals. Drawn from that copula, the second still landed before the first on three rows in ten. So the plan reads four kinds of rule off the reference rows, and computes those columns after the draw:

| Rule read off the sample | Computed as | Still drawn |
|---|---|---|
| lag | base + gap, when the gap varies far less than the columns | the gap |
| sum of parts | the parts + a rest that takes few values | the rest |
| calendar part | the year, month, day or hour of an instant | nothing |
| determines | the value that a code fixes | nothing |

**Two thresholds.** A rule is kept when it holds on 99 % of the rows it applies to. A table that breaks its own rule on a few rows then keeps doing so. `determines` needs 99.9 %, because a value that is looked up follows the rest of the row only through its code. One fee followed the pickup zone on 99.3 % of the rows. Looked up, it lost two thirds of its correlation with distance.

![On the trips scenario, four stages from independent draws to the full row plan: pairs lost fall at the copula, the order rule is only fixed by relations, detection only moves with the code lists](../designs/assets/row-structure-ladder.png)

*No single mechanism does it: each stage fixes what the one before it cannot (single runs, on the local loop).*

### D4 — A temporal column follows its observed instants

`coupled` replaces the uniform blend of ADR 0025. That blend was an interim choice, and it is the one marginal that cannot be coupled. A column cannot follow another and be spread over its range at once. The age floor and the sentinel values stay.

### D5 — The model proposes, the data decides

With `row_structure_llm: on`, one request per table asks which columns are computed from others. Its answer can name only the table's own columns. Each candidate must hold on the reference rows at the threshold of D3, and it fills only a column that the search found nothing for. So a wrong guess costs one check. The candidates are stored with the free-text pools, so every worker checks the same ones.

On the two tables tried, with Qwen 2.5 7B, its proposals added no rule. On the taxi table it gave two correct candidates, and the search had found both. So it stays off. The key is kept for a wide table, where a search cannot try every combination. That is not measured.

### D6 — Two more keys

- **`closed_vocabulary_unseen_mass`** keeps a string column categorical when at most this share of rows hold a value seen once. That share is the [Good-Turing estimate](https://doi.org/10.1093/biomet/40.3-4.237) of the values not seen yet. It is near 1 for an identifier, and near 0 for a code list that the sample has saturated.
- **`min_value_count`** emits a category, or a repeated decimal, only when at least that many source rows share it. Rarer categories are dropped, and rarer amounts are moved. It asks the source through the store of ADR 0026. Without a store it drops only what the sample holds once.

## Consequences

- Each launch logs one `row_structure_plan` per table, with every derived column and its rule.
- **Limit: tails.** The copula ties the extremes of two correlated columns together, even when the source's extreme is a data error. A linear correlation that the outlier had destroyed in the source then reappears. The evaluator reads it as an invented Pearson pair, while the rank correlation is right.
- **Limit: a loose order.** An order whose gap is as wide as its columns is not derived. The copula breaks it on a few rows in a hundred. A proposal of D5 can vouch for it.
- **Limit: the sample.** A rule that the reference sample does not show is not found.
- The fit takes a fraction of a second on 20 columns. On several hundred it is not measured.
- `sdfb_core/engines/joint/` imports no engine, so `b2_library` can use it later.

## Alternatives

- **Anchor each row on a real row and perturb it** ([Segers et al. 2017](https://doi.org/10.1016/j.jmva.2016.11.010)). It keeps every kind of dependence, with one dial between copying and independence. But every landed row would have a source row, which is what the copying tests look for. The dial would trade those tests against fidelity in each run. It stays the candidate if the limits above matter.
- **A learned generator for all columns.** By the findings above it is behind a copula on pairs, keeps no functional dependency, and needs minutes of fit per table. ADR 0013 rules out models that write rows, at this row count.
- **[Desbordante](https://github.com/Desbordante/desbordante-core) for the rules.** It finds every kind of rule used here, and more. Its AGPL-3.0 licence cannot ship in an Apache-2.0 image.
- **Believe the model's proposals, or let its answers vote.** The check is cheap and the data is at hand.
- **On by default from the start.** Every deployment's rows would change on a laptop's evidence. The revision did it all the same one day later, for the reason it gives.

## Acceptance

- **On a Mac, met on the four taxi scenarios.** Under one rank-dependent pair in four is lost. At most 0.07 % of rows break the pickup order. The copying tests pass. The golden rows hold under `master`'s values.
- **On Dataflow, open:** fewer pairs fail, `row.null_pattern_tvd` passes, no privacy metric gets worse, and CPU time per row stays within a quarter of the independent run's.

## Revision 2026-12-04: the three keys are the defaults

`row_structure` went from `independent` to `coupled`, `min_value_count` from 0 to 10, and `closed_vocabulary_unseen_mass` from off to 0.01.

**Why before the Dataflow run.** It is the maintainer's decision. None of the three has a flag, so the Composer overlay cannot carry them ([ADR 0043](0043-generator-config.md) R2). An environment that wants them would need a config file on every launch, and an acceptance run should test the image as it ships. The evidence did not change and is still a laptop's. What changed is who must act: a deployment that wants the old rows now sets three keys.

- **R1 — Stored caches stay apart.** `closed_vocabulary_unseen_mass` shapes three stores. A cache key got a suffix only when a value differed from the current default. So rows built with the key off would have been served to the new default. Now a key has no suffix at the value its rows were built under ([ADR 0043](0043-generator-config.md#revision-2026-12-04-a-default-that-moves)). The first launch builds pools, chunks and fan-out again, and a file with the old value finds the old rows. The two other keys shape no store.
- **R2 — The golden rows are `master`'s**, compared under `master`'s values (`config_parity.py::MASTERS_VALUES`). A second test runs them at today's defaults: `b1_rag` lands other rows of the same shape, and `b2_library`, which reads none of the three, lands `master`'s.
- **R3 — The way back** is a `config_uri` file, never `sdfb_env.yaml`, whose keys become launch parameters. In that file `null` now means off for the third key:

```yaml
generation:
  row_structure: independent
  min_value_count: 0
free_text:
  closed_vocabulary_unseen_mass: null
```

- **R4 — What the next launch shows.** Every `b1_rag` row changes.
  - `categorical_value_floor` and `numeric_value_floor` say what the floor removed. With a source-value store that is one more query per categorical column in `setup()`. Its cost on Dataflow is not measured.
  - `closed_vocabulary` names each column kept categorical. A repeated identifier in a small table can qualify and then takes source values: declare the key, or route the column to the model.
  - A narrow table whose columns determine each other gives more rows that repeat an earlier one. The uniqueness step rejects them as before (`row.duplicate`).

If the Dataflow acceptance fails, the three values go back in one commit.
