# B.2 library-wrapper engine (`b2_library`)

`B2LibraryEngine` — one of the two `GenerationEngine` implementations behind
the shared ABC (M1 §6). Library choice: **`sdgx`** (Apache-2.0). See
[`SPIKE_LIBRARY_CHOICE.md`](SPIKE_LIBRARY_CHOICE.md) for the decision record
(sdgx selected; SDV/GaussianCopula deferred pending BSL-1.1 sign-off) and the
fit-time / RAM / sample-quality measurement plan.

Design of record: [ADR 0013](../../../../../../docs/adr/0013-distribution-estimator-spine.md).

## What samples the rows: `generation.b2_backend`

The values of every column come from its profile (`fidelity.py`), through
`EmpiricalBackend.sample_column`: inverse-CDF numerics over 11 deciles,
empirical categoricals, jittered temporals. The backend decides one thing:
**where in its distribution each row's value falls**, and so whether the
columns of a row have anything to do with each other.

```mermaid
flowchart LR
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563
  R["⚪ reference rows"]:::data
  P["⚙️ column profiles<br/>fidelity.py"]:::cpu
  F["⚙️ sdgx model<br/>fitted once"]:::cpu
  U["🎲 uniforms<br/>one per cell"]:::cpu
  V["⚙️ sample_column<br/>inverse CDF"]:::cpu
  O["⚪ rows"]:::data
  R --> P --> V --> O
  R -. "sdgx_copula, sdgx_ctgan" .-> F -. "its sample's ranks" .-> U
  U --> V
```

| `b2_backend` | Uniforms come from | Dependence between columns | Fit |
|---|---|---|---|
| `empirical` (default) | the seeded generator, per column | none | none; bit for bit reproducible |
| `sdgx_copula` | `sdgx`'s Gaussian copula, fitted on the reference rows | rank dependence, columns NULL together | a second or two, CPU; the same model from the same seed |
| `sdgx_ctgan` | `sdgx`'s CTGAN, fitted on the reference rows | whatever the GAN learns in its epochs | minutes, CPU; not the same model twice |

How the sdgx backends work (`sdgx_backend.py`, [ADR 0049](../../../../../../docs/adr/0049-b2-sdgx-joint-model.md)):
the reference rows become a frame of normal scores, category tokens and one
column naming each row's NULL pattern; the model is fitted
on it in memory, on the CPU, from a seed; per batch its sample is reduced to
each cell's position in the model's own marginal, a uniform, and the
profiles turn the uniforms into values. So NULL rates, `similarity`,
temporal quantiles, ranges and rounding are the same under every backend,
and no value the model emits reaches a row. What each backend scores on the
local loop is in
[`docs/designs/2026-12-03-b2-sdgx-backend.md`](../../../../../../docs/designs/2026-12-03-b2-sdgx-backend.md).

The sdgx backends need the `library` extra (`sdgx` 0.2.4 and torch; the
image installs it). `sdgx` declares `numpy<2`, which the workspace lifts
with one `override-dependencies` entry in the root `pyproject.toml`.

When the fit cannot run, the table is still generated, by the empirical
draws, and the log says why:

```
SDFB_MILESTONE name=b2_backend_fallback backend=empirical reason=sdgx_not_installed scope=process detail="no module named 'sdgx'"
SDFB_MILESTONE name=b2_backend_fallback backend=empirical reason=sdgx_fit_failed model=copula error=… detail=…
SDFB_MILESTONE name=b2_backend_fallback backend=empirical reason=nothing_to_couple model=copula detail='1 columns'
```

The first is said once per process (`sdgx_incompatibility()` probes with
`importlib.util.find_spec`); the others once per table. A fit that ran logs
`b2_backend_fitted backend=sdgx_copula columns=… null_patterns=… seconds=…`,
and `generation_plan backend=` names the sampler per table: `empirical`,
`sdgx_copula`, `sdgx_ctgan` or `sdgx_fallback_empirical`.

The history (why `sdgx` did not fit before 0.2.4 was pinned, and the
options weighed) is in
[`docs/designs/2026-11-16-b2-library-backend-assessment.md`](../../../../../../docs/designs/2026-11-16-b2-library-backend-assessment.md).

## The spine (fit-once, vectorized-sample, LLM-only-for-free-text)

```
setup(model_client, ctx):       # once per Beam worker; idempotent
    profile reference_rows → per-column ColumnProfile          (fidelity.py)
    fit the statistical backend ONCE                            (backends.py)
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
table) on top of the Mode-A Pandera contract.

## Modules

| File | Responsibility |
|---|---|
| `engine.py` | `B2LibraryEngine` — lifecycle, orchestration, pickling hooks. Registers as `"b2_library"`. |
| `fidelity.py` | Column profiling (`ColumnKind`, `ColumnProfile`) + post-hoc enforcement (`enforce_value`). LOCAL to B.2; may consolidate to `engines/_fidelity.py` post-merge. |
| `backends.py` | Sampling-backend seam and `EmpiricalBackend` (pure NumPy, deterministic, the default and the reproducibility-contract backend). `sample_column` turns uniforms into one column's values for every backend. Also the once-per-process `sdgx` probe. |
| `sdgx_backend.py` | `SdgxBackend`: the frame a model is fitted on, the in-memory seeded CPU fit of `sdgx`'s copula or CTGAN, and the uniforms read off its sample (ADR 0049). `sdgx` is imported in `fit()` only. |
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
- With the empirical backend the fitted engine pickles across the Beam
  worker boundary (the dynamic Pydantic record model is rebuilt from `ctx`
  on unpickle — see `engine.__getstate__/__setstate__`). A fitted `sdgx`
  model does not pickle, and says so; the pipeline builds the engine on the
  worker, in `setup()`, so nothing asks it to.

## Running the contract + engine tests

```bash
uv run pytest -m "not gpu and not gcp" -q     # 5 ABC contract tests + B.2 unit tests
uv sync --all-packages --group dev --extra library   # sdgx 0.2.4 + torch
uv run pytest packages/sdfb-tests/tests/unit/engines/test_b2_sdgx_backend.py -q
```

The ABC contract runs the default backend, the deterministic NumPy one.
Without the `library` extra the tests that fit `sdgx` itself are skipped;
the rest of that file runs everywhere, on a stand-in model.
