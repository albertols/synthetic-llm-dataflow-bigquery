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
"""A floor under the values the B.1 engine emits exactly
(`generation.min_value_count`, ADR 0048).

Two of the engine's draws hand back a reference value as it is:

  a categorical draw   emits every observed category at its observed share,
                       so a category one source row holds comes back on
                       every ten-thousandth generated row
  a numeric draw       interpolates between sorted observed values, and
                       between two equal ones the interpolation is flat: a
                       value the sample holds twice is emitted as it is

Neither is a leak when the value is common (a currency, a standard fee).
Both are when it is rare. With the key set to `k`, a value is emitted
exactly only if at least `k` SOURCE rows share it:

  categories   below the floor are dropped, and the rest keep their shares
               among themselves
  numbers      below the floor are moved off the value by a step of the
               column's scale, staying in their neighbourhood

"At least k source rows" is asked of the source itself where a launch has a
source-value store (`fetch_frequent`, the query the numeric scrub of
ADR 0026 already runs for integer columns). Without one the sample stands
in, at the weakest floor it can vouch for: a value the sample holds once.
A sample is a small share of the source, so its counts say little more.

The integer columns of ADR 0026 keep their own scrub; this covers what it
leaves out: every category, and numbers that are not whole.

Design: docs/DESIGN.md §5 Fidelity
(ADR 0026, 0048).
"""

# Heavy or optional dependencies are imported lazily, where they are used.
# pylint: disable=import-outside-toplevel

from __future__ import annotations

import dataclasses
import logging
from collections import Counter
from collections.abc import Collection
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

from sdfb_core.engines.b1_rag.profile import ColumnKind, ColumnProfile
from sdfb_core.observability import log_milestone

if TYPE_CHECKING:  # pragma: no cover - typing only
  from sdfb_core.engines.b1_rag._fidelity import ColumnSampler

# Without a store: what a sample can vouch for.
_SAMPLE_FLOOR = 2
# A softened number moves by up to this many steps of its scale.
_MAX_STEPS = 3
# A float has no scale: it moves by this share of itself (or of 1).
_FLOAT_STEP = 1e-4


def _canonical(value: Any) -> str:
  """A value as the store spells it (`CAST(col AS STRING)`), with numbers
    reduced to one spelling: 2.50, 2.5 and Decimal('2.500') are one value."""
  if isinstance(value, bool):
    return str(value).lower()
  try:
    number = Decimal(str(value))
  except (InvalidOperation, ValueError):
    return str(value)
  if not number.is_finite():
    return str(value)
  return format(number.normalize(), "f")


def _frequent(ctx: Any, column: str, k: int) -> frozenset[str] | None:
  """The values at least `k` source rows share, canonical; None when the
    launch has no store to ask, or the store cannot say."""
  fetch = getattr(
      getattr(ctx, "source_value_store", None), "fetch_frequent", None)
  if fetch is None:
    return None
  try:
    found = fetch(column, k)
  except Exception as exc:  # pylint: disable=broad-exception-caught
    log_milestone(
        "value_floor_store_error",
        level=logging.WARNING,
        column=column,
        error=type(exc).__name__,
    )
    return None
  return None if found is None else frozenset(_canonical(v) for v in found)


def _kept(counts: dict[Any, int], frequent: frozenset[str] | None) -> set:
  """The values of `counts` that clear the floor."""
  if frequent is not None:
    return {v for v in counts if _canonical(v) in frequent}
  return {v for v, n in counts.items() if n >= _SAMPLE_FLOOR}


def apply(ctx: Any,
          profiles: dict[str, ColumnProfile],
          *,
          skip: Collection[str] = ()) -> dict[str, frozenset[float]]:
  """Apply the floor to `profiles` in place; return, per numeric column,
    the values a draw must not emit exactly.

    A column in `skip` is someone else's (a foreign key's values are its
    parent's). A column the floor would empty keeps what it has, with a
    WARNING: a table of a dozen rows has no value a dozen rows share.
    """
  k = ctx.generator_config.generation.min_value_count
  soft: dict[str, frozenset[float]] = {}
  if k <= 0:
    return soft
  for name, profile in list(profiles.items()):
    if name in skip:
      continue
    if profile.kind is ColumnKind.CATEGORICAL and profile.categories:
      frequent = _frequent(ctx, name, k)
      kept = _kept(profile.categories, frequent)
      dropped = len(profile.categories) - len(kept)
      if not kept:
        log_milestone(
            "value_floor_skipped",
            level=logging.WARNING,
            column=name,
            categories=len(profile.categories),
            min_count=k,
        )
        continue
      if dropped:
        profiles[name] = dataclasses.replace(
            profile,
            categories={
                v: n for v, n in profile.categories.items() if v in kept
            })
      log_milestone(
          "categorical_value_floor",
          column=name,
          kept=len(kept),
          dropped=dropped,
          min_count=k,
          source="store" if frequent is not None else "sample",
      )
    elif profile.kind is ColumnKind.NUMERIC and not profile.is_integral:
      counts = Counter(
          float(v)
          for v in profile.observed_values
          if isinstance(v, (int, float, Decimal)) and not isinstance(v, bool))
      # Only a value the sample holds twice can come back exactly.
      ties = {v: n for v, n in counts.items() if n >= _SAMPLE_FLOOR}
      if not ties:
        continue
      frequent = _frequent(ctx, name, k)
      rare = set(ties) - _kept(ties, frequent) if frequent is not None else {
          v for v, n in ties.items() if n < k
      }
      if rare:
        soft[name] = frozenset(rare)
      log_milestone(
          "numeric_value_floor",
          column=name,
          ties=len(ties),
          softened=len(rare),
          min_count=k,
          source="store" if frequent is not None else "sample",
      )
  return soft


def soften(rng: Any, sampler: ColumnSampler, values: list,
           soft: frozenset[float]) -> list:
  """`values` with every member of `soft` moved off itself, by a few steps
    of the column's scale (a decimal) or a sliver of its size (a float),
    back inside the observed range."""
  profile = sampler.profile
  lo, hi = profile.numeric_min, profile.numeric_max
  if profile.is_decimal:
    scale = profile.decimal_scale if profile.decimal_scale is not None else 2
    step = 10.0**-scale
  else:
    step = 0.0
  out = list(values)
  for i, value in enumerate(values):
    if value is None or float(value) not in soft:
      continue
    number = float(value)
    for _ in range(_MAX_STEPS * 2):
      if step:
        moved = number + step * int(rng.integers(1, _MAX_STEPS + 1)) * (
            1 if rng.random() < 0.5 else -1)  # noqa: PLR2004 - a coin
      else:
        moved = number + (abs(number) or 1.0) * _FLOAT_STEP * float(
            rng.uniform(-1.0, 1.0))
      if lo is not None and hi is not None:
        moved = min(max(moved, lo), hi)
      if moved not in soft and moved != number:
        out[i] = sampler._coerce_numeric(moved)  # pylint: disable=protected-access
        break
  return out


__all__ = ["apply", "soften"]
