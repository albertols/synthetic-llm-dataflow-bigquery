# `b2_library`: column profiles, and a backend that links the columns

`B2LibraryEngine` implements [`GenerationEngine`](../base.py). It profiles each column of the reference sample once per worker, and draws every row from the profiles with NumPy. The model only fills free-text columns ([ADR 0013](../../../../../../docs/adr/0013-distribution-estimator-spine.md), [ADR 0049](../../../../../../docs/adr/0049-b2-sdgx-joint-model.md)).

## What links the columns: `generation.b2_backend`

![Under each value of b2_backend, a source of ranks feeds the column profiles, which give the values; only the copula also computes columns](../../../../../../docs/assets/diagrams/b2-backends.svg)

*The backend decides where in its distribution each value of a row falls. The profile decides the value.*

| Value | Ranks come from | Between columns | Fit |
|---|---|---|---|
| `copula` (default) | the Gaussian copula of [`engines/joint`](../joint) | rank dependence, NULLs together, and computed columns: an order, a sum, a calendar part, a code and its label | NumPy on the CPU. The same rows give the same model |
| `empirical` | the seeded generator, per column | nothing | none |
| `sdgx_ctgan` | the CTGAN of [`sdgx`](https://github.com/hitsz-ids/synthetic-data-generator) | what the GAN learns in its epochs, no computed column | over a minute on the CPU. Never the same model twice. Needs the `library` extra |

- **Set it** with `--b2_backend`, the DAG or template parameter of that name, or a config file. It shapes no stored cache.
- **The way back** to every release before 2026-12-06 is `empirical` ([example](../../../../../../config/generator.local.empirical.example.yaml)).
- **`sdgx_copula`** is a deprecated name of `copula`. It logs `b2_backend_renamed` once per process.
- **The same under every backend:** marginals, NULL rates, ranges, rounding and `similarity`. No value that a model emits reaches a row.

**How the copula works** (`copula_backend.py`). Each column becomes the normal scores of one latent, and a run of equal values shares one score. One more latent holds each row's NULL pattern. Every pair is measured on the rows that hold both, and the correlation matrix is the model. The rules of a row come from the reference rows (`joint.relations`) and are applied after each draw (`joint.derive`).

**How the GAN works** (`sdgx_backend.py`). CTGAN is fitted in memory on scores, category tokens and NULL patterns. Its sample becomes ranks ([figure and readings](../../../../../../docs/designs/2026-12-03-b2-sdgx-backend.md#2-how-it-works)).

## When a fit cannot run

The empirical draws then generate the table, and the log says why:

```
SDFB_MILESTONE name=b2_backend_fallback backend=empirical reason=nothing_to_couple model=copula detail='1 latents, 12 rows'
SDFB_MILESTONE name=b2_backend_fallback backend=empirical reason=sdgx_not_installed scope=process detail="no module named 'sdgx'"
SDFB_MILESTONE name=b2_backend_fallback backend=empirical reason=sdgx_fit_failed model=ctgan error=… detail=…
```

- The copula needs 30 reference rows and two latents. CTGAN needs 50 rows.
- The `sdgx` probe speaks once per process, the others once per table.
- A fit that ran logs `b2_backend_fitted backend=copula columns=… null_patterns=… relations=… derived=… seconds=…`.
- `generation_plan backend=` names what sampled each table: `copula`, `empirical`, `sdgx_ctgan`, `copula_fallback_empirical` or `sdgx_fallback_empirical`.

## Life of the engine

| Call | How often | What it does |
|---|---|---|
| `setup()` | once per worker, idempotent | profiles the columns (`fidelity.py`) and fits the backend |
| `generate_batch(n, cfg)` | many times, on the CPU | draws n seeded rows, fills free text (`freetext.py`), clamps constants, ranges and enums, and yields `GeneratedRecord` |
| `teardown()` | once | releases the model |

A drawn NULL stays wherever the column is nullable. The Mode A Pandera contract checks the rows again, and rejects go to the DLQ.

## Modules

| File | Job |
|---|---|
| `engine.py` | `B2LibraryEngine`: life cycle, choice of the backend, pickling |
| `fidelity.py` | column profiles (`ColumnKind`, `ColumnProfile`) and `enforce_value` |
| `backends.py` | `EmpiricalBackend`, and `sample_column`, which turns uniforms into values for every backend through [`engines/empirical_cdf.py`](../empirical_cdf.py). Also the `sdgx` probe |
| `copula_backend.py` | `CopulaBackend`, the default |
| `rules.py` | this engine's side of the computed columns |
| `frame.py` | what a joint model reads off the reference rows: a number line per column, and each row's NULL pattern |
| `temporal.py` | kinds of temporal columns, the age floor, and the temporal draw |
| `sdgx_backend.py` | `SdgxBackend`: the frame, the seeded fit on the CPU, and the ranks. It imports `sdgx` in `fit()` only |
| `freetext.py` | the free-text hook: a bounded pool of unique values, drawn with replacement |

`b5_nemo_safe_synthesizer` extends this engine with `backend="empirical"` for the columns that its model does not write.

## `similarity`

| Where | Near 1 | Near 0 |
|---|---|---|
| categories (`_similarity_to_sampling_temperature`) | the most frequent value | flat over the observed values |
| free text (`similarity_to_temperature`, `_blend_pools`) | a low model temperature, and more observed values | a high temperature, and more values from the model |

## Limits

- The package imports no Beam, no vLLM and no GCP client. `sdgx` and torch load inside `SdgxBackend.fit()`.
- With `copula` or `empirical`, a fitted engine pickles. A fitted `sdgx` model does not, and says so. The pipeline builds the engine on the worker, in `setup()`.
- A string column above 50 distinct values goes to free text, also when it is a code list ([ADR 0049](../../../../../../docs/adr/0049-b2-sdgx-joint-model.md), R6).

## Tests

```bash
uv run pytest -m "not gpu and not gcp" -q            # the ABC contract (on the copula) and the engine's tests
uv sync --all-packages --group dev --extra library   # sdgx 0.2.4 and torch
uv run pytest packages/sdfb-tests/tests/unit/engines/test_b2_sdgx_backend.py -q
```

Without the extra, the tests that fit `sdgx` itself are skipped. The rest run on a stand-in model.

Why `sdgx` was chosen: [`SPIKE_LIBRARY_CHOICE.md`](SPIKE_LIBRARY_CHOICE.md). Why it did not run before 2026-12-03: [the backend assessment](../../../../../../docs/designs/2026-11-16-b2-library-backend-assessment.md).
