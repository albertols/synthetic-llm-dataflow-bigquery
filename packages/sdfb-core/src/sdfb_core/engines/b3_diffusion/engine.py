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
"""``B3DiffusionEngine``: rows from a tabular diffusion model (ADR 0052).

The third engine behind the `GenerationEngine` ABC. `b1_rag` and
`b2_library` draw each column from a profile of the reference sample;
this one fits a model of whole rows on that sample and emits the values the
model decodes:

  setup(model_client, ctx):       # once per worker process, idempotent
      profile the columns as b2 does (a string list the sample has
      saturated is a category, b1's test), and split them:
        inside   numbers, instants, categories, and the NULLs of every
                 column no key mechanism writes, one flag per NULL block
        outside  keys, FK tuples, a driven child's fan-out columns, free
                 text, shaped identifiers, constants, nested and REPEATED
                 columns, and what the encoded-width cap leaves out
      encode the reference rows, fit the diffusion model ONCE  (fit.py);
      in the pool branch, fit nothing
  generate_batch(n, cfg):         # many times
      sample n encoded rows and decode them          (model.py, encoding.py)
      draw the outside columns with b2's samplers and the free-text hook,
      and lay the model's NULLs over the ones it flags
      overlay FK tuples and candidate keys, validate, yield
  generate_for_keys(keys, cfg):   # a driven child (ADR 0036, 0037)
      the same rows, laid over the parent keys and their cells
  teardown():                     # release the fitted model

The engine never drops a row. One that fails the record model is yielded
as it is, unvalidated, so that the pipeline's own validation stage routes it
to the dead-letter queue with its error; `b3_rows_invalid` counts them.

PURE sdfb-core: no ``apache_beam``, no GCP, and PyTorch only inside
`model.py` and `fit.py`, imported when `setup()` runs. Without PyTorch,
`setup()` raises `TorchMissingError` and says what to install.

Design: docs/DESIGN.md §2 Engines; §4 Relational generation; §5 Fidelity;
§7 Validation and the dead-letter queue
(ADR 0031, 0036, 0037, 0044, 0046, 0048, 0052).
"""

from __future__ import annotations

import dataclasses
import json
import logging
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

import numpy as np

from sdfb_core.codegen import derive_record_model
from sdfb_core.contracts import GeneratedRecord
from sdfb_core.contracts.prompt_constraint import parse_prompt_constraint
from sdfb_core.engines.b2_library.backends import EmpiricalBackend
from sdfb_core.engines.b2_library.fidelity import (
    ColumnKind,
    ColumnProfile,
    enforce_value,
    profile_table,
)
from sdfb_core.engines.b2_library.freetext import FreeTextHook
from sdfb_core.engines.b3_diffusion import encoding, fit, model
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
    build_constraints_detail,
    build_plan,
    build_plan_detail,
    log_plan_pretty,
    should_log_plan,
)
from sdfb_core.observability import log_milestone

# Why a column stays outside the model, as the plan names it.
OUTSIDE_KEY = "key"
OUTSIDE_FOREIGN_KEY = "foreign_key"
OUTSIDE_FANOUT = "fanout"
OUTSIDE_CANDIDATE_KEY = "candidate_key"
OUTSIDE_FREE_TEXT = "free_text"
OUTSIDE_CONSTANT = "constant"
OUTSIDE_NESTED = "nested"
OUTSIDE_WIDTH = "width_cap"
OUTSIDE_NOT_ENCODED = "not_encoded"
# Outside the model for what their values are, not for a key role: the
# model still decides on which rows such a column is NULL.
_FLAGGED_OUTSIDE = frozenset(
    {OUTSIDE_FREE_TEXT, OUTSIDE_CONSTANT, OUTSIDE_NESTED, OUTSIDE_NOT_ENCODED})
# Rows of the model's own output the decoder is calibrated on: one sampling
# chunk. At 8,192 rows a share is known to about half a point.
CALIBRATION_ROWS = fit.SAMPLE_CHUNK_ROWS
# The seeds PyTorch's generators take.
_SEED_SPAN = (1 << 63) - 1


class B3DiffusionEngine(GenerationEngine):
  """Tabular diffusion engine: one model of whole rows, fitted per worker.

    Every column the model does not hold is produced as `b2_library`
    produces it: the empirical samplers for constants and for the columns
    the width cap leaves out, the free-text hook for model pools and shaped
    identifiers, the shared key machinery for FK tuples, fan-out cells and
    candidate keys. A nested or REPEATED column is drawn as a whole
    observed value.
    """

  name = "b3_diffusion"

  def __init__(self) -> None:
    self._ctx: GenerationContext | None = None
    self._record_model: type[GeneratedRecord] | None = None
    self._profiles: dict[str, ColumnProfile] = {}
    # The profiles the outside samplers draw from: `_profiles`, but with no
    # NULL share where the model decides a column's NULLs.
    self._draw_profiles: dict[str, ColumnProfile] = {}
    self._free_text_cols: list[str] = []
    # String column -> the share of its rows holding a value seen once, for
    # each column tested as a code list (`_keep_code_lists`).
    self._unseen_mass: dict[str, float] = {}
    # Column -> why it is outside the model (the constants above).
    self._outside: dict[str, str] = {}
    self._encoder: encoding.TableEncoder | None = None
    self._model: fit.FittedModel | None = None
    self._calibration: encoding.Calibration | None = None
    self._empirical: EmpiricalBackend | None = None
    # Nested / REPEATED columns: the sample's own values, drawn whole.
    self._observed: dict[str, list] = {}
    self._freetext_hook: FreeTextHook | None = None
    self._fk_key_pools: list = []
    self._fanout: FanoutPlan | None = None
    self._candidate_keys: list = []
    self._fitted: bool = False

  # -- lifecycle ----------------------------------------------------------

  def setup(self, model_client: ModelClient, ctx: GenerationContext) -> None:
    if self._fitted:
      return  # idempotent: never re-profile, never re-fit.
    # The pool branch (ADR 0044) builds an engine for its free-text pools
    # only: no row is generated there, so nothing is fitted and PyTorch is
    # not asked for. Fitting there too doubled every table's setup.
    pool_only = bool(getattr(ctx, "pool_branch", False))
    if not pool_only:
      model.require_torch()

    self._ctx = ctx
    self._record_model = derive_record_model(ctx.table_schema)
    self._profiles = profile_table(
        ctx.table_schema,
        ctx.reference_rows,
        max_age_years=ctx.generator_config.generation.temporal_max_age_years_b2)
    self._bind_relational(ctx)
    self._keep_code_lists(ctx)
    self._free_text_cols = [
        name for name, p in self._profiles.items()
        if p.kind is ColumnKind.FREE_TEXT
    ]
    self._freetext_hook = FreeTextHook(
        model_client,
        strict=ctx.strict_freetext,
        source_value_store=getattr(ctx, "source_value_store", None),
    )
    self._fit_row_model(ctx, fit_model=not pool_only)
    if pool_only:
      log_milestone(
          "b3_fit_skipped",
          engine=self.name,
          table=ctx.table_schema.fqn,
          reason="pool_branch")
    else:
      # Once per process and table: the generating engine's to log.
      self._log_generation_plan(ctx)
    self._fitted = True

  def _keep_code_lists(self, ctx: GenerationContext) -> None:
    """A string column the sample has saturated is a code list, not text.

        b2's profiler sends every string column of more than 50 distinct
        values to free text, where the hook grows new values from the
        column's shape or asks the model for them: for a list of diagnosis
        or product codes, codes that do not exist, drawn without regard to
        the rest of the row. The test is `b1_rag`'s (ADR 0048 D6,
        `free_text.closed_vocabulary_unseen_mass`): the share of rows
        holding a value seen once, the Good-Turing estimate of the chance
        that the next row holds a new value. At or under the key's value
        the column becomes a category, and the encoder gives its most
        frequent values a slot each and the rest one slot between them.

        Above it the column stays text and outside the model, its NULLs
        inside: the shared slot draws from the rows the engine read, and on
        a list the sample has not saturated the codes seen once would come
        back as copies (`field.value_memorization_lift`). The plan carries
        each tested column's share (`unseen_mass`). As in `b1_rag`, a
        column routed to the model server (`route: "llm"`) is not tested,
        nor is one a key mechanism writes.
        """
    self._unseen_mass = {}
    limit = ctx.generator_config.free_text.closed_vocabulary_unseen_mass
    if limit is None:
      return
    roles = self._outside_by_role(ctx)
    for column in ctx.table_schema.columns:
      if (roles.get(column.name) != OUTSIDE_FREE_TEXT or
          column.bq_type != "STRING"):
        continue
      constraint = parse_prompt_constraint(
          column.description, column=column.name)
      if constraint is not None and constraint.route == "llm":
        continue
      counts = Counter(row[column.name]
                       for row in ctx.reference_rows
                       if isinstance(row.get(column.name), str))
      rows = sum(counts.values())
      if not rows:
        continue
      once = sum(1 for count in counts.values() if count == 1)
      self._unseen_mass[column.name] = round(once / rows, 4)
      if once / rows > limit:
        continue
      profile = self._profiles[column.name]
      ranked = counts.most_common()
      self._profiles[column.name] = ColumnProfile(
          name=profile.name,
          bq_type=profile.bq_type,
          kind=ColumnKind.CATEGORICAL,
          nullable=profile.nullable,
          null_fraction=profile.null_fraction,
          categories=tuple(value for value, _ in ranked),
          weights=tuple(count / rows for _, count in ranked),
      )
      log_milestone(
          "closed_vocabulary",
          engine=self.name,
          column=column.name,
          distinct=len(counts),
          rows=rows,
      )

  def _bind_relational(self, ctx: GenerationContext) -> None:
    """FK tuples, candidate keys and the fan-out recipe, as b2 binds them:
        their columns get placeholder profiles and are overlaid per batch."""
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
    if self._fanout is None:
      return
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
        "conditional": len(self._fanout.conditional),
    }
    candidate_cap = (payload or {}).get("candidate_cap")
    if candidate_cap is not None:
      fields["candidate_cap"] = candidate_cap
    log_milestone("fanout_bound", **fields)

  def _outside_by_role(self, ctx: GenerationContext) -> dict[str, str]:
    """Columns the model never holds, whatever their values look like.
        A column with several roles is named by the mechanism that writes
        it last: the fan-out, then an FK tuple, then a candidate key."""
    keys = set(ctx.pk_columns) | set(ctx.identity_columns) | set(
        ctx.table_schema.primary_keys or ())
    outside: dict[str, str] = dict.fromkeys(sorted(keys), OUTSIDE_KEY)
    for encoder in self._candidate_keys:
      outside.update(dict.fromkeys(encoder.cols, OUTSIDE_CANDIDATE_KEY))
    for pool in self._fk_key_pools:
      outside.update(dict.fromkeys(pool.cols, OUTSIDE_FOREIGN_KEY))
    if self._fanout is not None:
      outside.update(dict.fromkeys(self._fanout.columns, OUTSIDE_FANOUT))
    for column in ctx.table_schema.columns:
      profile = self._profiles[column.name]
      if column.name in outside:
        continue
      if column.is_repeated or column.is_struct:
        outside[column.name] = OUTSIDE_NESTED
      elif profile.kind is ColumnKind.FREE_TEXT:
        outside[column.name] = OUTSIDE_FREE_TEXT
      elif profile.kind is ColumnKind.CONSTANT:
        outside[column.name] = OUTSIDE_CONSTANT
      elif not encoding.supported(column, profile):
        outside[column.name] = OUTSIDE_NOT_ENCODED
    return outside

  def _fit_row_model(self, ctx: GenerationContext, *, fit_model: bool) -> None:
    """Split the columns, fit the model on the ones inside, and prepare
        the samplers of the ones outside. Without `fit_model` every column
        is left to the samplers."""
    settings = ctx.generator_config.diffusion
    outside = self._outside_by_role(ctx)
    inside = [
        c for c in ctx.table_schema.columns
        if fit_model and c.name not in outside
    ]
    self._encoder = None
    self._model = None
    self._calibration = None
    # A column drawn outside the model still has its NULLs decided inside
    # it, with every other column's, unless a key mechanism owns the column
    # (an FK tuple and a fan-out edge carry their own NULLs).
    flag_only = [
        c for c in ctx.table_schema.columns
        if fit_model and outside.get(c.name) in _FLAGGED_OUTSIDE
    ]
    if (inside or flag_only) and ctx.reference_rows:
      encoder = encoding.fit_encoder(
          inside,
          self._profiles,
          ctx.reference_rows,
          max_categories=settings.max_categories,
          max_width=settings.max_encoded_width,
          flag_only=flag_only)
      outside.update(dict.fromkeys(encoder.left_out, OUTSIDE_WIDTH))
      outside.update(dict.fromkeys(encoder.not_encoded, OUTSIDE_NOT_ENCODED))
      if encoder.width:
        seed = fit.fit_seed(ctx.reference_digest, ctx.table_schema.fqn,
                            settings, encoder.layout())
        matrix = encoder.encode(ctx.reference_rows, np.random.default_rng(seed))
        low, high = encoder.bounds()
        self._encoder = encoder
        self._model = fit.fit_model(
            matrix, settings, seed=seed, low=low, high=high)
        # The decoder is fitted to what this model returns: one chunk of
        # its own rows, drawn once, against the encoded sample.
        self._calibration = encoder.calibration(
            self._model.sample(CALIBRATION_ROWS, seed), matrix)
        self._log_fit(ctx, seed)
    self._outside = outside
    # A column whose NULL flag is in the model is drawn without NULLs and
    # the model's are laid over it (`_draw`): its samplers get a profile
    # with no NULL share, and the empty strings' share among the rest.
    flagged = set(self._encoder.flag_only) if self._encoder is not None else ()
    self._draw_profiles = dict(self._profiles)
    for name in flagged:
      profile = self._profiles[name]
      kept = max(1.0 - profile.null_fraction, 1e-9)
      self._draw_profiles[name] = dataclasses.replace(
          profile,
          null_fraction=0.0,
          empty_fraction=min(1.0, profile.empty_fraction / kept))
    # Outside, not free text (the hook's), not nested (drawn whole): b2's
    # empirical samplers. Key columns are overlaid afterwards where a key
    # mechanism owns them, exactly as in b2.
    nested = {name for name, why in outside.items() if why == OUTSIDE_NESTED}
    self._observed = {
        column.name: [
            row.get(column.name)
            for row in ctx.reference_rows
            if row.get(column.name) is not None or
            (column.is_nullable and column.name not in flagged)
        ] for column in ctx.table_schema.columns if column.name in nested
    }
    self._empirical = EmpiricalBackend()
    self._empirical.fit(ctx.reference_rows, {
        name: self._draw_profiles[name] for name in outside if name not in nested
    })

  def _log_fit(self, ctx: GenerationContext, seed: int) -> None:
    assert self._model is not None and self._encoder is not None
    fitted = self._model
    log_milestone(
        "b3_fit",
        # A fit the clock stopped is not the fit the settings asked for.
        level=logging.WARNING if fitted.stopped != "steps" else logging.INFO,
        engine=self.name,
        table=ctx.table_schema.fqn,
        rows=fitted.rows,
        columns=len(self._encoder.codecs),
        null_flags=len(self._encoder.null_blocks),
        width=fitted.width,
        steps=fitted.steps,
        planned_steps=fit.planned_steps(fitted.rows,
                                        ctx.generator_config.diffusion),
        seconds=fitted.seconds,
        loss=fitted.loss,
        device=fitted.device,
        stopped=fitted.stopped,
        seed=seed,
    )

  def _log_generation_plan(self, ctx: GenerationContext) -> None:
    """ONE milestone mapping every column to how it is generated: b2's
        plan, plus which columns the diffusion model holds and why each of
        the others is outside it."""
    if not should_log_plan(self.name, ctx.reference_digest,
                           ctx.table_schema.fqn):
      return
    modelled = list(self._encoder.names) if self._encoder is not None else []
    log_milestone(
        "generation_plan",
        engine=self.name,
        table=ctx.table_schema.fqn,
        columns=len(self._profiles),
        backend="diffusion" if self._model is not None else "empirical",
        plan=json.dumps(build_plan(self._profiles), separators=(",", ":")),
        columns_detail=json.dumps(
            build_plan_detail(self._profiles), separators=(",", ":")),
        modelled=json.dumps(modelled, separators=(",", ":")),
        outside=json.dumps(
            dict(sorted(self._outside.items())), separators=(",", ":")),
        width_capped=",".join(
            sorted(
                n for n, why in self._outside.items() if why == OUTSIDE_WIDTH)),
        # Each NULL flag of the model and the columns that share it; a
        # column named here and not in `modelled` has its value drawn
        # outside the model and its NULLs decided inside it.
        null_blocks=json.dumps([list(block) for block in self.null_blocks],
                               separators=(",", ":")),
        # Why a string column of many values is a category or stays text:
        # its share of rows holding a value seen once, against the limit.
        unseen_mass=json.dumps(self._unseen_mass, separators=(",", ":")),
        unseen_mass_limit=(
            ctx.generator_config.free_text.closed_vocabulary_unseen_mass),
    )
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
  # As in b2: the dynamically created record model is dropped on dump and
  # rebuilt from the schema on load. The fitted model pickles as CPU tensors
  # (`FittedModel.__getstate__`).

  def __getstate__(self) -> dict:
    state = self.__dict__.copy()
    state["_record_model"] = None
    return state

  def __setstate__(self, state: dict) -> None:
    self.__dict__.update(state)
    if self._record_model is None and self._ctx is not None:
      self._record_model = derive_record_model(self._ctx.table_schema)

  def teardown(self) -> None:
    self._model = None
    self._encoder = None
    self._calibration = None
    self._empirical = None
    self._observed = {}
    self._freetext_hook = None
    self._record_model = None
    self._profiles = {}
    self._draw_profiles = {}
    self._free_text_cols = []
    self._unseen_mass = {}
    self._outside = {}
    self._fk_key_pools = []
    self._candidate_keys = []
    self._fanout = None
    self._ctx = None
    self._fitted = False

  # -- generation ---------------------------------------------------------

  @property
  def modelled_columns(self) -> tuple[str, ...]:
    """The columns the diffusion model holds, in feature order."""
    return self._encoder.names if self._encoder is not None else ()

  @property
  def null_blocks(self) -> tuple[tuple[str, ...], ...]:
    """The columns behind each NULL flag of the model: NULL together."""
    return self._encoder.null_blocks if self._encoder is not None else ()

  @property
  def outside_columns(self) -> dict[str, str]:
    """Column -> why it is generated outside the model."""
    return dict(self._outside)

  def _draw(self, n: int, cfg: GenerationConfig,
            rng: np.random.Generator) -> dict[str, list]:
    """`n` values of every column, before any key is laid over them."""
    assert self._empirical is not None and self._freetext_hook is not None
    # Temperature 1: the reference marginal itself, whatever `similarity`.
    columns = self._empirical.sample_columns(n, rng, temperature=1.0)
    for name, observed in self._observed.items():
      picks = rng.integers(0, len(observed), size=n) if observed else ()
      columns[name] = [observed[i] for i in picks] if observed else [None] * n
    matrix = None
    if self._model is not None and self._encoder is not None:
      matrix = self._model.sample(n, int(rng.integers(0, _SEED_SPAN)))
      columns.update(self._encoder.decode(matrix, rng, self._calibration))
    for name in self._free_text_cols:
      columns[name] = self._freetext_hook.sample(self._draw_profiles[name], n,
                                                 cfg, rng)
    if matrix is not None and self._encoder is not None:
      # The NULLs of the columns drawn outside the model, as the model
      # placed them: together with each other and with its own columns.
      masks = self._encoder.null_masks(matrix, self._calibration)
      for name in self._encoder.flag_only:
        columns[name] = [
            None if gone else value for value, gone in zip(
                columns[name], masks[name].tolist(), strict=True)
        ]
    return columns

  def _records(
      self,
      columns: dict[str, list],
      n: int,
      *,
      passthrough: frozenset[str] = frozenset(),
      skip: Sequence[bool] = (),
  ) -> Iterator[GeneratedRecord]:
    """One record per row. A row the record model refuses is yielded
        unvalidated: the pipeline's validation stage owns the rejection."""
    assert self._ctx is not None and self._record_model is not None
    modelled = set(self.modelled_columns)
    plan = []
    for column in self._ctx.table_schema.columns:
      name = column.name
      values = columns.get(name)
      # A decoded value is final, and so are a key a mechanism wrote and a
      # nested value drawn whole; every other column goes through b2's
      # clamp to the observed support.
      as_is = (
          name in modelled or name in passthrough or name in self._observed)
      plan.append((name, values, None if as_is else self._profiles.get(name)))
    invalid = 0
    first_error = ""
    for i in range(n):
      if skip and skip[i]:
        continue
      row: dict[str, Any] = {}
      for name, values, profile in plan:
        raw = values[i] if values is not None else None
        # A NULL drawn for a column that may be NULL stays one. b2's clamp
        # returns a constant column's value whatever was drawn, and a
        # column that is NULL on all rows but a few, with one value on
        # those, is a constant to the profiler.
        if profile is None or (raw is None and profile.nullable):
          row[name] = raw
        else:
          row[name] = enforce_value(profile, raw)
      try:
        yield self._record_model.model_validate(row)
      except Exception as exc:  # pylint: disable=broad-exception-caught
        invalid += 1
        first_error = first_error or f"{type(exc).__name__}: {exc}"[:200]
        yield self._record_model.model_construct(**row)
    if invalid:
      log_milestone(
          "b3_rows_invalid",
          level=logging.WARNING,
          engine=self.name,
          table=self._ctx.table_schema.fqn,
          rows=invalid,
          of=n,
          first_error=first_error,
      )

  def generate_batch(
      self,
      n: int,
      cfg: GenerationConfig,
  ) -> Iterator[GeneratedRecord]:
    if not self._fitted or self._record_model is None:
      raise RuntimeError(
          "B3DiffusionEngine.generate_batch called before setup() "
          "(or after teardown()).")
    if self._ctx is None or not self._ctx.reference_rows or n <= 0:
      return

    rng = np.random.default_rng(cfg.seed)
    columns = self._draw(n, cfg, rng)
    # Enforced FK columns: whole parent key tuples (ADR 0031).
    for pool in self._fk_key_pools:
      drawn = pool.draw(n, rng, use_numpy=True)
      for i, name in enumerate(pool.cols):
        columns[name] = [t[i] for t in drawn]
    # Adopted candidate keys (ADR 0046): the discriminator from the row
    # ordinal, never clamped.
    keyed = apply_candidate_keys(self._candidate_keys, columns, cfg, n)
    yield from self._records(columns, n, passthrough=keyed)

  def generate_for_keys(
      self,
      keys: Sequence[tuple],
      cfg: GenerationConfig,
      matches: Mapping[str, Sequence[Sequence[Sequence]]] | None = None,
      spans: Sequence[Sequence[int]] | None = None,
  ) -> Iterator[GeneratedRecord]:
    if not self._fitted or self._record_model is None:
      raise RuntimeError(
          "B3DiffusionEngine.generate_for_keys called before setup()")
    if self._fanout is None:
      raise RuntimeError(
          "B3DiffusionEngine.generate_for_keys: ctx.fanout is not set")
    assert self._ctx is not None
    plan = self._fanout
    run_id = self._ctx.pipeline_run_id
    rng = np.random.default_rng(cfg.seed)
    chunk_rows = max(1, int(cfg.batch_size or 1000))
    # The joint per-key draw of the conditional edges (ADR 0037), computed
    # once: a child's cell and its candidate tuples are two halves of one
    # combination index.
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
      columns = self._draw(n, cfg, rng)
      # Enforced edges outside the driving one still draw whole tuples;
      # applied first, so the driving edge wins any overlap.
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
      yield from self._records(columns, n, passthrough=plan.columns, skip=skip)
