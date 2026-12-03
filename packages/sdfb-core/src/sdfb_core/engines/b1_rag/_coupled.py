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
"""The row plan of the B.1 engine: which draws of a row are made together.

`generation.row_structure: coupled` (ADR 0048). With the default,
`independent`, nothing here runs and every column is drawn on its own.

A plan is fitted once per engine setup from the reference rows and the
column samplers. It holds two things (`sdfb_core.engines.joint`):

  a coupling    one latent per thing a row decides together, in a Gaussian
                copula:
                  value:<column>   the value of a numeric, temporal or
                                   categorical column
                                   column. A category column with no
                                   order of its own is cut into its
                                   categories in the order that follows the
                                   latent it explains best (`_order_nominal`)
                  spike:<column>   whether a numeric column holds the one
                                   value that fills it (a tip of zero); its
                                   value latent then ranks the other values
                  null:<column>    whether a group of columns is NULL:
                                   columns NULL on exactly the same
                                   reference rows share one latent, so they
                                   are NULL together in what is generated,
                                   by construction
                  lag:<column>,    the part of a derived column that is
                  rest:<column>    still drawn: a gap, a rest
  relations     the columns computed from others once those are drawn: a
                gap added to its base, a total added up, a calendar part
                read off an instant, a label looked up from its code

`RowPlan.draw` returns one batch's uniforms; the samplers turn them into
values through their own inverse CDFs (`ColumnSampler.sample_coupled`), and
`RowPlan.derive` then overwrites the derived columns, in an order each one's
sources are ready in. A derived column keeps its own draw wherever its rule
cannot apply (its base is NULL), and keeps its own NULLs.

Fitted state is read-only after `build_row_plan` returns, and a draw's
generator is seeded from the batch seed alone, so the shared engine of
ADR 0034 can draw from many threads and a retried batch repeats.

NumPy is imported lazily, like everywhere in this engine.

Design: docs/DESIGN.md §5 Fidelity; §6 Throughput
(ADR 0026, 0034, 0048).
"""

# Heavy or optional dependencies are imported lazily, where they are used.
# pylint: disable=import-outside-toplevel

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sdfb_core.engines.b1_rag.profile import (
    ColumnKind,
    temporal_from_float,
    temporal_string_from_float,
    temporal_to_float,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
  from sdfb_core.engines.b1_rag._fidelity import ColumnSampler

VALUE, NULL, SPIKE, LAG, REST = "value:", "null:", "spike:", "lag:", "rest:"
# A category seen on a handful of rows says little about where it belongs:
# its mean is pulled toward the column's by this many rows of prior, which
# also keeps one row from deciding a rare category's place.
_ORDER_PRIOR_ROWS = 5.0
# Reordering one column changes what the others are measured against.
_ORDER_SWEEPS = 2
# TIME has no date: it is neither a base nor a target of a rule on instants.
_INSTANT_TYPES = frozenset({"DATE", "DATETIME", "TIMESTAMP"})


@dataclass(frozen=True)
class RowDraw:
  """One batch's coupled uniforms."""
  # column -> the uniform its value is drawn at.
  values: Mapping[str, Any]
  # column -> the uniform its NULL decision is drawn at.
  nulls: Mapping[str, Any]
  # derived column -> the uniform its drawn part (gap, rest) is drawn at.
  parts: Mapping[str, Any]
  # column -> the uniform that decides whether it holds its spike.
  spikes: Mapping[str, Any]


@dataclass(frozen=True)
class RowPlan:
  """What a row draws together, and what it computes (module docstring)."""
  coupling: Any  # sdfb_core.engines.joint.Coupling
  # column -> index of its value latent in the coupling.
  value_latent: Mapping[str, int]
  # column -> index of the latent its NULL decision reads.
  null_latent: Mapping[str, int]
  # derived column -> index of the latent of its drawn part.
  part_latent: Mapping[str, int]
  # column -> index of the latent of its spike.
  spike_latent: Mapping[str, int]
  # The NULL groups of more than one column, for the plan's log line.
  null_groups: tuple[tuple[str, ...], ...]
  # Sources before targets.
  relations: tuple[Any, ...] = ()
  # How many of them a proposal brought and the reference rows bore out.
  accepted_proposals: int = 0

  def draw(self, seed: int, n: int) -> RowDraw:
    """The uniforms of `n` rows, a pure function of `seed`."""
    import numpy as np

    uniforms = self.coupling.uniforms(np.random.default_rng(seed), n)
    return RowDraw(
        values={
            c: uniforms[:, i] for c, i in self.value_latent.items()
        },
        nulls={
            c: uniforms[:, i] for c, i in self.null_latent.items()
        },
        parts={
            c: uniforms[:, i] for c, i in self.part_latent.items()
        },
        spikes={
            c: uniforms[:, i] for c, i in self.spike_latent.items()
        })

  def derive(self, columns: dict[str, list], draw: RowDraw,
             samplers: Mapping[str, ColumnSampler], rng) -> None:
    """Overwrite, in `columns`, every derived column from its sources.

        A row keeps what was drawn for it where the rule cannot apply (a
        source is NULL) and where the column itself was drawn NULL.
        """
    import numpy as np

    for relation in self.relations:
      target = relation.target
      if target not in columns or any(
          s not in columns for s in relation.sources):
        continue
      _DERIVE[relation.kind](np, relation, columns, draw, samplers, rng)

  def summary(self) -> dict[str, Any]:
    """Counts for the `row_structure_plan` milestone, and the derived
        columns by name: no value."""
    from sdfb_core.engines.joint import relations as rules

    return {
        "latents":
            len(self.coupling.names),
        "value_columns":
            len(self.value_latent),
        "null_columns":
            len(self.null_latent),
        "null_groups":
            len(self.null_groups),
        "null_grouped_columns":
            sum(len(g) for g in self.null_groups),
        "spike_columns":
            len(self.spike_latent),
        "relations":
            len(self.relations),
        "relations_from_proposals":
            self.accepted_proposals,
        **rules.summary(self.relations),
        "derived":
            ",".join(_named(r) for r in self.relations),
    }


def _named(relation: Any) -> str:
  """A relation in a log line: `target<-kind(source+source)`."""
  sources = "+".join(relation.sources)
  return f"{relation.target}<-{relation.kind}({sources})"


# --------------------------------------------------------------------------
# a column on a number line, both ways
# --------------------------------------------------------------------------
def _is_instant(sampler: ColumnSampler) -> bool:
  profile = sampler.profile
  return (profile.bq_type in _INSTANT_TYPES or
          profile.temporal_format is not None)


def _number(value: Any) -> float:
  """A cell on a number line; NaN for NULL and for what is not a number."""
  if value is None or isinstance(value, bool):
    return float("nan")
  if isinstance(value, (int, float, Decimal)):
    return float(value)
  return float("nan")


def _instant(sampler: ColumnSampler, value: Any) -> float:
  """A cell of an instant column as epoch seconds; NaN when it has none."""
  if value is None:
    return float("nan")
  seconds = (temporal_to_float(value) if sampler.profile.temporal_format is None
             else sampler._temporal_axis(value))  # pylint: disable=protected-access
  return float("nan") if seconds is None else seconds


def _axis(np, sampler: ColumnSampler, values: Sequence[Any]):
  """`values` of this column on its number line."""
  if _is_instant(sampler):
    return np.asarray([_instant(sampler, v) for v in values], dtype="float64")
  return np.asarray([_number(v) for v in values], dtype="float64")


def _numeric_categories(sampler: ColumnSampler) -> bool:
  categories = sampler.profile.categories
  return bool(categories) and all(
      isinstance(c, (int, float, Decimal)) and not isinstance(c, bool)
      for c in categories)


def _cell(sampler: ColumnSampler, number: float) -> Any:
  """A number back as a cell of this column: its type, its scale, inside
    the range it was observed in."""
  profile = sampler.profile
  if _is_instant(sampler):
    lo, hi = profile.numeric_min, profile.numeric_max
    if profile.kind is ColumnKind.TEMPORAL and lo is not None and hi is not None:
      number = min(max(number, lo), hi)
    if profile.temporal_format is not None:
      return temporal_string_from_float(number, profile.temporal_format)
    return temporal_from_float(number, profile.bq_type)
  if profile.kind is ColumnKind.NUMERIC:
    lo, hi = profile.numeric_min, profile.numeric_max
    if lo is not None and hi is not None:
      number = min(max(number, lo), hi)
    return sampler._coerce_numeric(number)  # pylint: disable=protected-access
  # A category of numbers: the type its values have.
  like = next(iter(profile.categories))
  if isinstance(like, Decimal):
    exponent = like.as_tuple().exponent
    places = max(-exponent, 0) if isinstance(exponent, int) else 0
    return Decimal(str(round(number, places)))
  if isinstance(like, int):
    return round(number)
  return float(number)


# --------------------------------------------------------------------------
# applying a relation to a batch
# --------------------------------------------------------------------------
def _overwrite(np, sampler: ColumnSampler, cells: list, numbers) -> None:
  """Put `numbers` into `cells` wherever both have something."""
  for i in np.flatnonzero(~np.isnan(numbers)).tolist():
    if cells[i] is not None:
      cells[i] = _cell(sampler, float(numbers[i]))


def _derive_lag(np, relation, columns, draw, samplers, rng) -> None:
  from sdfb_core.engines.joint.relations import draw_from

  del rng
  base = _axis(np, samplers[relation.base], columns[relation.base])
  gap = draw_from(relation.gaps, draw.parts[relation.target])
  _overwrite(np, samplers[relation.target], columns[relation.target],
             base + gap)


def _derive_sum(np, relation, columns, draw, samplers, rng) -> None:
  from sdfb_core.engines.joint.relations import step_from

  del rng
  total = step_from(relation.rests, draw.parts[relation.target])
  for name, sign in relation.parts:
    # A part that is NULL adds nothing, as it did when the rule was read.
    total = total + sign * np.nan_to_num(
        _axis(np, samplers[name], columns[name]), nan=0.0)
  _overwrite(np, samplers[relation.target], columns[relation.target], total)


def _derive_calendar_part(np, relation, columns, draw, samplers, rng) -> None:
  from sdfb_core.engines.joint.relations import calendar_part

  del draw, rng
  base = _axis(np, samplers[relation.base], columns[relation.base])
  _overwrite(np, samplers[relation.target], columns[relation.target],
             calendar_part(base, relation.part))


def _derive_determines(np, relation, columns, draw, samplers, rng) -> None:
  del draw, samplers
  cells, bases = columns[relation.target], columns[relation.base]
  uniforms = rng.random(len(cells))
  for i, key in enumerate(bases):
    if key is None or cells[i] is None:
      continue
    row = relation.table.get(key)
    if row is None:
      continue
    values, upper = row
    pick = min(
        int(np.searchsorted(upper, uniforms[i], side="right")),
        len(values) - 1)
    cells[i] = values[pick]


_DERIVE = {
    "lag": _derive_lag,
    "sum": _derive_sum,
    "calendar_part": _derive_calendar_part,
    "determines": _derive_determines,
}


# --------------------------------------------------------------------------
# fitting
# --------------------------------------------------------------------------
def _null_mask(np, rows: Sequence[Mapping[str, Any]], name: str):
  return np.asarray([row.get(name) is None for row in rows], dtype=bool)


def _view(np, name: str, sampler: ColumnSampler, values: Sequence[Any]):
  """This column as relations read it, or None for one no rule reads."""
  from sdfb_core.engines.joint import relations as rules

  profile = sampler.profile
  if profile.kind in (ColumnKind.FREE_TEXT, ColumnKind.CONSTANT):
    return None
  if _is_instant(sampler):
    return rules.Column(name, rules.INSTANT, axis=_axis(np, sampler, values))
  if profile.kind is ColumnKind.NUMERIC:
    scale = profile.decimal_scale if profile.is_decimal else (
        0 if profile.is_integral else 6)
    return rules.Column(
        name,
        rules.NUMBER,
        axis=_axis(np, sampler, values),
        integral=profile.is_integral,
        scale=2 if scale is None else scale)
  if profile.kind is not ColumnKind.CATEGORICAL:
    return None
  keys = [None if v is None else _key(v) for v in values]
  if not _numeric_categories(sampler):
    return rules.Column(name, rules.CATEGORY, keys=keys)
  return rules.Column(
      name,
      rules.CATEGORY,
      keys=keys,
      axis=_axis(np, sampler, values),
      integral=all(isinstance(c, int) for c in profile.categories))


def _key(value: Any) -> Any:
  from sdfb_core.engines.b1_rag.profile import _hashable

  return _hashable(value)


def _order_nominal(np, name: str, sampler: ColumnSampler, values: Sequence[Any],
                   scores: Mapping[str, Any]) -> bool:
  """Order this column's categories along the latent they explain best.

    A latent carries dependence along one line. Numbers have theirs; a
    category column (a zone, a status) has none, and cut by falling share
    its place on the line means nothing: whatever it moves with is lost.
    The remedy is the one optimal scaling gives a nominal variable (Gifi,
    "Nonlinear Multivariate Analysis", Wiley 1990): among the other
    latents, take the one whose score the categories separate best (the
    largest correlation ratio), and order the categories by its mean in
    each. Returns True when the order changed.
    """
  codes = sampler.category_codes(np, values)
  seen = codes >= 0
  count = int(codes.max()) + 1 if seen.any() else 0
  if count < 3:  # noqa: PLR2004 - two categories are in order either way
    return False
  best, best_ratio = None, 0.0
  for other, score in scores.items():
    if other == f"{VALUE}{name}":
      continue
    both = seen & ~np.isnan(score)
    if both.sum() < len(score) // 2:
      continue
    held = np.bincount(codes[both], minlength=count).astype("float64")
    centred = score[both] - score[both].mean()
    total = float((centred**2).sum())
    if total <= 0.0:
      continue
    sums = np.bincount(codes[both], weights=centred, minlength=count)
    means = sums / (held + _ORDER_PRIOR_ROWS)
    ratio = float((held * means**2).sum()) / total
    if ratio > best_ratio:
      best, best_ratio = means, ratio
  if best is None:
    return False
  categories, _, _ = sampler._ordered_categories(np)  # pylint: disable=protected-access
  # Stable: categories the latent does not tell apart keep their order.
  order = [categories[int(i)] for i in np.argsort(best, kind="stable")]
  if order == list(categories):
    return False
  sampler.set_category_order(order)
  return True


@dataclass
class _Latents:
  """What `build_row_plan` gathers before it fits: every latent's scores,
    and which latent each column reads for what."""
  scores: dict[str, Any]
  value: dict[str, str]
  spike: dict[str, str]
  null: dict[str, str]
  part: dict[str, str]
  views: list
  null_groups: list[list[str]]


def _column_latents(np, reference_rows, samplers, skip) -> _Latents:
  """The value and spike latents of each column, its view for relations,
    and the NULL groups: columns NULL on exactly the same reference rows
    share one latent."""
  from sdfb_core.engines.joint import state_scores

  out = _Latents({}, {}, {}, {}, {}, [], [])
  masks: dict[bytes, Any] = {}
  groups: dict[bytes, list[str]] = {}
  for name, sampler in samplers.items():
    if name in skip:
      continue
    profile = sampler.profile
    values = [row.get(name) for row in reference_rows]
    if sampler.couples():
      out.value[name] = f"{VALUE}{name}"
      out.scores[out.value[name]] = sampler.reference_scores(np, values)
      if sampler.spike(np) is not None:
        codes, shares = sampler.spike_codes(np, values)
        out.spike[name] = f"{SPIKE}{name}"
        out.scores[out.spike[name]] = state_scores(codes, shares)
    view = _view(np, name, sampler, values)
    if view is not None:
      out.views.append(view)
    nullable = profile.nullable and 0.0 < profile.null_fraction < 1.0
    if nullable and profile.kind is not ColumnKind.CONSTANT:
      mask = _null_mask(np, reference_rows, name)
      key = np.packbits(mask).tobytes()
      groups.setdefault(key, []).append(name)
      masks[key] = mask
  for key, columns in groups.items():
    share = float(masks[key].mean())
    latent = f"{NULL}{columns[0]}"
    # State 0 is NULL: it takes the low end of the unit interval, where a
    # sampler looks for it (`u < null_fraction`).
    out.scores[latent] = state_scores(
        np.where(masks[key], 0, 1), np.asarray([share, 1.0 - share]))
    for column in columns:
      out.null[column] = latent
  out.null_groups = list(groups.values())
  return out


def _part_latents(np, latents: _Latents, found: Sequence[Any]) -> None:
  """The latent of what a derived column still draws: a gap, a rest. It
    moves with the other columns as the column itself did (a long trip has
    a long gap)."""
  from sdfb_core.engines.joint import rank_scores
  from sdfb_core.engines.joint import relations as rules

  by_name = {view.name: view for view in latents.views}
  for relation in found:
    if isinstance(relation, rules.Lag):
      part = by_name[relation.target].axis - by_name[relation.base].axis
      latent = f"{LAG}{relation.target}"
    elif isinstance(relation, rules.SumOfParts):
      part = by_name[relation.target].axis - sum(
          sign * np.nan_to_num(by_name[name].axis, nan=0.0)
          for name, sign in relation.parts)
      latent = f"{REST}{relation.target}"
    else:
      continue
    latents.scores[latent] = rank_scores(part)
    latents.part[relation.target] = latent


def relation_columns(
    samplers: Mapping[str,
                      ColumnSampler], skip: Collection[str] = ()) -> list[str]:
  """The columns a relation can read or write: what a proposal may name."""
  return [
      name for name, sampler in samplers.items()
      if name not in skip and sampler.profile.kind not in (ColumnKind.FREE_TEXT,
                                                           ColumnKind.CONSTANT)
  ]


def build_row_plan(
    reference_rows: Sequence[Mapping[str, Any]],
    samplers: Mapping[str, ColumnSampler],
    *,
    skip: Collection[str] = (),
    drawn_only: Collection[str] = (),
    proposed: Sequence[Any] = (),
) -> RowPlan | None:
  """The plan for these samplers, or None when fewer than two things could
    be drawn together.

    `skip` names the columns something else owns end to end (foreign keys,
    driving columns, routed constraints, identity columns): they keep the
    draw they have, and no rule reads or writes them. `drawn_only` names
    columns that are coupled but never computed: the ones whose drawn values
    are checked against the source afterwards (ADR 0026), which a computed
    value would slip past. `proposed` are candidate relations from outside
    (`joint.propose`): each is verified on the reference rows, and fills
    only a column the search found no relation for.
    """
  import numpy as np

  from sdfb_core.engines.joint import fit
  from sdfb_core.engines.joint import relations as rules

  latents = _column_latents(np, reference_rows, samplers, skip)
  nominal = [
      name for name in latents.value
      if samplers[name].profile.kind is ColumnKind.CATEGORICAL and
      not samplers[name].has_natural_order()
  ]
  for _ in range(_ORDER_SWEEPS):
    for name in nominal:
      values = [row.get(name) for row in reference_rows]
      if _order_nominal(np, name, samplers[name], values, latents.scores):
        latents.scores[latents.value[name]] = samplers[name].reference_scores(
            np, values)
  verified = rules.verify(proposed, latents.views)
  found = tuple(
      r for r in rules.merged(rules.discover(latents.views), verified)
      if r.target not in drawn_only)
  _part_latents(np, latents, found)
  if len(latents.scores
        ) < 2:  # noqa: PLR2004 - one latent has nothing to move with
    return None
  coupling = fit(latents.scores)

  def indexed(names: Mapping[str, str]) -> dict[str, int]:
    return {column: coupling.index(latent) for column, latent in names.items()}

  return RowPlan(
      coupling=coupling,
      value_latent=indexed(latents.value),
      null_latent=indexed(latents.null),
      part_latent=indexed(latents.part),
      spike_latent=indexed(latents.spike),
      null_groups=tuple(tuple(g) for g in latents.null_groups if len(g) > 1),
      relations=found,
      accepted_proposals=sum(any(r is v for v in verified) for r in found))


__all__ = ["RowDraw", "RowPlan", "build_row_plan", "relation_columns"]
