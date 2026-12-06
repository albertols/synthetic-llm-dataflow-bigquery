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
"""Sampling-backend seam for the B.2 library engine (design §2).

Three backends sit behind one interface:

* :class:`EmpiricalBackend` — pure NumPy. Fits per-column empirical
  distributions and samples vectorized on CPU. Deterministic given a seed.
  This is the default (``generation.b2_backend: empirical``), the offline
  fallback, and what the 5 ``GenerationEngine`` ABC contract tests pin.
  It draws every column on its own.

* ``CopulaBackend`` (``copula_backend.py``, ADR 0049) — a Gaussian copula
  over the columns' own profiles, the one of ``sdfb_core.engines.joint``
  (ADR 0048). NumPy only, deterministic given a seed.

* ``SdgxBackend`` (``sdgx_backend.py``, ADR 0049) — fits ``sdgx``'s CTGAN
  on the reference rows. Needs the ``library`` extra.

The last two decide how the columns of a row go together, and nothing
else. The values still come from this module: each hands one uniform per
row and column to :meth:`EmpiricalBackend.sample_column`, which maps it
through the column's own profile.

This module also holds the probe (:func:`sdgx_incompatibility`) that says,
once per process, whether ``sdgx`` can be fitted here at all.

A fitted :class:`EmpiricalBackend` is plain data and pickles across the
Beam worker boundary. Free-text columns are **excluded** from every
backend — they are produced by the ``ModelClient`` free-text hook
(``freetext.py``), not sampled here.

Design: docs/DESIGN.md §2 Engines; §4 Relational generation; §5 Fidelity
(ADR 0022, 0036, 0048, 0049).
"""

# Heavy or optional dependencies are imported lazily, where they are used.
# pylint: disable=import-outside-toplevel

from __future__ import annotations

import logging
import threading
from importlib.util import find_spec
from typing import Protocol, cast

import numpy as np

from sdfb_core.engines.b2_library.fidelity import ColumnKind, ColumnProfile
from sdfb_core.engines.b2_library.temporal import sample_temporal
from sdfb_core.engines.empirical_cdf import inverse_cdf
from sdfb_core.observability import log_milestone

# Below this temperature, categorical sampling collapses to the modal value
# (maximal mimicry) instead of softmax-reweighting — avoids divide-by-tiny.
_TEMP_EPSILON = 1e-9
# An inverse-CDF needs at least two quantile points to interpolate between.
_MIN_QUANTILE_POINTS = 2
# Smoothing added to weights before the log in temperature reweighting.
_LOG_SMOOTHING = 1e-12


class SamplingBackend(Protocol):
  """What the engine needs from a fitted distribution model.

    ``sample_columns(n, rng)`` returns one Python ``list`` per non-free-text
    column name → length-``n`` list of sampled values. Free-text columns are
    omitted (the LLM hook fills them). Seeded via the passed ``np.random``
    generator for reproducibility.
    """

  def fit(self, reference_rows: list[dict],
          profiles: dict[str, ColumnProfile]) -> None:
    ...

  def sample_columns(
      self,
      n: int,
      rng: np.random.Generator,
      *,
      temperature: float = 1.0,
  ) -> dict[str, list]:
    """Sample ``n`` values for every non-free-text column."""


def _samplable_profiles(
    profiles: dict[str, ColumnProfile],) -> dict[str, ColumnProfile]:
  """Profiles the backend is responsible for (everything but free-text)."""
  return {
      name: p
      for name, p in profiles.items()
      if p.kind is not ColumnKind.FREE_TEXT
  }


class EmpiricalBackend:
  """Pure-NumPy empirical sampler. Deterministic. The contract-test backend.

    Per the FASTGEN spine: constants are copied, numbers and instants drawn
    through their whole sorted sample by inverse transform (never outside
    the observed ``[min, max]``), categoricals drawn from the empirical
    frequency table. ``temperature``
    (from ``cfg.similarity``) widens categorical sampling toward uniform as
    it rises; at ``temperature == 0`` categorical draws collapse to the
    modal value (maximal mimicry).
    """

  def __init__(self) -> None:
    self._profiles: dict[str, ColumnProfile] = {}

  def fit(
      self,
      reference_rows: list[dict],  # pylint: disable=unused-argument
      profiles: dict[str, ColumnProfile]) -> None:
    # Profiling already happened in the engine; the empirical backend is
    # stateless beyond the profiles it samples from.
    self._profiles = _samplable_profiles(profiles)

  def sample_columns(
      self,
      n: int,
      rng: np.random.Generator,
      *,
      temperature: float = 1.0,
  ) -> dict[str, list]:
    out: dict[str, list] = {}
    for name, p in self._profiles.items():
      out[name] = self.sample_column(p, n, rng, temperature)
    return out

  @staticmethod
  def sample_column(
      p: ColumnProfile,
      n: int,
      rng: np.random.Generator,
      temperature: float,
      *,
      u: np.ndarray | None = None,
      null_u: np.ndarray | None = None,
  ) -> list:
    """``n`` values of one column, from its profile.

        ``u`` and ``null_u`` are uniforms in (0, 1), one per row, that take
        the place of the generator's own: ``u`` picks the value through the
        column's inverse CDF and ``null_u`` decides which rows are NULL. A
        joint model passes them (ADR 0049); without them every column is
        drawn on its own, and the draws are the ones this method has always
        made (the frozen golden rows depend on that).
        """
    # Inject nulls first where the schema allows and the reference showed
    # them, so the marginal null-rate is preserved.
    if not (p.nullable and p.null_fraction > 0.0):
      null_mask = np.zeros(n, dtype=bool)
    elif null_u is None:
      null_mask = rng.random(n) < p.null_fraction
    else:
      null_mask = null_u < p.null_fraction

    if p.kind is ColumnKind.CONSTANT:
      values: list = [p.constant_value] * n

    elif p.kind is ColumnKind.NUMERIC:
      lo = p.minimum if p.minimum is not None else 0.0
      hi = p.maximum if p.maximum is not None else lo
      if len(p.quantiles) >= _MIN_QUANTILE_POINTS:
        # Inverse transform sampling through the whole sorted sample,
        # b1's marginal too (sdfb_core.engines.empirical_cdf): a skewed
        # source marginal lands skewed, and a spike, a run of round
        # amounts or the top of a long tail survives. Plain
        # uniform-in-range put ~99% of a 90/10 heavy-tailed column above
        # its true p90 (ADR 0022); eleven deciles flattened everything
        # inside a decile (ADR 0049, revised 2026-12-06).
        draws = inverse_cdf(rng.random(n) if u is None else u, p.ordered)
      elif hi > lo:
        draws = rng.uniform(lo, hi, size=n) if u is None else lo + u * (hi - lo)
      else:
        draws = np.full(n, lo)
      values = [round(x) for x in draws
               ] if p.is_integer else [float(x) for x in draws]

    elif p.kind is ColumnKind.CATEGORICAL:
      values = _sample_categorical(p, n, rng, temperature, u)

    elif p.kind is ColumnKind.TEMPORAL:
      # TEMPORAL profiles always carry a value type (set beside kind).
      values = _inject_temporal_sentinels(
          p,
          sample_temporal(
              p.minimum,
              p.maximum,
              cast("str", p.temporal_value_type),
              p.temporal_format,
              n,
              rng,
              ordered=(p.ordered
                       if len(p.quantiles) >= _MIN_QUANTILE_POINTS else None),
              ties=p.rare_ties,
              u=u,
          ),
          rng,
      )

    else:  # FREE_TEXT shouldn't reach here (filtered in fit()).
      values = [None] * n

    return [None if null_mask[i] else values[i] for i in range(n)]


def _inject_temporal_sentinels(
    p: ColumnProfile,
    values: list,
    rng: np.random.Generator,
) -> list:
  """Overwrite jittered temporal values with the profile's sentinel values
    at their observed fractions (0001-01-01 / 9999-12-31 style — excluded
    from the jitter [min, max] by the profiler, reproduced here instead)."""
  if not p.temporal_sentinels:
    return values
  draws = rng.random(len(values))
  out = list(values)
  for i, r in enumerate(draws):
    acc = 0.0
    for sentinel_value, fraction in p.temporal_sentinels:
      acc += fraction
      if r < acc:
        out[i] = sentinel_value
        break
  return out


def _categorical_probabilities(
    p: ColumnProfile,
    temperature: float,
) -> tuple[np.ndarray, bool]:
  """(probability per category, whether the draw is random).

    ``temperature`` interpolates between the empirical distribution
    (``1.0``) and either uniform (``>1``) or the mode (``→0``). We map
    ``cfg.similarity`` so similarity→1 ⇒ temperature→0 (mimic) and
    similarity→0 ⇒ temperature→~2 (diverge) in the engine.

    The flag is False when the column collapses onto its mode and no
    generator is consulted: the caller repeats the mode.
    """
  cats = list(p.categories)
  weights = np.asarray(p.weights, dtype=float)
  if weights.sum() <= 0:
    weights = np.ones(len(cats))
  weights = weights / weights.sum()

  # Sparsity categories (empty/whitespace strings, None) keep their exact
  # empirical mass — empty parity is a hard fidelity metric and the
  # similarity blend flattening it failed `freetext.empty_parity` on the
  # 2026-08-09 B_TABLE R1 (B.1 parity: ColumnSampler._categorical_masses).
  # Reweighting applies only within the substantive remainder.
  sparse = np.asarray(
      [c is None or (isinstance(c, str) and not c.strip()) for c in cats])
  sub_mass = float(weights[~sparse].sum())
  if sparse.any() and sub_mass > 0:
    sub_w = weights[~sparse] / sub_mass
    if temperature <= _TEMP_EPSILON:
      reweighted = np.zeros_like(sub_w)
      reweighted[int(np.argmax(sub_w))] = 1.0
    else:
      logits = np.log(sub_w + _LOG_SMOOTHING) / temperature
      logits -= logits.max()
      reweighted = np.exp(logits)
      reweighted /= reweighted.sum()
    probs = weights.copy()
    probs[~sparse] = reweighted * sub_mass
    probs /= probs.sum()
    return probs, True

  if temperature <= _TEMP_EPSILON:
    # Collapse to the mode: maximal mimicry.
    probs = np.zeros(len(cats))
    probs[int(np.argmax(weights))] = 1.0
    return probs, False

  # Temperature reweighting in log space, then renormalize.
  logits = np.log(weights + _LOG_SMOOTHING) / temperature
  logits -= logits.max()
  probs = np.exp(logits)
  probs /= probs.sum()
  return probs, True


def _sample_categorical(
    p: ColumnProfile,
    n: int,
    rng: np.random.Generator,
    temperature: float,
    u: np.ndarray | None = None,
) -> list:
  """Empirical-frequency categorical draw with temperature reweighting.

    With ``u`` the categories are read off their cumulative probabilities,
    in the profile's order, instead of drawn by the generator.
    """
  cats = list(p.categories)
  if not cats:
    # A driven child's inherited-edge placeholder (ADR 0036): the real
    # values are not known at fit time — `generate_for_keys` overwrites
    # this column from the parent keys right after sampling — so there
    # is nothing to draw from. Mirrors the constant fill's empty-
    # categories fallback; without this guard `np.asarray([])` on the
    # empty `cats` list below defaults to float64 (not bool), and the
    # sparsity mask's `~sparse` raises TypeError.
    return [None] * n
  probs, drawn = _categorical_probabilities(p, temperature)
  if u is not None:
    picks = np.minimum(
        np.searchsorted(np.cumsum(probs), u, side="right"),
        len(cats) - 1)
  elif not drawn:
    return [cats[int(np.argmax(probs))]] * n
  else:
    picks = rng.choice(len(cats), size=n, p=probs)
  return [cats[int(i)] for i in picks]


# The connector the fit needs: absent from sdgx 0.2.0.
_SDGX_CONNECTOR = "sdgx.data_connectors.dataframe_connector"
# The probe's verdict, computed once per process ({"reason": str | None}).
_SDGX_PROBE: dict[str, str | None] = {}
_SDGX_PROBE_LOCK = threading.Lock()


def _sdgx_version() -> str:
  from importlib.metadata import PackageNotFoundError, version

  try:
    return version("sdgx")
  except PackageNotFoundError:
    return "unknown"


def _probe_sdgx() -> tuple[str | None, str]:
  """(reason, detail): reason None when `_fit_sdgx` can import what it
    needs. ``find_spec`` on the dotted name imports ``sdgx`` and
    ``sdgx.data_connectors`` (pandas + pluggy in 0.2.0, no torch) but not
    the connector."""
  try:
    if find_spec("sdgx") is None:
      return "sdgx_not_installed", "no module named 'sdgx'"
    if find_spec(_SDGX_CONNECTOR) is None:
      return ("sdgx_incompatible",
              f"sdgx {_sdgx_version()} has no {_SDGX_CONNECTOR}")
  # The probe must never fail the engine: any error importing the parent
  # packages is an incompatibility, like the import failures fit() caught.
  except Exception as e:  # pylint: disable=broad-exception-caught
    return "sdgx_incompatible", f"{type(e).__name__}: {e}"[:160]
  return None, ""


def sdgx_incompatibility() -> str | None:
  """Why ``sdgx`` cannot be fitted in this process, or None when it can.

    Probed once per process; the first caller logs the one
    ``b2_backend_fallback`` milestone, so a job with many b2 tables says
    it once instead of failing the same import per table (2026-11-13:
    every b2 table logged ``No module named
    sdgx.data_connectors.dataframe_connector``)."""
  with _SDGX_PROBE_LOCK:
    if "reason" not in _SDGX_PROBE:
      reason, detail = _probe_sdgx()
      _SDGX_PROBE["reason"] = reason
      if reason is not None:
        log_milestone(
            "b2_backend_fallback",
            level=logging.WARNING,
            backend="empirical",
            reason=reason,
            scope="process",
            detail=detail,
        )
    return _SDGX_PROBE["reason"]
