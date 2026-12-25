# ADR 0052 — `b3_diffusion`: a tabular diffusion model of whole rows, fitted on the reference sample once per worker process and sampled in bulk

**Status:** Proposed (2026-12-05). Built, and measured on invented tables and on the local loop. **Not run on a GPU or on Dataflow.** The [acceptance](#acceptance) decides whether it stays.
**Revised:** 2026-12-06, after the first five-seed sweeps. Single tables kept their pairs about as well as `b1_rag`, and driven child tables did not. D2, D3 and D5 changed, and D9 and D10 are new.
**Extends:** [ADR 0006](0006-generation-engine-abc.md). [ADR 0013](0013-distribution-estimator-spine.md) (the estimator is a diffusion model, and the values are its own). [ADR 0043](0043-generator-config.md) (a `diffusion` section of eight keys; none shapes a cache key).
**Keeps:** [ADR 0031](0031-joint-fk-key-draws.md), [0036](0036-parent-driven-fanout-generation.md), [0037](0037-multi-parent-children.md) and [0046](0046-driving-key-candidate-keys.md) (keys stay outside the model). [ADR 0023](0023-source-domain-pool-rejection.md) and [0024](0024-structured-prompt-constraint-templates.md) (free text). [ADR 0034](0034-generation-throughput-single-barrier-shared-engines.md) (the fitted state is read-only). [ADR 0001](0001-no-managed-gcp-services.md) (no Hub, and no weights to ship).
**Does not replace:** [ADR 0048](0048-row-coherent-sampling.md). `b1_rag` has a copula and exact rules; this engine learns the joint distribution and has no exact rules.
**Evidence:** [the engines compared on five open datasets](../designs/2026-12-08-engines-compared.md). **Full text:** [this record before it was shortened](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/f94e649/docs/adr/0052-b3-tabular-diffusion-engine.md).

## Context

`b1_rag` and `b2_library` draw each column from a profile. [ADR 0048](0048-row-coherent-sampling.md) gave `b1_rag` a Gaussian copula, which keeps monotone dependence between pairs. It cannot say that a category changes the whole distribution of a number. It cannot say either that three columns move together in a way that no pair shows. `b2_library` was built to wrap a library model that would, and that library [has never fitted in a run](../../packages/sdfb-core/src/sdfb_core/engines/b2_library/README.md).

A model of whole rows is the direct answer, and one from the literature is small enough to fit inside a worker:

| Method | What it gives |
|---|---|
| TabDDPM ([Kotelnikov et al., ICML 2023](https://arxiv.org/abs/2209.15421)) | a diffusion model over the row: an MLP denoiser, and numbers through a quantile transform. It trains in minutes |
| DDPM ([Ho et al. 2020](https://arxiv.org/abs/2006.11239)), cosine schedule ([Nichol and Dhariwal 2021](https://arxiv.org/abs/2102.09672)) | the base of TabDDPM, and the noise schedule |
| DDIM ([Song et al. 2021](https://arxiv.org/abs/2010.02502)) | deterministic sampling in tens of steps, not a thousand, which makes a million rows affordable |

The training set is the reference sample that a launch already carries, up to about 10,000 rows (`GenerationContext.reference_rows`).

## Decision

![setup() profiles the sample, encodes each row as a vector, fits the denoiser once and calibrates the decoder; each batch samples and decodes rows, then adds keys, text and constants from the b2_library code](../assets/diagrams/b3-engine.svg)

### D1 — An engine of its own

`b3_diffusion` is a `GenerationEngine` under `sdfb_core/engines/b3_diffusion/`, on every launch surface. It is not a flag of `b2_library`, because it makes rows by another mechanism. Pipeline, validation, gate and audit do not change.

### D2 — The row as a vector: scores, slots and NULL flags

`encoding.py` uses NumPy only and is fitted on the reference sample.

| Column | Features | To the vector | Back |
|---|---|---|---|
| a number, or an instant as its epoch | 1 | its rank in the sample as a normal score (`joint.normal.ppf`, ADR 0048). A run of ties is spread over the interval that it fills | a position in the sorted sample: interpolated between two values seen once, a sample value as it is next to a repeated one. Never outside the observed range. INT64 is rounded, NUMERIC keeps its declared scale |
| a category: BOOL, STRING, or a scalar that the profiler reads as one | one per value, at most `max_categories` | +1 for the row's value, -1 for the others | the largest feature wins |
| a category with more values than slots | `max_categories` | the most frequent keep a slot each; the rest share the last | the shared slot draws from the shares of its own values |
| a string code list that the sample has saturated (D9) | as a category | as a category | as a category |
| NULL, for a NULLABLE column that holds NULLs | 1 per NULL block | the columns that are NULL on exactly the same rows share one flag | NULL where the flag is above its cut, for every column of the block at once |

- **A REQUIRED column has no flag,** so it cannot come back NULL.
- **A NULL block is NULL together on every row,** by construction. One flag per column held a code and its label together only as well as the model learned it.
- **Categories use the same Gaussian diffusion as numbers,** decoded by the largest feature (analog bits, [Chen et al. 2023](https://arxiv.org/abs/2208.04202)). One process needs one loss and one sampler.
- **The width cap.** Columns enter in schema order until the row is `max_encoded_width` wide. A column that does not fit is drawn independently by the sampler of `b2_library`, and the plan names it (`width_capped`). Its NULL flag still enters while there is room.

### D3 — What never enters the model, and the NULLs that do

![The model decides values and NULLs of numbers and categories; for text, constants and nested columns it decides only the NULLs; keys bring both from their own mechanism](../assets/diagrams/b3-null-flags.svg)

Outside the model are the values of:

- primary, identity and candidate keys, FK tuples, and the driving and cell columns of a driven child
- free text, JSON and shaped identifiers
- constants, STRUCT and REPEATED columns.

Each uses the mechanism of `b2_library`. One exception: a nested or REPEATED column is drawn as a whole observed value, because `b2_library` yields a string there that the record model refuses.

The model decides **where** a column is NULL for every column that no key mechanism writes. The engine draws an outside value without NULLs and lays the model's mask over it (`TableEncoder.null_masks`). An FK tuple and a fan-out edge keep their own NULLs. The plan lists every block (`null_blocks`) and every column inside (`modelled`).

### D4 — The denoiser predicts noise through two terms that it does not have to learn

The denoiser is an MLP: `layers` hidden layers of `hidden_width`, SiLU, and a sinusoidal embedding of the step. It trains on the squared error of the predicted noise, over 1,000 steps of the cosine schedule. Its prediction is

`eps = sqrt(1 - a_t) · x_t + sqrt(a_t) · f(x_t, t)`, with `f` = MLP + one linear map from the input.

`f` is what [Salimans and Ho 2022](https://arxiv.org/abs/2202.00512) call *v*. The two fixed terms are the preconditioning of [Karras et al. 2022](https://arxiv.org/abs/2206.00364) for data of unit scale. The reason is measured, on the invented 10,000 x 100 table of the Consequences (457 features, hidden width 512, 3,000 steps, 50 DDIM steps):

| Denoiser | Spread of the sampled scores against the sample's | Mean error of a pair's correlation | Mean error of a NULL share |
|---|---|---|---|
| plain MLP that predicts the noise | 2.8 times too wide | not read: the samples were noise | 0.29 |
| + `sqrt(1 - a_t) · x_t` | 1.18 | 0.056 | 0.053 |
| + the linear map from the input (the engine) | 0.92 | 0.008 | 0.020 |

- **Why the plain MLP fails:** it must carry its whole input to its output through layers barely wider than the input. At high noise, the noise is nearly the input. At low noise, it is the input minus the row, scaled up.
- **Dead end:** two and three times the fit steps did not move the second row.
- **A limit stays:** the configuration refuses a `max_encoded_width` above `hidden_width`. The linear map was measured up to 457 of 512, not beyond.

### D5 — Fitted once per worker process, reproducibly

The fit takes `fit_steps` steps of AdamW (warm-up, cosine decay, clipped gradients), each on `batch_rows` reference rows at random noise levels. It ends sooner after 500 passes over a small sample, or after `fit_seconds_max` of wall clock.

One CPU `torch.Generator` gives everything random in the fit. Its seed is a hash of the reference digest, the table, the `diffusion` settings and the encoded layout. Sampling noise comes from a CPU generator with the batch's seed. A batch is a function of its seed and of the fitted model. The device is CUDA when a GPU has a gibibyte free, else the CPU.

**Only the generating engine fits.** The pool branch (`sdfb_beam/dofns/pools.py`) generates no row. There the engine fits nothing, does not ask for PyTorch and logs `b3_fit_skipped reason=pool_branch`. The first sweeps had logged `b3_fit` twice per table, with the same seed.

### D6 — The decoder is calibrated on the model's own output

After the fit, the engine draws one chunk of 8,192 encoded rows and fits the decoder to them (`TableEncoder.calibration`):

- **A NULL flag** is cut at the model's own quantile, so the share above it is the sample's NULL rate.
- **A score** becomes a uniform by its rank among the model's own scores of that column.
- **Category slots** get offsets that make the shares of the largest slot the sample's. This is a convex problem.

One fitted model decoded both ways, on the same 10,000 rows of the two invented tables:

| Mean over columns, against the reference | 20 columns, face value | 20 columns, calibrated | 100 columns, face value | 100 columns, calibrated | `b2_library`, independent |
|---|---|---|---|---|---|
| numbers: Kolmogorov-Smirnov distance | 0.027 | 0.014 | 0.021 | 0.012 | 0.064 |
| categories: total variation | 0.083 | 0.018 | 0.063 | 0.017 | 0.010 |
| NULL rate, absolute error | 0.010 | 0.004 | 0.023 | 0.004 | 0.003 |
| pairs: rank correlation, absolute error | 0.013 | 0.013 | 0.017 | 0.016 | 0.122 / 0.104 |

Calibration moves the marginals and leaves the pairs where they were. What the model adds is how the columns of a row go together: about an eighth of the pair error of independent draws.

### D7 — The engine never drops a row

`b1_rag` and `b2_library` discard a row that the record model refuses. This engine yields it unvalidated (`model_construct`). The validation stage then rejects it with its rule and its error, and it lands in the dead-letter queue. `b3_rows_invalid` counts them per batch.

### D8 — PyTorch from the `embedding` extra, imported in `setup()`

There is no new dependency: the `embedding` extra already locks PyTorch, and the GPU image installs it. The import of the engine needs NumPy only.

Without PyTorch, `setup()` raises `TorchMissingError`, which names the extra. The engine does not fall back to independent sampling: if it cannot fit its model, it refuses to start. `torch_problem()` gives the same answer without raising, for a launcher that asks before it submits. None asks yet.

### D9 — A string code list that the sample has saturated is a category

![With closed_vocabulary_unseen_mass at 0.01, a long string column whose values repeat enters the model as a category; with null, every such column stays text outside the model](../assets/diagrams/b3-code-lists.svg)

The profiler of `b2_library` sends every STRING column of more than 50 distinct values to free text. A long code column therefore never reached the shared slot of D2. The hook grew codes from its shape, with no regard to the rest of the row.

The engine now applies the test of `b1_rag` ([ADR 0048](0048-row-coherent-sampling.md) D6, `free_text.closed_vocabulary_unseen_mass`), after the key bindings. The test is the share of rows that hold a value seen once. That is the Good-Turing estimate of the chance that the next row holds a new value ([Good 1953](https://doi.org/10.1093/biomet/40.3-4.237)).

- **At or under the limit,** the `max_categories - 1` most frequent values get a slot each, and the rest share one.
- **Above it,** the column stays text. The shared slot draws from the rows that the engine read, so codes seen once would come back as copies of source values. `field.value_memorization_lift` checks that on every column that is not free text.
- **Not tested,** as in `b1_rag`: a column with `route: "llm"`, and a column that a key mechanism writes.
- **On record:** the plan holds each tested column's share (`unseen_mass`), and `closed_vocabulary` names each column kept.

### D10 — A NULL drawn for a nullable column stays a NULL

In the first sweeps, `row.null_pattern_tvd` read 0.997 on a driven child. `b1_rag` landed 0.014, and independent draws 0.495. **Root cause:**

1. A column that is NULL on all rows but a few, with one value on those, is a CONSTANT to the profiler of `b2_library`.
2. The clamp of `b2_library` (`enforce_value`) returns a constant column's value whatever was drawn, a NULL included.
3. This engine sent every outside column through that clamp. The column landed never NULL, so almost every row had a NULL pattern that the source does not hold.

A root table goes through the same clamp: the child was only the first table with such a column. The engine now passes a drawn NULL through, and D3 gives that column's NULLs to the model.

## Alternatives considered

| Option | Verdict |
|---|---|
| **TabSyn** ([Zhang et al., ICLR 2024](https://arxiv.org/abs/2310.09656)): diffusion in the latent space of a transformer VAE, with better published scores than TabDDPM on mixed tables | Not taken: two models and two fits, and several times the code and the setup time. Here the categories are low-cardinality when they reach the model (D2). It is the next step if one-hot rows prove too wide |
| **TabDDPM as published**: multinomial diffusion for categories, sampling over all 1,000 steps | Not taken: two processes and two losses for a gain that the calibrated readings do not call for, and a thousand network evaluations per row |
| **A library**: SDV, sdgx CTGAN, the TabDDPM reference code | Not taken: a new dependency, and the [b2 assessment](../designs/2026-11-16-b2-library-backend-assessment.md) records what the last one cost. About 600 lines on PyTorch alone are easier to pin |
| **A flag on `b2_library`** | Not taken: its backend samples columns, not rows that carry their own NULLs and categories, and it drops refused rows (D7) |
| **Extend the copula of ADR 0048** | It stays the cheaper answer where dependence is monotone and rules are exact. It cannot hold a dependence that is neither |

## Consequences

**Cost.** Setup takes seconds to about a minute of CPU per table and per worker process. The readings are from an Apple arm64 laptop with PyTorch 2.11 on two CPU threads, shared with other jobs. The fit had 3,000 steps of 512 rows (`batch_rows` is 1,024 today) and a 3 x 512 denoiser:

| Invented table | Encoded width | `setup()` | of which fit | `generate_batch`, 10,000 rows | in batches of 1,000 | in batches of 16 | Peak RSS |
|---|---|---|---|---|---|---|---|
| 10,000 x 20 (19 modelled) | 91 | 49 s | 46 s | 4,300 rows/s | 4,200 rows/s | 1,100 rows/s | 0.5 GB |
| 10,000 x 100 (99 modelled) | 457 | 74 s | 69 s | 2,500 rows/s | 2,250 rows/s | 640 rows/s | 0.9 GB |

- **On an idle machine,** an earlier denoiser without the linear map fitted the two tables in 26 s and 37 s. It sampled 5,900 and 5,100 rows/s. A GPU has not been measured.
- **Throughput is below that of the other engines.** They look values up in NumPy; this one needs fifty network evaluations per row.

**Reproducibility.** Every worker process fits its own model from the same seed. The models are equal on one machine type and one device. Elsewhere they differ in the last bits, so a bundle retried on another kind of worker need not replay the same rows. A fit that the clock stopped depends on the machine's speed, and logs `b3_fit stopped=seconds` as a warning.

**Fidelity:**

- **Dependence is learned, not guaranteed.** On an invented table where one date never precedes another, the engine breaks the order on 4 rows in 100. Independent draws break it on 43. Exact rules stay with ADR 0048.
- **Its values meet the validators as new values.** A continuous column gives numbers that the sample does not hold, inside its range. Rare categories come back at their observed share: `generation.min_value_count` belongs to `b1_rag` and is not read. A table of few low-cardinality columns repeats whole rows, and the pipeline rejects the repeats (`row.duplicate`), as for any engine.
- **Three settings do not reach the model's columns:** `generation.similarity`, `generation.row_structure` and the temporal age floors. Those columns follow the sample.
- **An open code list keeps its NULLs in the model and its values out of it** (D9). Two launches of the first sweeps show both sides:

| Table | Columns | Rows with a code seen once | Route |
|---|---|---|---|
| claims, 2,296 reference rows (`20261205T164848Z-inpatient_claims-b3_diffusion-b3`) | every diagnosis and procedure code | 11 to 57 in 100 | text |
| payments, 10,000 rows (`20261205T162005Z-transactions-b3_diffusion-b3`) | merchant category code (96 values), state (57 values) | at most 1 in 1,000 | in the model |
| payments, the same launch | merchant, its city, its ZIP code | 5, 3 and 5 in 100 | text |

  A column at 1 to 5 in 100 changes route when `closed_vocabulary_unseen_mass` moves. The route of `b1_rag` moves with it.
- **A kept code list costs `max_categories` features.** Ten of them take 320 of the default 512. The cap then leaves later columns of the schema to independent draws.

**Operation:**

- **The launcher's preflight does not call `torch_problem()`.** On workers without PyTorch, a launch fails in `setup()` after submission, not before it.
- **A new opt-in test marker, `torch`,** covers the fitted-engine tests and the engine's contract tests. CI has no PyTorch, and runs the encoding tests and the path without it.
- **On macOS, FAISS and PyTorch in one process can abort,** because each brings an OpenMP runtime. The two test selections therefore run apart. A `b3_diffusion` launch does not load FAISS.

## Acceptance

In the order that they can be run:

1. `uv run pytest -m torch -q` passes. On an invented table, the fitted engine keeps a planted correlation of 0.99 within 0.08, and a category's effect on a number within 12 %. The independent draws of `b2_library` keep neither (below 0.1 and below 10 %). NULL rates are within 5 points. The same seed gives the same rows, and two fits of one sample give the same model.
2. The default selection passes with no PyTorch installed. The import of `sdfb_core.engines` loads neither `torch` nor `apache_beam`.
3. On the local loop, for a scenario with dependent columns, `loop.py run --engine b3_diffusion` lands the requested rows with `validation_runs.status = PASSED`. `loop.py compare` against `b1_rag` (coupled) shows pair metrics that are not worse beyond the seed-to-seed spread. Column metrics and copying tests have not `moved` for the worse. If the pair metrics are worse than the copula's, the engine stays opt-in and this ADR says so.
4. On the local loop, a launch with `--relationships`: every child key is a landed parent key, and no primary key repeats. On the driven children of the first sweeps (`accidents_es.people`, `claims.inpatient_claims`), `row.null_pattern_tvd` is not worse than that of `b1_rag` beyond the spread (D3, D10).
5. On an L4 worker: `b3_fit device=cuda`, a fit of 3,000 steps under 30 s for a table of 100 columns, and a run of 1,000,000 rows. Its generation stage is at most 3 times slower than that of `b1_rag`.
6. Two workers of one Dataflow job log the same `b3_fit seed`, and losses equal to four decimals.

Until 3 to 6 are accepted, the status stays Proposed and `b1_rag` stays the default engine. [The comparison](../designs/2026-12-08-engines-compared.md) holds the readings of 3 and 4 so far.

**Open, from that comparison (§8 and §9):**

- **Copied values.** The decoder can land a number that one sample row holds, and `field.value_memorization_lift` fails on two datasets. A floor of ten rows, like that of `b1_rag`, would close it.
- **No plan on record.** The engine does not implement `plan_columns` ([ADR 0051](0051-column-routes-on-record.md)). The evaluator then scores its text columns as categories, so its column metrics do not compare with those of the other engines.
- **The order of the claims' dates** breaks on 15 % of the rows. `b1_rag` and `b2_library` derive one date from the other.
