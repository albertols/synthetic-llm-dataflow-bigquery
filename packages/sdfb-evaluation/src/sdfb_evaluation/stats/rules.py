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
"""Rules the source rows obey within a row, and how often landed rows break
them: the maths behind `pair.rule_violation_rate` and
`table.rule_violation_max` (ADR 0051 D3).

The pair metrics score how two columns move together (correlation,
association, joint tables). A table also holds rules that are either kept or
broken, row by row, and a correlation near the source's can hide many broken
rows:

  ordered         `a <= b` on (nearly) every row where both are set, e.g. a
                  pickup and its drop-off (two temporal or two numeric
                  columns)
  null_together   columns that are NULL on exactly the same rows
  determines      the value of `a` fixes the value of `b`, e.g. a code and
                  its label
  calendar_part   an integer column that is the year, month, day or hour
                  (UTC) of a timestamp column

`discover` reads them off the source rows, keeping a rule only when it holds
on at least `MIN_SUPPORT` of the rows it applies to AND the same columns
paired at random would not obey it (`support - chance >= MIN_LIFT`): a rule
that independent columns keep anyway says nothing about the generator. The
one exception is `null_together`, whose rows share an exact NULL pattern by
construction: its chance (independent masks of that NULL rate agreeing on a
row) is reported, not tested. `violations` counts the landed rows a rule
applies to and those that break it; a violation rate is the second over the
first.

    kind            applies to the rows where       broken when
    ──────────────  ──────────────────────────────  ───────────────────────
    ordered         both columns are set            a > b
    null_together   every row                       some, not all, NULL
    determines      a is set and the source maps    b is not the value the
                    its value                       source maps a to
    calendar_part   both columns are set            the part differs

A `determines` rule maps each value of `a` to the value of `b` it most often
has in the SOURCE rows (ties: the pair seen first), so a landed row is
judged against the source's own mapping, and a landed value of `a` the
source never holds is not counted.

A port of the local loop's `scripts/local/row_checks.py` (copied, never
imported: this package stands alone, ADR 0041), with its constants and its
decisions, vectorised with NumPy: columns are factorised once (a dictionary
in first-seen order, NULL a value of its own, as the loop's `set` counted
it) and `determines` reads the majority of each value off one `np.unique`
of the joint codes. One reading differs from the loop's: temporal cells are
all UNIX microseconds (`canonical.numeric_value`, the evaluator's one
temporal scale), so a DATE and a TIMESTAMP column are compared on one axis,
where the loop put a DATE on a scale of its own and never found an order
between the two.

Cells are as the evaluator's encoder delivers them to a row sample: numbers
as floats, temporal values as UNIX microseconds (a `datetime` or `date` is
read on the same scale), strings as strings, booleans as booleans, NULL as
None. Types are the columns' BigQuery types.

Design: docs/DESIGN.md §11 Evaluation (sdfb-evaluation)
(ADR 0041, 0051).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any, NamedTuple

import numpy as np

from sdfb_evaluation.canonical import numeric_value

__all__ = [
    "CALENDAR_PART",
    "DETERMINES",
    "KINDS",
    "MAX_DETERMINANT_VALUES",
    "MAX_EQUAL_SHARE",
    "MIN_LIFT",
    "MIN_ROWS_PER_VALUE",
    "MIN_SUPPORT",
    "MIN_VALUES",
    "NULL_TOGETHER",
    "ORDERED",
    "PARTS",
    "SCALAR_TYPES",
    "Columns",
    "Rule",
    "Tally",
    "columns_of",
    "discover",
    "scalar_types",
    "violations",
]

Columns = Mapping[str, Sequence[Any]]

MIN_SUPPORT = 0.99
# A rule must beat what independently paired columns would score by this.
MIN_LIFT = 0.05
# `determines` is searched from columns that repeat: at most this many
# distinct values, each seen about this often or more.
MAX_DETERMINANT_VALUES = 2_000
MIN_ROWS_PER_VALUE = 5
# An "ordered" pair that is equal on more rows than this is two copies of a
# column, which `determines` reports.
MAX_EQUAL_SHARE = 0.5
# A column needs at least this many values to tell anything apart.
MIN_VALUES = 2
_SEED = 7

ORDERED, NULL_TOGETHER, DETERMINES, CALENDAR_PART = ("ordered", "null_together",
                                                     "determines",
                                                     "calendar_part")
KINDS = (ORDERED, NULL_TOGETHER, DETERMINES, CALENDAR_PART)
PARTS = ("year", "month", "day", "hour")

_TEMPORAL = frozenset({"TIMESTAMP", "DATETIME", "DATE"})
_NUMERIC = frozenset(
    {"INT64", "INTEGER", "FLOAT64", "FLOAT", "NUMERIC", "BIGNUMERIC"})
_INTEGER = frozenset({"INT64", "INTEGER"})
SCALAR_TYPES = _TEMPORAL | _NUMERIC | frozenset({"STRING", "BOOL", "BOOLEAN"})
_NO_CODE = -1


class Rule(NamedTuple):
  """One rule of the source rows."""
  kind: str
  columns: tuple[str, ...]
  # `calendar_part`: which part; every other kind: "".
  detail: str
  # Share of the source rows the rule applies to that obey it.
  support: float
  # The same share with the columns paired at random.
  chance: float

  @property
  def label(self) -> str:
    """`kind (detail): a, b`: the rule's name, unique within a table."""
    detail = f" ({self.detail})" if self.detail else ""
    columns = ", ".join(self.columns)
    return f"{self.kind}{detail}: {columns}"


class Tally(NamedTuple):
  """How many rows a rule applies to, and how many of them break it."""
  broken: int
  applies: int

  @property
  def rate(self) -> float | None:
    """The violation rate, or None when the rule applies to no row."""
    return self.broken / self.applies if self.applies else None


def scalar_types(fields: Iterable[Mapping[str, Any]]) -> dict[str, str]:
  """Name -> BigQuery type of the scalar, non-REPEATED columns of a JSON
  schema, in order: the columns a rule can read."""
  return {
      str(f["name"]): str(f.get("type") or "").upper()
      for f in fields
      if str(f.get("mode") or "").upper() != "REPEATED" and
      str(f.get("type") or "").upper() in SCALAR_TYPES
  }


def columns_of(rows: Sequence[Mapping[str, Any]],
               names: Iterable[str]) -> dict[str, list[Any]]:
  """Rows as columns (an absent cell is NULL)."""
  return {name: [row.get(name) for row in rows] for name in names}


def _length(columns: Columns, names: Iterable[str]) -> int:
  return max((len(columns[name]) for name in names), default=0)


def _number(value: Any) -> float:
  if value is None:
    return float("nan")
  number = numeric_value(value)
  return float("nan") if number is None else number


def _axis(cells: Sequence[Any]) -> np.ndarray:
  """A temporal or numeric column on a number line (NaN for NULL)."""
  return np.fromiter((_number(v) for v in cells),
                     dtype=np.float64,
                     count=len(cells))


def _nulls(cells: Sequence[Any]) -> np.ndarray:
  return np.fromiter((v is None for v in cells), dtype=bool, count=len(cells))


def _codes(cells: Sequence[Any]) -> tuple[np.ndarray, list[Any]]:
  """Each cell's code and the values in code order (first seen first);
  NULL is a value of its own, equal values share a code as in a `set`."""
  index: dict[Any, int] = {}
  codes = np.fromiter((index.setdefault(v, len(index)) for v in cells),
                      dtype=np.int64,
                      count=len(cells))
  return codes, list(index)


def _null_code(values: Sequence[Any]) -> int:
  return next((i for i, v in enumerate(values) if v is None), _NO_CODE)


def _parts(axis: np.ndarray, part: str) -> np.ndarray:
  """The calendar `part` (UTC) of each UNIX-microsecond value (NaN for
  NULL)."""
  out = np.full(axis.shape, np.nan)
  known = ~np.isnan(axis)
  stamps = axis[known].astype(np.int64).astype("datetime64[us]")
  days = stamps.astype("datetime64[D]")
  months = stamps.astype("datetime64[M]")
  if part == "year":
    values = stamps.astype("datetime64[Y]").astype(np.int64) + 1970
  elif part == "month":
    values = months.astype(np.int64) % 12 + 1
  elif part == "day":
    values = (days - months.astype("datetime64[D]")).astype(np.int64) + 1
  else:
    values = (stamps.astype("datetime64[h]") -
              days.astype("datetime64[h]")).astype(np.int64)
  out[known] = values
  return out


def _distinct(values: np.ndarray) -> int:
  """Distinct values, NULL (NaN) counted as one, as a `set` counts None."""
  known = values[~np.isnan(values)]
  return int(np.unique(known).size) + int(known.size < values.size)


def _ordered(axes: Mapping[str, np.ndarray], kinds: Mapping[str, str],
             rng: np.random.Generator) -> list[Rule]:
  rules = []
  for family in (_TEMPORAL, _NUMERIC):
    names = [name for name, kind in kinds.items() if kind in family]
    for a in names:
      for b in names:
        if a == b:
          continue
        both = ~np.isnan(axes[a]) & ~np.isnan(axes[b])
        if both.sum() < MIN_ROWS_PER_VALUE:
          continue
        left, right = axes[a][both], axes[b][both]
        support = float((left <= right).mean())
        if support < MIN_SUPPORT or float(
            (left == right).mean()) > MAX_EQUAL_SHARE:
          continue
        chance = float((left <= rng.permutation(right)).mean())
        if support - chance >= MIN_LIFT:
          rules.append(Rule(ORDERED, (a, b), "", support, chance))
  return rules


def _null_together(nulls: Mapping[str, np.ndarray]) -> list[Rule]:
  groups: dict[bytes, list[str]] = {}
  rates: dict[bytes, float] = {}
  for name, mask in nulls.items():
    rate = float(mask.mean())
    if 0.0 < rate < 1.0:
      key = np.packbits(mask).tobytes()
      groups.setdefault(key, []).append(name)
      rates[key] = rate
  rules = []
  for key, names in groups.items():
    if len(names) > 1:
      rate = rates[key]
      # Independent masks of this rate agree on a row with this chance.
      chance = rate**len(names) + (1 - rate)**len(names)
      rules.append(Rule(NULL_TOGETHER, tuple(names), "", 1.0, chance))
  return rules


def _majority_hits(left: np.ndarray, right: np.ndarray, width: int) -> int:
  """Over rows of (left code, right code): the rows whose right code is
  the most frequent one of their left code. The joint codes `left * width
  + right` sort by left code first, so each left code's counts are one
  run."""
  uniq, counts = np.unique(left * width + right, return_counts=True)
  groups = uniq // width
  starts = np.flatnonzero(np.r_[True, groups[1:] != groups[:-1]])
  return int(np.maximum.reduceat(counts, starts).sum())


def _determines(codes: Mapping[str, tuple[np.ndarray, list[Any]]],
                n: int) -> list[Rule]:
  distinct = {name: len(values) for name, (_, values) in codes.items()}
  most = min(MAX_DETERMINANT_VALUES, n // MIN_ROWS_PER_VALUE)
  rules = []
  for a, (left, left_values) in codes.items():
    if not MIN_VALUES <= distinct[a] <= most:
      continue
    known = left != _null_code(left_values)
    applies = int(known.sum())
    if not applies:
      continue
    for b, (right, _) in codes.items():
      # A column with one value is fixed by anything; one with as many
      # values as `a` or more is searched from its own side.
      if a == b or distinct[b] < MIN_VALUES or distinct[b] > distinct[a]:
        continue
      support = _majority_hits(left[known], right[known], distinct[b]) / applies
      if support < MIN_SUPPORT:
        continue
      chance = float(np.bincount(right).max()) / n
      if support - chance >= MIN_LIFT:
        rules.append(Rule(DETERMINES, (a, b), "", support, chance))
  return rules


def _calendar_parts(axes: Mapping[str, np.ndarray],
                    kinds: Mapping[str, str]) -> list[Rule]:
  rules = []
  stamps = [name for name, kind in kinds.items() if kind in _TEMPORAL]
  integers = [name for name, kind in kinds.items() if kind in _INTEGER]
  for stamp in stamps:
    for part in PARTS:
      # A DATE has no hour: every cell of the part is NULL.
      if part == "hour" and kinds[stamp] == "DATE":
        continue
      parts = _parts(axes[stamp], part)
      if _distinct(parts) < MIN_VALUES:
        continue
      for name in integers:
        both = ~np.isnan(parts) & ~np.isnan(axes[name])
        if both.sum() < MIN_ROWS_PER_VALUE:
          continue
        held, cells = parts[both], axes[name][both]
        support = float((held == cells).mean())
        if support < MIN_SUPPORT:
          continue
        _, counts = np.unique(cells, return_counts=True)
        chance = float(counts.max()) / cells.size
        if support - chance >= MIN_LIFT:
          rules.append(
              Rule(CALENDAR_PART, (stamp, name), part, support, chance))
  return rules


def discover(columns: Columns, types: Mapping[str, str]) -> list[Rule]:
  """The rules `columns` obey, for those of their columns `types` names
  with a scalar BigQuery type: ordered, null_together, determines, then
  calendar_part, each in column order. Fewer than `MIN_ROWS_PER_VALUE`
  rows hold none."""
  kinds = {
      name: kind.upper()
      for name, kind in types.items()
      if kind.upper() in SCALAR_TYPES and name in columns
  }
  n = _length(columns, kinds)
  if n < MIN_ROWS_PER_VALUE:
    return []
  rng = np.random.default_rng(_SEED)
  axes = {
      name: _axis(columns[name])
      for name, kind in kinds.items()
      if kind in _TEMPORAL | _NUMERIC
  }
  return [
      *_ordered(axes, kinds, rng),
      *_null_together({name: _nulls(columns[name]) for name in kinds}),
      *_determines({name: _codes(columns[name]) for name in kinds}, n),
      *_calendar_parts(axes, kinds),
  ]


def _mapping(left_cells: Sequence[Any],
             right_cells: Sequence[Any]) -> dict[Any, Any]:
  """Each non-NULL value of `left_cells` with the value of `right_cells`
  it most often has (a tie goes to the pair seen first)."""
  left, left_values = _codes(left_cells)
  right, right_values = _codes(right_cells)
  rows = np.flatnonzero(left != _null_code(left_values))
  if not rows.size:
    return {}
  width = len(right_values)
  uniq, first, counts = np.unique(
      left[rows] * width + right[rows], return_index=True, return_counts=True)
  groups = uniq // width
  order = np.lexsort((first, -counts, groups))
  ranked = groups[order]
  chosen = order[np.r_[True, ranked[1:] != ranked[:-1]]]
  return {
      left_values[int(uniq[i] // width)]: right_values[int(uniq[i] % width)]
      for i in chosen.tolist()
  }


def _determined(mapping: Mapping[Any, Any], left: Sequence[Any],
                right: Sequence[Any]) -> Tally:
  applies = kept = 0
  for a, b in zip(left, right, strict=True):
    if a is not None and a in mapping:
      applies += 1
      kept += mapping[a] == b
  return Tally(applies - kept, applies)


def violations(rule: Rule, source: Columns, landed: Columns) -> Tally:
  """How many rows of `landed` the rule applies to and how many of them
  break it. `source` supplies what a `determines` rule maps each value to;
  `violations(rule, source, source)` is the source's own count.

  Raises:
    ValueError: an unknown rule kind.
  """
  n = _length(landed, rule.columns)
  if rule.kind == ORDERED:
    left, right = (_axis(landed[name]) for name in rule.columns)
    both = ~np.isnan(left) & ~np.isnan(right)
    return Tally(int((left[both] > right[both]).sum()), int(both.sum()))
  if rule.kind == NULL_TOGETHER:
    if not n:
      return Tally(0, 0)
    masks = np.stack([_nulls(landed[name]) for name in rule.columns])
    return Tally(int((masks.any(axis=0) != masks.all(axis=0)).sum()), n)
  if rule.kind == DETERMINES:
    a, b = rule.columns
    return _determined(_mapping(source[a], source[b]), landed[a], landed[b])
  if rule.kind == CALENDAR_PART:
    stamp, name = rule.columns
    parts = _parts(_axis(landed[stamp]), rule.detail)
    cells = _axis(landed[name])
    both = ~np.isnan(parts) & ~np.isnan(cells)
    return Tally(int((parts[both] != cells[both]).sum()), int(both.sum()))
  raise ValueError(f"unknown rule kind {rule.kind!r}")
