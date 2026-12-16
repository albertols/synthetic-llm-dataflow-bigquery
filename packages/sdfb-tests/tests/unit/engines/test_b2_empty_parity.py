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
"""B.2 profiler: empty_fraction + empties leave the text_pool (Task 5)."""

import pytest
from sdfb_core.contracts.schema import FieldSchema
from sdfb_core.engines.b2_library.fidelity import ColumnKind, profile_column


def _field(name: str = "NOTES") -> FieldSchema:
  return FieldSchema.model_validate({
      "name": name,
      "type": "STRING",
      "mode": "NULLABLE"
  })


def test_mostly_empty_freetext_column():
  rows = [{
      "NOTES": ""
  } for _ in range(90)] + [{
      "NOTES": f"REF {i:04d} SETTLED PAYMENT ORDER"
  } for i in range(60)]
  prof = profile_column(_field(), rows)
  assert prof.kind is ColumnKind.FREE_TEXT
  assert prof.empty_fraction == pytest.approx(90 / 150)
  assert "" not in prof.text_pool
  assert prof.shape_mix is not None


def test_null_and_empty_are_separate_fractions():
  rows = ([{
      "NOTES": None
  } for _ in range(20)] + [{
      "NOTES": ""
  } for _ in range(30)] + [{
      "NOTES": f"LONG DESCRIPTION VALUE NUMBER {i:03d}"
  } for i in range(55)])
  prof = profile_column(_field(), rows)
  assert prof.null_fraction == pytest.approx(20 / 105)
  assert prof.empty_fraction == pytest.approx(30 / 105)


def test_all_empty_column_routes_constant_empty():
  prof = profile_column(_field(), [{"NOTES": ""} for _ in range(40)])
  assert prof.kind is ColumnKind.CONSTANT
  assert prof.constant_value == ""


def test_categorical_keeps_empties_in_categories():
  rows = ([{
      "CODE": ""
  } for _ in range(50)] + [{
      "CODE": "A"
  } for _ in range(25)] + [{
      "CODE": "B"
  } for _ in range(25)])
  prof = profile_column(_field("CODE"), rows)
  assert prof.kind is ColumnKind.CATEGORICAL
  assert "" in prof.categories
  assert prof.empty_fraction == 0.0


def test_one_value_and_empties_is_two_states_not_a_constant():
  # A flag that is `Y` or nothing. Called a constant, it landed `Y` in every
  # row of a column that is empty in 99.9 % of the source (2026-12-15).
  rows = [{"CODE": ""} for _ in range(995)] + [{"CODE": "Y"} for _ in range(5)]
  prof = profile_column(_field("CODE"), rows)
  assert prof.kind is ColumnKind.CATEGORICAL
  assert dict(zip(prof.categories, prof.weights,
                  strict=True)) == pytest.approx({
                      "": 0.995,
                      "Y": 0.005
                  })


def test_one_value_and_nulls_stays_a_constant_with_its_null_share():
  # NULL is not an empty string: the profile keeps the one value and how
  # often the column holds nothing, as before.
  rows = [{
      "CODE": None
  } for _ in range(995)] + [{
      "CODE": "Y"
  } for _ in range(5)]
  prof = profile_column(_field("CODE"), rows)
  assert prof.kind is ColumnKind.CONSTANT and prof.constant_value == "Y"
  assert prof.null_fraction == pytest.approx(0.995)
