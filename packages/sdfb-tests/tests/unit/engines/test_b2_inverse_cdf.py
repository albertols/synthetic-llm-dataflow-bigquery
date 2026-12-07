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
"""B.2 inverse-CDF sampling through the whole sorted sample (ADR 0022,
ADR 0049 revised 2026-12-06).

Uniform-in-range flattened every skewed marginal: a 90/10 heavy-tailed
column landed ~99% of its draws above the true p90. Eleven deciles kept the
coarse shape and flattened everything inside a decile: a spike at zero, a
run of round fares, the top tenth of a long tail. b2 now draws through
every observed value, as b1 does (``sdfb_core.engines.empirical_cdf``),
under every backend; an instant a few rows share is moved off itself.

Design: docs/DESIGN.md §2 Engines; §5 Fidelity
(ADR 0022, 0049).
"""

# Test module: pytest fixtures and white-box access are intentional.
# pylint: disable=protected-access

import pickle
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pytest
from sdfb_core.contracts.schema import TableSchema
from sdfb_core.engines.b2_library.backends import EmpiricalBackend
from sdfb_core.engines.b2_library.copula_backend import CopulaBackend
from sdfb_core.engines.b2_library.fidelity import (
    ColumnKind,
    profile_column,
    profile_table,
)


def _field(type_: str):
  return TableSchema.model_validate({
      "table_info": {
          "table_id": "p.d.t"
      },
      "schema": [{
          "name": "C",
          "type": type_,
          "mode": "NULLABLE"
      }],
  }).columns[0]


def _two_columns() -> TableSchema:
  return TableSchema.model_validate({
      "table_info": {
          "table_id": "p.d.t"
      },
      "schema": [{
          "name": "C",
          "type": "TIMESTAMP",
          "mode": "REQUIRED"
      }, {
          "name": "D",
          "type": "FLOAT64",
          "mode": "REQUIRED"
      }],
  })


def _draw(prof, n: int, seed: int) -> list:
  return [
      v for v in EmpiricalBackend.sample_column(
          prof, n, np.random.default_rng(seed), 0.5) if v is not None
  ]


def test_numeric_profile_carries_its_whole_sorted_sample():
  values = [float(v) for v in range(101)]
  rows = [{"C": v} for v in reversed(values)]
  prof = profile_column(_field("FLOAT64"), rows)
  assert prof.quantiles == tuple(values)
  assert prof.ordered.tolist() == values
  # Built once per profile: every batch reads the same array.
  assert prof.ordered is prof.ordered


def test_skewed_numeric_marginal_survives_sampling():
  # 90% of mass in [0, 10], 10% at 1000. Uniform over [0, 1000] would put
  # ~1% of draws at or below 10; the empirical CDF puts ~90% there.
  rows = [{"C": float(i % 11)} for i in range(900)]
  rows += [{"C": 1000.0}] * 100
  prof = profile_column(_field("FLOAT64"), rows)
  nums = _draw(prof, 2000, 7)
  low = sum(1 for v in nums if v <= 10.0) / len(nums)
  assert 0.85 <= low <= 0.95, f"low-mass fraction {low} lost the skew"
  assert min(nums) >= 0.0 and max(nums) <= 1000.0


def test_a_spike_and_the_top_of_a_long_tail_survive():
  """A quarter of the rows hold zero and the rest a long tail. The draws
    hold zero on a quarter of the rows and reach the sample's 99th
    percentile; eleven deciles held zero on a fifth and drew the top tenth
    on a straight line from the 90th percentile to the maximum."""
  tail = np.random.default_rng(5).lognormal(3.0, 1.2, size=7_500)
  rows = [{"C": 0.0}] * 2_500 + [{"C": float(v)} for v in tail]
  prof = profile_column(_field("FLOAT64"), rows)
  nums = np.asarray(_draw(prof, 40_000, 9))
  sample = np.asarray(prof.quantiles)
  assert np.mean(nums == 0.0) == pytest.approx(0.25, abs=0.01)
  p99 = float(np.quantile(sample, 0.99))
  assert float(np.quantile(nums, 0.99)) == pytest.approx(p99, rel=0.05)
  deciles = sample[np.round(np.arange(11) * (sample.size - 1) / 10).astype(int)]
  coarse = np.interp(
      np.random.default_rng(9).random(40_000), np.linspace(0.0, 1.0, 11),
      deciles)
  assert np.mean(coarse == 0.0) < 0.21
  assert float(np.quantile(coarse, 0.99)) > 1.5 * p99


def test_round_amounts_stay_round():
  """Most fares are whole: forty whole amounts on twenty rows each, and 200
    rows of cents. A value k of m sorted rows share is drawn exactly on
    (k - 1) / (m - 1) of the draws, so 760 / 999 of them are whole. Through
    eleven deciles almost none were."""
  amounts = [float(5 + i % 40) for i in range(800)]
  amounts += [5.0 + (i % 400) * 0.1 + 0.05 for i in range(200)]
  rows = [{"C": v} for v in amounts]
  prof = profile_column(_field("FLOAT64"), rows)
  nums = np.asarray(_draw(prof, 20_000, 4))
  assert np.mean(nums == np.round(nums)) == pytest.approx(
      40 * 19 / 999, abs=0.02)
  sample = np.asarray(prof.quantiles)
  deciles = sample[np.round(np.arange(11) * (sample.size - 1) / 10).astype(int)]
  coarse = np.interp(
      np.random.default_rng(4).random(20_000), np.linspace(0.0, 1.0, 11),
      deciles)
  assert np.mean(coarse == np.round(coarse)) < 0.05


def test_integer_rounding_still_applies():
  rows = [{"C": i} for i in range(200)]
  prof = profile_column(_field("INT64"), rows)
  draws = EmpiricalBackend.sample_column(prof, 100, np.random.default_rng(3),
                                         0.5)
  assert all(isinstance(v, int) for v in draws if v is not None)


def test_similarity_does_not_shape_a_number():
  """`similarity` is a categorical temperature in b2; a number's draw does
    not read it."""
  rows = [{"C": float(i * i)} for i in range(300)]
  prof = profile_column(_field("FLOAT64"), rows)
  hot = EmpiricalBackend.sample_column(prof, 500, np.random.default_rng(1), 2.0)
  cold = EmpiricalBackend.sample_column(prof, 500, np.random.default_rng(1),
                                        0.0)
  assert hot == cold


def test_temporal_burst_density_survives_sampling():
  # 28 June days carry 10 rows each; 20 January days carry 1 each →
  # 48 distinct (> the 20-category enum cap → TEMPORAL). ~93% of the
  # mass is June; uniform over Jan..June would spread it evenly.
  rows = [{
      "C": date(2026, 6, 1 + (i % 28))
  } for i in range(280)] + [{
      "C": date(2026, 1, 2 + i)
  } for i in range(20)]
  prof = profile_column(_field("DATE"), rows)
  assert prof.kind is ColumnKind.TEMPORAL
  assert len(prof.quantiles) == 300
  dates = _draw(prof, 1000, 11)
  june = sum(1 for d in dates if d.month >= 5) / len(dates)
  assert june == pytest.approx(280 / 300, abs=0.03)


def _instants() -> tuple[list[dict], datetime, datetime]:
  """2,000 invented timestamps over two months, one instant two rows share
    and one a load job stamped on 300 rows."""
  start = datetime(2026, 3, 1, tzinfo=UTC)
  rng = np.random.default_rng(17)
  rows = [{
      "C": start + timedelta(seconds=float(s))
  } for s in rng.uniform(0, 60 * 86_400, size=2_000)]
  twice = datetime(2026, 3, 20, 9, 30, 15, tzinfo=UTC)
  stamp = datetime(2026, 4, 1, tzinfo=UTC)
  for row in rows[:2]:
    row["C"] = twice
  for row in rows[100:400]:
    row["C"] = stamp
  return rows, twice, stamp


@pytest.mark.parametrize("backend", ["empirical", "copula"])
def test_an_instant_a_few_rows_share_never_lands_and_a_stamp_does(backend):
  """Inverse transform is flat between two equal instants: one two rows
    share is moved to its neighbourhood, one many rows share is nobody's
    own and lands at its share. The same under every backend."""
  rows, twice, stamp = _instants()
  # A second column that follows the first, so the copula has a pair.
  for row in rows:
    row["D"] = float(row["C"].timestamp() // 86_400 % 30)
  profiles = profile_table(_two_columns(), rows)
  prof = profiles["C"]
  if backend == "empirical":
    drawn = _draw(prof, 20_000, 3)
  else:
    copula = CopulaBackend()
    copula.fit(rows, profiles)
    assert copula.describe() == "copula"
    drawn = [
        v for v in copula.sample_columns(20_000, np.random.default_rng(3))["C"]
        if v is not None
    ]
  assert twice not in drawn
  assert sum(d == stamp for d in drawn) / len(drawn) == pytest.approx(
      300 / 2_000, abs=0.01)
  assert any(abs((d - twice).total_seconds()) < 3_600 for d in drawn)
  assert all(prof.minimum <= d.timestamp() <= prof.maximum for d in drawn)


def test_a_fitted_profile_pickles_with_its_arrays():
  rows, _, _ = _instants()
  prof = profile_column(_field("TIMESTAMP"), rows)
  _ = prof.ordered, prof.rare_ties
  again = pickle.loads(pickle.dumps(prof))
  assert again == prof
  assert again.ordered.tolist() == prof.ordered.tolist()
  assert _draw(again, 50, 8) == _draw(prof, 50, 8)
