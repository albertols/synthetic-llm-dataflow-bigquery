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
"""The marginal both engines draw numbers and instants from
(`sdfb_core.engines.empirical_cdf`): inverse transform through the whole
sorted sample, and an instant a few rows share moved off itself.

b1_rag and b2_library call the same two functions; the last tests pin that
the two engines turn the same uniforms into the same numbers.
"""

# Test module: white-box access is intentional.
# pylint: disable=protected-access

from __future__ import annotations

import numpy as np
import pytest
from sdfb_core.contracts.schema import TableSchema
from sdfb_core.engines.b1_rag._fidelity import ColumnSampler
from sdfb_core.engines.b1_rag.profile import profile_columns
from sdfb_core.engines.b2_library.backends import EmpiricalBackend
from sdfb_core.engines.b2_library.fidelity import profile_table
from sdfb_core.engines.empirical_cdf import TIE_KEEP, RareTies, inverse_cdf


def test_the_grid_points_are_the_order_statistics_and_between_is_linear():
  ordered = np.asarray([1.0, 2.0, 4.0, 8.0, 16.0])
  assert inverse_cdf(np.asarray([0.0, 0.25, 0.5, 0.75, 1.0]),
                     ordered).tolist() == [1.0, 2.0, 4.0, 8.0, 16.0]
  assert inverse_cdf(np.asarray([0.125, 0.875]),
                     ordered).tolist() == [1.5, 12.0]


def test_one_value_is_every_draw():
  assert inverse_cdf(np.asarray([0.0, 0.3, 1.0]),
                     np.asarray([7.0])).tolist() == [7.0, 7.0, 7.0]


def test_a_value_k_rows_share_is_drawn_on_its_share_of_the_draws():
  ordered = np.sort(np.concatenate([np.full(25, 3.0), np.arange(75.0) + 10]))
  drawn = inverse_cdf(np.random.default_rng(1).random(50_000), ordered)
  assert np.mean(drawn == 3.0) == pytest.approx(24 / 99, abs=0.01)


def test_rare_ties_are_the_values_two_to_nine_rows_share():
  ordered = np.sort(
      np.concatenate([[1.0], [2.0] * 2, [3.0] * (TIE_KEEP - 1),
                      [4.0] * TIE_KEEP, [5.0]]))
  ties = RareTies(ordered)
  assert ties.distinct.tolist() == [1.0, 2.0, 3.0, 4.0, 5.0]
  assert ties.rare.tolist() == [2.0, 3.0]


def test_a_rare_tie_is_moved_between_its_neighbours_midpoints():
  ties = RareTies(np.asarray([0.0, 10.0, 10.0, 20.0, 30.0]))
  drawn = np.asarray([10.0] * 1_000 + [25.0, 30.0])
  moved = ties.spread(np.random.default_rng(2), drawn)
  assert not np.any(moved[:1_000] == 10.0)
  assert moved[:1_000].min() >= 5.0 and moved[:1_000].max() <= 15.0
  assert moved[1_000:].tolist() == [25.0, 30.0]
  assert drawn[0] == 10.0  # the caller's array is left as it was


def test_without_a_rare_tie_the_generator_is_not_read():
  ties = RareTies(np.asarray([0.0, 1.0, 2.0] + [3.0] * TIE_KEEP))
  rng = np.random.default_rng(3)
  before = rng.bit_generator.state
  drawn = np.asarray([3.0, 0.5])
  assert ties.spread(rng, drawn) is drawn
  assert rng.bit_generator.state == before


# --- one marginal, two engines ---------------------------------------------


def _schema(kind: str) -> TableSchema:
  return TableSchema.model_validate({
      "table_info": {
          "table_id": "p.d.t"
      },
      "schema": [{
          "name": "C",
          "type": kind,
          "mode": "REQUIRED"
      }],
  })


def test_both_engines_turn_the_same_uniforms_into_the_same_numbers():
  values = np.random.default_rng(4).lognormal(2.0, 0.8, size=500).tolist()
  rows = [{"C": v} for v in values]
  u = np.random.default_rng(5).random(1_000)
  b1 = ColumnSampler(profile_columns(_schema("FLOAT64"), rows)["C"])
  b2 = profile_table(_schema("FLOAT64"), rows)["C"]
  from_b1 = b1.sample_coupled(np, np.random.default_rng(6), 1_000, 0.5, u=u)
  from_b2 = EmpiricalBackend.sample_column(
      b2, 1_000, np.random.default_rng(6), 0.5, u=u)
  assert from_b1 == from_b2
  assert from_b2 == inverse_cdf(u, np.sort(values)).tolist()


def test_b1s_own_numeric_draw_is_the_shared_one():
  """The independent draw b1 has always made: the generator's uniforms
    through the sorted sample, unchanged by the move."""
  values = [float(i * i % 97) + 0.5 for i in range(300)]
  sampler = ColumnSampler(
      profile_columns(_schema("FLOAT64"), [{
          "C": v
      } for v in values])["C"])
  drawn = sampler.sample_numpy(np.random.default_rng(7), 200, 0.5)
  expected = inverse_cdf(np.random.default_rng(7).random(200), np.sort(values))
  assert drawn == expected.tolist()
