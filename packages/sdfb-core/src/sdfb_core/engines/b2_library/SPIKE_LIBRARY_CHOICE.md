# B.2 library choice — spike write-up (M1 §6)

> **Status**: decided. `sdgx` is locked. This file is the spike record; once
> the choice is fully validated on the M4 it folds into this package's
> `README.md` (charter AC #2 / DRY policy). No bake-off was run — the
> decision was made on license + maintenance + spine-fit grounds (see
> [ADR 0013](../../../../../../docs/adr/0013-distribution-estimator-spine.md)).
>
> **2026-11-13: the selection never shipped.** The locked `sdgx` 0.2.0 has
> no `DataFrameConnector`, and 0.2.1–0.2.4 pin `numpy<2`; every b2 run has
> been sampled by the NumPy `EmpiricalBackend`. See the package
> [`README.md`](README.md#what-samples-the-rows-generationb2_backend).
> **2026-11-16:** what a working `sdgx` fit would take, the alternatives
> as published today, and three ways forward:
> [backend assessment](../../../../../../docs/designs/2026-11-16-b2-library-backend-assessment.md).
> **2026-12-03:** `sdgx` 0.2.4 fits, held beside numpy 2 by one override
> ([ADR 0049](../../../../../../docs/adr/0049-b2-sdgx-joint-model.md)).
> **2026-12-06:** the default backend is this repository's own Gaussian
> copula, not an `sdgx` model; `sdgx`'s CTGAN stays as `sdgx_ctgan`
> (ADR 0049's revision).

## Decision

**Use `sdgx` (hitsz-ids/synthetic-data-generator), CTGAN family, pinned in
the `[library]` extra (`sdgx==0.2.4` since 2026-12-03; `sdgx>=0.2.0` when
decided).**

| Candidate | License | Verdict |
|---|---|---|
| **`sdgx`** (hitsz-ids) | **Apache-2.0** | **Selected** — license-clean for production use; active; ships CTGAN + statistical models; in-memory `DataFrameConnector` fits the no-disk Beam-worker path. |
| SDV / `GaussianCopula` | BSL-1.1 | **Deferred upgrade path.** Technically stronger (richer constraint API, more deterministic sampling) but the Business Source License needs a legal review before production adoption. Recorded here, not adopted now. |
| DataDreamer | Apache-2.0/MIT | **Not selected** for the tabular spine — it is an LLM-orchestration framework (prompt/workflow), not a statistical tabular fitter. Its niche overlaps the free-text hook, which we already cover via the `ModelClient` Protocol; pulling a second LLM stack inside the Beam DoFn is redundant. |

Rationale in one line: of the candidates, `sdgx` is the only **license-clean,
statistical, in-memory-fittable** tabular library, and it slots directly into
the FASTGEN spine (fit-once in `setup`, vectorized `sample` in
`generate_batch`) without violating the no-Vertex / no-external-API
constraints.

## Why no per-row LLM generation (the spine)

Per ADR 0013: prompting the LLM per row is ~9,500× slower than statistical
sampling and collapses distributions toward linguistic-token frequency. So
the LLM is used **O(1)** (free-text columns only); `sdgx` provides the O(N)
statistical bulk.

## How `sdgx` is wired (this package)

*Rewritten 2026-12-06: the `Synthesizer` path this section described never
fitted (it needed a connector 0.2.0 lacks and pandas 3 broke it), and the
Gaussian copula is no longer `sdgx`'s
([ADR 0049](../../../../../../docs/adr/0049-b2-sdgx-joint-model.md) and its
revision of 2026-12-06).*

- `sdgx_backend.py::SdgxBackend` (`generation.b2_backend: sdgx_ctgan`) —
  `sdgx` is imported inside `fit()` only (it pulls torch). It fits
  `CTGANSynthesizerModel` itself, over an in-memory `DataFrameConnector`
  with `cacher="NoCache"`, on the CPU, from a seed derived from the reference
  digest, with numpy's and torch's process-wide generators seeded and
  restored around each call; never through `Synthesizer`, which flips a
  process-wide pandas option and caches rows on disk. A fitted model does
  not pickle (its metadata holds a lambda): the pipeline builds the engine
  on the worker.
- The model never sees a raw value and its rows are never emitted: it is
  fitted on normal scores, category tokens and one column naming each row's
  NULL pattern, and its sample is reduced to each cell's position in its own
  marginal, which the column profiles turn into values.
- The default backend is not `sdgx`'s: `copula_backend.py::CopulaBackend`
  fits the Gaussian copula of `sdfb_core/engines/joint` (ADR 0048), NumPy
  only, and computes the columns that are a function of others.
- Free-text / JSON / very-high-cardinality string columns are left out of
  every model and patched by the `ModelClient` free-text hook instead
  (`freetext.py`).
- `sdgx`'s metadata/constraint API is thinner than SDV's, so range / enum /
  constant fidelity is enforced **post-hoc** locally in `fidelity.py`
  (defense-in-depth on top of the Mode-A Pandera contract).
- `EmpiricalBackend` (pure NumPy) draws every column on its own: the
  `empirical` backend, and the fallback of the other two when a fit cannot
  run. The ABC reproducibility contract runs the default backend, the
  copula, which is NumPy only and deterministic (CTGAN is not the same model
  twice, across machines or runs).

## Measurements (charter AC #2 / #3)

These require the `[library]` extra (`uv sync --group dev --extra library`)
and are an **M4 task** — the laptop in this worktree had no reachable package index at the
time, so `sdgx` could not be installed or fitted here. To record on the M4:

| Metric | How to measure | Threshold |
|---|---|---|
| **Fit time, 10k reference rows** | time `SdgxBackend.fit()` with `epochs=100` on the real wide table | **> 5 min ⇒ spike review** (AC #3). Mitigations if breached: lower `epochs`, sub-sample reference, or switch this table to `EmpiricalBackend`. |
| **RAM (peak RSS during fit)** | `resource.getrusage` / `tracemalloc` around `fit()` | fits in the L4 worker's host RAM alongside vLLM (size the CTGAN batch down if contended). |
| **Sample-quality eyeball** | sample 1k rows, eyeball marginals vs. reference; confirm constants stayed constant, numerics in-range, categoricals plausible | qualitative pass; fidelity is also enforced by `fidelity.py` post-hoc. |

Empirical-backend timings (the laptop baseline, no fit cost beyond
profiling) are O(rows × columns) and sub-second for 10k rows; profiling is a
single pass over `reference_rows`.

## sdgx pin

Recorded in `config/models.yml` under `b2_library`, and in
`packages/sdfb-beam/pyproject.toml` `[project.optional-dependencies].library`.
