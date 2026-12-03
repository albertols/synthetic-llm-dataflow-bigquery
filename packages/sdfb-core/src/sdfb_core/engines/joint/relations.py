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
"""Rules a row obeys exactly: a column computed from others, not drawn.

A copula (`coupling.py`) keeps how strongly two columns move together. It
cannot keep a rule. Two instants a few minutes apart in a range of months
have a rank correlation of 1 to six decimals, and drawn from that copula the
second still lands before the first on three rows in ten: the order lives in
a difference a thousand times smaller than the range. A total that is the
sum of its parts is tied to each part and equal to no sum.

So the columns that are a function of others are taken out of the draw and
computed. Four kinds are read off the reference rows, each kept only when it
holds on at least `MIN_SUPPORT` of the rows it applies to:

  lag            `target = base + lag`, for two columns on one axis where
                 `base <= target` and the gap varies far less than either
                 column. The gap becomes a column of its own, drawn from the
                 observed gaps and coupled like any other
  sum of parts   `target = sum(parts) + rest`, where `rest` takes few
                 distinct values (an amount the table has no column for).
                 `rest` is drawn; the target is added up
  calendar part  an integer column that is the year, month, day or hour of a
                 temporal column
  determines     the value of a category column fixes the value of another
                 (a code and its label). Kept only when it is a definition,
                 `MIN_FUNCTION_SUPPORT`: a column that mostly follows
                 another keeps more of the row when it stays in the copula,
                 where it also moves with every other column

What is derived is never read from a reference row at generation time: a
lag and a rest are drawn through an inverse CDF like any numeric column, and
a `determines` table holds only values a categorical draw would emit anyway.

The engine supplies `Column` views of the reference rows and applies what
`discover` returns; nothing here knows an engine's types.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

# A relation is kept when it holds on at least this share of the rows it
# applies to. Below 1 on purpose: real tables break their own rules on a few
# rows, and those few are part of what is reproduced.
MIN_SUPPORT = 0.99
# `determines` asks for more: looked up, a column moves with the rest of the
# row only through its base. Measured on NYC taxi trips: a fee that follows
# the pickup zone on 99.3 % of the rows lost two thirds of its correlation
# with distance and fare when it was looked up instead of coupled.
MIN_FUNCTION_SUPPORT = 0.999
# A lag is derived only when the gap's spread is at most this share of the
# narrower column's: otherwise the pair is merely correlated, the copula's
# business.
MAX_LAG_SPREAD = 0.5
# A sum's rest may take at most this many distinct values.
MAX_REST_VALUES = 24
# A part's fitted coefficient is 1 (or -1) within this.
_UNIT = 0.05
# `determines` is searched from columns that repeat.
MAX_DETERMINANT_VALUES = 2_000
MIN_ROWS_PER_VALUE = 5
# A rule must beat what unrelated columns would score by this.
MIN_LIFT = 0.05
_MIN_ROWS = 30

NUMBER, INSTANT, CATEGORY = "number", "instant", "category"
_PARTS = ("year", "month", "day", "hour")
_SECONDS_PER_DAY = 86_400.0


@dataclass(frozen=True)
class Column:
  """One column of the reference rows, as relations read it."""
  name: str
  # NUMBER, INSTANT, CATEGORY, or anything else for a column no rule reads.
  kind: str
  # NUMBER and INSTANT, and a CATEGORY whose values are numbers: the value
  # on a number line (epoch seconds for an instant), NaN where the row has
  # none.
  axis: np.ndarray | None = None
  # CATEGORY: the value as the engine would emit it, None where NULL.
  keys: Sequence[Hashable] | None = None
  # A NUMBER whose values are whole, or a CATEGORY of whole numbers.
  integral: bool = False
  # Decimal places a NUMBER is rounded to before values are compared.
  scale: int = 6


@dataclass(frozen=True)
class Lag:
  """`target = base + gap`; `gaps` is the sorted sample a gap is drawn
    from."""
  target: str
  base: str
  gaps: np.ndarray
  support: float
  kind: str = "lag"

  @property
  def sources(self) -> tuple[str, ...]:
    return (self.base,)


@dataclass(frozen=True)
class SumOfParts:
  """`target = sum(sign * part) + rest`; `rests` is the sorted sample a
    rest is drawn from."""
  target: str
  parts: tuple[tuple[str, int], ...]
  rests: np.ndarray
  support: float
  kind: str = "sum"

  @property
  def sources(self) -> tuple[str, ...]:
    return tuple(name for name, _ in self.parts)


@dataclass(frozen=True)
class CalendarPart:
  """`target` is `part` of the instant `base`."""
  target: str
  base: str
  part: str
  support: float
  kind: str = "calendar_part"

  @property
  def sources(self) -> tuple[str, ...]:
    return (self.base,)


@dataclass(frozen=True)
class Determines:
  """The value of `base` gives the values `target` takes with it:
    `table[base value]` is `(values, cumulative shares)`."""
  target: str
  base: str
  table: Mapping[Hashable, tuple[tuple[Hashable, ...],
                                 np.ndarray]] = field(repr=False)
  support: float = 1.0
  kind: str = "determines"

  @property
  def sources(self) -> tuple[str, ...]:
    return (self.base,)


Relation = Lag | SumOfParts | CalendarPart | Determines


def _spread(values: np.ndarray) -> float:
  """A spread no outlier owns: the distance between the 10th and the 90th
    percentile."""
  if values.size < 2:  # noqa: PLR2004
    return 0.0
  low, high = np.quantile(values, [0.1, 0.9])
  return float(high - low)


def _lags(columns: Sequence[Column]) -> list[Lag]:
  found: dict[str, Lag] = {}
  best: dict[str, float] = {}
  for family in (INSTANT, NUMBER):
    group = [c for c in columns if c.kind == family and c.axis is not None]
    for target in group:
      for base in group:
        if base.name == target.name:
          continue
        assert base.axis is not None and target.axis is not None
        both = ~np.isnan(base.axis) & ~np.isnan(target.axis)
        if both.sum() < _MIN_ROWS:
          continue
        gap = target.axis[both] - base.axis[both]
        support = float((gap >= 0).mean())
        if support < MIN_SUPPORT or not np.any(gap != 0):
          continue
        narrower = min(_spread(base.axis[both]), _spread(target.axis[both]))
        tight = _spread(gap)
        if narrower <= 0 or tight > MAX_LAG_SPREAD * narrower:
          continue
        # The base a target follows most closely wins.
        if target.name not in best or tight < best[target.name]:
          best[target.name] = tight
          found[target.name] = Lag(target.name, base.name, np.sort(gap),
                                   support)
  return list(found.values())


def _more_parts(parts: list[tuple[int, int]], rest: np.ndarray,
                filled: np.ndarray, candidates: Sequence[int],
                scale: int) -> tuple[list[tuple[int, int]], np.ndarray]:
  """Add to `parts` every candidate column that makes the rest simpler.

    A least-squares fit finds the parts that carry the total's variance. A
    flat fee that is the same on nearly every row carries none, and its
    coefficient comes out anywhere. Whether it is a part shows elsewhere:
    taking it out leaves the rest with fewer distinct values.
    """
  parts = list(parts)
  taken = {i for i, _ in parts}
  distinct = len(np.unique(rest))
  improved = True
  while improved and distinct > 1:
    improved = False
    for i in candidates:
      if i in taken:
        continue
      for sign in (1, -1):
        trial = np.round(rest - sign * filled[:, i], scale)
        simpler = len(np.unique(trial))
        if simpler < distinct:
          parts.append((i, sign))
          taken.add(i)
          rest, distinct, improved = trial, simpler, True
          break
  return parts, rest


def _sums(columns: Sequence[Column]) -> list[SumOfParts]:
  # Anything on a number line can be a part: an amount with a handful of
  # values (a flat fee) is a category to the engine and a number here.
  numbers = [
      c for c in columns if c.kind in (NUMBER, CATEGORY) and c.axis is not None
  ]
  if len(numbers) < 3:  # noqa: PLR2004 - a total and two parts
    return []
  axes = [np.asarray(c.axis, dtype="float64") for c in numbers]
  # A part that is NULL adds nothing to its total.
  filled = np.column_stack([np.nan_to_num(axis, nan=0.0) for axis in axes])
  found = []
  for index, target in enumerate(numbers):
    rows = ~np.isnan(axes[index])
    if target.kind != NUMBER or rows.sum() < _MIN_ROWS:
      continue
    others = [
        i for i in range(len(numbers))
        if i != index and np.ptp(filled[rows][:, i]) > 0
    ]
    design = np.column_stack(
        [filled[rows][:, others],
         np.ones(int(rows.sum()))])
    if not others or np.linalg.matrix_rank(design) < design.shape[1]:
      continue
    weights = np.linalg.lstsq(design, axes[index][rows], rcond=None)[0][:-1]
    parts = [(others[i], int(np.sign(w)))
             for i, w in enumerate(weights)
             if abs(abs(w) - 1.0) <= _UNIT]
    if len(parts) < 2:  # noqa: PLR2004 - one part is a lag, not a sum
      continue
    rest = np.round(
        axes[index][rows] - sum(sign * filled[rows][:, i] for i, sign in parts),
        target.scale)
    parts, rest = _more_parts(parts, rest, filled[rows], others, target.scale)
    values, counts = np.unique(rest, return_counts=True)
    support = 1.0
    if len(values) > MAX_REST_VALUES:
      # A few stray rows may each carry a rest of their own: the rule holds
      # if the common rests cover enough rows.
      common = np.argsort(counts)[::-1][:MAX_REST_VALUES]
      support = float(counts[common].sum() / rest.size)
      if support < MIN_SUPPORT:
        continue
      rest = rest[np.isin(rest, values[common])]
    found.append(
        SumOfParts(target.name,
                   tuple((numbers[i].name, sign) for i, sign in parts),
                   np.sort(rest), support))
  # A total adds its parts up; the same rule read from a part's side has a
  # minus in it. The plain sum is the one to keep when both close a cycle.
  found.sort(key=lambda r: sum(sign < 0 for _, sign in r.parts))
  return found


def _part_of(seconds: np.ndarray, part: str) -> np.ndarray:
  """A calendar part of UTC instants given as epoch seconds (NaN stays
    NaN)."""
  out = np.full(seconds.shape, np.nan)
  seen = ~np.isnan(seconds)
  stamps = (seconds[seen] * 1e6).astype("int64").astype("datetime64[us]")
  if part == "year":
    out[seen] = stamps.astype("datetime64[Y]").astype(int) + 1970
  elif part == "month":
    out[seen] = stamps.astype("datetime64[M]").astype(int) % 12 + 1
  elif part == "day":
    days = stamps.astype("datetime64[D]") - stamps.astype("datetime64[M]")
    out[seen] = days.astype(int) + 1
  else:
    hours = stamps.astype("datetime64[h]") - stamps.astype("datetime64[D]")
    out[seen] = hours.astype(int)
  return out


def calendar_part(seconds: np.ndarray, part: str) -> np.ndarray:
  """The year, month, day or hour of UTC instants (epoch seconds), as
    floats with NaN kept: what a `CalendarPart` target is computed with."""
  return _part_of(np.asarray(seconds, dtype="float64"), part)


def _whole_axis(column: Column) -> np.ndarray | None:
  """A column of whole numbers on a number line, whichever way the engine
    holds it; None when it is not one."""
  if not column.integral:
    return None
  if column.axis is not None:
    return column.axis
  if column.keys is None:
    return None
  whole: list[float] = []
  for key in column.keys:
    whole.append(float(key) if isinstance(key, (int, float)) else float("nan"))
  return np.asarray(whole, dtype="float64")


def _calendar_parts(columns: Sequence[Column]) -> list[CalendarPart]:
  found = []
  instants = [c for c in columns if c.kind == INSTANT and c.axis is not None]
  for target in columns:
    whole = _whole_axis(target)
    if whole is None or target.kind == INSTANT:
      continue
    seen = ~np.isnan(whole)
    values, counts = np.unique(whole[seen], return_counts=True)
    if len(values) < 2 or seen.sum() < _MIN_ROWS:  # noqa: PLR2004
      continue
    chance = float(counts.max() / seen.sum())
    best: CalendarPart | None = None
    for base in instants:
      assert base.axis is not None
      for part in _PARTS:
        both = seen & ~np.isnan(base.axis)
        if both.sum() < _MIN_ROWS:
          continue
        support = float((_part_of(base.axis[both], part) == whole[both]).mean())
        if support < MIN_SUPPORT or support - chance < MIN_LIFT:
          continue
        if best is None or support > best.support:
          best = CalendarPart(target.name, base.name, part, support)
    if best is not None:
      found.append(best)
  return found


def _determines(columns: Sequence[Column]) -> list[Determines]:
  categories = [c for c in columns if c.kind == CATEGORY and c.keys is not None]
  found: dict[str, Determines] = {}
  for base in categories:
    assert base.keys is not None
    rows = len(base.keys)
    distinct = len(set(base.keys) - {None})
    if not 2 <= distinct <= min(  # noqa: PLR2004
        MAX_DETERMINANT_VALUES, rows // MIN_ROWS_PER_VALUE):
      continue
    for target in categories:
      assert target.keys is not None
      if target.name == base.name:
        continue
      target_distinct = len(set(target.keys) - {None})
      # A column fixed by anything, or with more values than the base, is
      # not this base's to give.
      if target_distinct < 2 or target_distinct > distinct:  # noqa: PLR2004
        continue
      seen: dict[Hashable, Counter] = {}
      for a, b in zip(base.keys, target.keys, strict=True):
        if a is not None and b is not None:
          seen.setdefault(a, Counter())[b] += 1
      applies = sum(sum(c.values()) for c in seen.values())
      if applies < _MIN_ROWS:
        continue
      support = sum(c.most_common(1)[0][1] for c in seen.values()) / applies
      overall = Counter(k for k in target.keys if k is not None)
      chance = overall.most_common(1)[0][1] / sum(overall.values())
      if support < MIN_FUNCTION_SUPPORT or support - chance < MIN_LIFT:
        continue
      held = found.get(target.name)
      if held is not None and held.support >= support:
        continue
      table = {}
      for value, counts in seen.items():
        ordered = counts.most_common()
        total = sum(n for _, n in ordered)
        table[value] = (tuple(v for v, _ in ordered),
                        np.cumsum([n / total for _, n in ordered]))
      found[target.name] = Determines(target.name, base.name, table, support)
  return list(found.values())


def _acyclic(relations: Sequence[Relation]) -> list[Relation]:
  """The relations in an order each one's sources are ready in, dropping
    the ones that would close a cycle (two columns that fix each other keep
    one direction: the first found)."""
  by_target: dict[str, Relation] = {}
  for relation in relations:
    by_target.setdefault(relation.target, relation)
  kept: dict[str, Relation] = {}

  def reaches(start: str, goal: str) -> bool:
    stack, seen = [start], set()
    while stack:
      name = stack.pop()
      if name == goal:
        return True
      if name in seen or name not in kept:
        continue
      seen.add(name)
      stack.extend(kept[name].sources)
    return False

  for target, relation in by_target.items():
    if not any(reaches(source, target) for source in relation.sources):
      kept[target] = relation
  ordered: list[Relation] = []
  placed: set[str] = set()

  def place(target: str) -> None:
    if target in placed or target not in kept:
      return
    placed.add(target)
    for source in kept[target].sources:
      place(source)
    ordered.append(kept[target])

  for target in kept:
    place(target)
  return ordered


def discover(columns: Sequence[Column]) -> list[Relation]:
  """The relations of these columns, each target once, sources first.

    When a column could be derived several ways the more exact kind wins: a
    calendar part, then a sum of parts, then a lag, then a category that is
    fixed by another.
    """
  ranked: list[Relation] = [
      *_calendar_parts(columns), *_sums(columns), *_lags(columns),
      *_determines(columns)
  ]
  return _acyclic(ranked)


def _proposed_sum(by_name: Mapping[str, Column], target: str,
                  sources: Sequence[str]) -> SumOfParts | None:
  column = by_name[target]
  parts = [by_name[s] for s in sources]
  if column.axis is None or any(p.axis is None for p in parts):
    return None
  rows = ~np.isnan(column.axis)
  if rows.sum() < _MIN_ROWS:
    return None
  rest = np.asarray(column.axis[rows], dtype="float64")
  for part in parts:
    rest = rest - np.nan_to_num(np.asarray(part.axis)[rows], nan=0.0)
  rest = np.round(rest, column.scale)
  values, counts = np.unique(rest, return_counts=True)
  support = 1.0
  if len(values) > MAX_REST_VALUES:
    common = np.argsort(counts)[::-1][:MAX_REST_VALUES]
    support = float(counts[common].sum() / rest.size)
    if support < MIN_SUPPORT:
      return None
    rest = rest[np.isin(rest, values[common])]
  return SumOfParts(target, tuple((s, 1) for s in sources), np.sort(rest),
                    support)


def _proposed_lag(by_name: Mapping[str, Column], target: str,
                  base: str) -> Lag | None:
  """An order someone vouched for: kept when it holds, however wide the
    gap. A search needs the gap to be tight to tell a rule from a
    correlation; a proposal already says which it is."""
  left, right = by_name[base], by_name[target]
  if left.axis is None or right.axis is None or left.kind != right.kind:
    return None
  both = ~np.isnan(left.axis) & ~np.isnan(right.axis)
  if both.sum() < _MIN_ROWS:
    return None
  gap = right.axis[both] - left.axis[both]
  support = float((gap >= 0).mean())
  if support < MIN_SUPPORT or not np.any(gap != 0):
    return None
  return Lag(target, base, np.sort(gap), support)


def verify(candidates: Sequence[Any],
           columns: Sequence[Column]) -> list[Relation]:
  """The proposed relations the reference rows bear out.

    `candidates` have a `kind`, a `target` and `sources` (`propose.py`).
    Each is held to the threshold a discovered relation of its kind meets;
    what fails, or names a column no rule reads, is dropped.
    """
  by_name = {c.name: c for c in columns}
  kept: list[Relation] = []
  for candidate in candidates:
    target, sources = candidate.target, tuple(candidate.sources)
    if target not in by_name or any(s not in by_name for s in sources):
      continue
    pair = [by_name[sources[0]], by_name[target]]
    found: Relation | None = None
    if candidate.kind == "sum" and len(sources) > 1:
      found = _proposed_sum(by_name, target, sources)
    elif candidate.kind == "lag":
      found = _proposed_lag(by_name, target, sources[0])
    elif candidate.kind == "calendar_part":
      found = next((r for r in _calendar_parts(pair) if r.target == target),
                   None)
    elif candidate.kind == "determines":
      found = next((r for r in _determines(pair) if r.target == target), None)
    if found is not None:
      kept.append(found)
  return kept


def merged(found: Sequence[Relation],
           proposed: Sequence[Relation]) -> list[Relation]:
  """Discovered relations with the proposed ones added: a column keeps the
    relation that was read off the data, and a proposal fills what the
    search did not find. Sources first, no cycle."""
  return _acyclic([*found, *proposed])


def draw_from(sample: np.ndarray, uniforms: np.ndarray) -> np.ndarray:
  """Values at `uniforms` through the inverse CDF of a sorted `sample`: how
    a lag or a rest is drawn."""
  if sample.size == 1:
    return np.full(uniforms.shape, float(sample[0]))
  grid = np.linspace(0.0, 1.0, sample.size)
  return np.asarray(np.interp(uniforms, grid, sample), dtype="float64")


def step_from(sample: np.ndarray, uniforms: np.ndarray) -> np.ndarray:
  """Values at `uniforms` through the step inverse CDF of a sorted
    `sample`: one of the observed values, never one in between. How a rest
    that takes few values is drawn."""
  index = np.minimum((uniforms * sample.size).astype(int), sample.size - 1)
  return np.asarray(sample[index], dtype="float64")


def summary(relations: Sequence[Relation]) -> dict[str, Any]:
  """Counts by kind, for a log line."""
  counts = Counter(relation.kind for relation in relations)
  return {f"relations_{kind}": n for kind, n in sorted(counts.items())}


__all__ = [
    "CATEGORY", "INSTANT", "MIN_FUNCTION_SUPPORT", "MIN_SUPPORT", "NUMBER",
    "CalendarPart", "Column", "Determines", "Lag", "Relation", "SumOfParts",
    "calendar_part", "discover", "draw_from", "merged", "step_from", "summary",
    "verify"
]
