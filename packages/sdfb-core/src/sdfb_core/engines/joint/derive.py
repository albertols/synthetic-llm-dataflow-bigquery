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
"""Applying the rules of a row to a batch: derived columns, computed.

`relations.py` reads the rules off the reference rows; this module is what
an engine does with them, and it is the same for every engine:

  part_scores   what a derived column still draws (the gap of a lag, the
                rest of a sum) gets a latent of its own in the coupling, so
                it moves with the other columns as the column itself did (a
                long trip has a long gap)
  apply         once a batch is drawn, every derived column is overwritten
                from its sources, in an order each one's sources are ready
                in. A row keeps what was drawn for it where the rule cannot
                apply (a source is NULL) and where the column itself was
                drawn NULL

What differs between engines is how a column's cells sit on a number line:
the engine supplies that as a `Cells`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol

import numpy as np

from sdfb_core.engines.joint import relations as rules
from sdfb_core.engines.joint.coupling import rank_scores

# The latents of what a derived column still draws, by prefix.
LAG, REST = "lag:", "rest:"


class Cells(Protocol):
  """An engine's columns on a number line, both ways."""

  def axis(self, name: str, cells: Sequence[Any]) -> np.ndarray:
    """`cells` of column `name` as floats (epoch seconds for an instant),
        NaN where a cell is NULL or has no place on the line."""

  def cell(self, name: str, number: float) -> Any:
    """`number` back as a cell of column `name`: its type, its scale,
        inside the range the column was observed in."""


def _axis(view: rules.Column) -> np.ndarray:
  assert view.axis is not None
  return view.axis


def part_scores(
    relations: Sequence[rules.Relation],
    views: Sequence[rules.Column]) -> dict[str, tuple[str, np.ndarray]]:
  """Per derived column that still draws something: the name of that
    part's latent and its scores on the reference rows, in `relations`'
    order. `views` are the columns the relations were read from."""
  by_name = {view.name: view for view in views}
  out: dict[str, tuple[str, np.ndarray]] = {}
  for relation in relations:
    if isinstance(relation, rules.Lag):
      part = _axis(by_name[relation.target]) - _axis(by_name[relation.base])
      latent = f"{LAG}{relation.target}"
    elif isinstance(relation, rules.SumOfParts):
      part = _axis(by_name[relation.target]) - sum(
          sign * np.nan_to_num(_axis(by_name[name]), nan=0.0)
          for name, sign in relation.parts)
      latent = f"{REST}{relation.target}"
    else:
      continue
    out[relation.target] = (latent, rank_scores(part))
  return out


def _overwrite(cells: Cells, name: str, column: list,
               numbers: np.ndarray) -> None:
  """Put `numbers` into `column` wherever both have something."""
  for i in np.flatnonzero(~np.isnan(numbers)).tolist():
    if column[i] is not None:
      column[i] = cells.cell(name, float(numbers[i]))


def _lag(relation: Any, columns: dict[str, list], parts: Mapping[str, Any],
         cells: Cells, rng: Any) -> None:
  del rng
  base = cells.axis(relation.base, columns[relation.base])
  gap = rules.draw_from(relation.gaps, parts[relation.target])
  _overwrite(cells, relation.target, columns[relation.target], base + gap)


def _sum(relation: Any, columns: dict[str, list], parts: Mapping[str, Any],
         cells: Cells, rng: Any) -> None:
  del rng
  total = rules.step_from(relation.rests, parts[relation.target])
  for name, sign in relation.parts:
    # A part that is NULL adds nothing, as it did when the rule was read.
    total = total + sign * np.nan_to_num(
        cells.axis(name, columns[name]), nan=0.0)
  _overwrite(cells, relation.target, columns[relation.target], total)


def _calendar_part(relation: Any, columns: dict[str, list],
                   parts: Mapping[str, Any], cells: Cells, rng: Any) -> None:
  del parts, rng
  base = cells.axis(relation.base, columns[relation.base])
  _overwrite(cells, relation.target, columns[relation.target],
             rules.calendar_part(base, relation.part))


def _determines(relation: Any, columns: dict[str, list],
                parts: Mapping[str, Any], cells: Cells, rng: Any) -> None:
  del parts, cells
  targets, bases = columns[relation.target], columns[relation.base]
  uniforms = rng.random(len(targets))
  for i, key in enumerate(bases):
    if key is None or targets[i] is None:
      continue
    row = relation.table.get(key)
    if row is None:
      continue
    values, upper = row
    pick = min(
        int(np.searchsorted(upper, uniforms[i], side="right")),
        len(values) - 1)
    targets[i] = values[pick]


_APPLY: dict[str, Callable[..., None]] = {
    "lag": _lag,
    "sum": _sum,
    "calendar_part": _calendar_part,
    "determines": _determines,
}


def apply(relations: Sequence[rules.Relation], columns: dict[str, list],
          parts: Mapping[str, Any], cells: Cells, rng: Any) -> None:
  """Overwrite, in `columns`, every derived column from its sources.

    `relations` come sources first (`relations.discover`); `parts` holds, per
    derived column, the uniforms its drawn part is drawn at; `rng` draws
    what a rule decides on its own (which of a code's labels a row gets). A
    relation whose target or source is not in `columns` is left alone.
    """
  for relation in relations:
    if relation.target not in columns or any(
        source not in columns for source in relation.sources):
      continue
    _APPLY[relation.kind](relation, columns, parts, cells, rng)


def named(relation: rules.Relation) -> str:
  """A relation in a log line: `target<-kind(source+source)`. No value."""
  sources = "+".join(relation.sources)
  return f"{relation.target}<-{relation.kind}({sources})"


__all__ = ["LAG", "REST", "Cells", "apply", "named", "part_scores"]
