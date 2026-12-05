# ADR 0048 — The columns of a row are drawn together: a Gaussian copula over the engine's own marginals, and the columns that are a function of others computed instead of drawn (`generation.row_structure`)

**Status:** ACCEPTED on the local loop (2026-12-03). **The default since 2026-12-04** ([revision below](#revision-2026-12-04-the-three-keys-are-the-defaults)): `coupled`, with the value floor and the closed code lists. Unit and engine tests are green and the loop's before and after are in the design document. **Not yet run on Dataflow**: the Dataflow acceptance below now decides whether the default stays.
**Evidence:** [`docs/designs/2026-12-03-row-coherent-sampling.md`](../designs/2026-12-03-row-coherent-sampling.md) (the loop's readings before and after, per scenario), on top of [the baseline](../designs/2026-12-03-local-inner-loop-baseline.md).
**Extends:** [ADR 0013](0013-distribution-estimator-spine.md) — the spine it promised "conditionals" and "simple joints" for; the LLM is still called O(1) times per run · [ADR 0025](0025-marginal-fidelity-by-construction.md) — every marginal it fixed stays as it is; one of its interim choices, the temporal blend, is replaced under the new key (D4) · [ADR 0026](0026-measurement-first-mask-integrity.md) — the source-value floor it applies to integer columns reaches categories and decimals (D6).
**Keeps:** [ADR 0023](0023-source-domain-pool-rejection.md) / [ADR 0028](0028-constraint-router-relational-plan.md) (no reference row is replayed; routed and identifier columns keep their draw) · [ADR 0031](0031-joint-fk-key-draws.md), [0036](0036-parent-driven-fanout-generation.md), [0037](0037-multi-parent-children.md), [0046](0046-driving-key-candidate-keys.md) (key columns are not touched) · [ADR 0034](0034-generation-throughput-single-barrier-shared-engines.md) (fitted state is read-only; one engine serves many threads) · [ADR 0043](0043-generator-config.md) (four catalogued keys; three are the defaults since the revision, and the golden rows are compared under master's values).

## Context

`b1_rag` profiled each column of the reference sample and drew each one from its own marginal. A deployment's evaluations showed what that costs, on every table measured: of the column pairs that depend on each other in the source, between 86 % and 100 % were lost and none was invented, the signature of independent draws and of nothing else. The strongest of the lost pairs were not statistical tendencies but definitions: one instant stored at three granularities, one amount in two units, a code and the code it rolls up to. The NULLs of a block of optional columns, all present or all absent in the source, landed in every combination.

The local loop ([ADR 0047](0047-local-macos-inference-and-emulators.md) D12) reproduces it on public data: every rank-dependent pair lost in four scenarios out of four, a pickup after its drop-off on half the rows, four columns that are NULL together split on one row in eight.

Three more defects stand in the way of any fix that only couples columns, and the same evaluations name them:

- **A timestamp is smeared over its range.** Half of each temporal draw was uniform over the column's range and the other half an observed instant with a jitter a quarter of the range wide. A day that holds four source rows in ten landed three in a hundred.
- **A code list of more than 50 values is replaced.** Above 50 distinct values a string column left the categorical route and was grown from its shape, one new code per row.
- **Rare values come back as they are.** A category one source row holds is emitted at its observed share; a decimal amount the sample holds twice is emitted exactly.

What the literature offers, read for this decision (2026-12-02; claims verified against their sources):

- No generator keeps functional dependencies on its own. CTGAN, TVAE and CTAB-GAN+ kept none of 136 and none of 32 in [Umesh et al. 2024](https://arxiv.org/abs/2409.17684); the fix that works is to generate the independent columns and rebuild the dependent ones from rules ([Umesh et al. 2025](https://arxiv.org/abs/2507.19211)).
- Rules alone do not restore correlation: in [TabKG 2026](https://arxiv.org/abs/2605.26823) rule consistency rose 26 to 43 points while pairwise-correlation similarity fell. The two are separate mechanisms.
- A Gaussian copula over empirical marginals is the cheapest joint sampler that is fitted once and sampled in bulk: in [NPGC 2026](https://arxiv.org/abs/2604.04195) it scored 0.939 on pair trends against 0.872 for CTGAN, fitting in under a second against minutes.
- A language model can propose which columns depend on which in a constant number of calls, and must not be believed without a check on data (TabKG; [PromptBN 2025](https://arxiv.org/abs/2511.00574)). Every published result used a hosted model.

## Decision

```mermaid
flowchart LR
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563
  R[("🗄️ reference<br/>sample")]:::store --> S["⚙️ scores<br/>one latent per column"]:::cpu
  R --> D["⚙️ relations<br/>read off the rows"]:::cpu
  L["🧠 model<br/>one call per table"]:::gpu -. "candidates" .-> V["🛡️ verify<br/>on the rows"]:::cpu
  V --> D
  S --> C["⚙️ copula<br/>one correlation matrix"]:::cpu
  D --> P["⚪ row plan"]:::data
  C --> P
  P --> U["🎲 coupled uniforms<br/>per batch"]:::cpu
  U --> M["🎲 the column's<br/>own inverse CDF"]:::cpu
  M --> X["⚙️ derived columns<br/>computed"]:::cpu
```

### D1 — one opt-in key, and the default is every release before it

`generation.row_structure` takes `independent` (default) or `coupled`. With the default no plan is fitted and every draw is the one it was: the frozen golden rows hold unchanged. The key is a file key (`--config_uri`), not a flag. It is opt-in because it changes every generated row of `b1_rag`, and because its evidence is a laptop's.

*Revised 2026-12-04: `coupled` is the default, and `independent` fits no plan as before. See the revision.*

### D2 — a Gaussian copula over the engine's own marginals

By Sklar's theorem a joint distribution is its marginals and a copula ([Nelsen 2006](https://doi.org/10.1007/0-387-28678-0)). The engine keeps its marginals, the ones ADR 0025 fixed, and replaces the independence copula by a Gaussian one ([Patki, Wedge and Veeramachaneni 2016](https://doi.org/10.1109/DSAA.2016.49)), fitted once in `setup()`:

- each reference value becomes a normal score through its own column's CDF; the correlation matrix of the scores is repaired to a valid one and factored (`sdfb_core/engines/joint/coupling.py`);
- a batch draws correlated normals, maps them to uniforms, and each column's sampler turns its uniform into a value through the inverse CDF it already had (`ColumnSampler.sample_coupled`).

Four things make it work on a warehouse table, each measured on the loop:

| What | Why |
|---|---|
| **A category or a run of ties scores the mean of a normal over its interval**, and the fit divides out what that loses ([Olsson, Drasgow and Dorans 1982](https://doi.org/10.1007/BF02294164)) | a discrete column's scores vary less than its latent; uncorrected, a column that is a function of another came back agreeing with it on four rows in five |
| **Columns NULL on exactly the same reference rows share one latent** | they are then NULL together by construction, not by correlation |
| **A numeric column's dominant value gets a latent of its own** | "the tip is zero on every cash trip" and "the tip follows the fare" cannot both live in one latent |
| **A category column with no order of its own is ordered along the latent it explains best** (optimal scaling, [Gifi 1990](https://www.wiley.com/en-us/shop/general-introductory-statistics/nonlinear-multivariate-analysis-p-9780471926207)) | a latent carries dependence along one line; a zone ordered by frequency moves with nothing |

The fitted state is a k-by-k matrix and each column's own sample. No reference row is kept as a row, and none is drawn from: unlike a sampler that anchors each generated row on a real one, nothing here can hand a row back.

### D3 — columns that are a function of others are computed, not drawn

A copula keeps how strongly two columns move together; it cannot keep a rule. Two instants a few minutes apart in a range of months correlate to six decimals, and drawn from that copula the second still lands before the first on three rows in ten. So the plan reads four kinds of rule off the reference rows (`sdfb_core/engines/joint/relations.py`) and computes those columns after the draw:

| Kind | Rule | What is still drawn |
|---|---|---|
| lag | `target = base + gap`, for a pair that is ordered **and** whose gap varies far less than either column | the gap, from the observed gaps, coupled like a column |
| sum of parts | `target = sum(parts) + rest`, where `rest` takes few values (an amount the table has no column for) | the rest |
| calendar part | an integer column is the year, month, day or hour of an instant | nothing |
| determines | a category fixes another (a code and its label) | nothing |

A rule is kept when it holds on 99 % of the rows it applies to, so a table that breaks its own rule on a few rows keeps doing so at that rate. `determines` asks for 99.9 %: looked up, a column moves with the rest of the row only through its base, and a fee that followed the pickup zone on 99.3 % of the rows lost two thirds of its correlation with distance when it was looked up instead of coupled.

### D4 — coupled, a temporal column follows its observed instants

The anchored and uniform blend of ADR 0025 was an interim choice, and it is the one marginal that cannot be coupled: a column cannot move with another and be smeared over its range at once. With `coupled`, a temporal column is drawn by inverse transform through its sorted observed instants, as a numeric column is. The age floor (`temporal_max_age_years_b1`) and the sentinel values stay as they are.

### D5 — the model proposes, the data decides

`generation.row_structure_llm: on` asks the model once per table which columns are computed from others (`sdfb_core/engines/joint/propose.py`). It sees the columns a rule can read, their types and descriptions, and the exemplar rows retrieval already picks; it answers in a JSON schema whose only column names are the table's own. Every candidate is then held to the reference rows with the threshold a discovered relation meets, and fills only a column the search found nothing for. A wrong guess costs one check.

The call is made in the pool branch, and the candidates are stored with the free-text pools under a name no column can have; generate workers read them back, so every worker verifies the same candidates and none asks for its own. With no pool store at all the one process asks for itself.

Measured with the self-hosted model of the local stack (Qwen 2.5 7B, guided JSON): two candidates on the taxi table, both correct, both already found by the search. The search found three relations there; the model, one of them twice. This key is kept for what a search cannot afford on a wide table, and is not yet shown to earn its call.

### D6 — two more keys, each a defect of its own

- `free_text.closed_vocabulary_unseen_mass` (default off): a string column stays categorical, whatever its distinct count, when at most this share of the sample's rows hold a value seen once. That share is the Good-Turing estimate of the mass of values not seen yet ([Good 1953](https://doi.org/10.1093/biomet/40.3-4.237)): near 1 for an identifier, near 0 for a code list the sample has saturated.
- `generation.min_value_count` (default 0): a categorical value, or a non-integer number the sample holds twice, is emitted exactly only when at least that many source rows share it. Rare categories are dropped; rare amounts are moved a step of their scale off themselves. It asks the source through the store ADR 0026 already uses, and without one drops only what the sample holds once.

*Revised 2026-12-04: the defaults are `0.01` and `10`. See the revision.*

## Alternatives considered

- **Anchor each generated row on a reference row** and perturb it in rank space (an empirical or Bernstein copula; [Segers, Sibuya and Tsukahara 2017](https://doi.org/10.1016/j.jmva.2016.11.010)). It keeps every kind of dependence, non-monotone ones too, with one dial between copying and independence. It was not built: every generated row would have a source row it came from, which is what the copying tests exist to catch, and the dial would trade them against fidelity run by run. It stays the candidate if the copula's known limit (below) proves to matter.
- **A learned generator for the bulk** (CTGAN, TVAE, a diffusion model, a language model writing rows). The evidence above puts CTGAN below a copula on pairs and at zero on functional dependencies, at minutes of fit per table; row-writing models are ruled out by ADR 0013 at this row count. The library engine explores that side.
- **A dependency-discovery library.** [Desbordante](https://github.com/Desbordante/desbordante-core) finds every kind of rule used here and more; it is AGPL-3.0 and cannot ship in an Apache-2.0 image.
- **Believing the model's proposals**, or letting a vote among its answers stand in for the check. The check is cheap and the data is at hand.
- **Default on.** Every deployment's rows would change on its next launch, on a laptop's evidence. *Taken on 2026-12-04 all the same, for the reason the revision gives.*

## Consequences

- With `coupled`, a launch logs one `row_structure_plan` milestone per table: how many latents, NULL groups and spikes, and each derived column with its rule.
- **Known limit: tails.** A Gaussian copula ties the extremes of two correlated columns together. Where the source's extreme of one column is a data error with an ordinary value in the other, the landed rows pair the extremes, and a linear correlation the outlier had destroyed in the source reappears (the evaluator reads it as an invented Pearson pair; the rank correlation is right).
- **Known limit: a loose order.** An order that holds on every row but whose gap is as wide as the columns is not derived by the search, and the copula breaks it on a few rows in a hundred. A proposal can vouch for it (D5).
- **Known limit: the sample.** Everything is read off the reference sample: a rule the sample does not show, or a code list it has not saturated, is not found.
- The fit is NumPy on the worker's CPU, inside `setup()`: a fraction of a second on the 20-column loop table. Its cost on a table of several hundred columns is not measured.
- `sdfb_core/engines/joint/` imports no engine. `b2_library` can wrap it.
- The evaluation prompt's lever map names the four keys, so an evaluation that finds lost pairs or a split NULL block points at a setting first.

## Acceptance

Falsifiable with what exists today.

On a Mac (`docs/LOCAL_STACK.md` §8), with `config/generator.local.coupled.example.yaml` against the baseline, same table, row count and seed:

1. The dependence block shows fewer than one in four rank-dependent pairs lost, and none invented by rank.
2. Every rule the scoreboard lists is broken on no more rows than the source breaks it, plus half a point.
3. `row.null_pattern_tvd` passes; the copying tests (`row.exact_match_rate`, `row.near_match_rate`, `row.dcr_train_holdout_share`) still pass.
4. No `column.*` metric that passed in the baseline fails.
5. With the default config, `pytest -m "not gpu and not gcp"` is green with the golden rows untouched. *Since the revision: green with the golden rows compared under master's values.*

On Dataflow, before the default moves (*since the revision: for the default to stay*): one launch of a table with known lost pairs, `coupled`, evaluated with `sdfb-eval`: the pair cell's fail share falls, `row.null_pattern_tvd` passes where it failed, no privacy metric regresses, and the generate stage's CPU time per row stays within a quarter of the independent run's.

## Revision 2026-12-04: the three keys are the defaults

**Claim:** a launch with no config file draws the columns of a row together, emits no value fewer than ten source rows share, and keeps a saturated code list categorical.

| Key | Was | Is |
|---|---|---|
| `generation.row_structure` | `independent` | `coupled` |
| `generation.min_value_count` | `0` | `10` |
| `free_text.closed_vocabulary_unseen_mass` | off (`null`) | `0.01` |

`generation.row_structure_llm` stays `off`: on the loop's table the model proposed only what the search had already found (the design document, §3).

**Why now, ahead of the Dataflow acceptance.** The maintainer's decision. None of the three has a flag, so the Composer overlay cannot carry them ([ADR 0043](0043-generator-config.md) R2): an environment that wants them needs a config file on every launch, and the acceptance run is better made on the image as it would ship. The evidence is unchanged and still a laptop's: on the loop's wide table the three together keep nearly every pair whose dependence the independent draws lose, with the copying tests unchanged (the design document, §1, has the readings). What moved is who has to act: a deployment that wants the old rows now sets three keys.

### R1 — Stored caches stay apart

`closed_vocabulary_unseen_mass` shapes three stores (`freetext_pools`, `rag_chunks`, `fk_fanout_stats`), and a cache key was suffixed only when a value left the *current* default: the rows an environment built with the key off would have been served to the new default. A key is now unsuffixed at the value its rows were built under ([ADR 0043](0043-generator-config.md), revision of 2026-12-04). So:

- the first launch at the new defaults **builds its pools, chunks and fan-out measurements again**, under suffixed keys;
- a file that sets the key back to `null` finds the rows stored before;
- pools that the coupled example file built earlier are the ones the default finds (same value, same suffix).

`row_structure` and `min_value_count` shape no store: the plan is fitted after the pools, and the floor acts on the profile.

### R2 — The golden rows are master's, compared under master's values

The pipeline goldens are rows, and a default that moves changes them. Their scenarios run under master's value for each moved key (`sdfb_tests/config_parity.py::MASTERS_VALUES`, which a test ties to the cache-key table). A second test runs them at today's defaults: the two `b1_rag` scenarios land other rows of the same shape, and `b2_library`, which reads none of the three, lands master's.

### R3 — The way back

One key each, in a `config_uri` file (a local path or `gs://`), never in `sdfb_env.yaml`, whose keys become launch parameters and these have none:

```yaml
generation:
  row_structure: independent
  min_value_count: 0
free_text:
  closed_vocabulary_unseen_mass: null
```

In a file `null` now means *off* for the third key: it was the default and is no longer. An environment file that already restates these keys keeps what it says. Locally the file is [`config/generator.local.independent.example.yaml`](../../config/generator.local.independent.example.yaml); the loop's baseline sweeps are measured under it.

### R4 — What a deployment sees on its next launch

- **Every `b1_rag` row changes.** One `row_structure_plan` milestone per table says what was fitted.
- **`categorical_value_floor` and `numeric_value_floor`** say what the floor dropped or moved, and `source=store|sample` says who was asked. With a source-value store that is one more query per categorical column in `setup()`; its cost on Dataflow is not measured.
- **`closed_vocabulary column= distinct= rows=`** names each string column kept categorical. A repeated identifier in a small, saturated table qualifies and is then drawn from its source values: declare the key in the relationship model, or route the column (`route: "llm"`).
- **A narrow table whose columns determine each other** yields more rows that repeat an earlier one whole; the uniqueness step rejects them as before (`row.duplicate`).

If the Dataflow acceptance fails, the three value lines and the two table entries go back in one commit.

