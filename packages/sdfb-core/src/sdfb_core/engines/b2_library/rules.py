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
"""b2_library's columns as the rules of a row read and write them.

A copula keeps how strongly two columns move together; it cannot keep a
rule (ADR 0048 D3). The rules themselves, and how a batch is made to obey
them, are ``sdfb_core.engines.joint``'s and the same for every engine
(``relations.py``, ``derive.py``). What is b2_library's own is how a
profiled column sits on a number line, both ways:

  views    each column of the reference rows as ``relations.discover``
           reads it: a number, an instant in epoch seconds, a category by
           its values
  cells    a batch's drawn cells on the same line, and a computed number
           back as a cell: an instant inside the range the column was
           observed in, a number clipped, rounded and quantized exactly as
           :func:`enforce_value` leaves every drawn one

A ``TIME`` column has no date and no place among instants; a temporal
column of twenty values or fewer is a category to this engine (its values
are an enumeration), and is read as one.

Design: docs/DESIGN.md §2 Engines; §5 Fidelity
(ADR 0048, 0049).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import numpy as np

from sdfb_core.engines.b2_library.fidelity import (
    ColumnKind,
    ColumnProfile,
    enforce_value,
)
from sdfb_core.engines.b2_library.frame import column_axis
from sdfb_core.engines.b2_library.temporal import (
    VT_TIME,
    epoch_seconds,
    from_epoch,
    from_epoch_seconds,
)
from sdfb_core.engines.joint import relations

if TYPE_CHECKING:
  from collections.abc import Mapping, Sequence

# Decimal places a FLOAT is compared at when a rule is read.
_FLOAT_SCALE = 6


def _is_instant(profile: ColumnProfile) -> bool:
  return (profile.kind is ColumnKind.TEMPORAL and
          profile.temporal_value_type not in (None, VT_TIME))


def views(axes: Mapping[str, np.ndarray],
          profiles: Mapping[str, ColumnProfile]) -> list[relations.Column]:
  """The reference rows' columns as relations read them.

    ``axes`` is ``frame.reference_axes``'s: a number as it is, an instant
    on its value type's own axis, a category as its position in the
    profile, NaN where the row has no value.
    """
  out: list[relations.Column] = []
  for name, axis in axes.items():
    profile = profiles[name]
    if _is_instant(profile):
      seconds = epoch_seconds(axis, cast("str", profile.temporal_value_type))
      out.append(relations.Column(name, relations.INSTANT, axis=seconds))
    elif profile.kind is ColumnKind.NUMERIC:
      scale = profile.decimal_scale
      if scale is None:
        scale = 0 if profile.is_integer else _FLOAT_SCALE
      out.append(
          relations.Column(
              name,
              relations.NUMBER,
              axis=axis,
              integral=profile.is_integer,
              scale=scale))
    elif profile.kind is ColumnKind.CATEGORICAL:
      keys = [
          None if np.isnan(code) else cast("Any", profile.categories[int(code)])
          for code in axis.tolist()
      ]
      out.append(relations.Column(name, relations.CATEGORY, keys=keys))
  return out


class ProfileCells:
  """What ``joint.derive`` asks an engine for (its ``Cells``)."""

  def __init__(self, profiles: Mapping[str, ColumnProfile]) -> None:
    self._profiles = profiles

  def axis(self, name: str, cells: Sequence[Any]) -> np.ndarray:
    """``cells`` of ``name`` as floats: epoch seconds for an instant, NaN
        for a NULL, a sentinel date, or a column with no number line."""
    profile = self._profiles[name]
    axis = column_axis(profile, list(cells))
    if axis is None or profile.kind is ColumnKind.CATEGORICAL:
      return np.full(len(cells), np.nan)
    if _is_instant(profile):
      return epoch_seconds(axis, cast("str", profile.temporal_value_type))
    return axis

  def cell(self, name: str, number: float) -> Any:
    """``number`` as a cell of ``name``, inside its observed range."""
    profile = self._profiles[name]
    if not _is_instant(profile):
      return enforce_value(profile, number)
    value_type = cast("str", profile.temporal_value_type)
    epoch = from_epoch_seconds(number, value_type)
    if profile.minimum is not None and profile.maximum is not None:
      epoch = min(max(epoch, profile.minimum), profile.maximum)
    return from_epoch(epoch, value_type, profile.temporal_format)


def finished(profile: ColumnProfile, cells: list) -> list:
  """A numeric column's drawn cells as rows will carry them: clipped,
    rounded, quantized. A total is added up from its parts as they land, so
    the parts are finished first; :func:`enforce_value` leaves a finished
    cell as it is."""
  if profile.kind is not ColumnKind.NUMERIC:
    return cells
  return [
      None if cell is None else enforce_value(profile, cell) for cell in cells
  ]


__all__ = ["ProfileCells", "finished", "views"]
