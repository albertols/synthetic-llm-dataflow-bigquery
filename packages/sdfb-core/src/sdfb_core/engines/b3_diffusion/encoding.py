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
"""Rows as vectors, and vectors back as rows (ADR 0052).

The diffusion model of `b3_diffusion` sees one vector of floats per reference
row and returns vectors of the same shape. This module is the two maps
between a row and its vector, fitted once on the reference sample:

  numbers, instants   one feature: the value's normal score. A value becomes
                      a uniform through the sample's own ranks, a run of ties
                      spread over the whole interval it fills, and the
                      uniform a standard normal through `joint.normal.ppf`.
                      Back, the score is read off the sorted sample: between
                      two values seen once it interpolates (a new value,
                      never outside the observed range); next to a value the
                      sample repeats it returns a sample value as it is
  categories          one feature per value, +1 for the row's value and -1
                      for the others; back, the largest feature wins. Above
                      `max_categories` values the most frequent keep a
                      feature each and the rest share the last one, which is
                      resolved by a draw from those values' own shares
  NULL                one flag feature, +1 where the row has no value, per
                      NULL block: the nullable columns that are NULL on
                      exactly the same rows of the sample share one flag, so
                      they come back NULL together on every row. A column
                      with no NULL in the sample has no flag and never comes
                      back NULL; a REQUIRED column never has one

Columns are encoded in schema order until the row is `max_width` wide; the
ones that do not fit are listed in `TableEncoder.left_out`, for the engine
to draw on their own.

**NULLs of columns whose values are drawn elsewhere.** A column outside the
model (free text, an identifier, a constant, a column the width cap left
out) can still have its NULL flag inside it (`fit_encoder(flag_only=...)`):
the model then decides on which rows it is NULL, together with every other
column, and the engine lays that over the value it drew
(`TableEncoder.null_masks`). The value features come first in the vector and
the flags after them.

NumPy only: no torch here, and nothing of a reference row is kept beyond
each column's sorted values and its category shares.

Design: docs/DESIGN.md §2 Engines
(ADR 0052).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, cast

import numpy as np

from sdfb_core.contracts.schema import FieldSchema
from sdfb_core.engines.b2_library.fidelity import ColumnKind, ColumnProfile
from sdfb_core.engines.b2_library.temporal import (
    VT_DATE,
    from_epoch,
    to_epoch,
    value_year,
)
from sdfb_core.engines.joint import normal

# The two states of a NULL flag and of a category feature.
ON, OFF = 1.0, -1.0
# `joint.normal` tabulates the normal CDF on [-6, 6]: no score lies outside.
SCORE_LIMIT = 6.0
# Calendar years that are placeholders, not dates (0001-01-01, 9999-12-31).
# An instant in one of them is never interpolated towards.
_SENTINEL_YEARS = frozenset({1, 9999})
# Decimal places BigQuery keeps: NUMERIC 9, BIGNUMERIC 38.
_MAX_PLACES = {"NUMERIC": 9, "BIGNUMERIC": 38}
# A FLOAT64 column whose values all have at most this many decimals is
# decoded to that many; with more it is left as the model returns it.
_FLOAT_PLACES_MAX = 6
# How far from a multiple of a granularity an epoch may sit and still be on
# it: float noise, far below the microsecond a timestamp resolves.
_ON_STEP = 1e-6
# A score decodes to the nearer of its two neighbours in the sorted sample.
_HALF = 0.5
# An axis needs two points.
_MIN_POINTS = 2
# `_slot_offsets`: at most this many rounds, the first steps this large
# (features lie in [-1, 1]), halved after `_OFFSET_DECAY` rounds, and done
# once every slot's share is within the tolerance of its target.
_OFFSET_ROUNDS = 120
_OFFSET_STEP = 2.0
_OFFSET_DECAY = 15.0
_OFFSET_TOLERANCE = 0.002
# The granularities, in seconds, an instant column is checked for.
_INSTANT_STEPS = (86_400.0, 3_600.0, 60.0, 1.0)
_INTEGER_TYPES = frozenset({"INTEGER", "INT64"})
_FLOAT_TYPES = frozenset({"FLOAT", "FLOAT64"})
_TEMPORAL_TYPES = frozenset({"DATE", "DATETIME", "TIME", "TIMESTAMP"})
_SCALARS = (str, bytes, bool, int, float, Decimal)


def _places(value: object) -> int:
  """Decimal places `value` is written with (0 for an integer)."""
  try:
    exponent = Decimal(str(value)).normalize().as_tuple().exponent
  except InvalidOperation:
    return 0
  return max(0, -exponent) if isinstance(exponent, int) else 0


def _is_tied(grid: np.ndarray) -> np.ndarray:
  """Per sorted value: whether the sample holds it more than once."""
  same = grid[1:] == grid[:-1]
  tied = np.zeros(grid.shape, dtype=bool)
  tied[1:] |= same
  tied[:-1] |= same
  return tied


@dataclass(frozen=True)
class NumberCodec:
  """A number or an instant: one normal score.

    `grid` is the sample's values on one axis (the number itself, or the
    instant's epoch as `b2_library.temporal` defines it), sorted. Integers
    above 2**53 lose their last digits on that axis; such columns are keys,
    and keys never reach this module.
    """

  name: str
  grid: np.ndarray
  # Per grid point: decoded as it is, never interpolated towards.
  exact: np.ndarray
  # Whether the column has a NULL flag (its own or its block's).
  null_flag: bool
  integer: bool = False
  # Decoded as a Decimal with `places` decimals (NUMERIC, BIGNUMERIC).
  decimal: bool = False
  places: int | None = None
  # Instants only: how `b2_library.temporal` reads and writes the value,
  # the sample's values in `grid` order, and the granularity in seconds.
  value_type: str | None = None
  fmt: str | None = None
  originals: tuple = ()
  step: float = 0.0

  @property
  def width(self) -> int:
    return 1

  @property
  def kind(self) -> str:
    return "instant" if self.value_type is not None else "number"

  def axis(self, value: object) -> float:
    """Where one value sits on the codec's axis; NaN for "no value"."""
    if value is None:
      return float("nan")
    try:
      if self.value_type is not None:
        return float(to_epoch(value, self.value_type, self.fmt))
      number = float(cast("Any", value))
    except (TypeError, ValueError, OverflowError):
      return float("nan")
    return number if np.isfinite(number) else float("nan")

  def scores(self, axis: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """Normal scores of axis values; 0 where there is none.

        A value seen `k` times fills `k / len(grid)` of the unit interval,
        and each of its rows takes its own point of that interval, so the
        scores of a column are standard normal whatever its ties.
        """
    present = ~np.isnan(axis)
    seen = axis[present]
    below = np.searchsorted(self.grid, seen, side="left")
    through = np.searchsorted(self.grid, seen, side="right")
    span = np.maximum(through - below, 1)
    # A value seen once sits in the middle of its interval, so that it
    # decodes to itself; a tied one anywhere in its own.
    within = np.where(span > 1, rng.random(seen.size), _HALF)
    uniform = (below + within * span) / self.grid.size
    out = np.zeros(axis.shape, dtype="float64")
    out[present] = normal.ppf(uniform)
    return out

  def values(self, scores: np.ndarray, own: np.ndarray | None = None) -> list:
    """The column's values for these scores, in the column's own type.

        A score is first a uniform: through the standard normal CDF, or,
        with `own` (the model's own scores of this column, sorted), through
        where it falls among them.
        """
    if own is None:
      uniform = normal.cdf(scores)
    else:
      uniform = np.interp(scores, own, (np.arange(own.size) + _HALF) / own.size)
    last = self.grid.size - 1
    position = np.clip(uniform * self.grid.size - _HALF, 0.0, last)
    low = np.minimum(position.astype("int64"), last - 1)
    share = position - low
    nearest = np.where(share < _HALF, low, low + 1)
    kept = self.exact[low] | self.exact[low + 1]
    between = self.grid[low] + share * (self.grid[low + 1] - self.grid[low])
    axis = np.where(kept, self.grid[nearest], between)
    if self.value_type is not None:
      return self._instants(axis, nearest, kept)
    if self.integer:
      return list(np.rint(axis).astype("int64").tolist())
    if self.decimal:
      places = self.places or 0
      return [Decimal(f"{x:.{places}f}") for x in axis.tolist()]
    if self.places is not None:
      return list(np.round(axis, self.places).tolist())
    return list(axis.tolist())

  def _instants(self, axis: np.ndarray, nearest: np.ndarray,
                kept: np.ndarray) -> list:
    if self.step and self.value_type != VT_DATE:
      axis = np.rint(axis / self.step) * self.step
    value_type = cast("str", self.value_type)
    return [
        self.originals[j] if same else from_epoch(x, value_type, self.fmt)
        for x, j, same in zip(
            axis.tolist(), nearest.tolist(), kept.tolist(), strict=True)
    ]


@dataclass(frozen=True)
class CategoryCodec:
  """A category column: one feature per slot.

    `values` have a slot each, most frequent first. `rest` share the last
    slot when the column has more values than slots; `rest_cum` is the
    cumulative share of each among them.
    """

  name: str
  values: tuple
  null_flag: bool
  rest: tuple = ()
  rest_cum: np.ndarray = field(
      default_factory=lambda: np.zeros(0, dtype="float64"))

  @property
  def slots(self) -> int:
    return len(self.values) + int(bool(self.rest))

  @property
  def width(self) -> int:
    return self.slots

  @property
  def kind(self) -> str:
    return "category"

  def slot_of(self) -> dict:
    """Value -> its slot; every value of `rest` maps to the last one."""
    slots = {value: i for i, value in enumerate(self.values)}
    slots.update(dict.fromkeys(self.rest, len(self.values)))
    return slots

  def decoded(self,
              block: np.ndarray,
              rng: np.random.Generator,
              offsets: np.ndarray | None = None) -> list:
    """The value of the largest feature of each row of `block`, once
        `offsets` (one per slot) are added when there are any."""
    winner = np.argmax(block if offsets is None else block + offsets, axis=1)
    out = [self.values[i] if i < len(self.values) else None for i in winner]
    if self.rest:
      shared = np.flatnonzero(winner == len(self.values))
      picks = np.searchsorted(
          self.rest_cum, rng.random(shared.size), side="right")
      picks = np.minimum(picks, len(self.rest) - 1)
      for row, pick in zip(shared.tolist(), picks.tolist(), strict=True):
        out[row] = self.rest[pick]
    return out


Codec = NumberCodec | CategoryCodec


@dataclass(frozen=True)
class Calibration:
  """What ties each decoded marginal to the sample's, whatever the model's
    own marginals are (`TableEncoder.calibration`). Keyed by column."""

  # A number or an instant: the model's own scores of the column, sorted.
  scores: dict[str, np.ndarray] = field(default_factory=dict)
  # A NULL flag, keyed by the first column of its block: the row is NULL
  # above this value (0 without calibration).
  cuts: dict[str, float] = field(default_factory=dict)
  # A category column: one offset per slot, added before the largest wins.
  offsets: dict[str, np.ndarray] = field(default_factory=dict)


def _slot_offsets(block: np.ndarray, target: np.ndarray) -> np.ndarray:
  """Offsets that make the shares of `argmax(block + offsets)` the
    `target` shares.

    The shares minus the target are the gradient of a convex function of the
    offsets (the dual of the transport of the rows onto the slots), so
    stepping against it converges; a slot that is short of rows is raised,
    one with too many lowered. The rows that change slot are the ones that
    were nearest to changing.
    """
  slots = block.shape[1]
  offsets = np.zeros(slots, dtype="float64")
  best, best_gap = offsets.copy(), np.inf
  for i in range(_OFFSET_ROUNDS):
    got = np.bincount(
        np.argmax(block + offsets, axis=1), minlength=slots) / block.shape[0]
    gap = float(np.abs(got - target).max())
    if gap < best_gap:
      best, best_gap = offsets.copy(), gap
    if gap <= _OFFSET_TOLERANCE:
      break
    offsets -= (got - target) * _OFFSET_STEP / (1.0 + i / _OFFSET_DECAY)
  return np.asarray(best, dtype="float32")


@dataclass(frozen=True)
class TableEncoder:
  """The fitted maps of one table: its codecs in feature order, then one
    feature per NULL block."""

  codecs: tuple[Codec, ...]
  # Columns that would have made the row wider than the cap.
  left_out: tuple[str, ...] = ()
  # Columns whose sample values no codec can hold (a STRUCT, an ARRAY, a
  # number column with fewer than two readable values).
  not_encoded: tuple[str, ...] = ()
  # One entry per NULL flag: the columns that are NULL on exactly the same
  # rows of the sample, in schema order. A column here need not have a
  # codec: its value may be drawn outside the model.
  null_blocks: tuple[tuple[str, ...], ...] = ()

  @property
  def value_width(self) -> int:
    return sum(codec.width for codec in self.codecs)

  @property
  def width(self) -> int:
    return self.value_width + len(self.null_blocks)

  @property
  def names(self) -> tuple[str, ...]:
    return tuple(codec.name for codec in self.codecs)

  @property
  def flag_only(self) -> tuple[str, ...]:
    """Columns with a NULL flag here and their value elsewhere."""
    held = set(self.names)
    return tuple(name for block in self.null_blocks for name in block
                 if name not in held)

  def _flag_of(self) -> dict[str, int]:
    """Column -> the feature index of its NULL flag."""
    base = self.value_width
    return {
        name: base + i for i, block in enumerate(self.null_blocks)
        for name in block
    }

  def bounds(self) -> tuple[np.ndarray, np.ndarray]:
    """The lowest and the highest value each feature can take."""
    high = []
    for codec in self.codecs:
      if isinstance(codec, NumberCodec):
        high.append(SCORE_LIMIT)
      else:
        high.extend([ON] * codec.slots)
    high.extend([ON] * len(self.null_blocks))
    top = np.asarray(high, dtype="float32")
    return -top, top

  def layout(self) -> list[dict[str, Any]]:
    """Per column, its kind and how many features it takes, then one entry
        per NULL block (for the log and for the fit seed)."""
    out: list[dict[str, Any]] = [{
        "column": codec.name,
        "kind": codec.kind,
        "features": codec.width,
        "null_flag": codec.null_flag,
    } for codec in self.codecs]
    out.extend({
        "column": ",".join(block),
        "kind": "null_flag",
        "features": 1,
        "null_flag": True,
    } for block in self.null_blocks)
    return out

  def encode(self, rows: Sequence[Mapping[str, Any]],
             rng: np.random.Generator) -> np.ndarray:
    """One float32 vector per row. `rng` places tied values (see
        `NumberCodec.scores`): the same generator state gives the same
        matrix."""
    out = np.full((len(rows), self.width), OFF, dtype="float32")
    start = 0
    for codec in self.codecs:
      raw = [row.get(codec.name) for row in rows]
      if isinstance(codec, NumberCodec):
        axis = np.asarray([codec.axis(v) for v in raw], dtype="float64")
        out[:, start] = codec.scores(axis, rng)
      else:
        slots = codec.slot_of()
        index = np.asarray([slots.get(_key(v), -1) for v in raw], dtype="int64")
        held = np.flatnonzero(index >= 0)
        out[held, start + index[held]] = ON
      start += codec.width
    for block in self.null_blocks:
      missing = np.asarray([row.get(block[0]) is None for row in rows],
                           dtype=bool)
      out[missing, start] = ON
      start += 1
    return out

  def null_masks(
      self,
      matrix: np.ndarray,
      calibration: Calibration | None = None) -> dict[str, np.ndarray]:
    """Column -> where it is NULL in the rows of `matrix`, for every
        column with a NULL flag. The columns of one block get one mask."""
    calibration = calibration or Calibration()
    base = self.value_width
    out: dict[str, np.ndarray] = {}
    for i, block in enumerate(self.null_blocks):
      mask = matrix[:, base + i] > calibration.cuts.get(block[0], 0.0)
      out.update(dict.fromkeys(block, mask))
    return out

  def decode(self,
             matrix: np.ndarray,
             rng: np.random.Generator,
             calibration: Calibration | None = None) -> dict[str, list]:
    """Column name -> one value per row of `matrix`, for the columns with
        a codec. `rng` resolves the shared slot of a category column with
        more values than slots.

        Without `calibration` a vector is read at face value: a score
        through the standard normal, a flag at zero, the largest slot as it
        is. That is exact for an encoded reference row; for what a model
        returns, pass the calibration fitted on its own output.
        """
    calibration = calibration or Calibration()
    masks = self.null_masks(matrix, calibration)
    out: dict[str, list] = {}
    start = 0
    for codec in self.codecs:
      if isinstance(codec, NumberCodec):
        values = codec.values(matrix[:, start].astype("float64"),
                              calibration.scores.get(codec.name))
      else:
        values = codec.decoded(matrix[:, start:start + codec.width], rng,
                               calibration.offsets.get(codec.name))
      if codec.name in masks:
        values = [
            None if gone else v
            for v, gone in zip(values, masks[codec.name].tolist(), strict=True)
        ]
      out[codec.name] = values
      start += codec.width
    return out

  def calibration(self, sample: np.ndarray,
                  reference: np.ndarray) -> Calibration:
    """Fit the decoder to the model: `sample` is what the fitted model
        returns (encoded rows it drew), `reference` the encoded sample it
        was fitted on.

        A model's marginals are close to the sample's, not equal to them,
        and a decoder that reads its output at face value passes the
        difference on: a NULL rate a few points off, a category share, the
        spread of a number. Read against the model's own output the
        marginals are the sample's by construction, column by column, and
        what the model contributes is how the columns of a row go together:

          NULL flag   cut at the model's own quantile of the flag, so the
                      share above it is the sample's NULL rate
          number      a score becomes a uniform by its rank among the
                      model's own scores of that column (its non-NULL rows)
          category    offsets per slot that make the shares of the largest
                      slot the sample's (`_slot_offsets`)
        """
    scores: dict[str, np.ndarray] = {}
    cuts: dict[str, float] = {}
    offsets: dict[str, np.ndarray] = {}
    base = self.value_width
    for i, block in enumerate(self.null_blocks):
      rate = float((reference[:, base + i] > 0.0).mean())
      cuts[block[0]] = float(np.quantile(sample[:, base + i], 1.0 - rate))
    flag_of = self._flag_of()
    start = 0
    for codec in self.codecs:
      held = np.ones(sample.shape[0], dtype=bool)
      held_before = np.ones(reference.shape[0], dtype=bool)
      flag = flag_of.get(codec.name)
      if flag is not None:
        cut = cuts[self.null_blocks[flag - base][0]]
        held_before = reference[:, flag] <= 0.0
        held = sample[:, flag] <= cut
      if int(held.sum()) >= _MIN_POINTS and held_before.any():
        if isinstance(codec, NumberCodec):
          scores[codec.name] = np.sort(sample[held, start].astype("float64"))
        else:
          before = reference[held_before, start:start + codec.width]
          target = np.bincount(
              np.argmax(before, axis=1),
              minlength=codec.width) / before.shape[0]
          offsets[codec.name] = _slot_offsets(
              sample[held, start:start + codec.width].astype("float64"), target)
      start += codec.width
    return Calibration(scores=scores, cuts=cuts, offsets=offsets)


def _key(value: object) -> object:
  """A value as a dictionary key; an unhashable one matches no slot."""
  try:
    hash(value)
  except TypeError:
    return None
  return value


def _instant_step(grid: np.ndarray) -> float:
  """The coarsest granularity every instant of the sample sits on, or 0."""
  for step in _INSTANT_STEPS:
    ratio = grid / step
    if np.all(np.abs(ratio - np.rint(ratio)) < _ON_STEP):
      return step
  return 0.0


def _number_places(column: FieldSchema, values: Sequence[object],
                   profile: ColumnProfile) -> int | None:
  """Decimals a decoded number is written with; None leaves it as it is."""
  if column.bq_type in _MAX_PLACES:
    if column.scale is not None:
      return int(column.scale)
    seen = max((_places(v) for v in values), default=0)
    return min(seen, _MAX_PLACES[column.bq_type])
  if column.bq_type in _FLOAT_TYPES and not profile.is_integer:
    seen = max((_places(v) for v in values), default=0)
    return seen if seen <= _FLOAT_PLACES_MAX else None
  return None


def _number_codec(column: FieldSchema, profile: ColumnProfile,
                  values: Sequence[object]) -> NumberCodec | None:
  """The codec of a NUMERIC or TEMPORAL column, or None when fewer than
    two of its sample values can be placed on an axis."""
  present = [v for v in values if v is not None]
  temporal = profile.kind is ColumnKind.TEMPORAL
  probe = NumberCodec(
      name=column.name,
      grid=np.zeros(0),
      exact=np.zeros(0, dtype=bool),
      null_flag=False,
      value_type=profile.temporal_value_type if temporal else None,
      fmt=profile.temporal_format if temporal else None)
  axis = np.asarray([probe.axis(v) for v in present], dtype="float64")
  placed = ~np.isnan(axis)
  if int(placed.sum()) < _MIN_POINTS:
    return None
  order = np.argsort(axis[placed], kind="stable")
  grid = axis[placed][order]
  exact = _is_tied(grid)
  null_flag = bool(column.is_nullable and 0 < len(present) < len(values))
  if not temporal:
    return NumberCodec(
        name=column.name,
        grid=grid,
        exact=exact,
        null_flag=null_flag,
        integer=column.bq_type in _INTEGER_TYPES,
        decimal=column.bq_type in _MAX_PLACES,
        places=_number_places(column, present, profile))
  value_type = cast("str", profile.temporal_value_type)
  kept = [v for v, ok in zip(present, placed.tolist(), strict=True) if ok]
  originals = tuple(kept[i] for i in order.tolist())
  sentinel = np.asarray([
      value_year(v, value_type, profile.temporal_format) in _SENTINEL_YEARS
      for v in originals
  ],
                        dtype=bool)
  return NumberCodec(
      name=column.name,
      grid=grid,
      exact=exact | sentinel,
      null_flag=null_flag,
      value_type=value_type,
      fmt=profile.temporal_format,
      originals=originals,
      step=_instant_step(grid))


def _category_codec(column: FieldSchema, profile: ColumnProfile,
                    values: Sequence[object],
                    max_categories: int) -> CategoryCodec | None:
  """The codec of a CATEGORICAL column of scalars, or None for a column
    whose values are not (a STRUCT, an ARRAY)."""
  if not profile.categories or not all(
      isinstance(c, _SCALARS) or type(c).__module__ == "datetime"
      for c in profile.categories):
    return None
  # Most frequent first; the profile's own order breaks ties.
  ranked = sorted(
      range(len(profile.categories)), key=lambda i: -profile.weights[i])
  null_flag = bool(column.is_nullable and any(v is None for v in values))
  if len(ranked) <= max_categories:
    return CategoryCodec(
        name=column.name,
        values=tuple(profile.categories[i] for i in ranked),
        null_flag=null_flag)
  head, tail = ranked[:max_categories - 1], ranked[max_categories - 1:]
  shares = np.asarray([profile.weights[i] for i in tail], dtype="float64")
  return CategoryCodec(
      name=column.name,
      values=tuple(profile.categories[i] for i in head),
      null_flag=null_flag,
      rest=tuple(profile.categories[i] for i in tail),
      rest_cum=np.cumsum(shares / shares.sum()))


def supported(column: FieldSchema, profile: ColumnProfile) -> bool:
  """Whether a column's profile is one this module can encode: a top-level
    scalar that the profiler read as a number, an instant or a category."""
  if column.is_repeated or column.is_struct:
    return False
  if profile.kind is ColumnKind.NUMERIC:
    return True
  if profile.kind is ColumnKind.TEMPORAL:
    return (profile.temporal_value_type is not None and
            (column.bq_type in _TEMPORAL_TYPES or column.bq_type == "STRING"))
  return profile.kind is ColumnKind.CATEGORICAL


def _null_mask(rows: Sequence[Mapping[str, Any]],
               column: FieldSchema) -> np.ndarray | None:
  """Where a column is NULL in the sample, or None when it has no NULL
    flag to give: it is not NULLABLE, or it is NULL on no row or on all."""
  if not column.is_nullable:
    return None
  mask = np.asarray([row.get(column.name) is None for row in rows], dtype=bool)
  return mask if 0 < int(mask.sum()) < mask.size else None


def fit_encoder(
    columns: Sequence[FieldSchema],
    profiles: Mapping[str, ColumnProfile],
    rows: Sequence[Mapping[str, Any]],
    *,
    max_categories: int,
    max_width: int,
    flag_only: Sequence[FieldSchema] = (),
) -> TableEncoder:
  """The encoder of `columns` (schema order) over the reference `rows`.

    A column is skipped, and named in `left_out`, when adding it (its value
    features, and a NULL flag if it opens a new block) would make the row
    wider than `max_width`; a later, narrower column may still fit. One
    whose values no codec can hold is named in `not_encoded`.

    `flag_only` are columns whose values are drawn outside the model. Each
    one that holds NULLs gets its NULL flag here all the same, as do the
    columns just skipped, while there is room: joining a block that exists
    costs nothing, a new block one feature.
    """
  codecs: list[Codec] = []
  left_out: list[str] = []
  not_encoded: list[str] = []
  blocks: dict[bytes, list[str]] = {}
  width = 0

  def flag_cost(mask: np.ndarray | None) -> int:
    return int(mask is not None and np.packbits(mask).tobytes() not in blocks)

  def join(name: str, mask: np.ndarray | None) -> None:
    if mask is not None:
      blocks.setdefault(np.packbits(mask).tobytes(), []).append(name)

  skipped: list[FieldSchema] = []
  for column in columns:
    profile = profiles[column.name]
    values = [row.get(column.name) for row in rows]
    codec: Codec | None
    if profile.kind is ColumnKind.CATEGORICAL:
      codec = _category_codec(column, profile, values, max_categories)
    else:
      codec = _number_codec(column, profile, values)
    mask = _null_mask(rows, column)
    if codec is None:
      not_encoded.append(column.name)
      skipped.append(column)
    elif width + codec.width + flag_cost(mask) > max_width:
      left_out.append(column.name)
      skipped.append(column)
    else:
      width += codec.width + flag_cost(mask)
      codecs.append(codec)
      join(column.name, mask)
  for column in [*flag_only, *skipped]:
    mask = _null_mask(rows, column)
    if width + flag_cost(mask) <= max_width:
      width += flag_cost(mask)
      join(column.name, mask)
  order = {column.name: i for i, column in enumerate([*columns, *flag_only])}
  return TableEncoder(
      codecs=tuple(codecs),
      left_out=tuple(left_out),
      not_encoded=tuple(not_encoded),
      null_blocks=tuple(
          tuple(sorted(block, key=lambda name: order.get(name, 0)))
          for block in blocks.values()))


__all__ = [
    "OFF", "ON", "SCORE_LIMIT", "Calibration", "CategoryCodec", "Codec",
    "NumberCodec", "TableEncoder", "fit_encoder", "supported"
]
