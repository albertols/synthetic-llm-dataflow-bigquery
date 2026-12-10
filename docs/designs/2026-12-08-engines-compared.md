# Four engines on five open datasets: what each keeps, what it costs, and what the judges miss

**Status:** EVIDENCE, measured on the local stack from 2026-12-05 to 2026-12-08. No engine code changes with this document; each engine's own branch carries its change.
**Companions:** the datasets: [open data for the loop](2026-12-04-open-data-for-the-loop.md) · the evaluator reading the engine's routes: [ADR 0051](../adr/0051-column-routes-on-record.md) · on their own branches: `b1_rag`'s model requests (ADR 0050), `b2_library`'s copula (ADR 0049, revised), `b3_diffusion` (ADR 0052), `b4_great` (ADR 0053) · commands: [`docs/LOCAL_STACK.md`](../LOCAL_STACK.md) §8.

## 1. Evidence

Four engines generated the same five open datasets, five seeds each, on the same machine, and two judges scored what landed: the evaluator (`sdfb-eval`, as the loop runs it) and an independent check written for this comparison, which imports no code of the engines or of the evaluator.

| Engine | How a row is made | Code measured |
|---|---|---|
| `b1_rag` | each column from its measured profile; columns the source ties together drawn together (ADR 0048); text from a pool the model writes once | master (`0.11.0`), sweeps of 2026-12-05 |
| `b2_library`, copula | each column through its whole sorted sample, tied by a Gaussian copula fitted in-house; text from the same pool | its branch (ADR 0049 revised), 2026-12-07 |
| `b2_library`, empirical | the same marginals, each column on its own: the mode the copula replaces as default | the same branch, 2026-12-07 |
| `b3_diffusion` | a small denoising diffusion model of the whole row ([Kotelnikov et al., ICML 2023](https://arxiv.org/abs/2209.15421)) fitted in each worker, emitting its own values | its branch (ADR 0052), 2026-12-07 |
| `b4_great` | a small language model fine-tuned on rows written as "column is value" sentences ([Borisov et al., ICLR 2023](https://arxiv.org/abs/2210.06280)), sampled and parsed | its branch (ADR 0053), local only, 2026-12-07 |

```mermaid
flowchart LR
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563
  S[("🗄️ source<br/>reference rows")]:::store
  P["⚙️ profile<br/>per column"]:::cpu
  B1["🎲 b1_rag<br/>groups drawn together"]:::cpu
  B2["🎲 b2_library<br/>copula over marginals"]:::cpu
  B3["⚙️ b3_diffusion<br/>fit, then sample rows"]:::cpu
  B4["🧠 b4_great<br/>fine-tune, write rows"]:::gpu
  T["🧠 text pool<br/>written once"]:::gpu
  L[("🗄️ landed rows")]:::store
  S --> P --> B1 --> L
  P --> B2 --> L
  S --> B3 --> L
  S --> B4 --> L
  T --> B1
  T --> B2
  T --> B3
```

`b1`, `b2` and `b3` share the keys, the foreign keys and the model-written text (the pool); they differ in how the other columns of a row are drawn together. `b4` writes the columns it can parse back and leaves the rest, constants included, to `b2_library`'s samplers.

Sweeps (`runs/local_loop/_sweeps/<SWEEP>/`, local and gitignored), five seeds at 5,000 root rows (60 cards; 2,500 accidents), Gemma 4 E4B for model-written text: `*-b1_rag-b1-master`, `*-b2_library-b2v2-copula`, `*-b2_library-b2v2-empirical`, `*-b3_diffusion-b3-fixed`, `*-people-b4_great-b4`; b4's other launches are named in §6.

The independent check (first seed of each sweep, exported rows only):

- **pairs**: a pair of columns is *tied* in the source when its strength is at least 0.30 (Spearman's rho for two numbers, Cramér's V for two categories, a rank correlation ratio for one of each) and *lost* when what landed keeps less than half of it; up to 45 columns a table, the fullest first;
- **each column on its own**: total variation over the values of a column with at most 50 of them (NULL one of them), the Kolmogorov-Smirnov statistic plus the change in NULL share for a number or instant with more; a column is off at 0.10;
- **utility**: a gradient-boosted model of one target trained on 70 % of each side's rows and scored on the source's other 30 % ("train on synthetic, test on real", [Esteban et al., 2017](https://arxiv.org/abs/1706.02633));
- **rows**: exact copies against the source, duplicates, NULL blocks, and each dataset's own rules read from what the columns mean.

## 2. What a source ties together, and what each engine keeps

![Four panels, one per dataset: the share of the source's tied pairs each engine keeps; b3 keeps the most, b2 empirical keeps none](assets/engines-dependence.png)

*Claim: counted over every pair, `b3_diffusion` keeps the most of what a source ties together. Formally: of 258 tied pairs in the mortgage applications it loses 100 where `b1_rag` loses 211 and the copula 189; of 230 in the energy certificates, 13 against 104 and 66. On the claims' beneficiaries `b1` and the copula keep all 93, `b3` loses 8. `b2`'s empirical mode loses every tied pair on every table, as designed.*

The evaluator reads the same launches more kindly: on the mortgage applications it counts `b1` losing 6.6 of 42 rank-dependent pairs and 2.6 of 25 category-dependent ones. It is not wrong about those pairs; it grades every pair among 20 columns only, chosen by an entropy proxy that favours columns with ten or more distinct values (`context/plan.py::select_pairs`, `pair_max_columns: 20`). The mortgage applications tie 248 pairs of category columns, and none of them has both its columns among the evaluator's 20 (for 230, neither column is): 36 of the 40 columns in those pairs hold two to nine values (how an application was submitted and paid, the automated underwriting system, the decision itself, the manufactured-home fields, the co-applicant's "observed" flags). So on wide tables the evaluator's dependence figure is a view of a fifth of the columns, and not of the fifth where the ties are.

## 3. Column by column, the engines are close

![Two panels, mortgages and housing: each engine's mean distance of a column to its source against the tied pairs it loses; the engines sit close on the first axis and far apart on the second](assets/engines-tradeoff.png)

*Claim: column by column the engines are close; the pairs separate them. Formally: on the mortgage applications 2 or 3 of 100 columns are off for every engine (mean distance 0.017 to 0.022); on the certificates 5 to 7 of 68 (`b1` 0.043, `b3` 0.058, the copula 0.064). The tied pairs lost range from 13 to 230 on the same table.*

The evaluator's count of failing column metrics says otherwise on the certificates (`b1` 71, `b3` 110), and that difference is mostly not in the data. Since ADR 0051 the evaluator plans a table from the engine's own record: a column the engine routes to the model pool is scored as text. The three engines planned the same table three ways: 5 text columns for `b1`, 9 for `b2`, none for `b3`, which records no plan, so its pooled columns were scored as categories and failed category adherence. The repository's evaluation report on the same runs (`runs/evaluation_reports/local-engines-20261208/`, local) found the same effect for `b2` on the claims and the payments: `b2`'s record names its long code columns as model-pool columns, its plan reads them as text and leaves them out of the pair grid (208 category pairs graded for `b1` and `b3` on the claims, 77 for `b2`). `b1` against `b3` compares on every table but the certificates; `b2` compares cleanly with them on the claims' beneficiaries and the mortgage applications only, which is why its high `pair_trend_score` on the payments (0.970 against 0.677) does not rank it.

## 4. Telling the rows apart, and using them

![pMSE ratio per dataset and engine on a log scale; every engine sits 15 to 550 times above the value of a second source sample on the wide tables, and near 1 on the accidents' people](assets/engines-detection.png)

*Claim: every engine is still easy to tell from its source on the wide tables. Formally: `table.pmse_ratio` ([Snoke et al., 2018](https://doi.org/10.1111/rssa.12358)) is 15 to 32 on the claims, the mortgage applications and the certificates for every engine, 150 to 550 on the payments, and about 1 on the accidents' people (b4 aside); `table.detection_auc` ([Lopez-Paz & Oquab, 2017](https://arxiv.org/abs/1610.06545)) is 0.96 to 1.00 on the three wide tables for all.*

A model trained on the landed rows and scored on held-out source rows tells the same story as §2:

<!-- utility:begin -->
| dataset | target | trained on the source | b1_rag | b2_library, copula | b2_library, empirical | b3_diffusion |
|---|---|---:|---:|---:|---:|---:|
| mortgages | `action_taken` | 0.968 | 0.767 | 0.659 | 0.531 | 0.905 |
| housing | `qualificaci_de_consum_d` | 0.931 | 0.561 | 0.725 | 0.491 | 0.728 |
<!-- utility:end -->

A lender's decision is predicted from `b3`'s rows almost as well as from real ones (0.905 against 0.968); from `b1`'s, 0.767. A certificate's rating letter depends on the energy figures beside it, a category tied to numbers; `b1` draws those apart (0.561), the copula and `b3` keep part of the tie (0.725, 0.728).

## 5. What a launch costs

![Launch seconds per dataset and engine on a log scale: b2 is the cheapest everywhere, b1 and b3 pay for their text pool, b4 takes thousands of seconds](assets/engines-cost.png)

*Claim: `b2_library` is the cheapest launch; `b4_great` is one to two orders of magnitude slower. Formally: 20 to 76 s for `b2` against 33 to 381 s for `b1` (which builds its text pool on the certificates and the accidents) and 57 to 141 s for `b3`; `b4` took 3,204 s on the accidents and 9,523 s on the claims, with a peak of 15 GB.*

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

Read the column-metric counts within an engine only (§3). The rules within a row (ADR 0051 D3) separate the engines the other way round from the pairs: on the mortgage applications the copula breaks 38 of 121, `b1` 61.8, `b3` 80.2. Those rules are exact ("this code determines that one"); a model that learns the joint distribution keeps the tie in strength and still breaks it on a share of rows, where `b1`'s derived columns and the copula's ranks keep it on most.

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

With 82 million parameters, 1,024 tokens of context and a fit cut at 900 s on the CPU (the local model server holds the Apple GPU), `b4` writes valid rows on tables of up to about ten columns. On 29 columns most sentences name a column twice (17,531 of 21,411 on the first claims seed); on 64, none parses. Its launches report success all the same: a table that lands 2 % of the rows asked is a warning (`row_projection_shortfall`), not a failure, and its detection AUC of 0.641 on the claims is a classifier's reading of 49 rows, not a result.

On the accidents' people, where it does write rows, one column decides its pMSE of 204: `positiva_droga` is NULL on 99.7 % of the source rows and `True` on the others, so the profiler calls it a constant; `b4` leaves constants to `b2_library`, whose post-hoc clamp on master copies the value over the NULLs. Every landed row says `True`. That is `b2_library`'s defect, fixed on its branch (a NULL drawn for a constant stays NULL) and still on master, which `b4`'s branch is based on.

## 7. At scale

One launch of 100,000 rows of each wide table, the source seeded whole (135,608 mortgage applications, 150,950 certificates), and `b1_rag` at #39 on the certificates as well; then the payments at 500 cards against the sweeps' 60. The evaluator reads a uniform sample of 30,000 rows a side (`loop.py run --fresh --source_rows 0 --num_rows 100000 --eval_rows 30000`), a closed sample of 200 cards a side on the payments (`--eval_roots 200`), so `table.pmse_ratio`, which grows with the rows it is computed on, is left out. Runs: `runs/local_loop/20261208T*-big100k-*` and `*-big500cards-*`, 2026-12-08, Gemma 4 E4B.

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

- **Every launch landed the 100,000 rows asked**, within eight minutes and 1.6 GB on this machine. On the mortgages, where `b1_rag` asks the model nothing, twenty times the rows cost it 1.6 times its launch; `b3_diffusion` 2.4 times; `b2_library` 3.9 times, from the cheapest start. On the certificates only #39's two launches built their pools cold, and the ratio is 1.7. The other certificates launches put back the pools their sweeps had stored (`--keep_pools`), so their seconds are not a cold launch's and are not compared.
- **The readings keep the order of §2 and §4.** Every engine is still told apart from its source (detection AUC 0.998 to 1.000). The copula keeps the rank-dependent pairs of the mortgages best (3 lost of 40); `b1_rag` and `b3_diffusion` lose 12 of 44, `b1_rag` more than at 5,000 rows (6.6 of 41.6; `b3_diffusion` 9.8 of 42, the copula 3.0 of 38); one run each on a larger sample, so a direction to confirm, not a result.
- **The model-written columns are where size shows** (the figure). `b1_rag` at master draws each from a pool of at most 512 values (`free_text.free_text_pool_max`): the street address lands 512 distinct values against 52,861 in the source, each on about 195 rows, and at a million rows it would be about 1,950. On the short codes the pool holds about as many values as the source and the commonest value keeps its share, except the house number (3.7 % in the source, 0.2 % landed: a pool is uniform). #39 draws those short codes from the source instead (its `free_text.code_max_mean_len`), and the house number's commonest share comes back (3.9 %); its street address stops at 512 like master's.
- **`b2_library` writes these columns by their shape, one value a row** (§9): 100,000 street addresses for 100,000 rows, 9,814 floors against 565, and, among the columns `b1_rag` samples from the source's own values, 99,164 town names against 958. Where it does not invent it collapses: 32 doors against 510.
- **The payments at 500 cards** land 204,903 to 226,327 payments in under two minutes: 410 a card for `b1_rag`, 425 for the copula and 453 for `b3_diffusion`, against 439 in the source. On `b3_diffusion`'s tables `peek.py fk` finds no duplicate key and no orphan. Their evaluation needed two fixes on this branch: the closed sample's export no longer joins (the emulator never finished it), and the evaluator now measures the edges of a closed sample, which it had left out as a sample. With both, one more `b1_rag` launch at 500 cards reads no orphan, a fan-out distribution 0.025 from the source's (total variation) and every kept card with its payments. Its one warning, a mean fan-out 0.946 of the source's, compares two different samples of 200 cards and is within their noise: the key check (the fk/pk prompt's local variant, run on the whole tables) counts 443 payments a card against 439 in the source, with no duplicate key and no orphan.
- `b3_diffusion` records no plan, so the loop cannot tell which of its columns the model wrote, and it has no row in the table below.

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

**What this machine could not do.** Every failure was the emulators', after the launch had landed:

<!-- limits:begin -->
| Size | What failed |
|---|---|
| a million rows of a wide table | the GCS emulator broke the load file's resumable upload at about 1.17 GB |
| 300,000 rows | the mortgages: the same upload; the certificates: the BigQuery emulator's SQLite ran out of memory on a query over the landed table |
| 100,000 rows, evaluated whole | the export's sample query over the whole seeded source (68 to 100 columns) ran SQLite out of memory; a 30,000-row sample a side (`--eval_rows`) passes |
| 2,300 cards (1,009,974 payments landed), then 500 cards | the closed sample's join of the payments to the kept cards: the emulator ran it row by row and dropped the connection, after 18 minutes at 500 cards. Fixed on this branch: a child is read by lists of its parent's kept keys, 45 to 58 s at 500 cards |
<!-- limits:end -->

## 8. What the judges got right, and what they missed

| Finding | Evaluator | Independent check | Verdict |
|---|---|---|---|
| `b2` empirical keeps no tie between columns | `pair_trend_score` 0.64 to 0.85 on the four tables with tied pairs; 35.8 of 42 to 73.8 of 75 rank-dependent pairs lost | every tied pair lost | **agrees** |
| `b3` keeps more of the pairs than `b1` on wide tables | not visible: 20 columns graded, few low-cardinality codes among them | 100 against 211 lost (mortgages), 13 against 104 (certificates) | **blind spot**: the 20-column pair view |
| `b3` fails more column metrics than `b1` on the certificates | 110 against 71 | 6 against 5 columns off, distances 0.058 against 0.043 | **false alarm** across engines: three engines, three plans of one table |
| `b4` writes `True` over 99.7 % NULLs | `pmse_ratio` 204 (fails); `detection_auc` 0.68 (passes) | a column off by 1.0; 4 of 9 columns off | **agrees** on pMSE; **blind spot** of the detection AUC: scikit-learn's gradient boosting gives a categorical feature with one known value and NULLs no split at all ([categorical support](https://scikit-learn.org/stable/modules/ensemble.html#categorical-features-support)): AUC 0.5 where the same column as a number reads 0.999 |
| `b4` landed 95 of 5,000 beneficiaries | success with a warning; its detection AUC reads 0.64 on 49 rows | 1.9 % of the rows asked | **blind spot**: no reading compares rows landed with rows asked |
| `b2` invents values in long code columns (payments: one code column lands about 88 times its source's distinct values) | report F-009: `column.novelty_mass` fails on 87 of 89 text-planned columns; rules from a code to its label broken on every row | `b2`'s transactions columns sit at mean distance 0.37 (5 of 10 off), against 0.17 for `b1` and 0.19 for `b3` | **agrees**; and a **blind spot of the check**: its pairs leave out text columns with more than 50 values, so it never saw those ties |
| `b3` and `b2` copy individual numeric values of the reference sample (mortgages, certificates) | report F-017 and F-018: `field.value_memorization_lift` fails on 14 to 17 of 79 numeric columns; up to 270 for `b3` | values found only in the reference sample land about four times as often as in a fresh source sample for `b3` on the mortgages (twice on the certificates); at that baseline for `b2`; never for `b1`, whose rare-value floor holds | **agrees** for `b3`; **not confirmed** for `b2` on the check's columns (500 or more distinct values) |
| Orphans and fan-out of the payments at 500 cards | every relationship metric `not_evaluated`: the evaluator read the closed sample of 200 cards as a 40 % row sample | `peek.py fk` on `b3`'s tables: no duplicate key, no orphan | **blind spot** of the loop and the evaluator together, closed on this branch: the fixture marks a closed sample and the relational pass reads its edges as whole (then, for `b1`: no orphan, fan-out 0.025 from the source's), which agrees with the key check; its mean fan-out ratio on a closed sample (0.946, a warning) is **a false alarm** of two samples of 200 roots, noisier than the 5 % warn |
| No copy of a source row | `row.exact_match_rate` 0 everywhere | no landed row equal to a reference row on the wide tables; on the accidents' people 63 % to 69 % are (`b1`, the copula, `b3`), against 85 % of held-out source rows | **agrees**: a nine-column table of codes repeats itself; the held-out baseline says so |

## 9. What follows

**Defaults.** `b2_library`'s copula as its default (its branch) is confirmed on all five datasets: the empirical mode loses every tie and wins nothing. `b1_rag`'s model-request defaults (ADR 0050, its branch) were measured separately and change no reading on these datasets; this document moves no default.

**`b1_rag`, by what each change is expected to buy:**

1. *Ties among low-cardinality codes* (mortgages: 208 of 248 category pairs lost). The row structure groups columns by measured dependence (ADR 0048); codes of two to nine values that tie in large cliques need to be drawn together as one group, or through a copula over their codes as `b2` does, which keeps 63 of the 248, or learned jointly as `b3` does, which keeps 148.
2. *A category tied to numbers* (certificates: 77 of 136 such pairs lost; the rating letter predicted at 0.561 against 0.931). Numbers drawn given the category's bucket would carry the rating letter into the energy figures.
3. *Utility*: the two changes above are what the 0.767 → 0.905 gap to `b3` on the mortgage decision measures.
4. *Repeats at scale*: a pool never grows with the rows (§7: the street address lands 512 values, each about 195 times, at 100,000 rows). A pool target that grows with the rows, up to a cap, is the change; what each step costs is known in kind: a pool of 1,000 instead of 512 took about twice the pool time for the same variety per value (measured on `b1_rag`'s model-request branch).

**The evaluator:**

1. The detection AUC sees a NULL-rate change in a one-value categorical column (a fix on this branch: such a column enters the classifier as a number).
2. A reading of rows landed against rows asked, so a launch that lands 2 % of them cannot read as a good one.
3. Comparing engines: the GUI's engines-side-by-side view and `loop.py compare` say when two runs were planned differently (column kinds or `encoding_plan_digest`), and `b3_diffusion` and `b4_great` record their plan (`plan_columns`), so a pooled column is text for every engine.
4. The pair view on wide tables: `sdfb-eval --pair_max_columns` already widens it (20 by default), but the loop does not forward it, and its ranking leaves the low-cardinality codes out; forwarding the option (with the sweeps recording it, since it changes what is counted) and ranking the codes in are the change.
5. On a closed sample, `relationship.fanout_mean_ratio` compares two independent samples of roots: its band needs their noise (about 6.5 % at 200 roots a side, above its 5 % warn), which the metric has no floor for today.

**`b2_library`** (from the evaluation report, checked above, and its code read by the repository's `evaluation-interpreter`): a string column above 50 distinct values is free text by a fixed threshold (`_CATEGORICAL_MAX_CATEGORIES = 50` in `b2_library/fidelity.py`), and one with an identifier-like shape is then written by that shape, one value a row, never from the pool (`freetext.py::_generate_fill`). At 5,000 rows that reads as invented codes; at 100,000 it is a value a row (§7). `b1_rag`'s closed-vocabulary routing is the cure. Its NULL patterns are capped at 64 (`frame.py`), the likely reason the claims' inpatient rows read `row.null_pattern_tvd` 0.75. Reference values can come back verbatim because the rare-value spread is not applied to non-integer draws (`backends.py`); the check above did not see it on columns of 500 or more values, the evaluator's lift did on others.

**`b3_diffusion`**: it decodes numbers onto values of the reference sample, so rare values are replayed (above): the decoder snaps to a value one sample row holds whenever its neighbour in the sorted sample is tied (`encoding.py`), so snapping only to values tied on at least ten rows, as `b1_rag`'s floor does, closes it. Its text routing is `b2_library`'s profiler with a closed-vocabulary step of its own, not `b1_rag`'s, so `b1_rag`'s free-text knobs do not reach it. It records no plan (§3), and it breaks the order of the claims' dates on 15 % of rows where `b1` and `b2` derive one date from the other: the shared relation derivation (ADR 0048) applied after sampling.

**`b4_great`**: a larger base model, a GPU fit and a longer one are the levers its ADR names; on this machine it stays a narrow-table engine, and its yield and rows landed are now part of its readings.

## 10. Acceptance

1. `make_engines_compared_figures.py` regenerates the five figures, and `--doc` rewrites the six tables between their markers with no change to this file.
2. Every number above is in that script's `MEASURED` block; nothing in this document is a reading typed by hand.
3. No row of `housing_es` or `mortgages`, and no file under `runs/` or `data/`, is in a commit; the check reads exported rows on this machine and only counts leave it.

## 11. Figure and evidence provenance

```bash
uv run --no-sync python3 scripts/doc/make_engines_compared_figures.py           # the figures, with the palette check
uv run --no-sync python3 scripts/doc/make_engines_compared_figures.py --doc     # the tables above, written between their markers
```

Every number is in the script's `MEASURED` block: the loop's scoreboards (`runs/local_loop/<RUN>/scoreboard.json`) and the independent check's counts, both local and gitignored. Palette: one hue per engine in a fixed order (blue `b1_rag`, aqua the copula, light grey the empirical mode, purple `b3_diffusion`, orange `b4_great`); the OKLab separation of neighbours is checked on each run, and every figure names the engines.

| Figure | File | Content |
|---|---|---|
| Dependence | `assets/engines-dependence.png` | tied pairs kept per engine and dataset, independent check, first seed |
| Trade-off | `assets/engines-tradeoff.png` | mean distance per column against tied pairs lost, mortgages and certificates |
| Detection | `assets/engines-detection.png` | `table.pmse_ratio` per engine and dataset, mean of five seeds |
| Cost | `assets/engines-cost.png` | launch seconds per engine and dataset, mean of the runs |
| Spread | `assets/engines-spread.png` | distinct values of each model-written column of the certificates, source against 100,000 rows landed |

Sources, retrieved 2026-12-08: [Kotelnikov et al., "TabDDPM: Modelling Tabular Data with Diffusion Models", ICML 2023](https://arxiv.org/abs/2209.15421); [Borisov et al., "Language Models are Realistic Tabular Data Generators", ICLR 2023](https://arxiv.org/abs/2210.06280); [Lopez-Paz & Oquab, "Revisiting Classifier Two-Sample Tests", ICLR 2017](https://arxiv.org/abs/1610.06545); [Snoke et al., "General and specific utility measures for synthetic data", JRSS A 2018](https://doi.org/10.1111/rssa.12358); [Esteban et al., "Real-valued (Medical) Time Series Generation with Recurrent Conditional GANs", 2017](https://arxiv.org/abs/1706.02633); [scikit-learn, histogram-based gradient boosting, categorical features support](https://scikit-learn.org/stable/modules/ensemble.html#categorical-features-support).
