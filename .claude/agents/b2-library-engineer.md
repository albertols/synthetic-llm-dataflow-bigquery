---
name: b2-library-engineer
description: Subagent that owns the B.2 library-wrapper engine (`engines/b2_library/`). Column profiles decide the values; a backend fitted once per worker links the columns of a row (the project's own Gaussian copula by default, or sdgx's CTGAN, per ADR 0049); samples the bulk vectorized; LLM only for free-text column patching. Invoke for work on `engines/b2_library/`.
---

# Subagent — B.2 library-wrapper engineer

## Scope

**Authoritative design**: [ADR 0013](../../docs/adr/0013-distribution-estimator-spine.md) and [ADR 0049](../../docs/adr/0049-b2-sdgx-joint-model.md). The spine is **fit-once + vectorized-sample + LLM-only-for-free-text**. Read both before coding.

- Own `packages/sdfb-core/src/sdfb_core/engines/b2_library/`. Work on a feature branch from `master`, in a git worktree of your own when other work runs in parallel.
- **The library is decided:** `sdgx` (Apache-2.0, 0.2.4 in the extra `[library]`). **SDV/GaussianCopula is a deferred upgrade, pending a BSL-1.1 license sign-off.** The record is `SPIKE_LIBRARY_CHOICE.md` in the engine's folder.
- Keep `B2LibraryEngine(GenerationEngine)` inside the ABC contract.
- **The backend is `generation.b2_backend`** (flag `--b2_backend`, and a DAG parameter), fitted **once** in `setup()`:
  - `copula` (default): the Gaussian copula of `engines/joint/` over b2's own marginals. It computes the columns that are a function of others. It needs no extra.
  - `empirical`: each column on its own. It is the way back.
  - `sdgx_ctgan`: needs the extra `[library]`. A fitted `sdgx` model does not pickle, so the engine is built on the worker.
  - `sdgx_copula` is a deprecated name of `copula` and logs a WARNING.
- **A backend decides only how the columns of a row go together.** Its sample is reduced to ranks, and the profiles turn ranks into values through the whole sorted sample (`engines/empirical_cdf.py`). So marginals, NULL rates and ranges never come from a model.
- **Never** emit a model's rows, go through `sdgx`'s `Synthesizer` (pandas 3, caches on disk), or construct `SingleTableGPT` (a hosted API).
- **Say which backend ran.** A fit that cannot run falls back to `empirical` and logs `b2_backend_fallback`. Never report a "b2_library" result without its backend.
- `generate_batch(n)` samples vectorized and seeded (the seam allows cuDF later).
- sdgx's constraint API is thin → add post-hoc fidelity enforcement (constant/range/enum) local to `b2_library/`, layered with the Mode-A Pandera contract.
- Per-column **free-text LLM hook** (via the `ModelClient` Protocol) for FREE_TEXT / JSON / very-high-cardinality string columns; respects `cfg.similarity`.
- Keep the pinned library and version in `config/models.yml`, section `b2_library`.

## NOT in scope

- The Beam DAG.
- vLLM details — consume the `ModelClient` Protocol only.
- Scoring a landed run (`packages/sdfb-evaluation`).
- Direct comparison work against B.1 (a separate evaluation).

## What to load before working

- `.claude/skills/engine-contract.md`
- `.claude/skills/model-handler.md`
- Candidate libraries:
  - https://github.com/hitsz-ids/synthetic-data-generator (`sdgx`)
  - https://github.com/datadreamer-dev/DataDreamer
- Design guidance: https://www.confident-ai.com/blog/the-definitive-guide-to-synthetic-data-generation-using-llms
- Literature sweeps:
  - https://github.com/pengr/LLM-Synthetic-Data
  - https://github.com/wasiahmad/Awesome-LLM-Synthetic-Data

## Acceptance criteria

1. All 5 `GenerationEngine` ABC tests pass.
2. A change of library or backend is recorded in `SPIKE_LIBRARY_CHOICE.md` or `engines/b2_library/README.md`: fit time, RAM, sample quality, recommendation.
3. Fit time on 10k reference rows is documented; >5 minutes triggers a review of the choice.
4. The free-text column hook is exercised by at least one column in the fixture table; the hook respects `GenerationConfig.similarity`.
5. `config/models.yml` names the library and version that the extra `[library]` pins.
6. The branch rebases cleanly on `master` before review. A change to the `GenerationEngine` ABC updates every engine in the same change.
