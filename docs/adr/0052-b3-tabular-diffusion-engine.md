# ADR 0052 — A third engine, `b3_diffusion`: a tabular diffusion model of whole rows, fitted on the reference sample once per worker and sampled in bulk

**Status:** PROPOSED (2026-12-05). Unit tests, the engine contract tests and an in-process pipeline run are green; the numbers below are measured on invented tables on one laptop CPU. **Not yet run on a GPU or on Dataflow**, and not yet accepted: the acceptance below decides whether it stays.
**Revised** 2026-12-06, after the first five-seed sweeps on the local loop: single tables kept their pairs about as well as `b1_rag`, and driven child tables did not. D2 and D3 now say where a column's NULLs are decided, D5 says the pool branch fits nothing, and D9 (a code list the sample has saturated) and D10 (a NULL drawn stays a NULL, the root cause) are new.
**Extends:** [ADR 0006](0006-generation-engine-abc.md) (a third implementation of the ABC; the seam is unchanged) · [ADR 0013](0013-distribution-estimator-spine.md) (fit once in `setup()`, sample the bulk vectorized, the LLM only for free text: this engine's estimator is a diffusion model, and it is the first whose values are its own) · [ADR 0043](0043-generator-config.md) (eight catalogued keys in a new `diffusion` section; none shapes a cache key).
**Keeps:** [ADR 0031](0031-joint-fk-key-draws.md), [0036](0036-parent-driven-fanout-generation.md), [0037](0037-multi-parent-children.md), [0046](0046-driving-key-candidate-keys.md) (keys never enter the model and are laid over its rows by the shared machinery) · [ADR 0023](0023-source-domain-pool-rejection.md) / [0024](0024-prompt-constraint-contract.md) (free text and shaped identifiers go through `FreeTextHook` unchanged) · [ADR 0034](0034-generation-throughput-single-barrier-shared-engines.md) (the fitted state is read-only; one engine serves many threads) · [ADR 0001](0001-no-managed-gcp-services.md) (PyTorch on the worker, nothing managed, no Hub, no weights to ship: the model is fitted in the job).
**Does not replace:** [ADR 0048](0048-row-coherent-sampling.md). `b1_rag` keeps its own marginals and couples them with a Gaussian copula and exact rules; this engine learns the joint and has no exact rules.

## Context

`b1_rag` and `b2_library` profile each column of the reference sample and draw from the profiles. What ties the columns of a row together was absent until [ADR 0048](0048-row-coherent-sampling.md) gave `b1_rag` a Gaussian copula, which keeps monotone dependence between pairs, and a set of exact rules read off the data. A copula over one latent per column cannot say that a category changes the whole distribution of a number, or that three columns move together in a way no pair shows. `b2_library` was built to wrap a library model that would, and that library has never fitted in a run (the b2 package's README).

A model of whole rows is the direct answer, and the literature now has one that is small enough to write and fit inside a worker:

- **TabDDPM** ([Kotelnikov, Baranchuk, Rubachev and Babenko, ICML 2023](https://arxiv.org/abs/2209.15421)): a denoising diffusion model over the row, an MLP denoiser, numbers through a quantile transform to a normal, trained in minutes on tables of this size. It is built on DDPM ([Ho, Jain and Abbeel 2020](https://arxiv.org/abs/2006.11239)) with the cosine schedule of [Nichol and Dhariwal 2021](https://arxiv.org/abs/2102.09672).
- **DDIM** ([Song, Meng and Ermon 2021](https://arxiv.org/abs/2010.02502)) samples such a model deterministically in tens of steps instead of a thousand, which is what makes a million rows affordable.

The reference sample a launch already carries (up to about 10,000 rows in `GenerationContext.reference_rows`) is the training set. Nothing else is needed: no weights in GCS, no Hub, no managed service.

## Decision

```mermaid
flowchart LR
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563
  REF["🐼 reference rows<br/>up to ~10,000"]:::data
  subgraph setup["setup(), once per worker process"]
    P["⚙️ profile<br/>b2's profiler"]:::cpu
    E["⚙️ encode<br/>one vector per row"]:::cpu
    F["⚙️ fit the denoiser<br/>3,000 steps, seeded"]:::cpu
    C["⚙️ calibrate the decoder<br/>on 8,192 rows of the model"]:::cpu
  end
  subgraph batch["generate_batch(n), many times"]
    S["🎲 DDIM, 50 steps<br/>chunks of 8,192"]:::cpu
    D["⚙️ decode"]:::cpu
    O["🔑🧠 keys, free text,<br/>constants: b2's machinery"]:::gpu
    V["✅ validate, yield every row"]:::cpu
  end
  REF --> P --> E --> F --> C
  C --> S --> D --> V
  P --> O --> V
```

### D1 — an engine of its own, registered as `b3_diffusion`

A third `GenerationEngine` under `sdfb_core/engines/b3_diffusion/`, chosen with `--engine b3_diffusion` on every launch surface. It is not a flag of `b2_library`: it produces rows by another mechanism, which is the case the engine contract reserves for a new engine. The pipeline, the validation stages, the gate and the audit are the ones every engine runs through.

### D2 — the row as a vector: scores, slots and NULL flags

`encoding.py`, NumPy only, fitted on the reference sample:

| Column | Features | To the vector | Back |
|---|---|---|---|
| a number, an instant (as its epoch) | 1 | its rank in the sample to a uniform, the uniform to a standard normal score (`joint.normal.ppf`, [ADR 0048](0048-row-coherent-sampling.md)); a run of ties is spread over the whole interval it fills | the score to a position in the sorted sample: interpolated between two values seen once, a sample value as it is next to one the sample repeats; never outside the observed range; INT64 rounded, NUMERIC at its declared scale |
| a category (BOOL, STRING, any scalar the profiler reads as one) | one per value, at most `max_categories` | +1 for the row's value, -1 for the others | the largest feature wins |
| a category with more values than slots | `max_categories` | the most frequent keep a slot each, the rest share the last | the shared slot is resolved by a draw from those values' own shares |
| a string code list the sample has saturated (D9) | as a category | as a category | as a category |
| NULL, for a NULLABLE column that holds NULLs | 1 more per NULL block | the columns NULL on exactly the same rows of the sample share one flag, +1 where the row has no value | NULL where the flag is above its cut, for every column of the block at once |

A REQUIRED column has no flag and cannot come back NULL. A NULL block (a code and its label, absent together) comes back NULL together on every row by construction, where one flag per column held it only as well as the model learned it. Categories are ±1 features under the same Gaussian diffusion as the numbers, decoded by the largest (the analog-bits reading of discrete data, [Chen, Zhang and Hinton 2023](https://arxiv.org/abs/2208.04202)), not TabDDPM's separate multinomial diffusion: one process, one loss, one sampler.

Columns are encoded in schema order until the row is `max_encoded_width` wide; the value features come first in the vector and the flags after them. A column that does not fit is drawn independently by b2's sampler and named in the plan (`width_capped`); its NULL flag still enters the model while there is room (D3).

### D3 — what never enters the model, and the NULLs that do

The values of primary, identity and candidate keys, FK tuples, a driven child's driving and cell columns, free text, JSON, shaped identifiers, constants, STRUCT and REPEATED columns. Each goes through the mechanism `b2_library` uses for it, called from this engine: the empirical samplers, `FreeTextHook`, `bind_fk_key_pools`, `apply_candidate_keys`, `expand_keys` and the conditional draws. One exception to "as b2": a nested or REPEATED column is drawn as a whole observed value, where b2's categorical route yields a string the record model refuses.

Where a column is NULL is decided in the model for every column no key mechanism writes, whatever route its value takes:

```mermaid
flowchart LR
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563
  subgraph model["inside the model"]
    V["⚙️ value features<br/>numbers, categories"]:::cpu
    N["⚙️ one flag per<br/>NULL block"]:::cpu
  end
  subgraph out["value drawn outside"]
    T["🧠 free text, shaped<br/>identifiers"]:::gpu
    C["⚙️ constants, nested,<br/>over the width cap"]:::cpu
  end
  K["🔑 keys, FK tuples,<br/>fan-out columns"]:::cpu
  R["⚪ row"]:::data
  V --> R
  N -- "NULL mask" --> R
  T -- "drawn without NULLs" --> R
  C -- "drawn without NULLs" --> R
  N -. "laid over" .-> T
  N -. "laid over" .-> C
  K -- "their own NULLs" --> R
```

A column whose value is drawn outside the model for what its values are keeps its NULL flag in it (`fit_encoder(flag_only=...)`): the engine draws the value with no NULL share and lays the model's mask over it (`TableEncoder.null_masks`), so the column is NULL on the rows the rest of the row says, and NULL together with any column that shares its block. An FK tuple and a fan-out edge carry their own NULLs and keep them. The plan names every block (`null_blocks`); a column listed there and not in `modelled` has its value outside the model and its NULLs inside it.

### D4 — the denoiser predicts noise through two terms it does not have to learn

An MLP (`layers` hidden layers of `hidden_width`, SiLU, a sinusoidal embedding of the step) trained on the squared error of the predicted noise, on the cosine schedule with 1,000 steps. Its prediction is

`eps = sqrt(1 - a_t) · x_t + sqrt(a_t) · f(x_t, t)`, with `f` = MLP + one linear map from the input.

So `f` is the quantity [Salimans and Ho 2022](https://arxiv.org/abs/2202.00512) call *v*, and the two fixed terms are the preconditioning of [Karras et al. 2022](https://arxiv.org/abs/2206.00364) for data of unit scale. The reason is measured, on the invented 10,000 x 100 table below (457 features, hidden width 512, 3,000 steps):

| Denoiser | Scores sampled, spread vs the sample's | Mean error of a pair's correlation | NULL share, mean error |
|---|---|---|---|
| plain MLP predicting the noise | 2.8 times too wide | not read: the samples were noise | 0.29 |
| + `sqrt(1 - a_t) · x_t` | 1.18 | 0.056 | 0.053 |
| + the linear map from the input | 0.92 | 0.008 | 0.020 |

The rows were read during development, in a harness with 50 DDIM steps; the committed engine is the third. The plain MLP has to carry its whole input to its output through hidden layers barely wider than it: at high noise the noise is nearly the input, at low noise it is the input minus the row, scaled up. Doubling and tripling the fit steps did not move the second row. `max_encoded_width` may still not exceed `hidden_width` (the config refuses it): the linear map was measured up to 457 of 512, not beyond.

### D5 — fitted once per worker process, reproducibly

`fit_steps` optimiser steps (AdamW, a warm-up then a cosine decay, gradient norm clipped), each on `batch_rows` reference rows at random noise levels. Two things end a fit sooner: a sample so small that the steps would pass over it more than 500 times, and `fit_seconds_max` of wall clock.

Everything random in the fit comes from one CPU `torch.Generator`: the initial weights, the rows of each step, their noise levels, their noise. Its seed is a hash of the reference digest, the table, the `diffusion` settings and the encoded layout. Sampling noise comes from a CPU generator seeded from the batch's seed (`sdfb_core.seeding`), so a batch is a function of its seed and of the fitted model. The device is CUDA when a GPU has a gibibyte free, else the CPU.

Only the generating engine fits. The pipeline's pool branch (`sdfb_beam/dofns/pools.py`) builds an engine for its free-text pools and generates no row: there the engine profiles and binds as usual, fits nothing, does not ask for PyTorch and logs `b3_fit_skipped reason=pool_branch`. The first sweeps logged `b3_fit` twice per table, the same seed both times.

### D6 — the decoder is calibrated on the model's own output

After the fit the engine draws one chunk of 8,192 encoded rows from the model and fits the decoder to them (`TableEncoder.calibration`): a NULL flag is cut at the model's own quantile, so the share above it is the sample's NULL rate; a score becomes a uniform by its rank among the model's own scores of that column; category slots get offsets that make the shares of the largest slot the sample's (a convex problem, the dual of a transport of the rows onto the slots).

Without it the decoder passes on whatever a model's marginals miss. The same fitted model (the denoiser of D4, default settings), the same 10,000 rows drawn, decoded both ways on the two invented tables below:

| Reading (mean over columns, vs the reference) | 20 columns, face value | 20 columns, calibrated | 100 columns, face value | 100 columns, calibrated | `b2_library`, independent |
|---|---|---|---|---|---|
| numbers: Kolmogorov-Smirnov distance | 0.027 | 0.014 | 0.021 | 0.012 | 0.064 |
| categories: total variation | 0.083 | 0.018 | 0.063 | 0.017 | 0.010 |
| NULL rate, absolute error | 0.010 | 0.004 | 0.023 | 0.004 | 0.003 |
| pairs: rank correlation, absolute error | 0.013 | 0.013 | 0.017 | 0.016 | 0.122 / 0.104 |

Calibration moves the marginals and leaves the pairs where they were. Marginals are then the sample's by construction, as they are in the other two engines, and what the model contributes is how the columns of a row go together: about an eighth of the pair error of independent draws.

### D7 — the engine never drops a row

`b1_rag` and `b2_library` validate each row against the record model and discard the ones it refuses. This engine yields every row: a refused one is yielded unvalidated (`model_construct`), the pipeline's validation stage rejects it with its rule and its error, and it lands in the dead-letter queue. `b3_rows_invalid` counts them per batch. An engine whose values are its own must not be the place where a bad one disappears.

### D8 — PyTorch from the `embedding` extra, imported in `setup()`

No new dependency: PyTorch is already locked through sdfb-beam's `embedding` extra, which the GPU image installs. `sdfb-core` imports it inside the functions that use it, so importing the engine needs NumPy only. Where it is missing, `setup()` raises `TorchMissingError` naming the extra; `torch_problem()` answers the same question without raising, for a launcher that asks before it submits; none asks yet (Consequences). There is no fallback to independent sampling: an engine that cannot fit its model refuses to start.

### D9 — a string code list the sample has saturated is a category

b2's profiler sends every STRING column of more than 50 distinct values to free text, so a code column of hundreds of values never reached the "top values and a shared slot" row of D2: it stayed outside the model and the hook grew codes from its shape, drawn without regard to the rest of the row. The engine applies `b1_rag`'s test ([ADR 0048](0048-row-coherent-sampling.md) D6, `free_text.closed_vocabulary_unseen_mass`) after the key bindings: the share of rows holding a value seen once, the Good-Turing estimate of the chance that the next row holds a new value ([Good 1953](https://doi.org/10.1093/biomet/40.3-4.237)). One panel per mode of the key:

```mermaid
flowchart LR
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563
  subgraph on["closed_vocabulary_unseen_mass: 0.01, the default"]
    A["⚪ STRING column<br/>over 50 values"]:::data --> Q{"🛡️ rows with a value<br/>seen once ≤ 1 %?"}:::cpu
    Q -- yes --> M["⚙️ a category in the model<br/>31 slots + 1 shared"]:::cpu
    Q -- no --> T["🧠 text, outside the model<br/>its NULL flag inside"]:::gpu
  end
  subgraph off["closed_vocabulary_unseen_mass: null"]
    B["⚪ STRING column<br/>over 50 values"]:::data --> T2["🧠 text, outside the model<br/>its NULL flag inside"]:::gpu
  end
```

A list at or under the limit enters the model as a category: its `max_categories - 1` most frequent values a slot each, the rest one shared slot, resolved by a draw from their own shares. A list above it stays text: the shared slot draws from the rows the engine read, and on a list the sample has not saturated the codes seen once would come back as copies of those rows' values, which `field.value_memorization_lift` gates on every column that is not free text. As in `b1_rag`, a column routed to the model server (`route: "llm"`) is not tested, nor is a column a key mechanism writes. The plan carries each tested column's share and the limit (`unseen_mass`, `unseen_mass_limit`), so it says why each such column is a category or stays text; `closed_vocabulary` names each column kept.

### D10 — a NULL drawn for a nullable column stays a NULL

The root cause of the driven-child readings of the first sweeps (`row.null_pattern_tvd` 0.997 on a child, where `b1_rag` landed 0.014 and independent draws 0.495): a column NULL on all rows but a few, with one value on those, is a CONSTANT to b2's profiler, and b2's clamp (`enforce_value`) returns a constant column's value whatever was drawn, the NULL included. The engine sent every column outside its model through that clamp, so such a column landed never NULL, and almost every row's NULL pattern was one the source does not hold. Nothing in it was specific to `generate_for_keys`: a root table's batch went through the same clamp, and the child was the first table with such a column. The engine now passes a NULL drawn for a NULLABLE column through as it is; D3 then gives that column's NULLs to the model.

## Alternatives considered

- **TabSyn** ([Zhang et al., ICLR 2024](https://arxiv.org/abs/2310.09656)): a diffusion model in the latent space of a transformer VAE, with better published scores than TabDDPM on mixed tables. Not taken: it is two models and two fits (the VAE, then the diffusion), a transformer over column tokens, and several times the code and the setup time, for a table whose categories are low-cardinality by the time they reach the model (D2). It is the next step if one-hot rows prove too wide.
- **TabDDPM as published**: multinomial diffusion for categories, ancestral sampling over all 1,000 steps. Not taken as is: two diffusion processes and two losses for a gain the calibrated readings above do not call for, and a thousand network evaluations per row.
- **A library** (SDV, sdgx CTGAN, the TabDDPM reference code): a new dependency, and the b2 assessment ([`2026-11-16-b2-library-backend-assessment.md`](../designs/2026-11-16-b2-library-backend-assessment.md)) records what the last one cost. About 600 lines on PyTorch alone are easier to pin than a library's transitive pins.
- **A flag on `b2_library`**: its backend seam samples columns, not rows that carry their own NULLs and categories, and its engine drops refused rows (D7).
- **Extending the copula of ADR 0048**: it stays the cheaper answer where dependence is monotone and rules are exact. It has no way to hold a dependence that is neither.

## Consequences

- **Setup costs seconds to a minute of CPU per table and per worker process.** Measured on an Apple arm64 laptop, PyTorch 2.11 on the CPU with two threads, default settings (3,000 steps of 512 rows, 3 x 512), the machine shared with other jobs:

  | Invented table | Encoded width | `setup()` | of which fit | `generate_batch`, 10,000 rows | in batches of 1,000 | in batches of 16 | Peak RSS |
  |---|---|---|---|---|---|---|---|
  | 10,000 x 20 (19 modelled) | 91 | 49 s | 46 s | 4,300 rows/s | 4,200 rows/s | 1,100 rows/s | 0.5 GB |
  | 10,000 x 100 (99 modelled) | 457 | 74 s | 69 s | 2,500 rows/s | 2,250 rows/s | 640 rows/s | 0.9 GB |

  On the same machine with nothing else running, an earlier variant of the denoiser (no linear map) fitted the two tables in 26 s and 37 s and sampled 5,900 and 5,100 rows/s. A GPU has not been measured.
- **Throughput is below the other engines'**, whose bulk draw is a NumPy lookup: fifty network evaluations per row. Small batches pay the per-call overhead of fifty passes each; the launcher's default batch size already scales with the row count.
- **Every worker process fits its own model.** The seed is the same, so the models are the same where the arithmetic is: one machine type, one device. Across CPU types or between CPU and GPU the fits differ in the last bits and the rows with them, so a bundle retried on another kind of worker need not replay the same rows. A fit the clock stopped depends on the machine's speed and logs `b3_fit stopped=seconds` at WARNING.
- **Dependence is learned, not guaranteed.** On an invented table where one date never precedes another, the engine breaks the order on 4 rows in 100 (independent draws: 43). Exact rules stay with ADR 0048.
- **Its own values meet the validators as new values.** A continuous column comes back as numbers the sample does not hold, inside its range; rare categories come back exactly, at their observed share (`generation.min_value_count` is `b1_rag`'s and is not read); a table of few low-cardinality columns repeats whole rows and the pipeline rejects the repeats (`row.duplicate`), as it does for any engine.
- **`generation.similarity`, `generation.row_structure` and the temporal age floors do not reach the model's columns.** They follow the sample.
- **A new opt-in test marker, `torch`.** The fitted-engine tests and the engine's contract tests run only when `-m` names it; CI, which has no PyTorch, runs the encoding tests and the no-PyTorch path.
- **An open code list keeps its NULLs in the model and its values out of it** (D9). On the claims table of the first sweeps' launches (2,296 reference rows; `20261205T164848Z-inpatient_claims-b3_diffusion-b3`) every diagnosis and procedure code column holds a code seen once on 11 to 57 rows in 100: all stay text, joint with the row in where they are NULL and drawn on their own in what they hold. On the payments table (10,000 rows; `20261205T162005Z-transactions-b3_diffusion-b3`) the merchant category code and the state (96 and 57 values, a code seen once on at most 1 row in 1,000) enter the model; the merchant, its city and its ZIP code (5, 3 and 5 rows in 100) do not. A column at 1 to 5 in 100 is the one where moving `closed_vocabulary_unseen_mass` changes the route, and it moves `b1_rag`'s route with it.
- **A kept code list costs `max_categories` features.** Ten of them take 320 of the default 512, and the width cap then leaves later columns of the schema to independent draws (`width_capped`), with their NULL flags in the model while there is room.
- **`torch_problem()` is not wired into the launcher's preflight.** A launch with `--engine b3_diffusion` on a worker without PyTorch fails in the worker's `setup()` with `TorchMissingError`, after submission, not before it.
- **On macOS, FAISS and PyTorch in one process can abort** (each brings an OpenMP runtime). It predates this engine (`b2_library`'s backend imports PyTorch when it is installed) and is why the two test selections run apart. A `b3_diffusion` launch does not load FAISS.

## Acceptance

Falsifiable, in the order they can be run:

1. `uv run pytest -m torch -q` passes: on an invented table the fitted engine keeps a planted correlation of 0.99 within 0.08 and a category's effect on a number within 12 %, where `b2_library`'s independent draws keep neither (below 0.1 and below 10 %); NULL rates within 5 points; the same seed gives the same rows, and two fits of one sample the same model.
2. The default selection passes with no PyTorch installed, and importing `sdfb_core.engines` loads neither `torch` nor `apache_beam`.
3. On the local loop, for one scenario with dependent columns: `loop.py run --engine b3_diffusion` lands the requested rows with `validation_runs.status = PASSED`, and `loop.py compare` against `b1_rag` (coupled) shows the pair metrics not worse beyond the seed-to-seed spread, with the column metrics and the copying tests not `moved` for the worse. If the pair metrics are worse than the copula's, the engine stays opt-in and this ADR says so.
4. On the local loop, a relational launch (`--relationships`) with `--engine b3_diffusion`: every child key is a landed parent key and no primary key repeats.
   On the driven children of the first sweeps (`accidents_es.people`, `claims.inpatient_claims`), `row.null_pattern_tvd` is not worse than `b1_rag`'s beyond the seed-to-seed spread (D3, D10).
5. On an L4 worker: `b3_fit device=cuda`, a fit of 3,000 steps under 30 s for a table of 100 columns, and a 1,000,000-row run whose generation stage is not slower than `b1_rag`'s by more than a factor of 3.
6. Two workers of one Dataflow job log the same `b3_fit seed` and losses equal to four decimals.

Until 3 to 6 are run, the status stays PROPOSED and `b1_rag` stays the default engine.
