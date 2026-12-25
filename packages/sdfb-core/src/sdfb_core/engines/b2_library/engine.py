#  Copyright 2026 The synthetic-llm-dataflow-bigquery Authors
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#      https://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
"""``B2LibraryEngine`` — the B.2 library-wrapper synthesis engine (M1 §6).

Implements the shared FASTGEN spine (ADR 0013, design §2/§4):

  setup(model_client, ctx):       # once per Beam worker, idempotent
      profile reference_rows → per-column ColumnProfile
      fit the backend ONCE (empirical, the copula, or sdgx's CTGAN: ADR 0049)
  generate_batch(n, cfg):         # many times; cheap
      vectorized-sample n rows from the fitted backend (seeded)
      enforce fidelity (constant/range/enum clamps, LOCAL to b2_library)
      patch FREE_TEXT / JSON / high-cardinality columns via the ModelClient hook
      yield GeneratedRecord
  teardown():                     # release the fitted model

The engine is built in ``DoFn.setup()``. With the empirical or the copula
backend all its state is plain data (profiles, a correlation matrix) and it
pickles across the worker boundary; a fitted sdgx model does not, and says
so. The bulk sampling is CPU/NumPy — only the bounded free-text pool touches
the GPU.

PURE sdfb-core: no ``apache_beam``, no ``vllm``, no GCP. ``sdgx`` (and
torch) are imported lazily inside the sdgx backend's ``fit()``, so importing
this module, and every backend but that one, works on a laptop with only
base deps installed.

Design: docs/DESIGN.md §2 Engines; §4 Relational generation; §5 Fidelity
(ADR 0013, 0023, 0030, 0031, 0036, 0037, 0046, 0049).
"""

from __future__ import annotations

import json
import logging
import threading
import zlib
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

import numpy as np

from sdfb_core.codegen import derive_record_model
from sdfb_core.contracts import GeneratedRecord
from sdfb_core.engines.b2_library import copula_backend
from sdfb_core.engines.b2_library.backends import EmpiricalBackend
from sdfb_core.engines.b2_library.copula_backend import CopulaBackend
from sdfb_core.engines.b2_library.fidelity import (
    ColumnKind,
    ColumnProfile,
    enforce_value,
    profile_table,
)
from sdfb_core.engines.b2_library.freetext import FreeTextHook
from sdfb_core.engines.b2_library.sdgx_backend import SdgxBackend
from sdfb_core.engines.base import (
    GenerationConfig,
    GenerationContext,
    GenerationEngine,
    ModelClient,
    apply_conditional_overrides,
    conditional_draws,
)
from sdfb_core.engines.candidate_keys import (
    apply_candidate_keys,
    bind_candidate_keys,
)
from sdfb_core.engines.fanout import FanoutPlan, expand_keys, span_starts
from sdfb_core.engines.fk_keys import bind_fk_key_pools
from sdfb_core.engines.generation_plan import (
    FOREIGN_KEY,
    build_constraints_detail,
    build_plan,
    build_plan_detail,
    log_plan_pretty,
    plan_labels,
    should_log_plan,
)
from sdfb_core.observability import log_milestone

_SDGX_PREFIX = "sdgx_"
# `sdgx_copula` named sdgx's Gaussian copula until 2026-12-05. The copula is
# now this repository's own (ADR 0049, revised), and a configuration that
# still says the old name gets it: old name -> the backend it selects.
_RENAMED_BACKENDS = {"sdgx_copula": copula_backend.NAME}
# The old names already warned about in this process.
_RENAMED_SAID: set[str] = set()
_RENAMED_LOCK = threading.Lock()


def _backend_named(choice: str) -> str:
  """The backend `choice` selects; a renamed one is said once per process."""
  current = _RENAMED_BACKENDS.get(choice)
  if current is None:
    return choice
  with _RENAMED_LOCK:
    said = choice in _RENAMED_SAID
    _RENAMED_SAID.add(choice)
  if not said:
    log_milestone(
        "b2_backend_renamed",
        level=logging.WARNING,
        asked=choice,
        backend=current,
        note=f"generation.b2_backend: {choice} is deprecated; "
        f"set {current}",
    )
  return current


class B2LibraryEngine(GenerationEngine):
  """Library-wrapper engine: fit-once statistical model + free-text LLM hook.

    The backend is chosen at ``setup`` time, by ``generation.b2_backend``
    (ADR 0049): ``copula`` (the default, a Gaussian copula over the column
    profiles, :class:`CopulaBackend`), ``empirical`` (every column drawn on
    its own from its profile) or ``sdgx_ctgan`` (sdgx's GAN,
    :class:`SdgxBackend`). The copula and the GAN decide how the columns of
    a row go together while the profiles still decide the values.
    ``backend`` overrides the configuration, for a test or a script.
    """

  name = "b2_library"

  def __init__(self, *, backend: str | None = None) -> None:
    self._backend_choice = backend
    self._ctx: GenerationContext | None = None
    self._record_model: type[GeneratedRecord] | None = None
    self._profiles: dict = {}
    self._free_text_cols: list[str] = []
    self._backend = None  # SamplingBackend | None
    self._freetext_hook: FreeTextHook | None = None
    self._fitted: bool = False
    # Enforced FK edges (ADR 0031) — joint parent-key tuple pools.
    self._fk_key_pools: list = []
    # A DRIVEN child's recipe (ADR 0036), bound in setup() from
    # ``ctx.fanout``; None keeps generate_batch's num_rows-driven path.
    self._fanout: FanoutPlan | None = None
    # Adopted candidate keys (ADR 0046), bound in setup().
    self._candidate_keys: list = []

  # -- lifecycle ----------------------------------------------------------

  def plan_columns(self, ctx: GenerationContext) -> dict[str, str]:
    """Column → its route, from the context alone (the ABC's contract):
        the labels of this engine's `generation_plan` milestone, with the
        columns of a foreign key named as such."""
    profiles = profile_table(
        ctx.table_schema,
        ctx.reference_rows,
        max_age_years=ctx.generator_config.generation.temporal_max_age_years_b2)
    foreign = {
        column for edge in (getattr(ctx, "fk_edges", None) or ())
        for column in (edge.get("cols") or ())
    }
    return dict(
        sorted((name, FOREIGN_KEY if name in foreign else label)
               for name, label in plan_labels(profiles).items()))

  def setup(self, model_client: ModelClient, ctx: GenerationContext) -> None:
    if self._fitted:
      return  # idempotent — never re-fit / re-profile.

    self._ctx = ctx
    self._record_model = derive_record_model(ctx.table_schema)
    self._profiles = profile_table(
        ctx.table_schema,
        ctx.reference_rows,
        max_age_years=ctx.generator_config.generation.temporal_max_age_years_b2)
    # FK columns take the parent's landed key TUPLES (ADR 0031),
    # drawn jointly per batch — mirroring B.1. The profile override
    # keeps them off the free-text path; the joint draw below owns
    # the values, overwriting whatever the backend sampled.
    self._fk_key_pools = bind_fk_key_pools(ctx)
    for pool in self._fk_key_pools:
      for i, fk_name in enumerate(pool.cols):
        base = self._profiles.get(fk_name)
        if base is None:
          continue
        values = tuple(dict.fromkeys(k[i] for k in pool.keys))
        self._profiles[fk_name] = ColumnProfile(
            name=base.name,
            bq_type=base.bq_type,
            kind=ColumnKind.CATEGORICAL,
            nullable=base.nullable,
            null_fraction=pool.null_fraction,
            categories=values,
            weights=tuple(1.0 / len(values) for _ in values),
        )
    self._candidate_keys = bind_candidate_keys(ctx)
    payload = getattr(ctx, "fanout", None)
    self._fanout = FanoutPlan.from_payload(payload) if payload else None
    if payload:
      assert self._fanout is not None
      for name in self._fanout.driving_cols:
        base = self._profiles.get(name)
        if base is not None:
          self._profiles[name] = ColumnProfile(
              name=base.name,
              bq_type=base.bq_type,
              kind=ColumnKind.CATEGORICAL,
              nullable=base.nullable,
              null_fraction=0.0,
              categories=(),
              weights=(),
          )
      fields: dict[str, Any] = {
          "driving_cols": ",".join(self._fanout.driving_cols),
          "cells": self._fanout.cells.size if self._fanout.cells else 0,
          "exact_cells": self._fanout.exact_cells,
          "mean_fanout": round(self._fanout.histogram.mean, 3),
          # ADR 0037 (design §8): the count of non-driving
          # conditional edges this plan resolves per key, and the
          # Top-M candidate cap (Task 6,
          # `ctx.fanout["candidate_cap"]`) when the launcher has
          # written one.
          "conditional": len(self._fanout.conditional),
      }
      candidate_cap = payload.get("candidate_cap")
      if candidate_cap is not None:
        fields["candidate_cap"] = candidate_cap
      log_milestone("fanout_bound", **fields)
    self._free_text_cols = [
        name for name, p in self._profiles.items()
        if p.kind is ColumnKind.FREE_TEXT
    ]
    self._freetext_hook = FreeTextHook(
        model_client,
        strict=ctx.strict_freetext,
        # ADR 0023 seam: B.2 builds pools lazily (no pool branch), so
        # the full-domain rejection set rides the generate-path ctx.
        source_value_store=getattr(ctx, "source_value_store", None),
    )

    # The pool branch builds free-text pools and never samples a row: a
    # joint model fitted there is a fit for nothing (a minute of CPU, for
    # CTGAN). It also leaves the plan line to the engine that does sample,
    # which is the one that knows whether its fit ran.
    choice = _backend_named(self._backend_choice or
                            ctx.generator_config.generation.b2_backend)
    idle = choice != "empirical" and bool(getattr(ctx, "pool_branch", False))
    backend = self._make_backend("empirical" if idle else choice, ctx)
    if ctx.reference_rows:
      backend.fit(ctx.reference_rows, self._profiles)
    self._backend = backend
    if not idle:
      self._log_generation_plan(ctx)
    self._fitted = True

  def _make_backend(self, choice: str, ctx: GenerationContext):
    if choice == "empirical":
      return EmpiricalBackend()
    # The columns this engine overwrites after sampling (parent keys, a
    # driven child's cells, adopted candidate keys) stay out of the model:
    # what it learned about them would be thrown away, and a key column
    # one-hot encoded is thousands of inputs.
    overwritten: set[str] = set()
    for pool in self._fk_key_pools:
      overwritten.update(pool.cols)
    if self._fanout is not None:
      overwritten.update(self._fanout.columns)
    for encoder in self._candidate_keys:
      overwritten.update(encoder.cols)
    if choice == copula_backend.NAME:
      # An identity column is coupled like any other and never computed
      # from one: a row is told apart by it.
      return CopulaBackend(skip=overwritten, drawn_only=ctx.identity_columns)
    if not choice.startswith(_SDGX_PREFIX):
      raise ValueError(f"unknown b2 backend {choice!r}")
    return SdgxBackend(
        choice.removeprefix(_SDGX_PREFIX),
        skip=overwritten,
        # The same reference rows give every worker the same seed.
        seed=zlib.crc32(ctx.reference_digest.encode("utf-8")),
    )

  def _backend_descriptor(self) -> str:
    """Which bulk sampler actually serves this run — a fit that fell back
        to independent columns (2026-07-22: CTGAN had never run in prod)
        must be visible here, not just in the b2_backend_fallback
        milestone."""
    if isinstance(self._backend, (CopulaBackend, SdgxBackend)):
      return self._backend.describe()
    return "empirical"

  def _log_generation_plan(self, ctx: GenerationContext) -> None:
    """ONE milestone mapping every column to its generation strategy —
        the b2 mirror of b1_rag's. B.2 free-text pools build lazily per
        batch (no pool_sources at setup); the run's bulk sampler is
        reported via `backend=` instead of a RAG seed strategy."""
    if not should_log_plan(self.name, ctx.reference_digest,
                           ctx.table_schema.fqn):
      return
    log_milestone(
        "generation_plan",
        engine=self.name,
        table=ctx.table_schema.fqn,
        columns=len(self._profiles),
        backend=self._backend_descriptor(),
        plan=json.dumps(build_plan(self._profiles), separators=(",", ":")),
        columns_detail=json.dumps(
            build_plan_detail(self._profiles), separators=(",", ":")),
    )
    # Fetched constraint clauses, verbatim — the b1 mirror (2026-08-20
    # follow-up: a Terraform description edit must be verifiable from
    # worker logs without a --prompt_debug run).
    constraints = build_constraints_detail(self._profiles)
    if constraints:
      log_milestone(
          "prompt_constraints_found",
          engine=self.name,
          table=ctx.table_schema.fqn,
          columns=",".join(constraints),
          count=len(constraints),
          enabled=bool(getattr(ctx, "prompt_constraints", True)),
          detail=json.dumps(constraints, separators=(",", ":")),
      )
    log_plan_pretty(self.name, ctx, self._profiles)

  # -- pickling across the Beam worker boundary ---------------------------
  #
  # The dynamically-created Pydantic record model (`create_model`) is the
  # one piece of state that may not pickle reliably, so we drop it on dump
  # and rebuild it from the (picklable) `TableSchema` in `ctx` on load. The
  # empirical and copula backends, the profiles, and the free-text hook are
  # all plain data. A fitted sdgx model does not pickle
  # (`SdgxBackend.__getstate__`); the pipeline builds the engine on the
  # worker, so nothing asks it to.

  def __getstate__(self) -> dict:
    state = self.__dict__.copy()
    state["_record_model"] = None
    return state

  def __setstate__(self, state: dict) -> None:
    self.__dict__.update(state)
    if self._record_model is None and self._ctx is not None:
      self._record_model = derive_record_model(self._ctx.table_schema)

  def teardown(self) -> None:
    self._backend = None
    self._freetext_hook = None
    self._record_model = None
    self._profiles = {}
    self._free_text_cols = []
    self._candidate_keys = []
    self._ctx = None
    self._fitted = False

  # -- generation ---------------------------------------------------------

  def generate_batch(
      self,
      n: int,
      cfg: GenerationConfig,
  ) -> Iterator[GeneratedRecord]:
    if not self._fitted or self._backend is None or self._record_model is None:
      raise RuntimeError("B2LibraryEngine.generate_batch called before setup() "
                         "(or after teardown()).")
    if self._ctx is None or not self._ctx.reference_rows or n <= 0:
      return

    rng = np.random.default_rng(cfg.seed)
    temperature = _similarity_to_sampling_temperature(cfg.similarity)

    # 1. Vectorized backend sample for all non-free-text columns.
    columns = self._backend.sample_columns(n, rng, temperature=temperature)

    # 2. Free-text columns via the bounded LLM pool hook.
    for name in self._free_text_cols:
      columns[name] = self._freetext_hook.sample(self._profiles[name], n, cfg,
                                                 rng)

    # 2b. Enforced FK columns: whole parent key tuples, overwriting
    # whatever the backend drew per column (ADR 0031).
    for pool in self._fk_key_pools:
      drawn = pool.draw(n, rng, use_numpy=True)
      for i, name in enumerate(pool.cols):
        columns[name] = [t[i] for t in drawn]

    # 2c. Adopted candidate keys (ADR 0046): the discriminator from the
    # row ordinal, passed through `enforce_value` untouched (a range
    # clamp would fold a widened value back onto another row's).
    keyed = apply_candidate_keys(self._candidate_keys, columns, cfg, n)

    # 3. Assemble rows, enforce fidelity, validate, yield.
    col_order = [c.name for c in self._ctx.table_schema.columns]
    for i in range(n):
      row = self._assemble_row(columns, col_order, i, passthrough=keyed)
      try:
        yield self._record_model.model_validate(row)
      except Exception:  # pylint: disable=broad-exception-caught
        continue

  def _assemble_row(
      self,
      columns: dict[str, list],
      col_order: list[str],
      i: int,
      *,
      passthrough: frozenset[str] = frozenset(),
  ) -> dict:
    row: dict = {}
    for name in col_order:
      raw = columns[name][i] if name in columns else None
      if name in passthrough:
        row[name] = raw
        continue
      profile = self._profiles.get(name)
      row[name] = enforce_value(profile, raw) if profile is not None else raw
    return row

  def generate_for_keys(
      self,
      keys: Sequence[tuple],
      cfg: GenerationConfig,
      matches: Mapping[str, Sequence[Sequence[Sequence]]] | None = None,
      spans: Sequence[Sequence[int]] | None = None,
  ) -> Iterator[GeneratedRecord]:
    if not self._fitted or self._backend is None or self._record_model is None:
      raise RuntimeError(
          "B2LibraryEngine.generate_for_keys called before setup()")
    if self._fanout is None:
      raise RuntimeError(
          "B2LibraryEngine.generate_for_keys: ctx.fanout is not set")
    assert self._ctx is not None
    plan = self._fanout
    run_id = self._ctx.pipeline_run_id
    rng = np.random.default_rng(cfg.seed)
    temperature = _similarity_to_sampling_temperature(cfg.similarity)
    col_order = [c.name for c in self._ctx.table_schema.columns]
    chunk_rows = max(1, int(cfg.batch_size or 1000))
    # Non-driving FK edges resolved per key
    # (ADR 0037) — the JOINT per-key draw, computed ONCE up front (a
    # no-op dict when the plan carries no conditional edges). It
    # decides each child's cell AND its candidate tuples together, so
    # `expand_keys` and the overrides below stay two halves of one
    # combination index (fix wave A1).
    # `table=` scopes the `fanout_rows_capped` milestone to THIS
    # driven table (final review, E3) — several of them share one
    # worker process in a single-job relational run (ADR 0030).
    draws = conditional_draws(
        plan,
        keys,
        run_id,
        matches,
        table=self._ctx.landing_table or self._ctx.log_table_prefix,
    )
    child_index: dict[tuple, int] = span_starts(keys, spans)
    for chunk in expand_keys(
        plan,
        keys,
        run_id,
        chunk_rows,
        draws=draws if plan.conditional else None,
        spans=spans,
    ):
      n = len(chunk)
      columns = self._backend.sample_columns(n, rng, temperature=temperature)
      for name in self._free_text_cols:
        columns[name] = self._freetext_hook.sample(self._profiles[name], n, cfg,
                                                   rng)
      # Enforced FK edges OUTSIDE the driving one (side-input or
      # already-landed BQ pools, ADR 0031) still draw whole parent key
      # tuples — `generate_batch` step 2b, which a driven child would
      # otherwise skip entirely and fall back to per-column marginals,
      # re-crossing the tuples it must not cross. Applied BEFORE the
      # driving/cell overrides so the driving edge wins any overlap.
      for pool in self._fk_key_pools:
        drawn = pool.draw(n, rng, use_numpy=True)
        for i, name in enumerate(pool.cols):
          columns[name] = [t[i] for t in drawn]
      cond_columns, skip = apply_conditional_overrides(plan, chunk, draws,
                                                       child_index)
      columns.update(cond_columns)
      for j, name in enumerate(plan.driving_cols):
        columns[name] = [key[j] for key, _ in chunk]
      if plan.cells is not None:
        for j, name in enumerate(plan.cells.cols):
          columns[name] = [cell[j] for _, cell in chunk]
      for i in range(n):
        if skip[i]:
          continue
        row = self._assemble_row(
            columns, col_order, i, passthrough=plan.columns)
        try:
          yield self._record_model.model_validate(row)
        except Exception:  # pylint: disable=broad-exception-caught
          continue


def _similarity_to_sampling_temperature(similarity: float) -> float:
  """Map ``cfg.similarity`` → backend categorical sampling temperature.

    similarity→1 ⇒ temperature→0 (collapse to the empirical mode: maximal
    mimicry); similarity→0 ⇒ temperature→~2 (flatten toward uniform within
    the observed support: maximal diversity). similarity 0.5 ≈ temperature
    1.0 (the empirical distribution itself).
    """
  s = min(max(similarity, 0.0), 1.0)
  return round(2.0 * (1.0 - s), 4)
