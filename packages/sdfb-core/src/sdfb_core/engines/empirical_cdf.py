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
"""The marginal a number or an instant is drawn from, for every engine.

A column's sorted sample is its empirical quantile function: the value at
rank ``i`` of ``m`` is the quantile at ``i / (m - 1)``. A uniform ``u`` is
mapped through it by interpolating between the two order statistics it falls
between (inverse transform sampling, Devroye 1986 ch. II), so

  * every draw stays inside the observed range;
  * a shape inside any interval of the sample survives: a spike, a run of
    round amounts, the top percent of a long tail;
  * a draw between two distinct values is a value no row holds, and a draw
    between two equal ones is that value: a value ``k`` rows share comes
    back on ``k / m`` of the draws.

The last point is what a few rows share being replayed means. An instant is
a quasi-identifier (ADR 0048 D4), so an instant that fewer than
:data:`TIE_KEEP` sample rows share is moved off itself (:class:`RareTies`);
one that many rows share (a load time, a batch stamp) is nobody's own and
stays exact.

``b1_rag`` draws its numbers, and its instants when the columns of a row
are coupled, from here; ``b2_library`` draws both from here under every
backend. NumPy only.

Design: docs/DESIGN.md §5 Fidelity
(ADR 0048).
"""

from __future__ import annotations

import numpy as np

# An instant at least this many sample rows share stays exact: the floor the
# validation probes call k-anonymous, met in the sample and so in the source.
TIE_KEEP = 10


def inverse_cdf(u: np.ndarray, ordered: np.ndarray) -> np.ndarray:
  """``u`` (uniforms in [0, 1]) through the sorted sample ``ordered``.

    Linear between consecutive order statistics; one value is every draw.
    """
  return np.asarray(
      np.interp(u, np.linspace(0.0, 1.0, ordered.size), ordered),
      dtype="float64")


class RareTies:
  """The values of a sorted sample that two to ``keep - 1`` rows share.

    Inverse transform is flat between two equal values, so a value the
    sample holds a few times would be drawn as it is. :meth:`spread` moves
    each such draw between the midpoints to the neighbouring distinct
    values, which is where interpolation puts a draw between two values that
    are not tied. Built once per column; plain data.
    """

  def __init__(self, ordered: np.ndarray, keep: int = TIE_KEEP) -> None:
    distinct, counts = np.unique(ordered, return_counts=True)
    self.distinct = distinct
    self.rare = distinct[(counts > 1) & (counts < keep)]

  def spread(self, rng: np.random.Generator, drawn: np.ndarray) -> np.ndarray:
    """``drawn`` with every draw that is a rare tie moved off it; the
        generator is read only when there is one."""
    if not self.rare.size:
      return drawn
    hit = np.flatnonzero(np.isin(drawn, self.rare))
    if not hit.size:
      return drawn
    distinct = self.distinct
    at = np.searchsorted(distinct, drawn[hit])
    below = distinct[np.maximum(at - 1, 0)]
    above = distinct[np.minimum(at + 1, distinct.size - 1)]
    low, high = (below + drawn[hit]) / 2.0, (above + drawn[hit]) / 2.0
    out = drawn.copy()
    out[hit] = low + rng.random(hit.size) * (high - low)
    return out


__all__ = ["TIE_KEEP", "RareTies", "inverse_cdf"]
