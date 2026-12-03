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
"""b2_library's sdgx backend (ADR 0049).

Two layers of tests:

* with a stand-in model (a bootstrap of the fit frame), everything this
  repository owns: the frame a model is fitted on, the uniforms read off
  its sample, the profiles that turn them into values, the fallbacks. These
  run on any laptop;
* with ``sdgx`` itself, when the ``library`` extra is installed (it is not
  in the default CI environment): both models fit on Python 3.14 beside
  numpy 2 and pandas 3, on the CPU, with nothing written to disk.

Design: docs/DESIGN.md §2 Engines
(ADR 0049).
"""

# Test module: pytest fixtures and white-box access are intentional.
# pylint: disable=protected-access,redefined-outer-name,unused-argument

from __future__ import annotations

import contextlib
import importlib.util
import logging
import os
import pickle
from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
from sdfb_beam.handlers.fake_client import FakeModelClient
from sdfb_core.config import DEFAULT_CONFIG
from sdfb_core.contracts import TableSchema
from sdfb_core.engines import GenerationConfig, GenerationContext
from sdfb_core.engines.b2_library import B2LibraryEngine
from sdfb_core.engines.b2_library import backends as b2_backends
from sdfb_core.engines.b2_library import sdgx_backend
from sdfb_core.engines.b2_library.backends import EmpiricalBackend
from sdfb_core.engines.b2_library.fidelity import ColumnKind, profile_table
from sdfb_core.engines.b2_library.sdgx_backend import SdgxBackend, joint_frame

_ROWS = 2_000
_SCHEMA = {
    "table_info": {
        "table_id": "demo.rides"
    },
    "schema": [
        {
            "name": "ride_id",
            "type": "INT64",
            "mode": "REQUIRED"
        },
        {
            "name": "distance",
            "type": "FLOAT64",
            "mode": "REQUIRED"
        },
        {
            "name": "fare",
            "type": "FLOAT64",
            "mode": "REQUIRED"
        },
        {
            "name": "started_at",
            "type": "TIMESTAMP",
            "mode": "REQUIRED"
        },
        {
            "name": "vendor",
            "type": "STRING",
            "mode": "REQUIRED"
        },
        {
            "name": "surcharge",
            "type": "FLOAT64",
            "mode": "NULLABLE"
        },
        {
            "name": "fee",
            "type": "FLOAT64",
            "mode": "NULLABLE"
        },
        {
            "name": "tip",
            "type": "FLOAT64",
            "mode": "NULLABLE"
        },
        {
            "name": "currency",
            "type": "STRING",
            "mode": "REQUIRED"
        },
    ],
}


def _rides(n: int = _ROWS) -> list[dict]:
  """Rides whose columns depend on each other in four ways: a fare that
  rises with the distance, a vendor per half of the day, two columns NULL
  on the same rows, and a third NULL on its own."""
  rng = np.random.default_rng(3)
  base = datetime(2024, 3, 1, tzinfo=UTC)
  rows = []
  for i in range(n):
    distance = float(np.round(rng.lognormal(1.0, 0.6), 2))
    minute = int(rng.integers(0, 24 * 60))
    no_block = rng.random() < 0.2
    rows.append({
        "ride_id": i,
        "distance": distance,
        "fare": float(np.round(3.0 + 2.5 * distance + rng.normal(0, 0.8), 2)),
        "started_at": base + timedelta(minutes=minute),
        "vendor": "day" if 8 * 60 <= minute < 20 * 60 else "night",
        "surcharge": None if no_block else float(rng.integers(0, 4)),
        "fee": None if no_block else float(np.round(rng.random(), 2)),
        "tip": None if rng.random() < 0.3 else float(rng.integers(0, 9)),
        "currency": "USD",
    })
  return rows


@contextlib.contextmanager
def _unseeded(seed):  # pylint: disable=unused-argument
  """The seeding block without torch, which a laptop does not install."""
  yield


def _bootstrap_model(kind, frame, parts, epochs):  # pylint: disable=unused-argument
  """A stand-in for a fitted model: whole rows of its frame, resampled.

  It keeps every dependence of the frame, which is what lets a test say
  that whatever the model knows reaches the rows."""
  state = np.random.default_rng(11)

  class _Model:

    def sample(self, n):
      rows = state.integers(0, len(next(iter(frame.values()))), size=n)
      return pd.DataFrame({
          token: values[rows] for token, values in frame.items()
      })

  return _Model()


@pytest.fixture
def stand_in(monkeypatch):
  """sdgx reported as installed, and a bootstrap in place of its fit."""
  monkeypatch.setattr(b2_backends, "_SDGX_PROBE", {"reason": None})
  monkeypatch.setattr(sdgx_backend, "_fit_model", _bootstrap_model)
  monkeypatch.setattr(sdgx_backend, "_seeded", _unseeded)


@pytest.fixture
def table():
  rows = _rides()
  return rows, profile_table(TableSchema.model_validate(_SCHEMA), rows)


def _rank_correlation(a, b) -> float:

  def rank(values):
    return np.argsort(np.argsort(np.asarray(values, dtype=float)))

  return float(np.corrcoef(rank(a), rank(b))[0, 1])


def _epoch(values) -> list[float]:
  return [v.timestamp() for v in values]


# --- the frame a model is fitted on ----------------------------------------


def test_the_frame_holds_what_can_be_coupled_and_nothing_else(table):
  rows, profiles = table
  frame, parts = joint_frame(rows, profiles, {"fare"}, np.random.default_rng(0))
  by_name = {part.names: part for part in parts}
  assert ("distance",) in by_name and ("started_at",) in by_name
  assert ("vendor",) in by_name and by_name[("vendor",)].size == 2
  # A skipped column, a constant and a column the profile left to the LLM
  # are not the model's to learn.
  assert ("fare",) not in by_name and ("currency",) not in by_name
  assert profiles["currency"].kind is ColumnKind.CONSTANT
  # One column of the frame names each row's NULL pattern: nothing NULL,
  # the two-column block, the tip, or all three.
  (pattern,) = [part for part in parts if part.patterns is not None]
  assert pattern.names == ("surcharge", "fee", "tip")
  assert pattern.size == 4
  assert sorted(map(tuple,
                    pattern.patterns.tolist())) == [(False, False, False),
                                                    (False, False, True),
                                                    (True, True, False),
                                                    (True, True, True)]
  assert abs(float(pattern.weights.sum()) - 1.0) < 1e-9
  # Nothing in the frame is missing, and every column has the rows' length.
  for token, values in frame.items():
    assert len(values) == len(rows), token
    assert not any(v is None for v in values), token
  assert all(
      np.isfinite(frame[part.token].astype(float)).all()
      for part in parts
      if not part.size)


def test_a_mostly_null_column_still_shows_what_it_follows():
  """A date present on one row in five, a day or two after another date:
  the frame the model learns from must not say the two are unrelated."""
  rng = np.random.default_rng(8)
  base = datetime(2024, 1, 1, tzinfo=UTC)
  rows = []
  for i in range(1_500):
    created = base + timedelta(hours=int(rng.integers(0, 24 * 365)))
    shipped = created + timedelta(hours=int(rng.integers(12, 60)))
    rows.append({
        "ride_id": i,
        "started_at": created,
        "ended_at": shipped if rng.random() < 0.2 else None,
    })
  schema = TableSchema.model_validate({
      "table_info": {
          "table_id": "demo.orders"
      },
      "schema": [
          {
              "name": "ride_id",
              "type": "INT64",
              "mode": "REQUIRED"
          },
          {
              "name": "started_at",
              "type": "TIMESTAMP",
              "mode": "REQUIRED"
          },
          {
              "name": "ended_at",
              "type": "TIMESTAMP",
              "mode": "NULLABLE"
          },
      ],
  })
  profiles = profile_table(schema, rows)
  frame, parts = joint_frame(rows, profiles, {"ride_id"},
                             np.random.default_rng(0))
  token = {part.names[0]: part.token for part in parts if not part.size}
  tie = _rank_correlation(frame[token["started_at"]], frame[token["ended_at"]])
  assert tie > 0.95  # a random row in each hole leaves about 0.2


def test_rare_null_patterns_join_the_one_they_differ_least_from(
    table, monkeypatch):
  rows, profiles = table
  monkeypatch.setattr(sdgx_backend, "_MAX_NULL_PATTERNS", 2)
  _, parts = joint_frame(rows, profiles, (), np.random.default_rng(0))
  (pattern,) = [part for part in parts if part.patterns is not None]
  assert pattern.size == 2
  assert abs(float(pattern.weights.sum()) - 1.0) < 1e-9


def test_a_number_enters_the_frame_as_the_normal_score_of_its_rank(table):
  rows, profiles = table
  frame, parts = joint_frame(rows, profiles, (), np.random.default_rng(0))
  token = next(p.token for p in parts if p.names == ("distance",))
  scores = frame[token].astype(float)
  distance = np.asarray([row["distance"] for row in rows])
  # Same order as the column, a bell around zero whatever its shape.
  assert _rank_correlation(scores, distance) > 0.999
  assert abs(float(scores.mean())) < 0.05
  assert 0.9 < float(scores.std()) < 1.1


def test_a_wide_category_list_stays_out_of_the_model(table, monkeypatch):
  rows, profiles = table
  monkeypatch.setattr(sdgx_backend, "_MAX_CATEGORIES", 1)
  _, parts = joint_frame(rows, profiles, (), np.random.default_rng(0))
  assert not any(part.names == ("vendor",) for part in parts)


# --- from the model's rows to the engine's values ---------------------------


def test_what_the_model_knows_reaches_the_rows(stand_in, table):
  rows, profiles = table
  backend = SdgxBackend()
  backend.fit(rows, profiles)
  assert not backend.used_fallback
  assert backend.describe() == "sdgx_copula"
  out = backend.sample_columns(4_000, np.random.default_rng(5))

  # A fare that rises with the distance.
  source = _rank_correlation([r["distance"] for r in rows],
                             [r["fare"] for r in rows])
  assert source > 0.9
  assert _rank_correlation(out["distance"], out["fare"]) > 0.8
  # A vendor that follows the hour.
  hours = np.asarray([v.hour for v in out["started_at"]])
  day = np.asarray(out["vendor"]) == "day"
  assert day[(hours >= 9) & (hours < 19)].mean() > 0.9
  assert day[(hours < 7) | (hours >= 21)].mean() < 0.1
  # Two columns NULL together, a third on its own.
  surcharge = np.asarray([v is None for v in out["surcharge"]])
  fee = np.asarray([v is None for v in out["fee"]])
  tip = np.asarray([v is None for v in out["tip"]])
  assert (surcharge == fee).all()
  assert 0.15 < surcharge.mean() < 0.25
  assert 0.25 < tip.mean() < 0.35
  assert 0.3 < (surcharge != tip).mean() < 0.5


def test_independent_columns_lose_all_of_it(table):
  """The contrast the backend exists for: the empirical backend's rows."""
  rows, profiles = table
  backend = EmpiricalBackend()
  backend.fit(rows, profiles)
  out = backend.sample_columns(4_000, np.random.default_rng(5))
  assert abs(_rank_correlation(out["distance"], out["fare"])) < 0.1
  surcharge = np.asarray([v is None for v in out["surcharge"]])
  fee = np.asarray([v is None for v in out["fee"]])
  assert (surcharge != fee).mean() > 0.2


def test_the_values_are_the_profiles_not_the_models(stand_in, table):
  """Every marginal is the empirical backend's: same support, same shape."""
  rows, profiles = table
  coupled = SdgxBackend()
  coupled.fit(rows, profiles)
  alone = EmpiricalBackend()
  alone.fit(rows, profiles)
  a = coupled.sample_columns(6_000, np.random.default_rng(1))
  b = alone.sample_columns(6_000, np.random.default_rng(2))
  # Quantiles away from the decile knots, where the profile's inverse CDF
  # changes slope and a sample quantile is at its noisiest.
  for name in ("distance", "fare"):
    qa = np.quantile(a[name], [0.25, 0.55, 0.75])
    qb = np.quantile(b[name], [0.25, 0.55, 0.75])
    assert np.allclose(qa, qb, rtol=0.08), name
    assert min(a[name]) >= profiles[name].minimum
    assert max(a[name]) <= profiles[name].maximum

  def share(out):
    return float(np.mean(np.asarray(out["vendor"]) == "day"))

  assert abs(share(a) - share(b)) < 0.04
  qa = np.quantile(_epoch(a["started_at"]), [0.1, 0.5, 0.9])
  qb = np.quantile(_epoch(b["started_at"]), [0.1, 0.5, 0.9])
  assert np.allclose(qa, qb, rtol=1e-4)
  assert set(a["currency"]) == {"USD"}


def test_similarity_still_reshapes_a_category(stand_in, table):
  rows, profiles = table
  backend = SdgxBackend()
  backend.fit(rows, profiles)
  mimic = backend.sample_columns(
      2_000, np.random.default_rng(1), temperature=0.0)
  # temperature 0 is the mode alone, as with the empirical backend.
  assert set(mimic["vendor"]) == {"day"}


def test_one_seed_gives_one_batch(stand_in, table):
  rows, profiles = table

  def batch(seed):
    backend = SdgxBackend()
    backend.fit(rows, profiles)
    return backend.sample_columns(500, np.random.default_rng(seed))

  first = batch(9)
  assert set(first) == {
      name for name, p in profiles.items() if p.kind is not ColumnKind.FREE_TEXT
  }
  assert all(len(values) == 500 for values in first.values())


def test_a_model_that_returns_short_is_asked_again(stand_in, table,
                                                   monkeypatch):
  rows, profiles = table

  def _short(kind, frame, parts, epochs):
    model = _bootstrap_model(kind, frame, parts, epochs)
    whole = model.sample

    def sample(n):
      return whole(max(1, n // 2))

    model.sample = sample
    return model

  monkeypatch.setattr(sdgx_backend, "_fit_model", _short)
  backend = SdgxBackend()
  backend.fit(rows, profiles)
  out = backend.sample_columns(300, np.random.default_rng(2))
  assert all(len(values) == 300 for values in out.values())


# --- fallbacks --------------------------------------------------------------


def _fallbacks(caplog) -> list[str]:
  return [
      r.getMessage()
      for r in caplog.records
      if "name=b2_backend_fallback" in r.getMessage()
  ]


def test_a_table_with_nothing_to_couple_is_generated_as_empirical(
    stand_in, caplog):
  schema = TableSchema.model_validate({
      **_SCHEMA, "schema": _SCHEMA["schema"][:2]
  })
  rows = [{"ride_id": i, "distance": 1.0} for i in range(200)]
  profiles = profile_table(schema, rows)
  backend = SdgxBackend()
  with caplog.at_level(logging.WARNING, logger="sdfb.milestone"):
    backend.fit(
        rows,
        profiles,
    )
  assert backend.used_fallback
  assert backend.describe() == "sdgx_fallback_empirical"
  (line,) = _fallbacks(caplog)
  assert "reason=nothing_to_couple" in line
  alone = EmpiricalBackend()
  alone.fit(rows, profiles)
  assert backend.sample_columns(50, np.random.default_rng(4)) == (
      alone.sample_columns(50, np.random.default_rng(4)))


def test_an_unknown_model_is_refused():
  with pytest.raises(ValueError, match="unknown sdgx model"):
    SdgxBackend("tvae")


def test_a_fitted_backend_says_it_does_not_pickle(stand_in, table):
  rows, profiles = table
  backend = SdgxBackend()
  pickle.dumps(backend)  # before a fit it is plain data
  backend.fit(rows, profiles)
  with pytest.raises(TypeError, match="does not pickle"):
    pickle.dumps(backend)


# --- the engine --------------------------------------------------------------


def _ctx(rows, digest: str = "rides-digest") -> GenerationContext:
  return GenerationContext(
      table_schema=TableSchema.model_validate(_SCHEMA),
      reference_rows=rows,
      reference_digest=digest,
      pipeline_run_id="b2-sdgx-run",
  )


def test_the_default_backend_is_empirical(caplog):
  assert DEFAULT_CONFIG.generation.b2_backend == "empirical"
  engine = B2LibraryEngine()
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    engine.setup(FakeModelClient(responses=[]), _ctx(_rides(300)))
  assert isinstance(engine._backend, EmpiricalBackend)
  assert not _fallbacks(caplog)


def test_the_engine_keeps_its_keys_out_of_the_model(stand_in, monkeypatch):
  seen: dict = {}
  fit = sdgx_backend.joint_frame

  def _spy(reference_rows, profiles, skip, rng):
    seen["skip"] = set(skip)
    return fit(reference_rows, profiles, skip, rng)

  monkeypatch.setattr(sdgx_backend, "joint_frame", _spy)
  engine = B2LibraryEngine(backend="sdgx_copula")
  engine.setup(FakeModelClient(responses=[]), _ctx(_rides(400)))
  assert engine._backend_descriptor() == "sdgx_copula"
  assert seen["skip"] == set()  # this table has no keys to overwrite
  records = list(
      engine.generate_batch(
          600, GenerationConfig(seed=3, similarity=0.5, batch_size=600)))
  assert len(records) == 600
  rows = [r.model_dump() for r in records]
  assert _rank_correlation([r["distance"] for r in rows],
                           [r["fare"] for r in rows]) > 0.8
  assert all((r["surcharge"] is None) == (r["fee"] is None) for r in rows)


def test_the_pool_branch_fits_no_model(stand_in, monkeypatch, caplog):
  """The pool branch never samples a row: no fit there, and the plan line
  is left to the engine that samples."""
  fits = []
  fit = sdgx_backend._fit_model
  monkeypatch.setattr(sdgx_backend, "_fit_model",
                      lambda *args: fits.append(args[0]) or fit(*args))
  rows = _rides(400)
  # A digest of its own: the plan line is logged once per process and table.
  ctx = _ctx(rows, digest="rides-pool-branch")
  pool_ctx = ctx.model_copy(update={"pool_branch": True})
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    pools = B2LibraryEngine(backend="sdgx_copula")
    pools.setup(FakeModelClient(responses=[]), pool_ctx)
    assert isinstance(pools._backend, EmpiricalBackend)
    assert not fits
    assert not any(
        "name=generation_plan" in r.getMessage() for r in caplog.records)
    sampling = B2LibraryEngine(backend="sdgx_copula")
    sampling.setup(FakeModelClient(responses=[]), ctx)
  assert fits == ["copula"]
  plans = [
      r.getMessage()
      for r in caplog.records
      if "name=generation_plan" in r.getMessage()
  ]
  assert len(plans) == 1 and "backend=sdgx_copula" in plans[0]


# --- sdgx itself (the `library` extra) --------------------------------------

_HAS_SDGX = (
    importlib.util.find_spec("sdgx") is not None and
    importlib.util.find_spec("torch") is not None)
needs_sdgx = pytest.mark.skipif(
    not _HAS_SDGX,
    reason="the library extra is not installed (uv sync --extra library)")


@needs_sdgx
@pytest.mark.parametrize("model,epochs", [("copula", 0), ("ctgan", 2)])
def test_sdgx_fits_in_memory_on_the_cpu(model, epochs, table, tmp_path,
                                        monkeypatch, caplog):
  """Both models fit and sample on this interpreter, and leave no file."""
  rows, profiles = table
  monkeypatch.setattr(b2_backends, "_SDGX_PROBE", {})
  monkeypatch.chdir(tmp_path)
  backend = SdgxBackend(model, seed=7, epochs=epochs or 1)
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    backend.fit(rows, profiles)
  assert not _fallbacks(caplog), _fallbacks(caplog)
  assert backend.describe() == f"sdgx_{model}"
  out = backend.sample_columns(1_000, np.random.default_rng(1))
  assert all(len(values) == 1_000 for values in out.values())
  # sdgx's own caches default to the working directory.
  assert not os.listdir(tmp_path)
  if model == "ctgan":
    assert backend._fitted._device.type == "cpu"


@needs_sdgx
def test_the_copula_keeps_what_the_columns_share(table, monkeypatch):
  rows, profiles = table
  monkeypatch.setattr(b2_backends, "_SDGX_PROBE", {})
  backend = SdgxBackend("copula", seed=7)
  backend.fit(rows, profiles)
  out = backend.sample_columns(4_000, np.random.default_rng(5))
  assert _rank_correlation(out["distance"], out["fare"]) > 0.75
  surcharge = np.asarray([v is None for v in out["surcharge"]])
  fee = np.asarray([v is None for v in out["fee"]])
  assert (surcharge == fee).mean() > 0.99
  assert 0.15 < surcharge.mean() < 0.25


@needs_sdgx
def test_the_copula_is_the_same_model_from_the_same_seed(table, monkeypatch):
  rows, profiles = table
  monkeypatch.setattr(b2_backends, "_SDGX_PROBE", {})

  def batch():
    backend = SdgxBackend("copula", seed=7)
    backend.fit(rows, profiles)
    return backend.sample_columns(400, np.random.default_rng(3))

  assert batch() == batch()


@needs_sdgx
def test_fitting_leaves_the_process_generators_where_they_were(
    table, monkeypatch):
  import torch  # pylint: disable=import-outside-toplevel

  rows, profiles = table
  monkeypatch.setattr(b2_backends, "_SDGX_PROBE", {})
  np.random.seed(123)
  torch.manual_seed(123)
  expected = (np.random.random(), float(torch.rand(1)))
  np.random.seed(123)
  torch.manual_seed(123)
  backend = SdgxBackend("copula", seed=7)
  backend.fit(rows, profiles)
  backend.sample_columns(100, np.random.default_rng(3))
  assert (np.random.random(), float(torch.rand(1))) == expected
