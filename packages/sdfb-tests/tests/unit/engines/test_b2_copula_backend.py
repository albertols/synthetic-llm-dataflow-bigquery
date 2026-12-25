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
"""b2_library's copula backend (ADR 0049, revised 2026-12-05).

The backend pairs the columns of a row with the Gaussian copula of
``sdfb_core.engines.joint`` (ADR 0048), in place of the one ``sdgx`` fitted.
Every test here runs on any laptop: nothing needs the ``library`` extra.

What is pinned, on invented rides:

  - a planted rank dependence reaches the rows, also where one column is a
    single value on most rows (the pairs ``sdgx``'s copula lost)
  - a category with no order of its own still follows the amount it bands
  - columns NULL together stay NULL together on every row, a NULL that is
    nested stays nested, and a column that is mostly NULL still follows the
    column it depends on
  - every marginal is the empirical backend's: the values are the profiles'
  - one seed gives one batch, from any fit of the same rows; the fitted
    backend pickles; ``sdgx`` and torch are never imported
  - a table with nothing to couple is generated as ``empirical``, and says so
  - the rules of a row are read off the reference rows and obeyed: an order
    between two instants, a total that is the sum of its parts, a calendar
    part of a timestamp, a code that fixes its label; an identity column is
    never computed
  - ``sdgx_copula`` in a config still selects this backend, with a warning

Design: docs/DESIGN.md §2 Engines; §5 Fidelity
(ADR 0048, 0049).
"""

# Test module: pytest fixtures and white-box access are intentional.
# pylint: disable=protected-access,redefined-outer-name

from __future__ import annotations

import logging
import pickle
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import numpy as np
import pytest
from sdfb_beam.handlers.fake_client import FakeModelClient
from sdfb_core.config.resolve import parse_config_text, resolve
from sdfb_core.contracts import TableSchema
from sdfb_core.engines import GenerationConfig, GenerationContext
from sdfb_core.engines.b2_library import B2LibraryEngine
from sdfb_core.engines.b2_library import engine as b2_engine
from sdfb_core.engines.b2_library.backends import EmpiricalBackend
from sdfb_core.engines.b2_library.copula_backend import CopulaBackend
from sdfb_core.engines.b2_library.fidelity import ColumnKind, profile_table

_ROWS = 2_000
_BANDS = ("gold", "bronze", "silver")  # in no order a fare would give them


def _col(name: str, kind: str, mode: str = "REQUIRED") -> dict:
  return {"name": name, "type": kind, "mode": mode}


_SCHEMA = {
    "table_info": {
        "table_id": "demo.rides"
    },
    "schema": [
        _col("ride_id", "INT64"),
        _col("distance", "FLOAT64"),
        _col("fare", "FLOAT64"),
        _col("toll", "FLOAT64"),
        _col("band", "STRING"),
        _col("started_at", "TIMESTAMP"),
        _col("ended_at", "TIMESTAMP", "NULLABLE"),
        _col("surcharge", "FLOAT64", "NULLABLE"),
        _col("fee", "FLOAT64", "NULLABLE"),
        _col("tip", "FLOAT64", "NULLABLE"),
        _col("rated_at", "TIMESTAMP", "NULLABLE"),
        _col("currency", "STRING"),
    ],
}


def _rides(n: int = _ROWS) -> list[dict]:
  """Invented rides whose columns depend on each other in six ways: a fare
  that rises with the distance; a toll that is zero on four rides in five
  and rises with the distance on the others; a band that names the fare's
  third; two columns NULL on the same rows and a third NULL on its own; an
  end that exists on one ride in five, hours after the start; and a rating
  that exists only on rides that ended."""
  rng = np.random.default_rng(3)
  base = datetime(2024, 3, 1, tzinfo=UTC)
  rows = []
  for i in range(n):
    distance = float(np.round(rng.lognormal(1.0, 0.6), 2))
    fare = float(np.round(3.0 + 2.5 * distance + rng.normal(0, 0.8), 2))
    started = base + timedelta(hours=int(rng.integers(0, 24 * 365)))
    ended = (
        started + timedelta(hours=int(rng.integers(1, 48)))
        if rng.random() < 0.2 else None)
    rated = ended is not None and rng.random() < 0.5
    no_block = rng.random() < 0.2
    rows.append({
        "ride_id": i,
        "distance": distance,
        "fare": fare,
        "toll": float(np.round(distance, 1)) if distance > 5.0 else 0.0,
        "band": _BANDS[0 if fare > 14.0 else (1 if fare < 8.0 else 2)],
        "started_at": started,
        "ended_at": ended,
        "surcharge": None if no_block else float(rng.integers(0, 4)),
        "fee": None if no_block else float(np.round(rng.random(), 2)),
        "tip": None if rng.random() < 0.3 else float(rng.integers(0, 9)),
        "rated_at": ended + timedelta(minutes=5) if rated else None,
        "currency": "USD",
    })
  return rows


@pytest.fixture(scope="module")
def table():
  rows = _rides()
  return rows, profile_table(TableSchema.model_validate(_SCHEMA), rows)


@pytest.fixture(scope="module")
def sampled(table):
  rows, profiles = table
  backend = CopulaBackend()
  backend.fit(rows, profiles)
  return backend.sample_columns(6_000, np.random.default_rng(5))


def _rank_correlation(a, b) -> float:
  """Spearman's, with tied values sharing their mean rank."""

  def rank(values):
    _, inverse, counts = np.unique(
        np.asarray(values, dtype=float),
        return_inverse=True,
        return_counts=True)
    return (np.cumsum(counts) - (counts + 1) / 2.0)[inverse]

  return float(np.corrcoef(rank(a), rank(b))[0, 1])


def _is_null(values) -> np.ndarray:
  return np.asarray([v is None for v in values])


def _epoch(values) -> list[float]:
  return [v.timestamp() for v in values]


def _milestones(caplog, name: str) -> list[str]:
  return [
      r.getMessage()
      for r in caplog.records
      if f"name={name}" in r.getMessage()
  ]


# --- what the columns of a row share ---------------------------------------


def test_a_planted_rank_dependence_reaches_the_rows(table, sampled):
  rows, _ = table
  source = _rank_correlation([r["distance"] for r in rows],
                             [r["fare"] for r in rows])
  assert source > 0.9
  # sdgx's copula was held to 0.75 on the same dependence.
  kept = _rank_correlation(sampled["distance"], sampled["fare"])
  assert kept == pytest.approx(source, abs=0.05)


def test_a_column_that_is_one_value_on_most_rows_keeps_its_tie(table, sampled):
  """A toll of zero on four rides in five: a randomised rank inside that
  run is noise a correlation cannot see through, and where sdgx's copula
  lost its pairs. Scored as one interval, the run keeps the tie."""
  rows, _ = table
  source = _rank_correlation([r["distance"] for r in rows],
                             [r["toll"] for r in rows])
  assert source > 0.5
  kept = _rank_correlation(sampled["distance"], sampled["toll"])
  assert kept == pytest.approx(source, abs=0.08)
  # The share of zero tolls is the profile's business, and unchanged.
  zero = float(np.mean(np.asarray(sampled["toll"]) == 0.0))
  assert zero == pytest.approx(
      float(np.mean([r["toll"] == 0.0 for r in rows])), abs=0.12)
  # Zero tolls go to the short rides, as in the source.
  distance = np.asarray(sampled["distance"])
  tolled = np.asarray(sampled["toll"]) > 0.0
  assert np.median(distance[tolled]) > 2 * np.median(distance[~tolled])


def test_a_category_with_no_order_follows_the_amount_it_bands(table, sampled):
  """`band` names the fare's third, and its first-seen order is not the
  fares'. Cut into the unit line in the order of the latent it explains
  best, it lands on the fares it names."""
  rows, profiles = table
  assert profiles["band"].kind is ColumnKind.CATEGORICAL
  fare = np.asarray(sampled["fare"])
  band = np.asarray(sampled["band"])
  mean = {name: float(fare[band == name].mean()) for name in _BANDS}
  assert mean["bronze"] < mean["silver"] < mean["gold"]
  right = ((band == "gold") == (fare > 14.0)) & (
      (band == "bronze") == (fare < 8.0))
  assert right.mean() > 0.85
  # Its own distribution is the profile's.
  for name in _BANDS:
    source = float(np.mean([r["band"] == name for r in rows]))
    assert float((band == name).mean()) == pytest.approx(source, abs=0.03)


def test_columns_null_together_stay_null_together(sampled):
  surcharge, fee = _is_null(sampled["surcharge"]), _is_null(sampled["fee"])
  tip = _is_null(sampled["tip"])
  # On every row, not on most: sdgx's copula was held to 99 in 100.
  assert (surcharge == fee).all()
  assert 0.17 < surcharge.mean() < 0.23
  assert 0.27 < tip.mean() < 0.33
  # The tip is NULL on its own rows.
  assert 0.3 < (surcharge != tip).mean() < 0.5


def test_a_nested_null_stays_nested(sampled):
  """A ride is rated only once it has ended: no row is rated and open."""
  ended, rated = ~_is_null(sampled["ended_at"]), ~_is_null(sampled["rated_at"])
  assert not (rated & ~ended).any()
  assert 0.17 < ended.mean() < 0.23
  assert 0.07 < rated.mean() < 0.13


def test_a_mostly_null_column_still_follows_what_it_depends_on(table, sampled):
  """An end present on one ride in five, within two days of the start: the
  pair is measured on the rows that hold both."""
  rows, _ = table
  both = [r for r in rows if r["ended_at"] is not None]
  source = _rank_correlation(
      _epoch([r["started_at"] for r in both]),
      _epoch([r["ended_at"] for r in both]))
  kept_rows = [i for i, v in enumerate(sampled["ended_at"]) if v is not None]
  kept = _rank_correlation(
      _epoch([sampled["started_at"][i] for i in kept_rows]),
      _epoch([sampled["ended_at"][i] for i in kept_rows]))
  assert source > 0.99
  assert kept > 0.95


def test_independent_columns_lose_all_of_it(table):
  """The contrast the backend exists for: the empirical backend's rows."""
  rows, profiles = table
  backend = EmpiricalBackend()
  backend.fit(rows, profiles)
  out = backend.sample_columns(4_000, np.random.default_rng(5))
  assert abs(_rank_correlation(out["distance"], out["fare"])) < 0.1
  assert abs(_rank_correlation(out["distance"], out["toll"])) < 0.1
  assert (_is_null(out["surcharge"]) != _is_null(out["fee"])).mean() > 0.2
  assert (~_is_null(out["rated_at"]) & _is_null(out["ended_at"])).any()


# --- the values are the profiles' -------------------------------------------


def test_the_values_are_the_profiles_not_the_models(table, sampled):
  """Every marginal is the empirical backend's: same support, same shape."""
  rows, profiles = table
  alone = EmpiricalBackend()
  alone.fit(rows, profiles)
  b = alone.sample_columns(6_000, np.random.default_rng(2))
  for name in ("distance", "fare"):
    qa = np.quantile(sampled[name], [0.25, 0.55, 0.75])
    qb = np.quantile(b[name], [0.25, 0.55, 0.75])
    assert np.allclose(qa, qb, rtol=0.08), name
    assert min(sampled[name]) >= profiles[name].minimum
    assert max(sampled[name]) <= profiles[name].maximum
  qa = np.quantile(_epoch(sampled["started_at"]), [0.1, 0.5, 0.9])
  qb = np.quantile(_epoch(b["started_at"]), [0.1, 0.5, 0.9])
  assert np.allclose(qa, qb, rtol=1e-3)
  assert set(sampled["currency"]) == {"USD"}
  # A column the backend reorders keeps its categories and their shares.
  assert set(sampled["band"]) == set(_BANDS)


def test_similarity_still_reshapes_a_category(table):
  rows, profiles = table
  backend = CopulaBackend()
  backend.fit(rows, profiles)
  mimic = backend.sample_columns(
      2_000, np.random.default_rng(1), temperature=0.0)
  # temperature 0 is the mode alone, as with the empirical backend.
  mode = max(_BANDS, key=[r["band"] for r in rows].count)
  assert set(mimic["band"]) == {mode}


def test_the_profiles_the_engine_holds_are_left_as_they_were(table):
  rows, profiles = table
  before = dict(profiles)
  backend = CopulaBackend()
  backend.fit(rows, profiles)
  assert profiles == before
  # The backend's own copy cuts the unit line in the fares' order.
  ordered = backend._profiles["band"].categories
  assert ordered in (("bronze", "silver", "gold"), ("gold", "silver", "bronze"))
  assert profiles["band"].categories != ordered


# --- one seed, one batch; plain data; no library extra ----------------------


def test_one_seed_gives_one_batch_from_any_fit_of_the_same_rows(table):
  rows, profiles = table

  def batch(seed):
    backend = CopulaBackend()
    backend.fit(rows, profiles)
    return backend.sample_columns(500, np.random.default_rng(seed))

  first = batch(9)
  assert first == batch(9)
  assert first != batch(10)
  assert set(first) == {
      name for name, p in profiles.items() if p.kind is not ColumnKind.FREE_TEXT
  }
  assert all(len(values) == 500 for values in first.values())


def test_a_fitted_backend_pickles(table):
  rows, profiles = table
  backend = CopulaBackend()
  backend.fit(rows, profiles)
  copy = pickle.loads(pickle.dumps(backend))
  assert copy.sample_columns(300, np.random.default_rng(4)) == (
      backend.sample_columns(300, np.random.default_rng(4)))


def test_the_backend_needs_no_library_extra(table, monkeypatch, caplog):
  """With sdgx and torch impossible to import, the fit runs and nothing
  falls back: the copula is this repository's own code."""
  rows, profiles = table
  for module in ("sdgx", "torch", "pandas"):
    monkeypatch.setitem(sys.modules, module, None)
  backend = CopulaBackend()
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    backend.fit(rows, profiles)
    backend.sample_columns(100, np.random.default_rng(0))
  assert not backend.used_fallback and backend.describe() == "copula"
  assert not _milestones(caplog, "b2_backend_fallback")
  (line,) = _milestones(caplog, "b2_backend_fitted")
  # Three states of (ended, rated), times the block, times the tip.
  assert "backend=copula" in line and "null_patterns=12" in line


# --- nothing to couple -------------------------------------------------------


def test_a_table_with_nothing_to_couple_is_generated_as_empirical(caplog):
  schema = TableSchema.model_validate({
      **_SCHEMA, "schema": _SCHEMA["schema"][:2]
  })
  rows = [{"ride_id": i, "distance": 1.0} for i in range(200)]
  profiles = profile_table(schema, rows)
  backend = CopulaBackend()
  with caplog.at_level(logging.WARNING, logger="sdfb.milestone"):
    backend.fit(rows, profiles)
  assert backend.used_fallback
  assert backend.describe() == "copula_fallback_empirical"
  (line,) = _milestones(caplog, "b2_backend_fallback")
  assert "reason=nothing_to_couple" in line
  alone = EmpiricalBackend()
  alone.fit(rows, profiles)
  assert backend.sample_columns(50, np.random.default_rng(4)) == (
      alone.sample_columns(50, np.random.default_rng(4)))


def test_too_few_rows_to_measure_a_pair_on_fall_back_too(caplog):
  rows = _rides(20)
  profiles = profile_table(TableSchema.model_validate(_SCHEMA), rows)
  backend = CopulaBackend()
  with caplog.at_level(logging.WARNING, logger="sdfb.milestone"):
    backend.fit(rows, profiles)
  assert backend.used_fallback
  assert len(_milestones(caplog, "b2_backend_fallback")) == 1


# --- the engine --------------------------------------------------------------


def _ctx(rows, digest: str = "rides-copula", **update) -> GenerationContext:
  ctx = GenerationContext(
      table_schema=TableSchema.model_validate(_SCHEMA),
      reference_rows=rows,
      reference_digest=digest,
      pipeline_run_id="b2-copula-run",
  )
  return ctx.model_copy(update=update) if update else ctx


def _config(backend: str):
  values = parse_config_text(
      f"config_version: 1\ngeneration:\n  b2_backend: {backend}\n",
      source="test")
  return resolve({"run_id": "r"}, values).config


def _generate(engine: B2LibraryEngine, n: int = 600, seed: int = 3):
  cfg = GenerationConfig(seed=seed, similarity=0.5, batch_size=n)
  return [r.model_dump() for r in engine.generate_batch(n, cfg)]


def test_the_engine_samples_through_the_copula(caplog):
  engine = B2LibraryEngine(backend="copula")
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    engine.setup(FakeModelClient(responses=[]), _ctx(_rides(600)))
  assert isinstance(engine._backend, CopulaBackend)
  (plan,) = _milestones(caplog, "generation_plan")
  assert "backend=copula" in plan
  rows = _generate(engine)
  assert len(rows) == 600
  assert _rank_correlation([r["distance"] for r in rows],
                           [r["fare"] for r in rows]) > 0.85
  assert all((r["surcharge"] is None) == (r["fee"] is None) for r in rows)
  # One seed, one batch; and the fitted engine crosses a pickle.
  assert _generate(engine) == rows
  assert _generate(pickle.loads(pickle.dumps(engine))) == rows


def test_the_engine_reads_the_backend_from_the_configuration():
  engine = B2LibraryEngine()
  engine.setup(
      FakeModelClient(responses=[]),
      _ctx(_rides(300), generator_config=_config("copula")))
  assert isinstance(engine._backend, CopulaBackend)


def test_the_engine_keeps_its_keys_out_of_the_model(monkeypatch):
  seen: dict = {}
  init = CopulaBackend.__init__

  def _spy(self, *, skip=(), drawn_only=()):
    seen["skip"] = set(skip)
    init(self, skip=skip, drawn_only=drawn_only)

  monkeypatch.setattr(CopulaBackend, "__init__", _spy)
  rows = _rides(300)
  ctx = _ctx(
      rows,
      digest="rides-copula-keys",
      fk_key_pools=({
          "cols": ["ride_id"],
          "keys": [[i] for i in range(50)],
      },))
  engine = B2LibraryEngine(backend="copula")
  engine.setup(FakeModelClient(responses=[]), ctx)
  assert seen["skip"] == {"ride_id"}
  assert "ride_id" not in engine._backend._value_latent


def test_the_pool_branch_fits_no_model(monkeypatch, caplog):
  """The pool branch never samples a row: no fit there, and the plan line
  is left to the engine that samples."""
  fits = []
  fit = CopulaBackend.fit
  monkeypatch.setattr(CopulaBackend, "fit",
                      lambda self, *args: fits.append(1) or fit(self, *args))
  rows = _rides(400)
  ctx = _ctx(rows, digest="rides-copula-pool-branch")
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    pools = B2LibraryEngine(backend="copula")
    pools.setup(
        FakeModelClient(responses=[]),
        ctx.model_copy(update={"pool_branch": True}))
    assert isinstance(pools._backend, EmpiricalBackend)
    assert not fits and not _milestones(caplog, "generation_plan")
    sampling = B2LibraryEngine(backend="copula")
    sampling.setup(FakeModelClient(responses=[]), ctx)
  assert fits == [1]
  (plan,) = _milestones(caplog, "generation_plan")
  assert "backend=copula" in plan


def test_sdgx_copula_still_selects_the_copula_and_says_it_was_renamed(
    monkeypatch, caplog):
  """`sdgx_copula` named sdgx's Gaussian copula. A file that still says so
  gets this repository's, and one warning per process."""
  monkeypatch.setattr(b2_engine, "_RENAMED_SAID", set())
  config = _config("sdgx_copula")
  assert config.generation.b2_backend == "sdgx_copula"
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    for digest in ("rides-renamed-a", "rides-renamed-b"):
      engine = B2LibraryEngine()
      engine.setup(
          FakeModelClient(responses=[]),
          _ctx(_rides(300), digest=digest, generator_config=config))
      assert isinstance(engine._backend, CopulaBackend)
  (line,) = _milestones(caplog, "b2_backend_renamed")
  assert "asked=sdgx_copula" in line and "backend=copula" in line
  record = next(r for r in caplog.records if "b2_backend_renamed" in r.message)
  assert record.levelno == logging.WARNING
  assert all("backend=copula" in plan
             for plan in _milestones(caplog, "generation_plan"))


def test_an_unknown_backend_is_refused():
  engine = B2LibraryEngine(backend="tvae")
  with pytest.raises(ValueError, match="unknown b2 backend"):
    engine.setup(FakeModelClient(responses=[]), _ctx(_rides(100)))


# --- the rules of a row (ADR 0048 D3, on b2's profiles) ----------------------

_TRIP_ROWS = 3_000
_ZONES = {
    f"Z{i:02d}": ("north", "south", "east", "west")[i % 4] for i in range(12)
}
_TRIPS_SCHEMA = {
    "table_info": {
        "table_id": "demo.trips"
    },
    "schema": [
        _col("trip_id", "INT64"),
        _col("ticket", "INT64"),
        _col("opened", "TIMESTAMP"),
        _col("closed", "TIMESTAMP", "NULLABLE"),
        _col("month", "INT64"),
        {
            **_col("fare", "NUMERIC"), "precision": 12,
            "scale": 2
        },
        {
            **_col("tip", "NUMERIC"), "precision": 12,
            "scale": 2
        },
        {
            **_col("total", "NUMERIC"), "precision": 12,
            "scale": 2
        },
        _col("zone", "STRING"),
        _col("area", "STRING"),
    ],
}
_RESTS = {Decimal("0.00"), Decimal("2.50")}


def _trips(n: int = _TRIP_ROWS) -> list[dict]:
  """Invented trips that obey four rules: a trip closes minutes after it
  opens (when it has closed at all); `month` is the month it opened in; the
  total is the fare, the tip and a surcharge no column carries; a zone lies
  in one area. And a ticket number just above the trip's own."""
  rng = np.random.default_rng(17)
  start = datetime(2025, 1, 10, tzinfo=UTC)
  codes = list(_ZONES)
  rows = []
  for i in range(n):
    opened = start + timedelta(seconds=float(rng.uniform(0, 80 * 86_400)))
    fare = Decimal(f"{3.0 + rng.gamma(2.0, 6.0):.2f}")
    tip = (fare * Decimal(f"{rng.uniform(0.0, 0.3):.2f}")).quantize(
        Decimal("0.01"))
    surcharge = Decimal("2.50") if rng.random() < 0.6 else Decimal("0.00")
    zone = codes[min(int(rng.exponential(3.0)), len(codes) - 1)]
    rows.append({
        "trip_id":
            50_000 + 7 * i,
        "ticket":
            50_000 + 7 * i + int(rng.integers(0, 4)),
        "opened":
            opened,
        "closed":
            None if rng.random() < 0.05 else opened +
            timedelta(seconds=60 + float(rng.gamma(2.0, 400.0))),
        "month":
            opened.month,
        "fare":
            fare,
        "tip":
            tip,
        "total":
            fare + tip + surcharge,
        "zone":
            zone,
        "area":
            _ZONES[zone],
    })
  return rows


def _trips_ctx(digest: str, **update) -> GenerationContext:
  ctx = GenerationContext(
      table_schema=TableSchema.model_validate(_TRIPS_SCHEMA),
      reference_rows=_trips(),
      reference_digest=digest,
      pipeline_run_id="b2-rules-run",
  )
  return ctx.model_copy(update=update) if update else ctx


def _broken(rows: list[dict]) -> dict[str, float]:
  """The share of rows that break each rule, among those it applies to."""
  closed = [r for r in rows if r["closed"] is not None]
  return {
      "order":
          float(np.mean([r["closed"] < r["opened"] for r in closed])),
      "sum":
          float(
              np.mean([
                  r["total"] - r["fare"] - r["tip"] not in _RESTS for r in rows
              ])),
      "month":
          float(np.mean([r["month"] != r["opened"].month for r in rows])),
      "area":
          float(np.mean([r["area"] != _ZONES[r["zone"]] for r in rows])),
  }


@pytest.fixture(scope="module")
def ruled():
  engine = B2LibraryEngine(backend="copula")
  engine.setup(FakeModelClient(responses=[]), _trips_ctx("trips-rules"))
  return engine, _generate(engine, n=2_000)


def test_the_source_obeys_its_rules_and_independent_columns_break_them():
  """What the rules are worth: drawn on its own, each column is right and
  each row is wrong."""
  assert not any(_broken(_trips()).values())
  engine = B2LibraryEngine(backend="empirical")
  engine.setup(FakeModelClient(responses=[]), _trips_ctx("trips-no-rules"))
  broken = _broken(_generate(engine, n=2_000))
  assert broken["order"] > 0.3
  assert broken["sum"] > 0.9
  assert broken["month"] > 0.3
  assert broken["area"] > 0.3


def test_the_rules_are_read_off_the_reference_rows(ruled, caplog):
  engine, _ = ruled
  found = {r.target: (r.kind, r.sources) for r in engine._backend._relations}
  assert found == {
      "closed": ("lag", ("opened",)),
      "month": ("calendar_part", ("opened",)),
      "total": ("sum", ("fare", "tip")),
      "area": ("determines", ("zone",)),
      "ticket": ("lag", ("trip_id",)),
  }
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    again = B2LibraryEngine(backend="copula")
    again.setup(FakeModelClient(responses=[]), _trips_ctx("trips-rules-log"))
  (line,) = _milestones(caplog, "b2_backend_fitted")
  assert "relations=5" in line and "relations_lag=2" in line
  assert "closed<-lag(opened)" in line and "total<-sum(fare+tip)" in line


def test_an_instant_lands_after_the_one_it_follows(ruled):
  _, rows = ruled
  assert _broken(rows)["order"] == 0.0
  # The gap is drawn from the observed gaps: minutes, as in the source.
  gaps = [(r["closed"] - r["opened"]).total_seconds()
          for r in rows
          if r["closed"] is not None]
  source = [(r["closed"] - r["opened"]).total_seconds()
            for r in _trips()
            if r["closed"] is not None]
  assert np.quantile(gaps, [0.25, 0.5, 0.75]) == pytest.approx(
      np.quantile(source, [0.25, 0.5, 0.75]), rel=0.1)
  # A derived column keeps its own NULLs.
  share = float(np.mean([r["closed"] is None for r in rows]))
  assert 0.03 < share < 0.07


def test_a_total_is_the_sum_of_its_parts(ruled):
  """To the cent: the parts are summed as they land, quantized."""
  _, rows = ruled
  assert _broken(rows)["sum"] < 0.01
  rests = [r["total"] - r["fare"] - r["tip"] for r in rows]
  surcharged = float(np.mean([rest == Decimal("2.50") for rest in rests]))
  assert 0.55 < surcharged < 0.65


def test_a_calendar_part_is_read_off_its_instant(ruled):
  _, rows = ruled
  assert _broken(rows)["month"] == 0.0
  assert {r["month"] for r in rows} == {1, 2, 3}


def test_a_code_fixes_its_label(ruled):
  _, rows = ruled
  assert _broken(rows)["area"] == 0.0
  assert {r["area"] for r in rows} == set(_ZONES.values())


def test_a_column_the_engine_must_draw_is_never_computed():
  """An identity column keeps its draw: a rule that would write it is
  dropped, and the rules that read it stay."""
  engine = B2LibraryEngine(backend="copula")
  engine.setup(
      FakeModelClient(responses=[]),
      _trips_ctx("trips-identity", identity_columns=("ticket",)))
  targets = {r.target for r in engine._backend._relations}
  assert "ticket" not in targets and "closed" in targets


def test_the_rules_keep_one_seed_one_batch_and_cross_a_pickle(ruled):
  engine, rows = ruled
  assert _generate(engine, n=2_000) == rows
  assert _generate(pickle.loads(pickle.dumps(engine)), n=2_000) == rows
  assert _generate(engine, n=2_000, seed=4) != rows
