# ADR 0049 — `b2_library` fits an `sdgx` model for how the columns of a row go together; the column profiles keep the values

**Status:** ACCEPTED on the local stack (Apple M6 / 32 GB, 2026-12-03) — both models fit and sample on Python 3.14 beside numpy 2 and pandas 3, and the local loop scores them on four skew scenarios and one relational model. **Not run on Dataflow**: the image has not been built with `sdgx` 0.2.4, and the fit has not been timed on a worker or on a wide table. The default (`empirical`) is unchanged for that reason.
**Revised 2026-12-06** ([below](#revision-2026-12-06-b2s-own-copula-its-rules-finer-marginals-and-the-default)): the copula is this repository's own and the default, the rules of a row are computed under it, and every b2 marginal is the whole sorted sample. Not run on Dataflow either.
**Evidence:** [`docs/designs/2026-12-03-b2-sdgx-backend.md`](../designs/2026-12-03-b2-sdgx-backend.md) (the loop's readings per backend, named runs under `runs/local_loop/`).
**Amends:** [ADR 0013](0013-distribution-estimator-spine.md) — its B.2 fit can now run; what the fitted model is used for is narrower than ADR 0013 assumed (D2).
**Follows:** [the B.2 backend assessment](../designs/2026-11-16-b2-library-backend-assessment.md) — this is its option C, with each of the five defects it listed designed out rather than patched.
**Keeps:** [ADR 0001](0001-no-managed-gcp-services.md) and hard constraint 4 (`sdgx`'s `SingleTableGPT` calls a hosted API and is never constructed) · [ADR 0022](0022-stats-driven-generation.md) (marginals by inverse CDF over the profile's quantiles) · [ADR 0031](0031-joint-fk-key-draws.md), [ADR 0036](0036-parent-driven-fanout-generation.md), [ADR 0046](0046-driving-key-candidate-keys.md) (key columns are overwritten after sampling and never enter the model) · [ADR 0043](0043-generator-config.md) (one `_const` key, default = every earlier release).

## Context

`b2_library` was selected to wrap the open-source [`sdgx`](https://github.com/hitsz-ids/synthetic-data-generator) ([ADR 0013](0013-distribution-estimator-spine.md)), and it never did: the locked 0.2.0 has no in-memory connector, and the releases that have it declare `numpy<2`. Every b2 table has been sampled by the NumPy empirical backend, one column at a time. The local loop's baseline shows what that costs ([baseline](../designs/2026-12-03-local-inner-loop-baseline.md)): every pair of columns that depends on each other in the source is independent in what lands, and columns that are NULL on the same rows are NULL at chance.

The assessment of 2026-11-16 found that making the fit run was the smaller part. Behind it sat five defects in the wrapper: NULL rates lost, CTGAN training on the GPU the vLLM server holds, one unseeded model per process, `similarity` and the temporal quantiles ignored, and reference rows cached on the worker's disk.

Three things were probed on this machine before deciding (throwaway environments, `sdgx` 0.2.4 with the workspace's numpy, pandas, scipy, scikit-learn and torch):

| Probe | Result |
|---|---|
| `sdgx`'s models with its `numpy<2` pin replaced | both fit and sample on Python 3.14 / numpy 2.3.5 / pandas 3.0.3 |
| The same through `sdgx`'s `Synthesizer`, as the old wrapper called it | CTGAN fails on pandas 3's string dtype unless `future.infer_string` is turned off for the process; rows are cached under `./.sdgx_cache` and `./.ndarry_cache` |
| The models fitted directly on a frame connector with `cacher="NoCache"` | no pandas option needed, no file written |

## Decision

```mermaid
flowchart LR
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563
  R["⚪ reference rows"]:::data
  P["⚙️ column profiles<br/>as before"]:::cpu
  J["⚙️ joint frame<br/>scores, tokens,<br/>NULL pattern"]:::cpu
  M["⚙️ sdgx model<br/>fitted once, CPU"]:::cpu
  S["🎲 model sample<br/>per batch"]:::cpu
  U["⚙️ rank in the model's<br/>own marginal"]:::cpu
  V["⚙️ profile inverse CDF"]:::cpu
  O["⚪ rows"]:::data
  R --> P --> V
  R --> J --> M --> S --> U --> V --> O
```

### D1 — one key, three values, default unchanged

`generation.b2_backend`: `empirical` (default), `sdgx_copula`, `sdgx_ctgan`. With `empirical` the rows are the ones every release has produced, bit for bit, and the `generation_plan` line now says `backend=empirical` instead of `sdgx_fallback_empirical`. The engine's constructor flag `use_sdgx` is gone; `B2LibraryEngine(backend=…)` overrides the configuration for a test.

### D2 — the model decides the pairing, the profiles decide the values

The fitted model's rows are never emitted. Each cell of its sample is replaced by its position in the model's own distribution of that column — the probability integral transform, randomised inside a run of equal values — which is a uniform in (0, 1). `EmpiricalBackend.sample_column` maps that uniform through the column's profile, exactly as it maps the generator's own uniform under `empirical`.

That one choice removes four of the assessment's five defects, and a sixth it did not list:

| Defect behind the old fit | Why it cannot occur |
|---|---|
| NULL rates lost (`sdgx` writes 0 and `'NAN_VALUE'`) | the frame holds no NULL; one column of it names each row's NULL pattern, and a pattern is drawn at the reference rows' own shares |
| `similarity` ignored | the categorical inverse CDF is the temperature-reweighted one, read at the model's uniform |
| temporal columns lose their shape | an instant enters the frame as a number and leaves through `sample_temporal`'s quantile vector |
| a model's own marginal is wrong (a parametric fit of a skewed amount; a category over-drawn) | only the order of the model's draws is used; its marginal cancels against itself |
| ranges, rounding, decimal scale | the profile's, as under `empirical` |

A consequence to state plainly: **no marginal moves with the backend.** What b2's 11-decile interpolation loses inside a decile, it loses under every backend.

### D3 — the frame the model is fitted on

A number or an instant enters as the normal score of its mid-rank (any increasing function of a column gives the same uniforms afterwards, and this is the one both models fit best); a category as a token for its position in the profile; and one more column that names each row's NULL pattern (which of its columns are NULL), so columns NULL together, and NULLs that are nested, stay so exactly. A missing value is filled with the value of a row that resembles it (the nearest row in the complete column it follows most closely), so the model sees no marker that is not data and a column that is mostly NULL still shows what it follows. Left out and drawn on their own: constants, free-text columns, a category list wider than 512 values, and every column the engine overwrites after sampling (parent keys, a driven child's cells, adopted candidate keys).

### D4 — the fit is direct, in memory, on the CPU, seeded

The backend fits `GaussianCopulaSynthesizerModel` or `CTGANSynthesizerModel` itself, over a `DataFrameConnector` with `cacher="NoCache"`, instead of going through `sdgx`'s `Synthesizer`. That drops the processors D2 makes redundant, the pandas option, and both on-disk caches. CTGAN is constructed with `device="cpu"`. `sdgx` draws from numpy's and torch's process-wide generators, so every call into it runs inside a lock that seeds both and restores them; the fit's seed is derived from the reference digest, so every worker starts from the same one. `sdgx`'s INFO logging (several lines per sample call) is disabled. The engine the pool branch builds never samples a row, so it fits no model and leaves the `generation_plan` line to the engine that does.

### D5 — the dependency is pinned and held by one override

`sdgx==0.2.4` in `sdfb-beam`'s `library` extra, and `override-dependencies = ["numpy>=2.3.3,<2.5.0"]` at the workspace root: the range pandas 3 and Apache Beam 2.76 already agree on, in place of `sdgx`'s `numpy<2`. The lock moves `sdgx` and nothing else's version.

### D6 — a fit that does not happen is said, never assumed

`b2_backend_fitted` (backend, columns, NULL patterns, seconds) when it ran; `b2_backend_fallback` with `reason=` `sdgx_not_installed` / `sdgx_incompatible` (once per process), `sdgx_fit_failed` or `nothing_to_couple` (per table) when it did not, and the table is generated by the empirical draws. `generation_plan backend=` is one of `empirical`, `sdgx_copula`, `sdgx_ctgan`, `sdgx_fallback_empirical`.

## Alternatives considered

- **Emit the model's rows.** The straightforward reading of "wrap `sdgx`", and what the old wrapper would have done. It brings back every defect in D2's table, and the model's values would need their own answer to [ADR 0023](0023-source-domain-pool-rejection.md)'s question (is this a source value?).
- **Keep going through `Synthesizer`**, with `future.infer_string` off around each call. A process-wide pandas option flipped per batch, beside other DoFn threads that use pandas.
- **A copula written here** (the assessment's option B). [ADR 0048](https://github.com/albertols/synthetic-llm-dataflow-bigquery/pull/37) builds one for `b1_rag` in `sdfb_core/engines/joint/`, with tie-aware scores, ordered categories and computed columns, and it keeps more than either `sdgx` model does on the same scenarios (the design document's last table). This ADR does not rule it out for b2; it makes the library the engine is named after do what it can, and measures it.
- **SDV / `copulas` / `ctgan` upstream.** BUSL-1.1 ([`SPIKE_LIBRARY_CHOICE.md`](../../packages/sdfb-core/src/sdfb_core/engines/b2_library/SPIKE_LIBRARY_CHOICE.md)); unchanged.
- **`sdgx`'s `SingleTableGPT`.** A hosted LLM API: hard constraint 4.

## Consequences

- b2 can keep rank dependence and shared NULLs with one line of configuration, and its marginals, NULL rates and privacy readings do not move when it does.
- It cannot keep a rule between columns (a pickup before its drop-off, a total that is the sum of its parts): a model that pairs ranks has no notion of one, and b2 has no computed columns.
- The package the fit depends on has had no release since 2024-12-03 and is held in place by an override. If a future numpy or pandas breaks it, the engine falls back and says so (D6); nothing else in the workspace imports it.
- `sdgx_ctgan` is not the same model twice, on one machine or across workers, whatever the seed: two workers of one job sample from two fits of the same data. `sdgx_copula` is the same model from the same seed on one machine.
- A fitted backend does not pickle (`sdgx`'s metadata holds a lambda), and raises if asked. The pipeline builds the engine on the worker.
- Calls into a fitted model are serialised within a process: `sdgx` draws from numpy's and torch's process-wide generators, so the lock that seeds them is held for each sample. The values are still computed outside it. What that costs a worker with several threads is not measured.
- The image already installs the `library` extra; with this lock it carries `sdgx` 0.2.4. A worker fits one model per process and per table, on its CPU.
- CI's default environment has no `library` extra: the tests that fit `sdgx` itself are skipped there and run where the extra is installed. The rest of the backend is tested everywhere on a stand-in model.

## Acceptance

Local, met on 2026-12-03 (design document, § Evidence):

1. With `b2_backend: empirical`, the frozen golden rows and the five ABC contract tests pass unchanged.
2. Both models fit on Python 3.14 / numpy 2 / pandas 3, on the CPU, and leave no file in the working directory (`test_b2_sdgx_backend.py`).
3. On the four skew scenarios, `sdgx_copula` loses fewer rank-dependent pairs than `empirical`, invents none, and the count of failing `column.*` cells stays within one of `empirical`'s; `row.null_pattern_tvd` passes; the copying tests pass.

Dataflow, open:

4. The image builds from this lock, and a b2 job with `b2_backend: sdgx_copula` logs `b2_backend_fitted` for every table and no `b2_backend_fallback`.
5. `SdgxBackend.fit` on the deployment's widest b2 table finishes inside the worker's start-up budget; if it does not, the table list for this backend is narrowed, not the budget widened.
6. On landed tables the evaluator's `pair.spearman_delta` fail share falls against the same tables under `empirical`, and no `column.*` or `row.*` privacy metric regresses.

## Revision 2026-12-06: b2's own copula, its rules, finer marginals, and the default

**Claim:** a launch with no config file draws the columns of a `b2_library` row together through the Gaussian copula `b1_rag` already uses, computes the columns that are a function of others, and draws every number and instant through its whole sorted sample.

| | Was (D1–D6) | Is |
|---|---|---|
| `generation.b2_backend` values | `empirical` (default), `sdgx_copula`, `sdgx_ctgan` | `copula` (default), `empirical`, `sdgx_ctgan`; `sdgx_copula` is a deprecated name of `copula` |
| What pairs the columns under the copula | `sdgx`'s `GaussianCopulaSynthesizerModel` | `sdfb_core/engines/joint` ([ADR 0048](0048-row-coherent-sampling.md) D2), NumPy only |
| A column that is a function of others | drawn, its rule broken at close to chance | computed, under `copula` |
| The marginal of a number or an instant | 11 deciles | every observed value, shared with `b1_rag` |
| How a launch sets the key | a config file | a flag, a DAG parameter, a Flex Template parameter, or a file |

```mermaid
flowchart LR
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563
  R["⚪ reference rows"]:::data
  P["⚙️ column profiles<br/>whole sorted sample"]:::cpu
  C["⚙️ Gaussian copula<br/>joint.coupling"]:::cpu
  L["⚙️ rules of a row<br/>joint.relations"]:::cpu
  U["🎲 coupled uniforms<br/>per batch"]:::cpu
  V["⚙️ inverse CDF<br/>empirical_cdf"]:::cpu
  D["⚙️ derived columns<br/>joint.derive"]:::cpu
  O["⚪ rows"]:::data
  R --> P --> V
  R --> C --> U --> V --> D --> O
  R --> L --> D
```

### R1 — The copula is this repository's own

`copula` (`b2_library/copula_backend.py`) fits the copula of `sdfb_core/engines/joint` over b2's own profiles: one latent per column, scored through the column's own CDF with a tie-aware score (a value that fills a share of the column gets one score, the mean of a normal over that share), pairs measured on the rows that hold both, a discrete column's correlation corrected for its coarseness ([Olsson, Drasgow & Dorans 1982](https://doi.org/10.1007/BF02294164)), one latent for each row's NULL pattern, and a category with no order of its own cut in the order of the latent it explains best (`joint.nominal_order`). The construction is the one `sdgx` wraps ([Patki, Wedge & Veeramachaneni 2016](https://doi.org/10.1109/DSAA.2016.49)); D2 is unchanged, the copula decides where in its distribution each row's value falls and the profile decides the value.

Why not `sdgx`'s: on the four skew scenarios every pair it still lost had a column with few values on at least one side (§1 of the design document). Its uniforms come from a rank randomised inside a run of equal values, which the correlation cannot see through; a tie-aware score keeps the run as one value. The own copula also needs no extra, is the same model from the same rows on every worker, pickles, and samples without the process-wide lock D4 needed. `SdgxBackend` now fits CTGAN only.

### R2 — The rules of a row

Under `copula` the four kinds of rule of ADR 0048 D3 are read off the reference rows (`joint.relations`) and applied after each draw (`joint.derive`): an instant that follows another by a tight gap, a total that is the sum of its parts and an amount no column carries, a calendar part of an instant, a code that fixes its label. What a derived column still draws (the gap, the rest) has a latent of its own; a total is added up from its parts as they land, quantized, so it holds to the cent; a derived column keeps its own NULLs and its observed range; an identity column is coupled and never computed (`rules.py` is b2's side: its columns on a number line, and a computed number back as a cell). The Consequences' "it cannot keep a rule between columns" holds for `empirical` and `sdgx_ctgan` only.

### R3 — The marginals: the whole sorted sample

D2 said "no marginal moves with the backend", and with it "what b2's 11-decile interpolation loses inside a decile, it loses under every backend". The first still holds; the second is gone. Every backend now maps a number's or an instant's uniform through every observed value (`sdfb_core/engines/empirical_cdf.py`, inverse transform sampling, [Devroye 1986, ch. II](https://luc.devroye.org/rnbookindex.html)): a spike at zero, a run of round amounts and the top of a long tail survive. `b1_rag` draws its numbers, and its instants when coupled, through the same two functions, so the engines no longer differ there. An instant that two to nine sample rows share is moved between its neighbours (`RareTies`): inverse transform is flat between equal values, and a rare real instant would otherwise come back; one many rows share (a load time) lands at its share. `similarity` still reshapes categories only, and `temporal_max_age_years_b2` still collapses the older instants onto the floor.

This changes every b2 row with a number or an instant, `empirical` included. The parity goldens' b2 scenario was captured again at the change (`sdfb_tests/config_parity.py::RECAPTURED`, laid over master's file, which stays unedited, [ADR 0043](0043-generator-config.md) R6).

### R4 — The default, and the key on every surface

`copula` is the default. Unlike ADR 0048's keys, `b2_backend` is a launcher flag (`--b2_backend`), a Composer DAG parameter and a Flex Template parameter, so an environment carries it without a file. It shapes no stored cache: no `salt.BUILT_UNDER` entry, nothing is built again. Its old value is in `config_parity.MASTERS_VALUES`, under which the pipeline goldens run; at today's defaults the parity fixture's ten reference rows are too few for the copula (under 30 it draws as `empirical` and `b2_backend_fallback reason=nothing_to_couple` says so), so b2 lands its golden rows there too.

The way back is `empirical` on any surface or in a file ([`config/generator.local.empirical.example.yaml`](../../config/generator.local.empirical.example.yaml); [`generator.local.independent.example.yaml`](../../config/generator.local.independent.example.yaml) holds it beside ADR 0048's three keys). `sdgx_copula` selects `copula` and logs `b2_backend_renamed` (a WARNING, once per process); the DAG's trigger form leaves it out.

**Why now, ahead of the Dataflow acceptance.** The maintainer's decision, on the local loop's open datasets (below). The evidence is a laptop's, and the readings were taken before R3; they are to be taken again at the branch head.

<!-- b2-open-table:begin -->
| table | engine and backend | rank-dependent pairs lost | category pairs lost | rules broken | failing column cells |
|---|---|---:|---:|---:|---:|
| `mortgages` | `b2_library[empirical]` | 35.8 of 42 | 23 of 25 | 93 of 120 | 99.4 |
| `mortgages` | `b2_library[copula]` | 2.6 of 42 | 5.2 of 25 | 67.2 of 120 | 70.2 |
| `payments` | `b2_library[empirical]` | 2.6 of 3 | 0.6 of 18 | MEASURED_BY_LEAD | MEASURED_BY_LEAD |
| `payments` | `b2_library[copula]` | 0 of 3 | 0.6 of 18 | MEASURED_BY_LEAD | MEASURED_BY_LEAD |
| `claims` | `b2_library[empirical]` | MEASURED_BY_LEAD | MEASURED_BY_LEAD | MEASURED_BY_LEAD | MEASURED_BY_LEAD |
| `claims` | `b2_library[copula]` | MEASURED_BY_LEAD | MEASURED_BY_LEAD | MEASURED_BY_LEAD | MEASURED_BY_LEAD |
| `accidents` | `b2_library[empirical]` | MEASURED_BY_LEAD | MEASURED_BY_LEAD | MEASURED_BY_LEAD | MEASURED_BY_LEAD |
| `accidents` | `b2_library[copula]` | MEASURED_BY_LEAD | MEASURED_BY_LEAD | MEASURED_BY_LEAD | MEASURED_BY_LEAD |
| `housing` | `b2_library[empirical]` | MEASURED_BY_LEAD | MEASURED_BY_LEAD | MEASURED_BY_LEAD | MEASURED_BY_LEAD |
| `housing` | `b2_library[copula]` | MEASURED_BY_LEAD | MEASURED_BY_LEAD | MEASURED_BY_LEAD | MEASURED_BY_LEAD |
| `mortgages` | `b1_rag`, master's defaults | 6.6 of 42 | 2.6 of 25 | | |
| `claims` | `b1_rag`, master's defaults | 4 of 41 | 22.2 of 121 | | |
| `certificates` | `b1_rag`, master's defaults | 1.4 of 75 | 18.8 of 74 | | |
| `payments` | `b1_rag`, master's defaults | MEASURED_BY_LEAD | 14 of 18 | | |
<!-- b2-open-table:end -->

The table is printed by `uv run --no-sync python3 scripts/doc/make_b2_library_figures.py --open-table`, from its `OPEN` and `B1_DEFAULTS` blocks (the only place those readings are typed); `MEASURED_BY_LEAD` marks a reading still to be taken.

### R5 — What a deployment sees on its next launch

- **Every b2 row changes**: its columns are paired, its derived columns computed, its numbers and instants drawn finer. One `b2_backend_fitted backend=copula columns=… relations=… derived=… seconds=…` milestone per table and process says what was fitted; `generation_plan backend=copula` (or `copula_fallback_empirical`).
- **A nullable column that is one value on the rows that hold one** keeps its NULLs (a clamp copied the value over them, on master too).
- **The image needs nothing new for the default**: the copula is NumPy only. `sdgx_ctgan` still needs the `library` extra.

### Acceptance of the revision

Local, met on invented rows (`uv run python scripts/ci/run_gates.py`): `test_b2_copula_backend.py` (a planted dependence reaches the rows, every marginal is the empirical backend's, the four rules hold, one seed one batch, the backend pickles), `test_empirical_cdf.py` (one marginal for both engines, the same uniforms giving the same numbers), `test_b2_inverse_cdf.py` (a spike, round amounts and the top of a tail survive; a rare instant never lands), `test_b2_backend_key.py` (the default, the flag, the way back, no cache).

Open, on the local loop: the table above at the branch head, all five open datasets.

Open, on Dataflow, replacing items 4 to 6:

4. A b2 job at the defaults logs `b2_backend_fitted backend=copula` for every table with 30 reference rows or more, and no `b2_backend_fallback` for them.
5. The copula's fit on the deployment's widest b2 table (the relation search grows faster than the column count) finishes inside the worker's start-up budget; if it does not, the search is narrowed, not the budget widened.
6. On landed tables `pair.spearman_delta`'s fail share falls against the same tables under `empirical`, the rules the source obeys hold, and no `column.*` or `row.*` privacy metric regresses.

If item 4 or 6 fails, the default goes back to `empirical` in one commit: the value line and the `MASTERS_VALUES` entry.
