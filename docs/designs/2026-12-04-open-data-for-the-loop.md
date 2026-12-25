# Open data for the local loop: five more sources, and what they score before any change

**Status:** Evidence for [ADR 0047](../adr/0047-local-macos-inference-and-emulators.md) D17, measured on the local stack on 2026-12-04.
**Commands, contents and terms of each dataset:** [`LOCAL_STACK.md`](../LOCAL_STACK.md#open-datasets) §4. **The first tables:** [the loop's baseline](2026-12-03-local-inner-loop-baseline.md).

## 1. What the tables are made of

![Nine tables of five sources by their columns: from 5 columns to 100, most of them text and codes, with from none to three quarters of their cells empty](assets/open-data-tables.png)

*The new tables are wider and emptier than the first ones, which had 9 to 20 columns and were nearly full.* In the widest claims table, 59 of 74 columns are NULL on more than half the rows.

<!-- tables:begin -->
| table | rows | columns | text and codes | numbers | dates and instants | yes / no | cells empty | columns more than half empty |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `payments.cards` | 571 | 5 | 1 | 2 | 2 | 0 | 0% | 0 |
| `payments.transactions` | 250,737 | 13 | 8 | 3 | 1 | 1 | 10% | 1 |
| `claims.beneficiaries` | 116,352 | 32 | 18 | 12 | 2 | 0 | 3% | 1 |
| `claims.inpatient_claims` | 66,705 | 35 | 24 | 7 | 4 | 0 | 22% | 7 |
| `claims.outpatient_claims` | 779,537 | 74 | 67 | 5 | 2 | 0 | 74% | 59 |
| `mortgages.applications` | 135,608 | 100 | 77 | 23 | 0 | 0 | 32% | 32 |
| `housing_es.certificates` | 150,950 | 68 | 35 | 25 | 1 | 7 | 14% | 9 |
| `accidents_es.accidents` | 21,688 | 11 | 7 | 3 | 1 | 0 | 1% | 0 |
| `accidents_es.people` | 51,067 | 11 | 8 | 1 | 0 | 2 | 17% | 1 |
<!-- tables:end -->

**Only `claims` is a pinned file.** The other four are a slice of a stream or of a live portal, so the same request on another day can return other rows. Each `manifest.json` records the day, the rows and a digest. A reading on these tables names its day: these are the rows of 2026-12-04.

## 2. What they score before any change

One sweep of five seeds per dataset: `b1_rag` with each column drawn on its own (`generation.row_structure: independent`, the default on that day). The three datasets with a parent and children are relational launches. The pairs are counted over every table that a launch landed. The last two columns read only the table named.

![Five datasets, the pairs of columns each source ties together and those lost in what landed: 21 of 21 for payments, 158 of 162 for claims, 57 of 67 for mortgages, 143 of 149 for the energy certificates, 17 of 18 for the accidents](assets/open-data-baseline.png)

*Drawn column by column, every new table loses the dependence of its source.* A pair is dependent by its Spearman correlation or its Cramér's V. Between 85 % and 100 % of those pairs fail `pair.spearman_delta` or `pair.cramers_v_delta` (`loop.py::_dependence`).

<!-- baseline:begin -->
| dataset | root rows asked | table read | its rows landed | rank-dependent pairs lost | category-dependent pairs lost | `table.detection_auc` | rules of the source broken |
|---|---:|---|---:|---:|---:|---:|---:|
| `payments` | 60 | `transactions` | 22,159 to 29,274 | 3.0 of 3 | 18.0 of 18 | 0.9999 | 3.0 of 6 |
| `claims` | 5,000 | `inpatient_claims` | 2,821 to 3,020 | 37.2 of 41 | 120.8 of 121 | 1.0000 | 4.0 of 5 |
| `mortgages` | 5,000 | `applications` | 5,000 | 35.4 of 42 | 21.6 of 25 | 0.9987 | 71.2 of 120 |
| `housing_es` | 5,000 | `certificates` | 5,000 | 72.8 of 75 | 69.8 of 74 | 0.9995 | 37.0 of 63 |
| `accidents_es` | 2,500 | `people` | 5,753 to 5,854 | 0.0 of 0 | 17.2 of 18 | 0.9509 | 3.0 of 3 |
<!-- baseline:end -->

- **The finding on the first tables holds on all five.** The mortgage applications keep the most pairs.
- **A classifier separates the two sides on every table.** The AUC is lowest for the people of an accident: 11 columns with few values each.
- **Rules within a row break.** They are the rules that [ADR 0051](../adr/0051-column-routes-on-record.md) D3 describes, read off the source rows.
- **A child table's rows are drawn, not asked for.** 60 cards landed 22,159 to 29,274 payments over the five seeds, and 36,386 in the launch below. The source holds 26,290 under its 60 cards.

This is the reading before `row_structure: coupled`. [The engines compared](2026-12-08-engines-compared.md) has the same datasets after it.

## 3. The keys of the three relational datasets

One more launch each, read back with `peek.py fk` on its model. Every landed key is unique, and every child row has its parent.

<!-- keys:begin -->
| dataset | model | root rows asked | rows landed | rows breaking a key |
|---|---|---:|---|---:|
| `payments` | `open_payments.yaml` | 60 | `cards` 60, `transactions` 36,386 | 0 |
| `claims` | `open_claims.yaml` | 5,000 | `beneficiaries` 5,000, `inpatient_claims` 2,832, `outpatient_claims` 33,686 | 0 |
| `accidents_es` | `open_accidents_es.yaml` | 2,500 | `accidents` 2,500, `people` 5,938 | 0 |
<!-- keys:end -->

## 4. Provenance

```bash
uv run --no-sync python3 scripts/doc/make_open_data_figures.py           # the figures
uv run --no-sync python3 scripts/doc/make_open_data_figures.py --table   # the tables
```

Each number is typed once, in the script's `MEASURED` block. The sweeps ran at commit `8113fb0`. The raw files are local: `data/open/<name>/manifest.json` and `runs/local_loop/_sweeps/<SWEEP>/sweep.json`. No real row of `housing_es` or `mortgages` is in this repository.

Sources, retrieved 2026-12-04: [IBM TabFormer](https://github.com/IBM/TabFormer) ([Padhi et al. 2021](https://arxiv.org/abs/2011.01843)), [CMS DE-SynPUF](https://www.cms.gov/data-research/statistics-trends-and-reports/medicare-claims-synthetic-public-use-files), [HMDA](https://ffiec.cfpb.gov/data-browser/), [Catalan energy certificates](https://analisi.transparenciacatalunya.cat/d/j6ii-t3w2) (Generalitat de Catalunya, ICAEN) and [Madrid traffic accidents](https://datos.madrid.es/portal/site/egob) (Ayuntamiento de Madrid).

**Full text:** [this document at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-12-04-open-data-for-the-loop.md).
