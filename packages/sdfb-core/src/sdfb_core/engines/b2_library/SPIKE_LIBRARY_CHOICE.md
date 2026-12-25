# Library choice for `b2_library`

**Status:** Decided: `sdgx`. No bake-off was run. The choice rests on licence, maintenance and fit with the design of [ADR 0013](../../../../../../docs/adr/0013-distribution-estimator-spine.md).

| Date | What changed |
|---|---|
| 2026-11-13 | The selection had never run. `sdgx` 0.2.0 has no `DataFrameConnector`, and 0.2.1 to 0.2.4 require `numpy<2`. The NumPy backend sampled every run |
| 2026-11-16 | [The backend assessment](../../../../../../docs/designs/2026-11-16-b2-library-backend-assessment.md) lists what a working fit takes, the alternatives and three ways forward |
| 2026-12-03 | `sdgx` 0.2.4 fits, held beside numpy 2 by one override ([ADR 0049](../../../../../../docs/adr/0049-b2-sdgx-joint-model.md)) |
| 2026-12-06 | The default backend is this repository's own Gaussian copula. `sdgx`'s CTGAN stays as `sdgx_ctgan` |

## Decision

**`sdgx` (hitsz-ids), the CTGAN family, pinned in the `library` extra** (`sdgx==0.2.4`; it was `>=0.2.0` when decided).

| Candidate | Licence | Verdict |
|---|---|---|
| **`sdgx`** | Apache 2.0 | **Selected.** It has CTGAN and statistical models. Its in-memory connector suits a Beam worker that writes no file |
| SDV, `GaussianCopula` | BSL 1.1 | **Deferred.** It is stronger: more constraints, more deterministic sampling. The licence needs a legal review before production |
| DataDreamer | Apache 2.0 / MIT | **Not selected.** It orchestrates LLM prompts and does not fit tables. The free-text hook already covers that job, and a second LLM stack inside a DoFn is redundant |

The LLM does not write the rows. One prompt per row is about 9,500 times slower than statistical sampling, and it moves the distributions toward token frequency (ADR 0013).

## How `sdgx` is wired

- `SdgxBackend` imports `sdgx` inside `fit()` only, because it pulls torch.
- It fits `CTGANSynthesizerModel` itself, in memory, on the CPU and from a seed. It never uses `Synthesizer`, which changes a process-wide pandas option and caches rows on disk.
- The model's rows never land. The engine's [README](README.md) shows what does.
- `sdgx`'s constraint API is thinner than SDV's. So `fidelity.py` holds ranges, enums and constants after the draw.

## Measurements

| Metric | Threshold | Result |
|---|---|---|
| Fit, 10,000 reference rows | over 5 minutes triggers a review | 77.1 s for `sdgx_ctgan` on `trips` ([readings](../../../../../../docs/designs/2026-12-03-b2-sdgx-backend.md#1-evidence)). A real wide table is not measured |
| Peak memory during the fit | fits beside vLLM in the worker's RAM | not measured on a worker |
| Sample quality | constants stay constant, numbers stay in range, categories are plausible | the profiles hold these, whatever the model does |

If a fit is too slow, sample fewer reference rows, lower the epochs, or use `copula`, which needs no library.

The pin is in `packages/sdfb-beam/pyproject.toml` (extra `library`), and `config/models.yml` names it under `b2_library`.
