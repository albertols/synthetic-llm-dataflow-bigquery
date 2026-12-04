#!/usr/bin/env python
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
them.

The evaluator scores how two columns move together (correlation, association,
joint tables). A table also holds rules that are either kept or broken, row
by row, and a correlation near the source's can hide many broken rows. This
module measures those, for the local loop's scoreboard (`loop.py`):

  ordered         `a <= b` on (nearly) every row, e.g. a pickup and its
                  drop-off
  null_together   columns that are NULL on exactly the same rows
  determines      the value of `a` fixes the value of `b`, e.g. a code and
                  its label
  calendar_part   an integer column that is the year, month, day or hour of
                  a timestamp column

`discover` reads them off the source rows, keeping a rule only when it holds
on at least `min_support` of the rows it applies to AND the same columns
paired at random would not obey it (a rule that independent columns keep
anyway says nothing about the generator). `violations` is the share of
landed rows that break one.

Pure Python and NumPy over rows held in memory: no engine code is imported,
so the generator is never judged by its own idea of a rule.

Design: docs/DESIGN.md §1 Architecture (ADR 0047).
"""

from __future__ import annotations

import datetime
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

import numpy as np

Rows = Sequence[Mapping[str, Any]]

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

_TEMPORAL = frozenset({"TIMESTAMP", "DATETIME", "DATE"})
_NUMERIC = frozenset(
    {"INT64", "INTEGER", "FLOAT64", "FLOAT", "NUMERIC", "BIGNUMERIC"})
_INTEGER = frozenset({"INT64", "INTEGER"})
_SCALAR = _TEMPORAL | _NUMERIC | frozenset({"STRING", "BOOL", "BOOLEAN"})
_PARTS = ("year", "month", "day", "hour")


class Rule(NamedTuple):
  """One rule of the source rows."""
  kind: str
  columns: tuple[str, ...]
  # `calendar_part`: which part; `determines`: nothing.
  detail: str
  # Share of the source rows the rule applies to that obey it.
  support: float
  # The same share with the columns paired at random.
  chance: float


def _axis(value: Any) -> float:
  """A temporal or numeric cell on a number line (NaN for NULL)."""
  if value is None:
    return float("nan")
  if isinstance(value, datetime.datetime):
    return value.timestamp()
  if isinstance(value, datetime.date):
    return float(value.toordinal()) * 86_400.0
  return float(value)


def _column(rows: Rows, name: str) -> list[Any]:
  return [row.get(name) for row in rows]


def _numbers(rows: Rows, name: str) -> np.ndarray:
  return np.asarray([_axis(v) for v in _column(rows, name)], dtype="float64")


def _nulls(rows: Rows, name: str) -> np.ndarray:
  return np.asarray([row.get(name) is None for row in rows], dtype=bool)


def _part(value: Any, part: str) -> int | None:
  if value is None:
    return None
  if part == "hour" and not isinstance(value, datetime.datetime):
    return None
  return int(getattr(value, part))


def _ordered(rows: Rows, kinds: Mapping[str, str],
             rng: np.random.Generator) -> list[Rule]:
  rules = []
  for family in (_TEMPORAL, _NUMERIC):
    names = [name for name, kind in kinds.items() if kind in family]
    axes = {name: _numbers(rows, name) for name in names}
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
          rules.append(Rule("ordered", (a, b), "", support, chance))
  return rules


def _null_together(rows: Rows, kinds: Mapping[str, str]) -> list[Rule]:
  groups: dict[bytes, list[str]] = {}
  rates: dict[bytes, float] = {}
  for name in kinds:
    mask = _nulls(rows, name)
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
      chance = (rate**len(names) + (1 - rate)**len(names))
      rules.append(Rule("null_together", tuple(names), "", 1.0, chance))
  return rules


def _mapping(left: list[Any], right: list[Any]) -> dict[Any, Any]:
  """Each value of `left` with the value of `right` it most often has."""
  seen: dict[Any, Counter] = {}
  for a, b in zip(left, right, strict=True):
    if a is not None:
      seen.setdefault(a, Counter())[b] += 1
  return {a: counts.most_common(1)[0][0] for a, counts in seen.items()}


def _determined_share(left: list[Any], right: list[Any],
                      mapping: Mapping[Any, Any]) -> tuple[float, int]:
  """(share of rows whose `right` is the mapped value, rows it applies to),
    over the rows whose `left` the mapping knows."""
  applies = hits = 0
  for a, b in zip(left, right, strict=True):
    if a is not None and a in mapping:
      applies += 1
      hits += mapping[a] == b
  return (hits / applies if applies else 0.0), applies


def _determines(rows: Rows, kinds: Mapping[str, str]) -> list[Rule]:
  columns = {name: _column(rows, name) for name in kinds}
  distinct = {name: len(set(values)) for name, values in columns.items()}
  rules = []
  for a, left in columns.items():
    if not MIN_VALUES <= distinct[a] <= min(MAX_DETERMINANT_VALUES,
                                            len(rows) // MIN_ROWS_PER_VALUE):
      continue
    for b, right in columns.items():
      # A column with one value is fixed by anything; one with as many
      # values as `a` or more is searched from its own side.
      if a == b or distinct[b] < MIN_VALUES or distinct[b] > distinct[a]:
        continue
      support, applies = _determined_share(left, right, _mapping(left, right))
      if not applies or support < MIN_SUPPORT:
        continue
      chance = Counter(right).most_common(1)[0][1] / len(right)
      if support - chance >= MIN_LIFT:
        rules.append(Rule("determines", (a, b), "", support, chance))
  return rules


def _calendar_parts(rows: Rows, kinds: Mapping[str, str]) -> list[Rule]:
  rules = []
  stamps = [name for name, kind in kinds.items() if kind in _TEMPORAL]
  integers = [name for name, kind in kinds.items() if kind in _INTEGER]
  for stamp in stamps:
    values = _column(rows, stamp)
    for part in _PARTS:
      parts = [_part(value, part) for value in values]
      if len(set(parts)) < MIN_VALUES:
        continue
      for name in integers:
        cells = _column(rows, name)
        pairs = [(p, c)
                 for p, c in zip(parts, cells, strict=True)
                 if p is not None and c is not None]
        if len(pairs) < MIN_ROWS_PER_VALUE:
          continue
        support = sum(p == c for p, c in pairs) / len(pairs)
        if support < MIN_SUPPORT:
          continue
        chance = Counter(c for _, c in pairs).most_common(1)[0][1] / len(pairs)
        if support - chance >= MIN_LIFT:
          rules.append(
              Rule("calendar_part", (stamp, name), part, support, chance))
  return rules


def discover(rows: Rows, fields: Sequence[Mapping[str, Any]]) -> list[Rule]:
  """The rules `rows` obey, for the scalar columns of `fields`."""
  kinds = {
      str(f["name"]): str(f.get("type") or "").upper()
      for f in fields
      if str(f.get("mode") or "").upper() != "REPEATED" and
      str(f.get("type") or "").upper() in _SCALAR
  }
  if len(rows) < MIN_ROWS_PER_VALUE:
    return []
  rng = np.random.default_rng(_SEED)
  return [
      *_ordered(rows, kinds, rng),
      *_null_together(rows, kinds),
      *_determines(rows, kinds),
      *_calendar_parts(rows, kinds),
  ]


def violations(rule: Rule, source: Rows, landed: Rows) -> float | None:
  """The share of `landed` rows the rule applies to that break it, or None
    when it applies to none. `source` supplies what a `determines` rule
    maps each value to."""
  if not landed:
    return None
  if rule.kind == "ordered":
    left, right = (_numbers(landed, name) for name in rule.columns)
    both = ~np.isnan(left) & ~np.isnan(right)
    return float((left[both] > right[both]).mean()) if both.any() else None
  if rule.kind == "null_together":
    masks = np.stack([_nulls(landed, name) for name in rule.columns])
    return float((masks.any(axis=0) != masks.all(axis=0)).mean())
  if rule.kind == "determines":
    a, b = rule.columns
    mapping = _mapping(_column(source, a), _column(source, b))
    share, applies = _determined_share(
        _column(landed, a), _column(landed, b), mapping)
    return (1.0 - share) if applies else None
  if rule.kind == "calendar_part":
    stamp, name = rule.columns
    pairs = [
        (_part(row.get(stamp), rule.detail), row.get(name)) for row in landed
    ]
    pairs = [(p, c) for p, c in pairs if p is not None and c is not None]
    if not pairs:
      return None
    return sum(p != c for p, c in pairs) / len(pairs)
  raise ValueError(f"unknown rule kind {rule.kind!r}")


def check(source: Rows, landed: Rows,
          fields: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
  """Every rule of `source` with the share of `landed` rows breaking it,
    worst first."""
  out = []
  for rule in discover(source, fields):
    broken = violations(rule, source, landed)
    out.append({
        "kind": rule.kind,
        "columns": list(rule.columns),
        "detail": rule.detail,
        "source_support": round(rule.support, 6),
        "chance": round(rule.chance, 6),
        "violations": None if broken is None else round(broken, 6),
    })
  out.sort(key=lambda item: -(item["violations"] or 0.0))
  return out


def partition_shares(rows: Rows, column: str) -> dict[str, float]:
  """Each day of `column` with its share of the rows that have one."""
  days = Counter()
  for row in rows:
    value = row.get(column)
    if value is not None:
      day = value.date() if isinstance(value, datetime.datetime) else value
      days[str(day)] += 1
  total = sum(days.values())
  return {day: count / total for day, count in days.items()} if total else {}


def partition_skew(source: Rows, landed: Rows, column: str) -> dict[str, Any]:
  """How the rows spread over the day partitions of `column`, both sides,
    and the total variation distance between the two spreads."""
  left, right = partition_shares(source,
                                 column), partition_shares(landed, column)
  days = set(left) | set(right)
  tvd = 0.5 * sum(abs(left.get(d, 0.0) - right.get(d, 0.0)) for d in days)
  return {
      "column": column,
      "partitions_source": len(left),
      "partitions_synthetic": len(right),
      "top_share_source": round(max(left.values(), default=0.0), 6),
      "top_share_synthetic": round(max(right.values(), default=0.0), 6),
      "share_tvd": round(tvd, 6),
  }
