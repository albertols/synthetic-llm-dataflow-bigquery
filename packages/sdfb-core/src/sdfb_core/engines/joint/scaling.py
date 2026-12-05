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
"""The order a nominal column is cut in: optimal scaling against the latents.

A latent carries dependence along one line (`coupling.py`). Numbers have
theirs; a category column (a zone, a status) has none, and cut in an order
that means nothing its place on the line means nothing: whatever it moves
with is lost. The remedy is the one optimal scaling gives a nominal variable
(Gifi, "Nonlinear Multivariate Analysis", Wiley 1990): among the other
latents, take the one whose score the states separate best (the largest
correlation ratio), and order the states by its mean in each.

Engine-free, like the rest of this package: the caller supplies each
reference row's state as an integer and the scores of the other latents, and
cuts its own unit interval in the order it gets back.
"""

from __future__ import annotations

from collections.abc import Mapping

import numpy as np

# A state seen on a handful of rows says little about where it belongs: its
# mean is pulled toward the column's by this many rows of prior, which also
# keeps one row from deciding a rare state's place.
ORDER_PRIOR_ROWS = 5.0
# Two states are in order either way.
_MIN_STATES = 3


def nominal_order(codes: np.ndarray,
                  scores: Mapping[str, np.ndarray],
                  *,
                  own: str = "") -> np.ndarray | None:
  """The states of a nominal column, in the order of the latent they
    explain best: state indices, lowest mean score first.

    `codes` holds each reference row's state (0, 1, ...), negative where the
    row has none; `scores` the other latents on the same rows (NaN where a
    row has no score); `own` names the column's own latent among them, which
    is not a candidate. None when the column has fewer than three states or
    no latent tells them apart: the caller keeps the order it has.

    The sort is stable: states the latent does not tell apart keep their
    order.
    """
  seen = codes >= 0
  count = int(codes.max()) + 1 if seen.any() else 0
  if count < _MIN_STATES:
    return None
  best, best_ratio = None, 0.0
  for other, score in scores.items():
    if other == own:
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
    means = sums / (held + ORDER_PRIOR_ROWS)
    ratio = float((held * means**2).sum()) / total
    if ratio > best_ratio:
      best, best_ratio = means, ratio
  if best is None:
    return None
  return np.asarray(np.argsort(best, kind="stable"))


__all__ = ["ORDER_PRIOR_ROWS", "nominal_order"]
