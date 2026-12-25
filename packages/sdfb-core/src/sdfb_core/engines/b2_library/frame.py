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
"""What a joint model reads off the reference rows (ADR 0049).

Both backends that pair the columns of a row (``copula_backend.py``,
``sdgx_backend.py``) start from the same two views of the reference rows,
and neither view holds a value a row will carry:

  axes       each column on a number line: a number as it is, an instant as
             its epoch, a category as its position in the profile; NaN
             where the row has no value
  patterns   which of the nullable columns each row holds NULL: its NULL
             pattern. The most frequent patterns are kept as they are, so
             columns NULL together, and NULLs that are nested, stay so
             exactly

NumPy only: this module imports with ``sdfb-core``'s base dependencies.

Design: docs/DESIGN.md §2 Engines
(ADR 0049).
"""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING

import numpy as np

from sdfb_core.engines.b2_library.fidelity import (
    ColumnKind,
    ColumnProfile,
    _hashable,
)
from sdfb_core.engines.b2_library.temporal import to_epoch

if TYPE_CHECKING:
  from collections.abc import Collection

# A column with one value has no order to give.
MIN_DISTINCT = 2
# The NULL patterns a table keeps as they are, most frequent first; a rarer
# one is counted as the kept pattern it differs least from.
MAX_NULL_PATTERNS = 64


def column_axis(profile: ColumnProfile,
                raw: list,
                *,
                max_categories: int | None = None) -> np.ndarray | None:
  """A column's reference values as floats, NaN where there is none.

    None when the column has nothing a joint model can use: a constant, a
    category list wider than ``max_categories``, a kind no backend couples.
    """
  out = np.full(len(raw), np.nan)
  if profile.kind is ColumnKind.NUMERIC:
    for i, value in enumerate(raw):
      if value is not None:
        out[i] = float(value)
    return out
  if profile.kind is ColumnKind.TEMPORAL and profile.temporal_value_type:
    sentinels = {_hashable(value) for value, _ in profile.temporal_sentinels}
    for i, value in enumerate(raw):
      if value is None or _hashable(value) in sentinels:
        continue
      # A sentinel date or a value of another shape has no place on the
      # axis: the row counts as one with no instant.
      with contextlib.suppress(Exception):
        out[i] = to_epoch(value, profile.temporal_value_type,
                          profile.temporal_format)
    return out
  if (profile.kind is ColumnKind.CATEGORICAL and
      len(profile.categories) >= MIN_DISTINCT and
      (max_categories is None or len(profile.categories) <= max_categories)):
    position = {category: i for i, category in enumerate(profile.categories)}
    for i, value in enumerate(raw):
      if value is not None:
        out[i] = position.get(_hashable(value), np.nan)
    return out
  return None


def reference_axes(
    reference_rows: list[dict],
    profiles: dict[str, ColumnProfile],
    skip: Collection[str],
    *,
    min_rows: int,
    max_categories: int | None = None,
) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray]]:
  """(axes, NULL masks) of the columns a joint model can read.

    ``axes`` holds every column outside ``skip`` with at least ``min_rows``
    values and two distinct ones; ``masks`` every nullable column outside
    ``skip`` that is NULL on some reference rows and not on all, whether it
    has an axis or not (a constant that is sometimes NULL has a pattern and
    no order).
    """
  axes: dict[str, np.ndarray] = {}
  masks: dict[str, np.ndarray] = {}
  for name, profile in profiles.items():
    if name in skip:
      continue
    raw = [row.get(name) for row in reference_rows]
    missing = np.asarray([value is None for value in raw], dtype=bool)
    if (profile.nullable and profile.null_fraction > 0.0 and missing.any() and
        not missing.all()):
      masks[name] = missing
    axis = column_axis(profile, raw, max_categories=max_categories)
    if axis is None:
      continue
    present = axis[~np.isnan(axis)]
    if present.size < min_rows or np.unique(present).size < MIN_DISTINCT:
      continue
    axes[name] = axis
  return axes, masks


def null_patterns(
    masks: dict[str, np.ndarray],
    keep: int = MAX_NULL_PATTERNS,
) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
  """(each row's pattern, the patterns, their shares), or None when no
    column is nullable.

    A pattern is one row of booleans, in the order of ``masks``: True where
    the column is NULL. The ``keep`` most frequent are kept, most frequent
    first; a rarer one is counted as the kept pattern it differs least
    from.
    """
  if not masks:
    return None
  matrix = np.stack(list(masks.values()), axis=1)
  patterns, inverse, counts = np.unique(
      matrix, axis=0, return_inverse=True, return_counts=True)
  order = np.argsort(-counts, kind="stable")
  kept = order[:keep]
  position = np.empty(len(patterns), dtype=int)
  position[kept] = np.arange(kept.size)
  for rare in order[keep:]:
    position[rare] = int(
        np.argmin((patterns[kept] != patterns[rare]).sum(axis=1)))
  codes = position[np.ravel(inverse)]
  weights = np.bincount(codes, minlength=kept.size) / codes.size
  return codes, patterns[kept], weights


__all__ = [
    "MAX_NULL_PATTERNS", "MIN_DISTINCT", "column_axis", "null_patterns",
    "reference_axes"
]
