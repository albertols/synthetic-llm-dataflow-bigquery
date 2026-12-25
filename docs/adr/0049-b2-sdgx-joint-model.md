# ADR 0049 — `b2_library` ties the columns of a row together with its own copula; the profiles keep the values

**Status:** Accepted on the local stack (2026-12-03). [Revised on 2026-12-06](#revision-2026-12-06-the-copula-is-our-own-and-the-default): the copula is this repository's own, and it is the default. Not run on Dataflow.
**Evidence:** [the readings of the `sdgx` models](../designs/2026-12-03-b2-sdgx-backend.md), and the tables below. **Full text:** [this record before it was shortened](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/e136210138927a47bbc912933ac8be9edec90c04/docs/adr/0049-b2-sdgx-joint-model.md).
**Amends:** [ADR 0013](0013-distribution-estimator-spine.md). Its `b2_library` fit can now run, and the fitted model does less than that record assumed (D2).
**Follows:** [the backend assessment](../designs/2026-11-16-b2-library-backend-assessment.md). This is its option C, and since the revision also its option B.
**Keeps:** no hosted API ([ADR 0001](0001-no-managed-gcp-services.md)). `sdgx`'s `SingleTableGPT` calls one, and is never built. Marginals by inverse CDF ([ADR 0022](0022-stats-driven-generation.md)). Key columns stay out of the model ([ADR 0031](0031-joint-fk-key-draws.md), [ADR 0036](0036-parent-driven-fanout-generation.md), [ADR 0046](0046-driving-key-candidate-keys.md)).

## Context

`b2_library` was chosen to wrap the open-source [`sdgx`](https://github.com/hitsz-ids/synthetic-data-generator), and it never did. The locked 0.2.0 has no in-memory connector, and the releases that have one declare `numpy<2`. So the NumPy backend drew every table one column at a time. [The local baseline](../designs/2026-12-03-local-inner-loop-baseline.md) shows the cost. Columns that depend on each other in the source are independent in what lands, and columns NULL on the same rows are NULL at chance.

To make the fit run was the smaller part. The assessment found five defects behind it:

- NULL rates were lost.
- CTGAN trained on the GPU that the vLLM server holds.
- Each process fitted its own model, without a seed.
- `similarity` and the temporal quantiles were ignored.
- Reference rows were cached on the worker's disk.

Three probes came before the decision (`sdgx` 0.2.4 with this workspace's numpy, pandas, scipy, scikit-learn and torch):

| Probe | Result |
|---|---|
| The models of `sdgx`, with its `numpy<2` pin replaced | both fit and sample on Python 3.14, numpy 2.3.5 and pandas 3.0.3 |
| The same through `sdgx`'s `Synthesizer`, as the old wrapper did | CTGAN fails on pandas 3's string type unless `future.infer_string` is off for the whole process. Rows are cached under `./.sdgx_cache` and `./.ndarry_cache` |
| The models fitted directly, with `cacher="NoCache"` | no pandas option, no file written |

## Decision

![Under each value of b2_backend, a source of ranks feeds the column profiles, which give the values; only the copula also computes columns](../assets/diagrams/b2-backends.svg)

*The backend decides where in its distribution each value of a row falls. The profile decides the value.*

### D1 — One key chooses the backend

`generation.b2_backend` had three values: `empirical` (default), `sdgx_copula` and `sdgx_ctgan`. The revision changed the values and the default. The constructor flag `use_sdgx` is gone; a test passes `B2LibraryEngine(backend=…)`.

### D2 — The model decides the pairing, the profiles decide the values

A row of the fitted model never lands. Each cell of its sample becomes its position in the model's own distribution of that column. Inside a run of equal values the position is random, so the result is uniform in (0, 1). `EmpiricalBackend.sample_column` then maps it through the column's profile, exactly as it maps the generator's own uniform under `empirical`. That one choice removes the defects:

| Defect behind the old fit | Why it cannot occur |
|---|---|
| NULL rates lost (`sdgx` writes 0 and `'NAN_VALUE'`) | the frame holds no NULL. One column names each row's NULL pattern, and patterns are drawn at the reference rows' own shares |
| `similarity` ignored | the uniform goes through the category table that `similarity` has already re-weighted |
| temporal columns lose their shape | an instant enters the frame as a number and leaves through the profile |
| the model's own marginal is wrong | only the order of its draws is used, so its marginal cancels out |
| ranges, rounding and decimal scale | they are the profile's, as under `empirical` |

As a result, **no marginal, NULL rate or range moves with the backend.**

### D3 — What the model is fitted on

| A column that is | enters the frame as |
|---|---|
| a number or an instant | the normal score of its mid-rank |
| a category | a token for its position in the profile |
| NULL on some rows | nothing of its own: one more column names each row's NULL pattern, so nested NULLs stay nested |
| a missing value | the value of the most similar row, so the model sees no marker that is not data |
| a constant, free text, a list of more than 512 categories, or a key that the engine overwrites | nothing: it is drawn on its own |

### D4 — The fit is direct, in memory, on the CPU and seeded

The backend fits `sdgx`'s model classes itself, not through `Synthesizer`. That drops the pandas option and both caches on disk. CTGAN gets `device="cpu"`. `sdgx` draws from the process-wide generators of numpy and torch, so a lock seeds and restores them around each call. The seed comes from the reference digest, so every worker starts from the same one. The pool branch samples no row, so it fits no model.

### D5 — One override holds the dependency

`sdgx==0.2.4` is in the `library` extra of `sdfb-beam`. `override-dependencies = ["numpy>=2.3.3,<2.5.0"]` at the workspace root replaces its `numpy<2`. That is the range on which pandas 3 and Beam 2.76 already agree. No other locked version moves.

### D6 — A fit that does not happen is said

`b2_backend_fitted` reports the backend, columns, NULL patterns and seconds. `b2_backend_fallback` gives a `reason=`, and the empirical draws then generate the table:

| Reason | Said |
|---|---|
| `sdgx_not_installed`, `sdgx_incompatible` | once per process |
| `sdgx_fit_failed`, `nothing_to_couple` | once per table |

`generation_plan backend=` names what sampled each table.

## Alternatives considered

- **Emit the model's rows.** This is the plain meaning of "wrap `sdgx`". It brings back every defect of D2's table. The model's values would also need their own answer to [ADR 0023](0023-source-domain-pool-rejection.md): is this a source value?
- **Keep `Synthesizer`, with `future.infer_string` off around each call.** That flips a process-wide pandas option per batch, beside other DoFn threads that use pandas.
- **A copula written here** (option B). First left open, because `b2_library` should show what its library can do. The revision chose it.
- **SDV, `copulas` and the original `ctgan`.** Their licence is BUSL-1.1 ([library choice](../../packages/sdfb-core/src/sdfb_core/engines/b2_library/SPIKE_LIBRARY_CHOICE.md)).
- **`SingleTableGPT`.** A hosted LLM API.

## Revision 2026-12-06: the copula is our own, and the default

| | Was (D1 to D6) | Is |
|---|---|---|
| Values of the key | `empirical` (default), `sdgx_copula`, `sdgx_ctgan` | `copula` (default), `empirical`, `sdgx_ctgan`. `sdgx_copula` is a deprecated name of `copula` |
| What links the columns | `sdgx`'s `GaussianCopulaSynthesizerModel` | `sdfb_core/engines/joint` ([ADR 0048](0048-row-coherent-sampling.md) D2), NumPy only |
| A column that is a function of others | drawn, its rule broken close to chance | computed, under `copula` |
| Marginal of a number or an instant | 11 deciles | every observed value, as in `b1_rag` |
| Where the key is set | a config file | also a flag, a DAG parameter and a Flex Template parameter |

### R1 — Why our own copula

Every pair that `sdgx`'s copula still lost had a column with few values on at least one side. It ranks at random inside a run of equal values, and the correlation cannot see through that noise. Ours gives the run one score, the mean of a normal over its share, and corrects the correlation for it ([Olsson et al. 1982](https://doi.org/10.1007/BF02294164)). A category with no order is cut in the order of the latent it explains best. One more latent holds each row's NULL pattern.

It also needs no extra, gives the same model from the same rows on every worker, pickles, and samples without the lock of D4. The construction is the one that `sdgx` wraps ([Patki et al. 2016](https://doi.org/10.1109/DSAA.2016.49)). `SdgxBackend` now fits CTGAN only.

### R2 — The rules of a row

Under `copula`, the four kinds of rule of ADR 0048 D3 are read off the reference rows (`joint.relations`) and applied after each draw (`joint.derive`):

- an instant that follows another by a tight gap
- a total that is the sum of its parts
- a calendar part of an instant
- a code that fixes its label.

A total is added up from its parts as they land, so it holds to the cent. A computed column keeps its own NULLs and its observed range. An identity column is linked but never computed. `empirical` and `sdgx_ctgan` still keep no rule.

### R3 — The marginals use the whole sorted sample

Every backend now maps a uniform through every observed value (`engines/empirical_cdf.py`, inverse transform sampling, [Devroye 1986](https://luc.devroye.org/rnbookindex.html)). A spike at zero, a run of round amounts and the top of a long tail survive. `b1_rag` uses the same two functions.

Inverse transform is flat between equal values, so a rare real instant would come back. An instant that two to nine sample rows share is therefore moved between its neighbours (`RareTies`). One that many rows share, such as a load time, lands at its share.

**This changes every `b2_library` row with a number or an instant, also under `empirical`.** The golden rows of that scenario were captured again ([ADR 0043](0043-generator-config.md) R6).

### R4 — The default, and the way back

`copula` is the default on every surface. The key shapes no stored cache, so nothing is built again. A table under 30 reference rows is drawn as `empirical`, and `b2_backend_fallback reason=nothing_to_couple` says so.

The way back is `empirical`, by flag, DAG parameter or file ([example](../../config/generator.local.empirical.example.yaml)). `sdgx_copula` selects `copula` and logs `b2_backend_renamed` once per process. The DAG's form leaves it out.

**Why before the Dataflow acceptance:** it is the maintainer's decision, on the open datasets of the local loop. The evidence comes from a laptop. These first readings were taken before R3:

<!-- b2-open-table:begin -->
| table | engine and backend | rank-dependent pairs lost | category pairs lost | rules broken | failing column cells |
|---|---|---:|---:|---:|---:|
| `mortgages` | `b2_library[empirical]` | 35.8 of 42 | 23 of 25 | 93 of 120 | 99.4 |
| `mortgages` | `b2_library[copula]` | 2.6 of 42 | 5.2 of 25 | 67.2 of 120 | 70.2 |
| `payments` | `b2_library[empirical]` | 2.6 of 3 | 0.6 of 18 | not measured | not measured |
| `payments` | `b2_library[copula]` | 0 of 3 | 0.6 of 18 | not measured | not measured |
| `mortgages` | `b1_rag`, master's defaults | 6.6 of 42 | 2.6 of 25 | | |
| `claims` | `b1_rag`, master's defaults | 4 of 41 | 22.2 of 121 | | |
| `certificates` | `b1_rag`, master's defaults | 1.4 of 75 | 18.8 of 74 | | |
| `payments` | `b1_rag`, master's defaults | not measured | 14 of 18 | | |
<!-- b2-open-table:end -->

`uv run --no-sync python3 scripts/doc/make_b2_library_figures.py --open-table` prints this table.

### R5 — What a deployment sees

- **Every `b2_library` row changes.** Each table logs one `b2_backend_fitted backend=copula columns=… relations=… derived=… seconds=…` per process.
- **A nullable column with one value keeps its NULLs.** A clamp copied the value over them in every earlier release.
- **The image needs nothing new.** Only `sdgx_ctgan` needs the `library` extra.

### R6 — Measured on the revised code (2026-12-07 and 2026-12-08)

Five seeds at 5,000 rows per dataset, on the local loop. A separate check counts the pairs, without the code of the evaluator or of the engines. A pair is *tied* at a strength of 0.30 or more in the source, and *lost* when what lands has under half of it. `b1_rag` runs at `master`'s defaults.

| Table and reading | `b1_rag` | `empirical` | `copula` |
|---|---:|---:|---:|
| mortgages: tied pairs lost, of 258 | 211 | 258 | **189** |
| mortgages: rules broken in a row (mean) | 61.8 of 120 | 68.6 of 121 | **38.0** of 121 |
| mortgages: utility for `action_taken` (real rows: 0.968) | **0.767** | 0.531 | 0.659 |
| certificates: tied pairs lost, of 230 | 104 | 230 | **66** |
| certificates: utility for the energy rating (real rows: 0.931) | 0.561 | 0.491 | **0.725** |
| beneficiaries: tied pairs lost, of 93 | 0 | 93 | 0 |
| beneficiaries: `table.detection_auc` (mean) | 1.000 | 0.986 | **0.792** |
| accidents: tied pairs lost, of 6 | 4 | 6 | 4 |
| accidents, people: rules broken, of 3 | 0.0 | 3.0 | 0.0 |

*Utility: a model trained on the landed rows and tested on source rows it has not seen.*

Column by column, the engines are close. The exception is beneficiaries, where `b2_library` is off on 5 of 31 columns and `b1_rag` on 3. Detection still separates the two sides on the wide tables (0.996 to 1.000).

At 100,000 rows every row lands. Mortgages take 117 s against 30 s at 5,000 rows, with a peak of 1.4 GB. Certificates take 242 s with stored pools. The copula loses 3 of 40 rank-dependent pairs of mortgages, and `b1_rag` loses 12 of 44.

**Found, and not fixed here:**

| Finding | Where |
|---|---|
| A string column above 50 distinct values goes to free text, also when it is a code list. Card payments land 9,169 merchant codes against 104 in the source | `_CATEGORICAL_MAX_CATEGORIES` in `fidelity.py`. The fix is to share `b1_rag`'s rule for closed lists |
| At 100,000 rows such a column gets one new value per row when it looks like an identifier: 99,164 town names against 958 | `freetext.py::_generate_fill`. **This is the first thing to change** |
| NULL patterns collapse on two tables: `row.null_pattern_tvd` is 0.75 on inpatient claims (`b1_rag`: 0.15) | a hypothesis, not checked: `MAX_NULL_PATTERNS = 64` in `frame.py` |
| Rare reference values may land as they are | `rare_ties.spread` is not applied to draws that are not whole numbers (`backends.py`). A separate check did not confirm it on numeric columns with 500 or more values |

## Consequences

- `b2_library` keeps rank dependence, shared NULLs and the rules of a row by default. Its marginals, NULL rates and ranges do not depend on the backend.
- `sdgx` has had no release since 2024-12-03, and an override holds it. If a later numpy or pandas breaks it, the engine falls back and says so. Nothing else imports it.
- `sdgx_ctgan` is not the same model twice, whatever the seed. Two workers of one job sample from two fits.
- A fitted `sdgx` model does not pickle (its metadata holds a lambda). The pipeline builds the engine on the worker.
- The lock of D4 serialises `sdgx`'s draws within a process. Its cost on a worker with several threads is not measured.
- A worker fits one model per process and per table, on its CPU.
- CI has no `library` extra, so it skips the tests that fit `sdgx` itself. A stand-in model covers the rest.

## Acceptance

**Met on the local stack.** On 2026-12-03, the golden rows and the ABC contract did not change under `empirical`. Both models fitted and left no file. `sdgx_copula` lost fewer pairs than `empirical` on four scenarios, and invented none. On 2026-12-06, on invented rows:

| Test file | What it holds |
|---|---|
| `test_b2_copula_backend.py` | a planted dependence reaches the rows, marginals equal `empirical`'s, the four rules hold, one seed gives one batch, the backend pickles |
| `test_empirical_cdf.py`, `test_b2_inverse_cdf.py` | one marginal for both engines. A spike, round amounts and a tail survive, and a rare instant never lands |
| `test_b2_backend_key.py` | the default, the flag, the way back, no cache |

**Open, on Dataflow:**

1. A `b2_library` job at the defaults logs `b2_backend_fitted backend=copula` for every table with 30 reference rows or more, with no `b2_backend_fallback` for them.
2. The fit on the widest `b2_library` table ends inside the worker's start-up budget. The search for rules grows faster than the column count. If it does not, narrow the search, not the budget.
3. On landed tables the fail share of `pair.spearman_delta` falls against `empirical`, the source's rules hold, and no `column.*` or `row.*` privacy metric gets worse.

If 1 or 3 fails, the default goes back to `empirical` in one commit: the value line and the `MASTERS_VALUES` entry.
