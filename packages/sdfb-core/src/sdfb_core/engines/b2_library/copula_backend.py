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
"""The B.2 backend that draws the columns of a row together (ADR 0049).

A Gaussian copula decides how the columns of a row go together; the engine's
own profiles decide what each value is. The copula is the one
``sdfb_core.engines.joint`` holds for every engine (ADR 0048): NumPy only,
fitted in a fraction of a second, the same from the same reference rows on
every worker, and plain data once fitted.

1. **Fit.** Each column of the reference rows becomes the scores of one
   latent, through the column's own distribution: a number or an instant by
   its rank (a run of equal values shares one score), a category by the
   interval of the unit line its profile gives it. One more latent holds
   each row's NULL pattern (which of its columns are NULL), so columns NULL
   together, and NULLs that are nested, stay so exactly. A row with no
   value in a column has no score there: every pair of latents is measured
   on the rows that have both. The correlation matrix of the latents is the
   whole model.

2. **Order what has no order.** A latent carries dependence along one line.
   A category with no order of its own, and the NULL patterns, are cut into
   the unit line in the order of the latent they explain best
   (``joint.nominal_order``). The backend keeps its own copy of such a
   column's profile, with the same categories and the same shares in that
   order.

3. **Read the rules.** A correlation cannot keep a rule: two instants
   minutes apart in a range of months land in either order. The columns
   that are a function of others are found on the reference rows
   (``joint.relations``: an order with a tight gap, a total and its parts,
   a calendar part of an instant, a code that fixes its label), and what
   such a column still draws (the gap, the rest of the sum) gets a latent
   of its own.

4. **Sample.** A batch draws correlated normals and maps them to uniforms,
   one per latent. :meth:`EmpiricalBackend.sample_column` maps each column's
   uniform through its profile, exactly as it maps the generator's own
   uniform under ``empirical``; the pattern's uniform picks a NULL pattern
   at the reference rows' own shares. Then the derived columns are computed
   from what was drawn (``joint.derive``), and keep their own NULLs.

So NULL rates, ``similarity``, the sorted sample a number or an instant is
drawn through, ranges and rounding are the profile's under this backend too,
and no marginal of a drawn column moves with it. A derived column is the one
exception to "the values are the profiles'": its value is its rule's.

Design: docs/DESIGN.md §2 Engines; §5 Fidelity
(ADR 0048, 0049).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import TYPE_CHECKING

import numpy as np

from sdfb_core.engines.b2_library.backends import (
    EmpiricalBackend,
    _samplable_profiles,
)
from sdfb_core.engines.b2_library.fidelity import ColumnKind, ColumnProfile
from sdfb_core.engines.b2_library.frame import (
    MIN_DISTINCT,
    null_patterns,
    reference_axes,
)
from sdfb_core.engines.b2_library.rules import ProfileCells, finished, views
from sdfb_core.engines.b2_library.temporal import (
    classify_temporal_values,
    to_epoch,
)
from sdfb_core.engines.joint import (
    Coupling,
    derive,
    fit,
    nominal_order,
    rank_scores,
    relations,
    state_scores,
)
from sdfb_core.engines.joint.coupling import MIN_PAIR_ROWS
from sdfb_core.observability import log_milestone

if TYPE_CHECKING:
  from collections.abc import Collection

# What `generation.b2_backend` calls this backend, and `generation_plan`
# reports when it samples.
NAME = "copula"
VALUE, NULLS = "value:", "nulls"
# A latent needs another to move with.
_MIN_LATENTS = 2
# Reordering one column changes what the others are measured against.
_ORDER_SWEEPS = 2


@dataclass(frozen=True)
class _NullPatterns:
  """The NULL patterns of the reference rows, in the order their latent's
    unit line is cut."""
  # The nullable columns a pattern speaks for.
  names: tuple[str, ...]
  # Per pattern, which of `names` are NULL.
  held: np.ndarray
  # The patterns' cumulative shares of the reference rows.
  upper: np.ndarray
  # The pattern's latent in the coupling.
  latent: int

  def uniforms(self, u: np.ndarray) -> dict[str, np.ndarray]:
    """Per column, the uniform its NULL decision reads: 0 where the row's
        pattern holds it NULL (below every NULL rate), 1 where it does not."""
    pick = np.minimum(
        np.searchsorted(self.upper, u, side="right"),
        len(self.upper) - 1)
    return {
        name: np.where(self.held[pick, column], 0.0, 1.0)
        for column, name in enumerate(self.names)
    }


def _natural_order(categories: tuple[object, ...]) -> list[int] | None:
  """The positions of `categories` in their own order, when they have one:
    numbers by value, instants by time. None for a nominal column."""
  if all(isinstance(c, (bool, int, float, Decimal)) for c in categories):
    keys = [float(c) for c in categories]  # type: ignore[arg-type]
  else:
    spec = classify_temporal_values(list(categories))
    if spec is None:
      return None
    try:
      keys = [to_epoch(c, *spec) for c in categories]
    # An instant no axis holds (year 1): the column keeps the order it has.
    except Exception:  # pylint: disable=broad-exception-caught
      return None
  return sorted(range(len(categories)), key=keys.__getitem__)


def _reordered(profile: ColumnProfile, codes: np.ndarray,
               order: np.ndarray) -> tuple[ColumnProfile, np.ndarray]:
  """`profile` with its categories in `order` (positions in the order it
    has), and `codes` renumbered to match. Same categories, same shares."""
  rank = np.empty(order.size, dtype=int)
  rank[order] = np.arange(order.size)
  renumbered = np.where(codes >= 0, rank[np.maximum(codes, 0)], -1)
  return replace(
      profile,
      categories=tuple(profile.categories[int(i)] for i in order),
      weights=tuple(profile.weights[int(i)] for i in order),
  ), renumbered


def _shares(profile: ColumnProfile) -> np.ndarray:
  weights = np.asarray(profile.weights, dtype="float64")
  return np.asarray(weights / weights.sum(), dtype="float64")


@dataclass
class _Latents:
  """What a fit gathers before the copula is fitted."""
  # Every samplable column; a categorical one with its categories in the
  # order its unit line is cut.
  profiles: dict[str, ColumnProfile]
  # latent -> its score on each reference row, NaN where the row has none.
  scores: dict[str, np.ndarray] = field(default_factory=dict)
  # categorical column -> each row's category, by position (-1: none).
  states: dict[str, np.ndarray] = field(default_factory=dict)
  # The categorical columns with no order of their own.
  nominal: list[str] = field(default_factory=list)
  # (each row's NULL pattern, the patterns, their shares), when the table
  # has more than one.
  patterns: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None

  def score_value(self, name: str) -> None:
    self.scores[f"{VALUE}{name}"] = state_scores(self.states[name],
                                                 _shares(self.profiles[name]))

  def score_patterns(self) -> None:
    if self.patterns is not None:
      self.scores[NULLS] = state_scores(self.patterns[0], self.patterns[2])


def _gather(axes: dict[str, np.ndarray], masks: dict[str, np.ndarray],
            profiles: dict[str, ColumnProfile]) -> _Latents:
  """One latent per column with an axis, and one for the NULL patterns."""
  latents = _Latents(dict(profiles))
  for name, axis in axes.items():
    profile = profiles[name]
    if profile.kind is ColumnKind.TEMPORAL:
      # Its own CDF: an instant older than the age floor is drawn at the
      # floor.
      latents.scores[f"{VALUE}{name}"] = rank_scores(
          np.clip(axis, profile.minimum, profile.maximum))
      continue
    if profile.kind is not ColumnKind.CATEGORICAL:
      latents.scores[f"{VALUE}{name}"] = rank_scores(axis)
      continue
    codes = np.where(np.isnan(axis), -1.0, axis).astype(int)
    natural = _natural_order(profile.categories)
    if natural is None:
      latents.nominal.append(name)
    else:
      latents.profiles[name], codes = _reordered(profile, codes,
                                                 np.asarray(natural))
    latents.states[name] = codes
    latents.score_value(name)
  found = null_patterns(masks)
  if found is not None and len(found[2]) >= MIN_DISTINCT:
    latents.patterns = found
    latents.score_patterns()
  return latents


def _order_nominal(latents: _Latents) -> None:
  """Cut every column with no order of its own, and the NULL patterns, in
    the order of the latent each explains best."""
  for _ in range(_ORDER_SWEEPS):
    for name in latents.nominal:
      order = nominal_order(
          latents.states[name], latents.scores, own=f"{VALUE}{name}")
      if order is None or order.size != len(latents.profiles[name].categories):
        continue
      latents.profiles[name], latents.states[name] = _reordered(
          latents.profiles[name], latents.states[name], order)
      latents.score_value(name)
    if latents.patterns is None:
      continue
    codes, held, shares = latents.patterns
    order = nominal_order(codes, latents.scores, own=NULLS)
    if order is None or order.size != len(shares):
      continue
    rank = np.empty(order.size, dtype=int)
    rank[order] = np.arange(order.size)
    latents.patterns = (rank[codes], held[order], shares[order])
    latents.score_patterns()


class CopulaBackend:
  """A Gaussian copula over the engine's own marginals (module docstring).

    ``skip`` names the columns the engine overwrites after sampling (keys);
    they stay out of the model and are drawn on their own. ``drawn_only``
    names columns that are coupled but never computed from others: the ones
    a row is told apart by (identity columns).

    When the table has nothing to couple (fewer than two latents, or too few
    reference rows to measure a pair on), the columns are drawn on their
    own, as the empirical backend draws them, and a ``b2_backend_fallback``
    milestone says so. :attr:`used_fallback` and :meth:`describe` report it.

    Fitted state is read-only, plain data: the instance pickles, and one
    instance can sample from many threads.
    """

  def __init__(
      self, *, skip: Collection[str] = (),
      drawn_only: Collection[str] = ()) -> None:
    self._skip = frozenset(skip)
    self._drawn_only = frozenset(drawn_only)
    self._profiles: dict[str, ColumnProfile] = {}
    self._coupling: Coupling | None = None
    # column -> the index of its value latent in the coupling.
    self._value_latent: dict[str, int] = {}
    self._patterns: _NullPatterns | None = None
    # The columns computed from others, sources first, and per such column
    # the latent of what it still draws (a gap, a rest).
    self._relations: tuple[relations.Relation, ...] = ()
    self._part_latent: dict[str, int] = {}
    self.used_fallback: bool = False

  def describe(self) -> str:
    """The backend that samples: what ``generation_plan`` reports."""
    return f"{NAME}_fallback_empirical" if self.used_fallback else NAME

  # -- fit ------------------------------------------------------------------

  def fit(self, reference_rows: list[dict],
          profiles: dict[str, ColumnProfile]) -> None:
    started = time.monotonic()
    self._profiles = _samplable_profiles(profiles)
    self._coupling, self._value_latent, self._patterns = None, {}, None
    self._relations, self._part_latent = (), {}
    self.used_fallback = True
    axes, masks = reference_axes(
        reference_rows, self._profiles, self._skip, min_rows=MIN_PAIR_ROWS)
    latents = _gather(axes, masks, self._profiles)
    _order_nominal(latents)
    seen = views(axes, self._profiles)
    found = tuple(
        relation for relation in relations.discover(seen)
        if relation.target not in self._drawn_only)
    parts = derive.part_scores(found, seen)
    for latent, scores in parts.values():
      latents.scores[latent] = scores
    if (len(latents.scores) < _MIN_LATENTS or
        len(reference_rows) < MIN_PAIR_ROWS):
      log_milestone(
          "b2_backend_fallback",
          level=logging.WARNING,
          backend="empirical",
          reason="nothing_to_couple",
          model=NAME,
          detail=f"{len(latents.scores)} latents, {len(reference_rows)} rows",
      )
      return
    coupling = fit(latents.scores)
    self._profiles = latents.profiles
    self._coupling = coupling
    self._value_latent = {
        name: coupling.index(f"{VALUE}{name}") for name in axes
    }
    self._relations = found
    self._part_latent = {
        target: coupling.index(latent) for target, (latent, _) in parts.items()
    }
    patterns = 0
    if latents.patterns is not None:
      _, held, shares = latents.patterns
      patterns = len(shares)
      self._patterns = _NullPatterns(
          names=tuple(masks),
          held=held,
          upper=np.cumsum(shares),
          latent=coupling.index(NULLS))
    self.used_fallback = False
    log_milestone(
        "b2_backend_fitted",
        backend=self.describe(),
        columns=len(axes),
        null_patterns=patterns,
        independent=len(self._profiles) - len(axes),
        rows=len(reference_rows),
        relations=len(found),
        **relations.summary(found),
        derived=",".join(derive.named(relation) for relation in found),
        seconds=round(time.monotonic() - started, 2),
    )

  # -- sample ---------------------------------------------------------------

  def sample_columns(
      self,
      n: int,
      rng: np.random.Generator,
      *,
      temperature: float = 1.0,
  ) -> dict[str, list]:
    values: dict[str, np.ndarray] = {}
    nulls: dict[str, np.ndarray] = {}
    parts: dict[str, np.ndarray] = {}
    if self._coupling is not None and n > 0:
      uniforms = self._coupling.uniforms(rng, n)
      values = {
          name: uniforms[:, latent]
          for name, latent in self._value_latent.items()
      }
      parts = {
          name: uniforms[:, latent]
          for name, latent in self._part_latent.items()
      }
      if self._patterns is not None:
        nulls = self._patterns.uniforms(uniforms[:, self._patterns.latent])
    columns = {
        name:
            EmpiricalBackend.sample_column(
                profile,
                n,
                rng,
                temperature,
                u=values.get(name),
                null_u=nulls.get(name),
            ) for name, profile in self._profiles.items()
    }
    if self._relations and self._coupling is not None and n > 0:
      # A total is added up from its parts as they land.
      for relation in self._relations:
        for source in relation.sources:
          columns[source] = finished(self._profiles[source], columns[source])
      derive.apply(self._relations, columns, parts,
                   ProfileCells(self._profiles), rng)
    return columns


__all__ = ["NAME", "CopulaBackend"]
