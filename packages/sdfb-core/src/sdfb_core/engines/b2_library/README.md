# B.2 library-wrapper engine (`b2_library`)

`B2LibraryEngine` — one of the two `GenerationEngine` implementations behind
the shared ABC (M1 §6). Library choice: **`sdgx`** (Apache-2.0), whose CTGAN is
one backend; the default backend is this repository's own Gaussian copula
(below). See [`SPIKE_LIBRARY_CHOICE.md`](SPIKE_LIBRARY_CHOICE.md) for the
decision record (sdgx selected; SDV/GaussianCopula deferred pending BSL-1.1
sign-off) and the fit-time / RAM / sample-quality measurement plan.

Design of record: [ADR 0013](../../../../../../docs/adr/0013-distribution-estimator-spine.md).

## What samples the rows: `generation.b2_backend`

The values of every column come from its profile (`fidelity.py`), through
`EmpiricalBackend.sample_column`: numbers and instants by inverse transform
through their whole sorted sample (`sdfb_core/engines/empirical_cdf.py`, the
same marginal `b1_rag` draws from; an instant a few rows share is moved off
itself), categoricals at their empirical frequencies. The backend decides
**where in its distribution each row's value falls**, and so whether the
columns of a row have anything to do with each other; under `copula` it also
computes the columns that are a function of others.

```mermaid
flowchart LR
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563
  R["⚪ reference rows"]:::data
  P["⚙️ column profiles<br/>fidelity.py"]:::cpu
  F["⚙️ joint model<br/>fitted once"]:::cpu
  U["🎲 uniforms<br/>one per cell"]:::cpu
  V["⚙️ sample_column<br/>inverse CDF"]:::cpu
  D["⚙️ derived columns<br/>copula only"]:::cpu
  O["⚪ rows"]:::data
  R --> P --> V --> D --> O
  R -. "copula, sdgx_ctgan" .-> F -. "coupled uniforms" .-> U
  U --> V
```

| `b2_backend` | Uniforms come from | Dependence between columns | Rules between columns | Fit |
|---|---|---|---|---|
| `copula` (default) | the Gaussian copula of `sdfb_core/engines/joint` (ADR 0048), fitted on the reference rows | rank dependence, a category along the latent it explains best, columns NULL together | computed: an order, a sum, a calendar part, a code and its label | NumPy, CPU; the same model from the same rows; pickles |
| `empirical` | the seeded generator, per column | none | broken at chance | none |
| `sdgx_ctgan` | `sdgx`'s CTGAN, fitted on the reference rows | whatever the GAN learns in its epochs | broken at chance | minutes, CPU; not the same model twice; needs the `library` extra |

`sdgx_copula`, the name the copula had while `sdgx` fitted it, still selects
`copula` and says so once per process (`b2_backend_renamed`, a WARNING).

The key is a flag (`--b2_backend`), a Composer DAG parameter, a Flex Template
parameter and a config file key; `empirical` is the way back, every release
before 2026-12-06 (`config/generator.local.empirical.example.yaml` locally).
It shapes no stored cache.

How the copula works (`copula_backend.py`, ADR 0049 revised 2026-12-06): each
column of the reference rows becomes the normal scores of one latent through
its own CDF (a run of equal values shares one score), one more latent holds
each row's NULL pattern, every pair of latents is measured on the rows that
hold both, and the correlation matrix is the model. A category with no order
of its own, and the NULL patterns, are cut in the order of the latent they
explain best. The rules of a row are read off the reference rows
(`joint.relations`) and applied after each draw (`joint.derive`); `rules.py`
is this engine's side of them. Under 30 reference rows, or with fewer than
two latents, the table is drawn as `empirical`.

How the GAN works (`sdgx_backend.py`): the reference rows become a frame of
normal scores, category tokens and one column naming each row's NULL
pattern; CTGAN is fitted on it in memory, on the CPU, from a seed; per batch
its sample is reduced to each cell's position in the model's own marginal,
a uniform. `sdgx` declares `numpy<2`, which the workspace lifts with one
`override-dependencies` entry in the root `pyproject.toml`.

So NULL rates, `similarity`, ranges and rounding are the profiles' under
every backend, no value a model emits reaches a row, and under `copula` a
derived column's value is its rule's. What the backends score on the local
loop: [`docs/designs/2026-12-03-b2-sdgx-backend.md`](../../../../../../docs/designs/2026-12-03-b2-sdgx-backend.md)
(sdgx's two models) and ADR 0049's revision (the copula on the open datasets).

When a fit cannot run, the table is still generated, by the empirical draws,
and the log says why:

```
SDFB_MILESTONE name=b2_backend_fallback backend=empirical reason=nothing_to_couple model=copula detail='1 latents, 12 rows'
SDFB_MILESTONE name=b2_backend_fallback backend=empirical reason=sdgx_not_installed scope=process detail="no module named 'sdgx'"
SDFB_MILESTONE name=b2_backend_fallback backend=empirical reason=sdgx_fit_failed model=ctgan error=… detail=…
```

The sdgx probe is said once per process (`sdgx_incompatibility()`); the
others once per table. A fit that ran logs `b2_backend_fitted backend=copula
columns=… null_patterns=… relations=… derived=… seconds=…` (or
`backend=sdgx_ctgan`), and `generation_plan backend=` names the sampler per
table: `copula`, `empirical`, `sdgx_ctgan`, `copula_fallback_empirical` or
`sdgx_fallback_empirical`.

The history (why `sdgx` did not fit before 0.2.4 was pinned, and the
options weighed) is in
[`docs/designs/2026-11-16-b2-library-backend-assessment.md`](../../../../../../docs/designs/2026-11-16-b2-library-backend-assessment.md).

## The spine (fit-once, vectorized-sample, LLM-only-for-free-text)

```
setup(model_client, ctx):       # once per Beam worker; idempotent
    profile reference_rows → per-column ColumnProfile          (fidelity.py)
    fit the backend ONCE: copula, empirical or sdgx_ctgan      (backends.py)
generate_batch(n, cfg):         # many times; cheap, CPU
    vectorized-sample n rows (seeded)                           (backends.py)
    enforce fidelity: constant / range / enum clamps            (fidelity.py)
    patch FREE_TEXT / JSON / high-cardinality cols via the LLM   (freetext.py)
    yield GeneratedRecord (Pydantic; Pandera + DLQ downstream)
teardown(): release the fitted model
```

The LLM runs **O(1)** in N (free-text columns only); the bulk N is sampled
vectorized on CPU. Fidelity is preserved *by construction* (constants copied,
numerics clipped to observed bounds, categoricals drawn from the empirical
table, a drawn NULL kept wherever the column is nullable) on top of the
Mode-A Pandera contract.

## Modules

| File | Responsibility |
|---|---|
| `engine.py` | `B2LibraryEngine` — lifecycle, orchestration, pickling hooks. Registers as `"b2_library"`. |
| `fidelity.py` | Column profiling (`ColumnKind`, `ColumnProfile`) + post-hoc enforcement (`enforce_value`). LOCAL to B.2; may consolidate to `engines/_fidelity.py` post-merge. |
| `backends.py` | Sampling-backend seam and `EmpiricalBackend` (pure NumPy, deterministic, every column on its own). `sample_column` turns uniforms into one column's values for every backend, through `sdfb_core/engines/empirical_cdf.py` for numbers and instants. Also the once-per-process `sdgx` probe. |
| `copula_backend.py` | `CopulaBackend`, the default: the Gaussian copula of `sdfb_core/engines/joint` over the profiles, the NULL-pattern latent, and the rules of a row applied after each draw (ADR 0049, revised 2026-12-06). |
| `rules.py` | This engine's side of the rules: its columns on a number line for `joint.relations`, and a computed number back as a cell for `joint.derive`. |
| `frame.py` | What a joint model reads off the reference rows: each column on a number line, and each row's NULL pattern. |
| `temporal.py` | Temporal classification, epoch round trips, the age floor, and the temporal draw. |
| `sdgx_backend.py` | `SdgxBackend`: the frame CTGAN is fitted on, the in-memory seeded CPU fit, and the uniforms read off its sample (ADR 0049). `sdgx` is imported in `fit()` only. |
| `freetext.py` | Per-column free-text LLM hook via the `ModelClient` Protocol. Bounded unique pool, sample-with-replacement, honors `cfg.similarity`. |

## `similarity` mapping

- **Backend categorical sampling** (`engine._similarity_to_sampling_temperature`):
  similarity→1 ⇒ temp→0 (collapse to the empirical mode, max mimicry);
  similarity→0 ⇒ temp→~2 (flatten toward uniform within the observed
  support, max diversity).
- **Free-text hook** (`freetext.similarity_to_temperature` + `_blend_pools`):
  similarity sets the LLM sampling temperature *and* biases the
  sample-with-replacement draw toward the observed reference pool (high
  similarity) vs. the LLM-generated pool (low similarity).

## Constraints honored

- Pure `sdfb-core`: no `apache_beam`, no `vllm`, no GCP. NumPy is the only
  always-on heavy dep (the vectorized-sampling backbone). `sdgx` (+ torch) is
  imported **lazily** inside `SdgxBackend.fit()` — importing this package
  works on a laptop with only base deps.
- An `sdgx` fit runs on the CPU (`device="cpu"`: on a worker the GPU is the
  vLLM server's), keeps the reference rows in memory (no `./.sdgx_cache`,
  no `./.ndarry_cache`) and leaves numpy's and torch's process-wide
  generators as it found them.
- Engines call only the `ModelClient` Protocol; never import vLLM.
- With the copula or the empirical backend the fitted engine pickles across
  the Beam worker boundary (the dynamic Pydantic record model is rebuilt from `ctx`
  on unpickle — see `engine.__getstate__/__setstate__`). A fitted `sdgx`
  model does not pickle, and says so; the pipeline builds the engine on the
  worker, in `setup()`, so nothing asks it to.

## Running the contract + engine tests

```bash
uv run pytest -m "not gpu and not gcp" -q     # 5 ABC contract tests + B.2 unit tests
uv sync --all-packages --group dev --extra library   # sdgx 0.2.4 + torch
uv run pytest packages/sdfb-tests/tests/unit/engines/test_b2_sdgx_backend.py -q
```

The ABC contract runs the default backend, the copula: NumPy only and
deterministic.
Without the `library` extra the tests that fit `sdgx` itself are skipped;
the rest of that file runs everywhere, on a stand-in model.
