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
"""The B.2 backend that fits an ``sdgx`` model (ADR 0049).

``sdgx`` decides how the columns of a row go together; the engine's own
profiles decide what each value is. The split is what lets a fitted model
keep every guarantee the empirical backend gives:

1. **Fit.** The reference rows become a frame the model can learn from: a
   number or an instant as the normal score of its rank, a category as a
   token for its position in the profile, and one more column that names,
   per row, which of the columns are NULL (the row's NULL pattern). Where
   a value is missing the frame holds the value of a row that resembles
   it, so the model sees no marker that is not data and a column that is
   mostly NULL still shows what it follows. One of ``sdgx``'s models is
   fitted on that frame, on the CPU, from a seed, with nothing written to
   disk.

2. **Read the model's own marginals.** A sample of the fitted model, taken
   once, gives the distribution of each frame column as the model draws it.

3. **Sample.** Per batch the model draws rows. Each cell is replaced by its
   position in the model's own distribution of that column (the probability
   integral transform, randomised inside a run of equal values), which is a
   uniform in (0, 1). :meth:`EmpiricalBackend.sample_column` maps it through
   the column's profile.

So a marginal the model fits badly costs nothing (a parametric fit of a
skewed amount, a category it over-draws): only the order of the model's
draws is used. NULL rates, ``similarity``, the temporal quantiles, ranges
and rounding are the profile's, as with the empirical backend. No value the
model emits reaches a row.

``sdgx`` is imported in :meth:`SdgxBackend.fit` only: it pulls torch, and
this module must import with ``sdfb-core``'s base dependencies alone.

Design: docs/DESIGN.md §5 Fidelity (ADR 0013, 0049).
"""

# Heavy or optional dependencies are imported lazily, where they are used.
# pylint: disable=import-outside-toplevel

from __future__ import annotations

import contextlib
import logging
import threading
import time
from dataclasses import dataclass
from statistics import NormalDist
from typing import TYPE_CHECKING, Any

import numpy as np

from sdfb_core.engines.b2_library.backends import (
    EmpiricalBackend,
    _samplable_profiles,
    sdgx_incompatibility,
)
from sdfb_core.engines.b2_library.fidelity import (
    ColumnKind,
    ColumnProfile,
    _hashable,
)
from sdfb_core.engines.b2_library.temporal import to_epoch
from sdfb_core.observability import log_milestone

if TYPE_CHECKING:
  from collections.abc import Collection, Iterator

# The models `generation.b2_backend` can name, after its `sdgx_` prefix.
MODELS = ("copula", "ctgan")
# sdgx's own default for CTGAN. Fewer leave the generator close to its
# initial state (design 2026-12-03, the epochs figure).
CTGAN_EPOCHS = 300
# Rows drawn from the fitted model, once, to read its marginals from.
_MARGINAL_ROWS = 20_000
# A categorical column joins the model up to this many categories: CTGAN
# one-hot encodes each one, and a key-like column would widen its network
# past use. Wider columns are drawn on their own.
_MAX_CATEGORIES = 512
# The model needs something to couple, and rows to learn it from.
_MIN_COLUMNS = 2
_MIN_ROWS = 50
# A column with one value has no order to give.
_MIN_DISTINCT = 2
# The NULL patterns a table keeps as they are, most frequent first; a rarer
# one is counted as the kept pattern it differs least from.
_MAX_NULL_PATTERNS = 64
# A missing value is filled from a row close in another column only when
# the two columns move together at least this much (rank correlation);
# below it, from any row.
_MIN_GUIDE = 0.3
# Uniforms stay inside the open interval the inverse CDFs expect.
_EDGE = 1e-9
# numpy's legacy seed is 32 bits.
_SEED_SPACE = 2**32
# sdgx draws from numpy's and torch's process-wide generators. Seeding them
# is a critical section: two tables fitting on two threads must not share
# one stream.
_GLOBAL_RNG = threading.Lock()


@dataclass(frozen=True, eq=False)
class _Part:
  """One column of the frame the model is fitted on."""
  token: str
  # The engine columns it stands for: one for a value, every nullable
  # column for the NULL pattern.
  names: tuple[str, ...]
  # 0 for a number or an instant; the number of categories otherwise.
  size: int = 0
  # The NULL pattern only: per pattern, which of `names` are NULL, and the
  # share of the reference rows that hold it.
  patterns: np.ndarray | None = None
  weights: np.ndarray | None = None


@contextlib.contextmanager
def _seeded(seed: int) -> Iterator[None]:
  """Run a block of sdgx on a seed, and leave the generators as found."""
  import torch

  with _GLOBAL_RNG:
    numpy_state = np.random.get_state()
    torch_state = torch.get_rng_state()
    np.random.seed(seed % _SEED_SPACE)
    torch.manual_seed(seed)
    try:
      yield
    finally:
      np.random.set_state(numpy_state)
      torch.set_rng_state(torch_state)


def _codes(profile: ColumnProfile, raw: list) -> np.ndarray | None:
  """A column's reference values as floats, NaN where there is none.

    None when the column has nothing a joint model can use: a constant, a
    category list too wide to encode, a kind this backend does not couple.
    """
  out = np.full(len(raw), np.nan)
  if profile.kind is ColumnKind.NUMERIC:
    for i, value in enumerate(raw):
      if value is not None:
        out[i] = float(value)
    return out
  if profile.kind is ColumnKind.TEMPORAL and profile.temporal_value_type:
    for i, value in enumerate(raw):
      if value is None:
        continue
      # A sentinel date or a value of another shape has no place on the
      # axis: the row takes another row's instant, like a missing one.
      with contextlib.suppress(Exception):
        out[i] = to_epoch(value, profile.temporal_value_type,
                          profile.temporal_format)
    return out
  if (profile.kind is ColumnKind.CATEGORICAL and
      _MIN_DISTINCT <= len(profile.categories) <= _MAX_CATEGORIES):
    position = {category: i for i, category in enumerate(profile.categories)}
    for i, value in enumerate(raw):
      if value is not None:
        out[i] = position.get(_hashable(value), np.nan)
    return out
  return None


def _normal_scores(values: np.ndarray) -> np.ndarray:
  """Each value as the standard normal quantile of its mid-rank.

    Only the order of a column reaches the rows (the module docstring), so
    the frame may hold any increasing function of it, and this is the one
    the models fit best: sdgx's copula fits a beta distribution to every
    column, and on a raw amount with one extreme value that fit puts all
    the rows in one corner and the correlation it reads is a fraction of
    the real one. Equal values share one score, so a spike stays a spike.
    """
  _, inverse, counts = np.unique(
      values, return_inverse=True, return_counts=True)
  below = np.cumsum(counts) - counts
  quantile = NormalDist().inv_cdf
  scores = np.asarray([
      quantile((b + c / 2.0) / values.size)
      for b, c in zip(below, counts, strict=True)
  ])
  return scores[inverse]


def _tokens(codes: np.ndarray) -> np.ndarray:
  """Category positions as the strings the model sees as discrete."""
  return np.asarray([f"k{int(code)}" for code in codes], dtype=object)


def _token_codes(column: np.ndarray, size: int) -> np.ndarray:
  """The model's tokens back as positions; -1 for anything else."""
  position = {f"k{i}": i for i in range(size)}
  return np.asarray([position.get(token, -1) for token in column], dtype=int)


def _ranks(values: np.ndarray) -> np.ndarray:
  return np.argsort(
      np.argsort(values, kind="stable"), kind="stable").astype(float)


def _fill(codes: np.ndarray, hole: np.ndarray, guides: list[np.ndarray],
          rng: np.random.Generator) -> None:
  """Give each missing cell the value of a row that resembles it.

    The model never emits a value for a NULL cell (the NULL pattern masks
    it), but it learns from every cell of the frame. A random row's value
    in each hole would teach it that the column follows nothing, in
    proportion to how often the column is NULL: a date present on one row
    in ten would keep a tenth of its tie to the date before it. So a hole
    takes the value of the row nearest to it in the complete column this
    one follows most closely, when there is one.
    """
  present = ~hole
  ranks = _ranks(codes[present])
  best, strength = None, _MIN_GUIDE
  for guide in guides:
    seen = guide[present]
    if np.ptp(seen) == 0:
      continue
    tie = abs(float(np.corrcoef(seen, ranks)[0, 1]))
    if tie > strength:
      best, strength = guide, tie
  if best is None:
    codes[hole] = rng.choice(codes[present], size=int(hole.sum()))
    return
  order = np.argsort(best[present], kind="stable")
  donors = codes[present][order]
  at = np.searchsorted(best[present][order], best[hole])
  # The neighbour below or the one above, at random.
  near = at - rng.integers(0, 2, size=at.size)
  codes[hole] = donors[np.clip(near, 0, donors.size - 1)]


def _null_patterns(nullable: dict[str, np.ndarray],
                   token: str) -> tuple[np.ndarray, _Part] | None:
  """The frame column that says which columns of a row are NULL."""
  if not nullable:
    return None
  names = tuple(nullable)
  matrix = np.stack([nullable[name] for name in names], axis=1)
  patterns, inverse, counts = np.unique(
      matrix, axis=0, return_inverse=True, return_counts=True)
  order = np.argsort(-counts, kind="stable")
  kept = order[:_MAX_NULL_PATTERNS]
  position = np.empty(len(patterns), dtype=int)
  position[kept] = np.arange(kept.size)
  for rare in order[_MAX_NULL_PATTERNS:]:
    position[rare] = int(
        np.argmin((patterns[kept] != patterns[rare]).sum(axis=1)))
  codes = position[np.ravel(inverse)]
  weights = np.bincount(codes, minlength=kept.size) / codes.size
  part = _Part(
      token, names, int(kept.size), patterns=patterns[kept], weights=weights)
  return _tokens(codes), part


def joint_frame(
    reference_rows: list[dict],
    profiles: dict[str, ColumnProfile],
    skip: Collection[str],
    rng: np.random.Generator,
) -> tuple[dict[str, np.ndarray], list[_Part]]:
  """The frame a model is fitted on, and what each of its columns is."""
  encoded: dict[str, np.ndarray] = {}
  nullable: dict[str, np.ndarray] = {}
  for name, profile in profiles.items():
    if name in skip:
      continue
    raw = [row.get(name) for row in reference_rows]
    missing = np.asarray([value is None for value in raw], dtype=bool)
    if (profile.nullable and profile.null_fraction > 0.0 and missing.any() and
        not missing.all()):
      nullable[name] = missing
    codes = _codes(profile, raw)
    if codes is None:
      continue
    present = codes[~np.isnan(codes)]
    if present.size < _MIN_ROWS or np.unique(present).size < _MIN_DISTINCT:
      continue
    encoded[name] = codes

  def discrete(name: str) -> bool:
    return profiles[name].kind is ColumnKind.CATEGORICAL

  # The most complete columns first: each is a guide for the ones after.
  guides: list[np.ndarray] = []
  for name in sorted(
      encoded, key=lambda key: int(np.isnan(encoded[key]).sum())):
    codes = encoded[name]
    hole = np.isnan(codes)
    if hole.any():
      _fill(codes, hole, guides, rng)
    if not discrete(name):
      guides.append(_ranks(codes))

  frame: dict[str, np.ndarray] = {}
  parts: list[_Part] = []
  for name, codes in encoded.items():
    token = f"v{len(parts)}"
    size = len(profiles[name].categories) if discrete(name) else 0
    frame[token] = _tokens(codes) if size else _normal_scores(codes)
    parts.append(_Part(token, (name,), size))
  flags = _null_patterns(nullable, f"n{len(parts)}")
  if flags is not None and flags[1].size >= _MIN_DISTINCT:
    frame[flags[1].token] = flags[0]
    parts.append(flags[1])
  return frame, parts


def _fit_model(kind: str, frame: dict[str, np.ndarray], parts: list[_Part],
               epochs: int) -> Any:
  """One of sdgx's models, fitted on the frame, in memory, on the CPU."""
  import pandas as pd
  from loguru import logger
  from sdgx.data_connectors.dataframe_connector import DataFrameConnector
  from sdgx.data_loader import DataLoader
  from sdgx.data_models.metadata import Metadata

  # sdgx logs every stage of every sample at INFO through loguru; on a
  # worker that is several lines per batch.
  logger.disable("sdgx")
  discrete = {part.token for part in parts if part.size}
  table = pd.DataFrame({
      token: pd.Series(values, dtype=object if token in discrete else float)
      for token, values in frame.items()
  })
  # A frame connector with no cache keeps the rows in memory: sdgx's
  # default loader writes them to `./.sdgx_cache` as parquet.
  loader = DataLoader(DataFrameConnector(df=table), cacher="NoCache")
  metadata = Metadata(
      column_list=list(table.columns),
      discrete_columns=discrete,
      float_columns=set(table.columns) - discrete,
  )
  model: Any
  if kind == "ctgan":
    from sdgx.models.ml.single_table.ctgan import CTGANSynthesizerModel

    # The default device is the GPU when torch sees one, and on a worker
    # that GPU is the one the vLLM server holds.
    model = CTGANSynthesizerModel(epochs=epochs, device="cpu")
  else:
    from sdgx.models.statistics.single_table.copula import (
        GaussianCopulaSynthesizerModel,)

    model = GaussianCopulaSynthesizerModel()
  model.fit(metadata, loader)
  return model


class SdgxBackend:
  """A joint model from ``sdgx`` over the engine's own marginals.

    ``model`` is ``"copula"`` (sdgx's Gaussian copula: a correlation matrix
    over the columns, fitted in a second or two) or ``"ctgan"`` (its GAN:
    minutes on a CPU, and not the same model twice from one seed). ``skip``
    names the columns the engine overwrites after sampling (keys); they stay
    out of the model.

    When ``sdgx`` cannot be fitted here (:func:`sdgx_incompatibility`), when
    the table has nothing to couple, or when the fit raises, the columns are
    drawn on their own, as the empirical backend draws them, and a
    ``b2_backend_fallback`` milestone says why. :attr:`used_fallback` and
    :meth:`describe` report it.

    A fitted instance does not pickle (``sdgx``'s metadata holds a lambda).
    Nothing asks it to: the engine is built on the worker, in ``setup()``.
    """

  def __init__(
      self,
      model: str = "copula",
      *,
      skip: Collection[str] = (),
      seed: int = 0,
      epochs: int = CTGAN_EPOCHS,
  ) -> None:
    if model not in MODELS:
      raise ValueError(f"unknown sdgx model {model!r}; one of {MODELS}")
    self.model = model
    self.epochs = epochs
    self._skip = frozenset(skip)
    self._seed = seed
    self._profiles: dict[str, ColumnProfile] = {}
    self._parts: list[_Part] = []
    self._fitted: Any = None
    # Per frame column, how the fitted model itself distributes it: sorted
    # draws for a number, (start, width) per category otherwise.
    self._marginals: dict[str, Any] = {}
    self.used_fallback: bool = False

  def describe(self) -> str:
    """The backend that samples: what ``generation_plan`` reports."""
    return "sdgx_fallback_empirical" if self.used_fallback else (
        f"sdgx_{self.model}")

  def __getstate__(self) -> dict:
    if self._fitted is not None:
      raise TypeError(
          "a fitted SdgxBackend does not pickle: build the engine on the "
          "worker (setup()), as the pipeline does")
    return self.__dict__.copy()

  # -- fit ------------------------------------------------------------------

  def fit(self, reference_rows: list[dict],
          profiles: dict[str, ColumnProfile]) -> None:
    self._profiles = _samplable_profiles(profiles)
    self._fitted = None
    self.used_fallback = True
    if sdgx_incompatibility() is not None:
      # Said once per process by the probe.
      return
    started = time.monotonic()
    frame, parts = joint_frame(reference_rows, self._profiles, self._skip,
                               np.random.default_rng(self._seed))
    values = [part for part in parts if part.patterns is None]
    if len(parts) < _MIN_COLUMNS or len(reference_rows) < _MIN_ROWS:
      self._fall_back("nothing_to_couple", f"{len(parts)} columns")
      return
    try:
      with _seeded(self._seed):
        self._fitted = _fit_model(self.model, frame, parts, self.epochs)
      self._parts = parts
      sample = self._draw(_MARGINAL_ROWS, self._seed + 1)
      self._marginals = {
          part.token: self._marginal(part, sample[part.token]) for part in parts
      }
    # Whatever sdgx or torch raise, the table still generates: the columns
    # are drawn on their own, and the milestone names what failed.
    except Exception as e:  # pylint: disable=broad-exception-caught
      # The message names WHAT failed (a missing module, say): the type
      # alone left the 2026-07-22 defect unknowable from worker logs.
      self._fall_back("sdgx_fit_failed", str(e), error=type(e).__name__)
      return
    self.used_fallback = False
    log_milestone(
        "b2_backend_fitted",
        backend=self.describe(),
        columns=len(values),
        null_patterns=sum(
            part.size for part in parts if part.patterns is not None),
        independent=len(self._profiles) - len(values),
        rows=len(reference_rows),
        epochs=self.epochs if self.model == "ctgan" else 0,
        seconds=round(time.monotonic() - started, 2),
    )

  def _fall_back(self, reason: str, detail: str, **fields: str) -> None:
    self._fitted = None
    self.used_fallback = True
    log_milestone(
        "b2_backend_fallback",
        level=logging.WARNING,
        backend="empirical",
        reason=reason,
        model=self.model,
        detail=detail[:160],
        **fields,
    )

  @staticmethod
  def _marginal(part: _Part, column: np.ndarray) -> Any:
    if not part.size:
      draws = column.astype(float)
      return np.sort(draws[np.isfinite(draws)])
    codes = _token_codes(column, part.size)
    # Half a count per category: one the sample never held still has a
    # place on the axis.
    counts = np.bincount(codes[codes >= 0], minlength=part.size) + 0.5
    widths = counts / counts.sum()
    return np.cumsum(widths) - widths, widths

  # -- sample ---------------------------------------------------------------

  def sample_columns(
      self,
      n: int,
      rng: np.random.Generator,
      *,
      temperature: float = 1.0,
  ) -> dict[str, list]:
    values: dict[str, np.ndarray] = {}
    nulls: dict[str, np.ndarray] = {}
    if self._fitted is not None and n > 0:
      values, nulls = self._uniforms(n, rng)
    return {
        name:
            EmpiricalBackend.sample_column(
                profile,
                n,
                rng,
                temperature,
                u=values.get(name),
                null_u=nulls.get(name),
            ) for name, profile in self._profiles.items()
    }

  def _draw(self, n: int, seed: int) -> dict[str, np.ndarray]:
    """``n`` rows of the fitted model, as one array per frame column."""
    frames = []
    have = 0
    with _seeded(seed):
      # A model may return a few rows short of what was asked.
      while have < n:
        frame = self._fitted.sample(n - have)
        if len(frame) == 0:
          raise RuntimeError("the fitted sdgx model returned no rows")
        frames.append(frame)
        have += len(frame)
    return {
        part.token:
            np.concatenate([
                np.asarray(frame[part.token], dtype=object) for frame in frames
            ])[:n] for part in self._parts
    }

  def _uniforms(
      self, n: int, rng: np.random.Generator
  ) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray]]:
    """Per engine column, where each row falls in the model's marginal."""
    sample = self._draw(n, int(rng.integers(0, _SEED_SPACE)))
    values: dict[str, np.ndarray] = {}
    nulls: dict[str, np.ndarray] = {}
    for part in self._parts:
      within = rng.random(n)
      marginal = self._marginals[part.token]
      if part.size:
        starts, widths = marginal
        codes = _token_codes(sample[part.token], part.size)
        known = np.clip(codes, 0, part.size - 1)
        u = np.where(codes >= 0, starts[known] + within * widths[known], within)
      else:
        draws = sample[part.token].astype(float)
        low = np.searchsorted(marginal, draws, side="left")
        high = np.searchsorted(marginal, draws, side="right")
        # A run of equal draws shares one stretch of the axis; each row
        # takes its own point in it.
        u = np.where(
            np.isfinite(draws),
            (low + within * (high - low + 1)) / (marginal.size + 1), within)
      u = np.clip(u, _EDGE, 1.0 - _EDGE)
      if part.patterns is None or part.weights is None:
        values[part.names[0]] = u
        continue
      # The row's pattern, at the reference rows' own shares; a column the
      # pattern holds NULL is NULL (0 is below every NULL rate, 1 above).
      held = np.minimum(
          np.searchsorted(np.cumsum(part.weights), u, side="right"),
          part.size - 1)
      for column, name in enumerate(part.names):
        nulls[name] = np.where(part.patterns[held, column], 0.0, 1.0)
    return values, nulls
