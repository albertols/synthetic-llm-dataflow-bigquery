# Open data for the local loop: five more sources, and what they score before any change

**Status:** EVIDENCE for [ADR 0047](../adr/0047-local-macos-inference-and-emulators.md) D17, measured on the local stack on 2026-12-04. No engine code changes with this document.
**Companions:** [the loop's baseline](2026-12-03-local-inner-loop-baseline.md) (the first tables, both engines) · commands: [`docs/LOCAL_STACK.md`](../LOCAL_STACK.md) §4 and §7.

## 1. Evidence

The loop judged an engine change on two kinds of table: a retailer's catalogue and a taxi fleet's trips, 9 to 20 columns, nearly full. `scripts/local/open_data.py` adds five public sources; this is what they are made of, as fetched on 2026-12-04.

![Nine tables of five sources by their columns: from 5 columns to 100, most of them text and codes, with from none to three quarters of their cells empty](assets/open-data-tables.png)

*Claim: the new tables are wider and emptier than the first ones. Formally: 5 to 100 columns a table, a share of NULL cells from 0 to 0.74, and in the widest claims table 59 of 74 columns NULL on more than half the rows.*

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

`claims` is a pinned file and the same rows on every machine. The other four are a slice of a stream or of a live portal: the same request on another day can return other rows, which is why each dataset's `manifest.json` records the day, the rows and a digest, and why a reading taken on them names the day. Code: `open_data.py::fetch`, `problems`.

## 2. How a source becomes a seeded dataset

```mermaid
flowchart LR
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563
  W["⚪ public source<br/>no account"]:::data --> R["⚙️ reader<br/>typed, keyed"]:::cpu
  R --> C["🛡️ check<br/>keys, floor of rows"]:::cpu
  C --> D[("📄 data/open/NAME<br/>Parquet + manifest")]:::store
  D --> U["⚙️ subset<br/>from the root table"]:::cpu
  U --> B[("🗄️ NAME<br/>source tables")]:::store
  U --> L[("🗄️ NAME_synthetic<br/>empty, described")]:::store
```

- **A reader types what the source leaves as text**: a code stays text (a state is `01`), an amount is a decimal, a date a date, and what the source writes for "not reported" (`NA`, `Exempt`, an empty field) is missing. A key the source does not carry is derived the same way every time.
- **Nothing is written unless every table came back whole**: unique keys, no orphan foreign key, and at least the rows the source held when the registry was written.
- **A subset is cut from the root table**, evenly across its keys, with every row of the other tables that hangs from those (`public_data.subset_under`).
- **The landing tables are provisioned empty and described**, because a launch reads its column descriptions and constraints from the landing table.

## 3. The two flags, one panel per mode

**`seed_emulators.py --open NAME | all`**

```mermaid
flowchart LR
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  A["⚙️ --open housing_es"]:::cpu --> A1[("🗄️ housing_es<br/>+ housing_es_synthetic")]:::store
  B["⚙️ --open all"]:::cpu --> B1[("🗄️ five source datasets<br/>five landing datasets")]:::store
  C["⚙️ no --open"]:::cpu --> C1[("🗄️ fixtures, thelook<br/>as before")]:::store
```

**`--open_rows N`**: the rows of the root table.

```mermaid
flowchart LR
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  A["⚙️ not given"]:::cpu --> A1[("🗄️ the dataset's own count<br/>60 cards, 4,000 beneficiaries")]:::store
  B["⚙️ --open_rows 500"]:::cpu --> B1[("🗄️ 500 root rows<br/>and their children")]:::store
  C["⚙️ --open_rows 0"]:::cpu --> C1[("🗄️ every row<br/>as fetched")]:::store
```

In a relational launch `--num_rows` counts the root table too, and the children follow from the source's own fan-out: the source holds 26,290 payments under 60 cards (§4 has what landed).

## 4. What the new tables score before any change

One five-seed sweep a dataset, `b1_rag` with every column drawn on its own (`generation.row_structure: independent`, the default of the branch these ran on), the three pairs as relational launches. The pairs are counted over every table a launch landed; the last two columns of the table are those of the table named.

![Five datasets, the pairs of columns each source ties together and those lost in what landed: 21 of 21 for payments, 158 of 162 for claims, 57 of 67 for mortgages, 143 of 149 for the energy certificates, 17 of 18 for the accidents](assets/open-data-baseline.png)

*Claim: drawn column by column, every new table loses the dependence its source has. Formally: of the pairs whose Spearman correlation or Cramér's V marks them as dependent in the source, between 85 % and 100 % fail the evaluator's `pair.spearman_delta` or `pair.cramers_v_delta` in what landed, a mean over five seeds. Code: `scripts/local/loop.py::_dependence`.*

<!-- baseline:begin -->
| dataset | root rows asked | table read | its rows landed | rank-dependent pairs lost | category-dependent pairs lost | `table.detection_auc` | rules of the source broken |
|---|---:|---|---:|---:|---:|---:|---:|
| `payments` | 60 | `transactions` | 22,159 to 29,274 | 3.0 of 3 | 18.0 of 18 | 0.9999 | 3.0 of 6 |
| `claims` | 5,000 | `inpatient_claims` | 2,821 to 3,020 | 37.2 of 41 | 120.8 of 121 | 1.0000 | 4.0 of 5 |
| `mortgages` | 5,000 | `applications` | 5,000 | 35.4 of 42 | 21.6 of 25 | 0.9987 | 71.2 of 120 |
| `housing_es` | 5,000 | `certificates` | 5,000 | 72.8 of 75 | 69.8 of 74 | 0.9995 | 37.0 of 63 |
| `accidents_es` | 2,500 | `people` | 5,753 to 5,854 | 0.0 of 0 | 17.2 of 18 | 0.9509 | 3.0 of 3 |
<!-- baseline:end -->

- **The first tables' finding holds on all five.** [The loop's baseline](2026-12-03-local-inner-loop-baseline.md) found it on a catalogue and on taxi trips; here it is 21 of 21 pairs on the payments and 57 of 67 on the mortgage applications, the table that keeps the most.
- **A classifier tells the two sides apart on every table**: an AUC of 0.95 for the people of an accident, 11 columns of few values each, and of 0.998 or more for the other four tables named.
- **The rules of the source that hold within a row break in what landed**: 37 of 63 on the certificates, 71 of 120 on the applications. These are what `scripts/local/row_checks.py::discover` reads off the source rows: an order between two columns, columns empty on the same rows, a value that fixes another, a calendar part of a timestamp.
- **A child table's rows are drawn, not asked for.** 60 cards landed between 22,159 and 29,274 payments over the five seeds, and 36,386 in the launch below; the source holds 26,290 under its 60 cards.
- **What this is for.** It is the reading to compare against: an engine change is judged on these tables with `loop.py sweep` and `loop.py compare` against the sweeps named in the script. No sweep with another row structure is in this document.

The three relational pairs, launched once more and read back with `peek.py fk` on their model:

<!-- keys:begin -->
| dataset | model | root rows asked | rows landed | rows breaking a key |
|---|---|---:|---|---:|
| `payments` | `open_payments.yaml` | 60 | `cards` 60, `transactions` 36,386 | 0 |
| `claims` | `open_claims.yaml` | 5,000 | `beneficiaries` 5,000, `inpatient_claims` 2,832, `outpatient_claims` 33,686 | 0 |
| `accidents_es` | `open_accidents_es.yaml` | 2,500 | `accidents` 2,500, `people` 5,938 | 0 |
<!-- keys:end -->

Every landed key is unique and every child row has its parent, on the three pairs.

## 5. Acceptance

Falsifiable with what exists today, on a Mac (`docs/LOCAL_STACK.md` §4):

1. `open_data.py fetch all`, then `check`: nine tables with the rows of §1 for `claims`, at least each dataset's floor for the others, and no problem.
2. `stack.sh seed --open all`: `peek.py tables` lists each source table with its subset's rows and each landing table empty; `peek.py schema housing_es_synthetic.certificates` shows the descriptions.
3. `loop.py run` on one table of each dataset lands and is scored; after a relational launch of a pair, `peek.py fk` on its model exits 0.
4. No file under `data/` and no row of `housing_es` or `mortgages` is in a commit.

## 6. Figure and evidence provenance

```bash
uv run --no-sync python3 scripts/doc/make_open_data_figures.py           # the figures, with the palette check
uv run --no-sync python3 scripts/doc/make_open_data_figures.py --table   # the tables above
```

Every number is in the script's `MEASURED` block. Raw evidence: `data/open/<name>/manifest.json` and `runs/local_loop/_sweeps/<SWEEP>/sweep.json` (local, gitignored). Palette: blue for the source or text columns, orange for what is lost or instants, aqua and purple for two more kinds of column; the OKLab separation of every touching pair is checked on each run.

| Figure | File | Content |
|---|---|---|
| Tables | `assets/open-data-tables.png` | columns by kind and empty cells per table, MEASURED on the fetch of 2026-12-04 |
| Baseline | `assets/open-data-baseline.png` | pairs tied together in the source and lost in what landed, MEASURED, five seeds a dataset at commit `8113fb0` |

Sources, retrieved 2026-12-04: [IBM TabFormer](https://github.com/IBM/TabFormer) (Padhi et al., "Tabular Transformers for Modeling Multivariate Time Series", [ICASSP 2021](https://arxiv.org/abs/2011.01843)); [CMS DE-SynPUF](https://www.cms.gov/data-research/statistics-trends-and-reports/medicare-claims-synthetic-public-use-files); [HMDA data browser](https://ffiec.cfpb.gov/data-browser/); [Certificats d'eficiència energètica d'edificis](https://analisi.transparenciacatalunya.cat/d/j6ii-t3w2), Generalitat de Catalunya, ICAEN; [Accidentes de tráfico de la Ciudad de Madrid](https://datos.madrid.es/portal/site/egob), Ayuntamiento de Madrid. Each source's terms: `open_data.py list`.
