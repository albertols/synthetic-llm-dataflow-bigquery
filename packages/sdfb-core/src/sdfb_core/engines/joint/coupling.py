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
"""A Gaussian copula over one latent per column: coupled uniforms.

By Sklar's theorem a joint distribution is its marginals plus a copula on
the unit cube. An engine that draws each column on its own keeps the
marginals and swaps the copula for independence. Here the copula is a
Gaussian one, estimated from the reference rows:

  scores   each reference value becomes a standard normal score through its
           column's own CDF (`rank_scores` for ordered values, `state_scores`
           for the states of a discrete column). A value that fills a whole
           interval of the CDF (a category, a run of ties) scores the mean
           of a normal variable over that interval
  fit      the correlation of the latents behind those scores, repaired to
           a valid correlation matrix, and its Cholesky factor
  draw     `n` correlated normal vectors through the normal CDF: one uniform
           per latent, uniform on its own and dependent together

The caller maps each uniform through the column's inverse CDF, so every
marginal is exactly what it was. What is kept is monotone dependence:
a rank correlation. A relation that is not monotone, and one that is exact
(a column that is a function of another), are the business of
`relations.py`.

**Discrete columns.** A category's score is one number for a whole interval
of the latent, so the scores of a discrete column vary less than the latent
does (variance `v < 1`), and their correlation with anything understates the
latent's. To first order the covariance of two such scores is the latent
correlation times `v_i * v_j`; `correlation` divides it back out, which is
the ad hoc polyserial and polychoric estimate (Olsson, Drasgow and Dorans,
"The polyserial correlation coefficient", Psychometrika 1982). Without it a
column that is a function of another would come back only loosely tied to
it.

Nothing here keeps a reference row: the fitted state is a k-by-k matrix.

Design: docs/DESIGN.md §5 Fidelity (ADR 0048).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

import numpy as np

from sdfb_core.engines.joint import normal

# Two latents seen together on fewer reference rows than this are left
# independent: a correlation from a handful of rows is noise.
MIN_PAIR_ROWS = 30
# The smallest eigenvalue the repaired correlation matrix keeps. Two columns
# that are copies of each other have a correlation of 1 and no Cholesky
# factor; at this floor they stay tied to six decimals.
EIGEN_FLOOR = 1e-6
# A latent whose scores do not vary carries no dependence.
_FLAT = 1e-12


def rank_scores(values: np.ndarray) -> np.ndarray:
  """Normal scores of `values` by rank; NaN marks "no value" and stays NaN.

    A value scores the mean of a normal variable over the ranks it spans:
    one rank for a value seen once, the whole run for tied values, so a
    value that fills 30 % of a column gets one score, not thirty.
    """
  values = np.asarray(values, dtype="float64")
  out = np.full(values.shape, np.nan)
  present = ~np.isnan(values)
  seen = values[present]
  if not seen.size:
    return out
  ordered = np.sort(seen, kind="stable")
  below = np.searchsorted(ordered, seen, side="left")
  through = np.searchsorted(ordered, seen, side="right")
  out[present] = normal.interval_mean(below / seen.size, through / seen.size)
  return out


def state_scores(codes: np.ndarray, probabilities: np.ndarray) -> np.ndarray:
  """Normal scores of the states of a discrete column.

    `codes` indexes `probabilities`, the states' shares in the order they
    partition the unit interval; a negative code marks "no value" and scores
    NaN. Each state scores the mean of a normal variable over its own
    interval, the interval a uniform has to fall in for the state to be
    drawn.
    """
  codes = np.asarray(codes)
  shares = np.asarray(probabilities, dtype="float64")
  upper = np.minimum(np.cumsum(shares), 1.0)
  means = normal.interval_mean(upper - shares, upper)
  out = np.full(codes.shape, np.nan)
  present = codes >= 0
  out[present] = means[codes[present]]
  return out


def correlation(scores: Mapping[str, np.ndarray]) -> np.ndarray:
  """The correlation matrix of the latents, in the mapping's order.

    Each pair is measured on the rows where both have a score, and
    corrected for what scoring whole intervals loses (module docstring). A
    pair with fewer than `MIN_PAIR_ROWS` such rows, and any latent that does
    not vary, is left at zero. The result is repaired to a valid correlation
    matrix (symmetric, unit diagonal, eigenvalues at least `EIGEN_FLOOR`).
    """
  stacked = np.column_stack(
      [np.asarray(s, dtype="float64") for s in scores.values()])
  seen = ~np.isnan(stacked)
  counts = seen.sum(axis=0)
  mean = np.where(seen, stacked, 0.0).sum(axis=0) / np.maximum(counts, 1)
  centred = np.where(seen, stacked - mean, 0.0)
  spread = np.sqrt((centred**2).sum(axis=0) / np.maximum(counts, 1))
  flat = spread < _FLAT
  centred = centred / np.where(flat, 1.0, spread)
  together = seen.T.astype("float64") @ seen.astype("float64")
  matrix = (centred.T @ centred) / np.maximum(together, 1.0)
  # Scores of a continuous column have unit spread; a discrete column's
  # spread is below 1, and its correlations are understated by that much.
  kept = np.where(flat, 1.0, np.minimum(spread, 1.0))
  matrix = matrix / (kept[:, None] * kept[None, :])
  matrix[together < MIN_PAIR_ROWS] = 0.0
  matrix[flat, :] = 0.0
  matrix[:, flat] = 0.0
  np.fill_diagonal(matrix, 1.0)
  return _repaired(np.clip(matrix, -1.0, 1.0))


def _repaired(matrix: np.ndarray) -> np.ndarray:
  """The nearest matrix that is a correlation matrix with a factor."""
  symmetric = (matrix + matrix.T) / 2.0
  values, vectors = np.linalg.eigh(symmetric)
  lifted = (vectors * np.maximum(values, EIGEN_FLOOR)) @ vectors.T
  scale = 1.0 / np.sqrt(np.diag(lifted))
  out = np.asarray(lifted * scale[:, None] * scale[None, :], dtype="float64")
  np.fill_diagonal(out, 1.0)
  return out


@dataclass(frozen=True)
class Coupling:
  """A fitted Gaussian copula: read-only, and safe to draw from in threads."""
  names: tuple[str, ...]
  # Lower-triangular: independent normals times its transpose have the
  # fitted correlation.
  factor: np.ndarray

  def uniforms(self, rng: np.random.Generator, n: int) -> np.ndarray:
    """`n` rows of one uniform per latent, in `names` order.

        Each column is uniform on [0, 1]; the columns are dependent as the
        reference rows' scores were.
        """
    independent = rng.standard_normal((n, len(self.names)))
    return normal.cdf(independent @ self.factor.T)

  def index(self, name: str) -> int:
    return self.names.index(name)


def fit(scores: Mapping[str, np.ndarray]) -> Coupling:
  """The copula of the latents in `scores` (name to scores, NaN where a row
    has no value for that latent)."""
  matrix = correlation(scores)
  return Coupling(names=tuple(scores), factor=np.linalg.cholesky(matrix))


__all__ = [
    "EIGEN_FLOOR", "MIN_PAIR_ROWS", "Coupling", "correlation", "fit",
    "rank_scores", "state_scores"
]
