# ADR 0048 — The columns of a row are drawn together (`generation.row_structure`)

**Status:** Accepted on the local loop (2026-12-03). The default since 2026-12-04 ([revision](#revision-2026-12-04-the-three-keys-are-the-defaults)). Not run on Dataflow yet: that run decides whether the default stays.
**Evidence:** [readings before and after](../designs/2026-12-03-row-coherent-sampling.md), [the baseline](../designs/2026-12-03-local-inner-loop-baseline.md). **Full text:** [this record at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0048-row-coherent-sampling.md).
**Extends:** [ADR 0013](0013-distribution-estimator-spine.md) (joint draws; the model is still called O(1) times per run). [ADR 0025](0025-marginal-fidelity-by-construction.md) (its marginals stay, except the temporal one, D4). [ADR 0026](0026-measurement-first-mask-integrity.md) (its value floor now also covers categories and decimals).
**Keeps:** no reference row is replayed ([ADR 0023](0023-source-domain-pool-rejection.md)), and key columns are not touched ([ADR 0036](0036-parent-driven-fanout-generation.md)).

## Context

`b1_rag` drew each column on its own. On every table measured, 86 % to 100 % of the source's dependent column pairs were lost. A pickup landed after its drop-off on half the rows. Columns that are NULL together in the source were split.

Three more defects sat beside it:

- timestamps were spread over their whole range
- invented codes replaced code lists of more than 50 values
- rare values came back as they were

Published work points to two separate mechanisms. A copula restores correlation at low cost ([NPGC 2026](https://arxiv.org/abs/2604.04195)). Only rules restore columns that are a function of others ([Umesh et al. 2025](https://arxiv.org/abs/2507.19211)).

## Decision

![Before and after on four scenarios: the share of dependent pairs lost, of rows with a pickup after its drop-off, and the largest day partition beside the source's](../designs/assets/row-structure-before-after.png)

| | Key | Default |
|---|---|---|
| D1 to D4 | `generation.row_structure` | `coupled` |
| D5 | `generation.row_structure_llm` | `off` |
| D6 | `free_text.closed_vocabulary_unseen_mass` | `0.01` |
| D6 | `generation.min_value_count` | `10` |

### D1 — One key turns it on (revised: on by default)

`independent` draws each column on its own, as before. `coupled` fits a row plan in `setup()`. It is a file key, with no flag. It shipped off, and the revision below made it the default.

### D2 — A Gaussian copula over the engine's own marginals

A joint distribution is its marginals plus a copula ([Nelsen 2006](https://doi.org/10.1007/0-387-28678-0)). The engine keeps its marginals and draws correlated uniforms for them ([Patki et al. 2016](https://doi.org/10.1109/DSAA.2016.49)). Four details make it work on warehouse tables:

| Detail | Why |
|---|---|
| a category scores the mean of its interval, and the fit corrects the loss ([Olsson et al. 1982](https://doi.org/10.1007/BF02294164)) | a discrete column varies less than the normal behind it |
| columns NULL on the same rows share one latent | they are then NULL together by construction |
| the dominant value of a number has its own latent | "no tip on a cash trip" and "the tip follows the fare" are two facts |
| an unordered category is ordered along the latent it explains best | an order by frequency moves with nothing |

The fitted state is a matrix and each column's own sample. No row is kept, so none can come back.

### D3 — Columns that are a function of others are computed, not drawn

| Rule read off the sample | Computed as | Still drawn |
|---|---|---|
| lag | base + gap, when the gap varies far less than the columns | the gap |
| sum of parts | the parts + a rest that takes few values | the rest |
| calendar part | the year, month, day or hour of an instant | nothing |
| determines | the value that a code fixes | nothing |

A rule is kept when it holds on 99 % of the rows it applies to. `determines` needs 99.9 %. One fee followed the pickup zone on 99.3 % of the rows. Looked up, it lost two thirds of its correlation with distance.

### D4 — A temporal column follows its observed instants

`coupled` replaces the uniform blend of ADR 0025. The age floor and the sentinel values stay.

### D5 — The model proposes, the data decides

With `row_structure_llm: on`, one request per table asks which columns are computed from others. Each answer must hold on the reference rows at the threshold of D3. On the two tables tried, its proposals added no rule. So it stays off.

### D6 — Two more keys

- **`closed_vocabulary_unseen_mass`** keeps a string column categorical when at most this share of rows hold a value seen once. That share is the [Good-Turing estimate](https://doi.org/10.1093/biomet/40.3-4.237) of the values not seen yet.
- **`min_value_count`** emits a category, or a repeated decimal, only when at least that many source rows share it. Rarer categories are dropped, and rarer amounts are moved.

## Consequences

- Each launch logs one `row_structure_plan` per table, with every derived column and its rule.
- **Limit: tails.** The copula ties the extremes of two correlated columns together, even when the source's extreme is a data error.
- **Limit: a loose order.** An order whose gap is as wide as its columns is not derived. The copula breaks it on a few rows.
- **Limit: the sample.** A rule that the reference sample does not show is not found.
- The fit takes a fraction of a second on 20 columns. On several hundred it is not measured.

## Alternatives

- **Anchor each row on a real row and perturb it.** Every landed row would have a source row, which is what the copying tests look for. It stays the candidate if the limits above matter.
- **A learned generator for all columns.** On published tests it is behind a copula on pairs and keeps no functional dependency ([Umesh et al. 2024](https://arxiv.org/abs/2409.17684)).
- **[Desbordante](https://github.com/Desbordante/desbordante-core) for the rules.** Its AGPL-3.0 licence cannot ship in an Apache-2.0 image.

## Acceptance

- **On a Mac, met on the four taxi scenarios.** Under one rank-dependent pair in four is lost. At most 0.07 % of rows break the pickup order. The copying tests pass. The golden rows hold under `master`'s values.
- **On Dataflow, open:** fewer pairs fail, `row.null_pattern_tvd` passes, no privacy metric gets worse, and CPU time per row stays within a quarter of the independent run's.

## Revision 2026-12-04: the three keys are the defaults

`row_structure` went from `independent` to `coupled`, `min_value_count` from 0 to 10, and `closed_vocabulary_unseen_mass` from off to 0.01. The maintainer decided it before the Dataflow run, because the three have no flag and an acceptance run should test the image as it ships.

- **R1 — Stored caches stay apart.** `closed_vocabulary_unseen_mass` shapes three stores, so the first launch builds pools, chunks and fan-out again ([ADR 0043](0043-generator-config.md#revision-2026-12-04-a-default-that-moves)). A file with the old value finds the old rows.
- **R2 — The golden rows are `master`'s**, compared under `master`'s values (`config_parity.py::MASTERS_VALUES`).
- **R3 — The way back** is a `config_uri` file, never `sdfb_env.yaml`:

```yaml
generation:
  row_structure: independent
  min_value_count: 0
free_text:
  closed_vocabulary_unseen_mass: null
```

- **R4 — What the next launch shows.** Every `b1_rag` row changes. `categorical_value_floor` and `numeric_value_floor` say what the floor removed. `closed_vocabulary` names each column kept categorical. A repeated identifier in a small table can qualify and then takes source values: declare the key, or route the column to the model.
