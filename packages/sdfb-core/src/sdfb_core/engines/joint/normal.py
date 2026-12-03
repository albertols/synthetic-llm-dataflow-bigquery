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
"""The standard normal CDF and its inverse over arrays, with NumPy only.

`sdfb-core` does not depend on SciPy, and `math.erf` is a scalar: called per
value it would cost more than the draw it serves. Both functions here are a
linear interpolation in one table of the CDF, built once with `math.erf` on
a grid of 24,001 points over [-6, 6]. The interpolation error is at most
`h**2 / 8 * max|phi'|`, about 8e-9 at this step, far below what a rank
transform of a 10,000-row sample can tell apart; and the two functions are
exact inverses of each other on the grid, which a round trip through both
relies on.

Outside the grid the CDF is clamped to its end values (1e-9 from 0 and 1).

Design: docs/DESIGN.md §5 Fidelity (ADR 0048).
"""

from __future__ import annotations

import math

import numpy as np

_LIMIT = 6.0
_POINTS = 24_001
_Z = np.linspace(-_LIMIT, _LIMIT, _POINTS)
_PHI = np.asarray(
    [0.5 * (1.0 + math.erf(z / math.sqrt(2.0))) for z in _Z.tolist()],
    dtype="float64")
# The probabilities the table spans: `ppf` clamps to them.
P_MIN, P_MAX = float(_PHI[0]), float(_PHI[-1])


def cdf(z: np.ndarray) -> np.ndarray:
  """P(Z <= z) for a standard normal Z, elementwise."""
  return np.asarray(np.interp(z, _Z, _PHI), dtype="float64")


def ppf(p: np.ndarray) -> np.ndarray:
  """The z with `cdf(z) == p`, elementwise; `p` is clamped to the table."""
  return np.asarray(
      np.interp(np.clip(p, P_MIN, P_MAX), _PHI, _Z), dtype="float64")


def pdf(z: np.ndarray) -> np.ndarray:
  """The standard normal density, elementwise."""
  return np.asarray(
      np.exp(-0.5 * np.square(z)) / math.sqrt(2.0 * math.pi), dtype="float64")


# Below this width an interval's mean score is its midpoint's, to every
# digit that matters; the closed form would divide two rounding errors.
_NARROW = 1e-4


def interval_mean(lower: np.ndarray, upper: np.ndarray) -> np.ndarray:
  """E[Z | cdf(Z) in (lower, upper)] for a standard normal Z, elementwise.

    The score of a value that occupies a whole interval of its column's
    CDF: a category, or a run of tied numbers. For a normal variable cut at
    `a < b` it is `(pdf(a) - pdf(b)) / (cdf(b) - cdf(a))`.
    """
  lower = np.asarray(lower, dtype="float64")
  upper = np.asarray(upper, dtype="float64")
  width = upper - lower
  wide = width >= _NARROW
  mean = ppf((lower + upper) / 2.0)
  closed = (pdf(ppf(lower)) - pdf(ppf(upper))) / np.where(wide, width, 1.0)
  # An interval that reaches 0 or 1 has a density of zero at that end.
  closed = np.where(lower <= 0.0, -pdf(ppf(upper)) / np.where(wide, width, 1.0),
                    closed)
  closed = np.where(upper >= 1.0,
                    pdf(ppf(lower)) / np.where(wide, width, 1.0), closed)
  whole = (lower <= 0.0) & (upper >= 1.0)
  return np.where(whole, 0.0, np.where(wide, closed, mean))


__all__ = ["P_MAX", "P_MIN", "cdf", "interval_mean", "pdf", "ppf"]
