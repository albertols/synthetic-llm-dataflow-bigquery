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
"""`b4_great.serialise`: rows as sentences and back (ADR 0053).

Pure Python: these tests run everywhere, with no torch. Every row here is
invented.

Design: docs/DESIGN.md §2 Engines
(ADR 0053).
"""

# Test module: pytest fixtures are intentional.
# pylint: disable=redefined-outer-name

from __future__ import annotations

import random
import subprocess
import sys
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

import pytest
from sdfb_core.contracts import TableSchema
from sdfb_core.engines.b2_library.fidelity import profile_table
from sdfb_core.engines.b4_great import serialise
from sdfb_core.engines.b4_great.serialise import (encode_row, parse_sentence,
                                                  plan_columns)

_SCHEMA = TableSchema.model_validate({
    "table_info": {
        "table_id": "p.d.shipments"
    },
    "schema": [
        {
            "name": "shipment_id",
            "type": "INT64",
            "mode": "REQUIRED"
        },
        {
            "name": "carrier",
            "type": "STRING",
            "mode": "REQUIRED"
        },
        {
            "name": "weight_kg",
            "type": "FLOAT64",
            "mode": "NULLABLE"
        },
        {
            "name": "fee",
            "type": "NUMERIC",
            "mode": "NULLABLE",
            "precision": 10,
            "scale": 2
        },
        {
            "name": "parcels",
            "type": "INT64",
            "mode": "REQUIRED"
        },
        {
            "name": "shipped_at",
            "type": "TIMESTAMP",
            "mode": "REQUIRED"
        },
        {
            "name": "packed_at",
            "type": "DATETIME",
            "mode": "REQUIRED"
        },
        {
            "name": "due_on",
            "type": "DATE",
            "mode": "NULLABLE"
        },
        {
            "name": "cutoff",
            "type": "TIME",
            "mode": "REQUIRED"
        },
        {
            "name": "booked_at",
            "type": "STRING",
            "mode": "REQUIRED"
        },
        {
            "name": "fragile",
            "type": "BOOL",
            "mode": "REQUIRED"
        },
        {
            "name": "depot",
            "type": "STRING",
            "mode": "REQUIRED"
        },
        {
            "name": "note",
            "type": "STRING",
            "mode": "NULLABLE"
        },
        {
            "name": "tags",
            "type": "STRING",
            "mode": "REPEATED"
        },
    ],
    "primary_keys": ["shipment_id"],
})


def _rows(count: int = 200) -> list[dict]:
  rng = random.Random(1)
  start = datetime(2026, 1, 1, tzinfo=UTC)
  rows = []
  for i in range(count):
    moment = start + timedelta(seconds=rng.randint(0, 86_400 * 200))
    rows.append({
        "shipment_id":
            i,
        # One value holds the pair separator.
        "carrier":
            rng.choice(["north", "south", "east, west", ""]),
        "weight_kg":
            None if i % 10 == 0 else round(rng.uniform(0.1, 40), 3),
        "fee":
            Decimal(rng.randint(100, 9_999)) / 100,
        "parcels":
            rng.randint(1, 9),
        "shipped_at":
            moment,
        "packed_at":
            moment.replace(tzinfo=None) - timedelta(hours=3),
        "due_on":
            None if i % 7 == 0 else date(2026, 2, 1) +
            timedelta(days=rng.randint(0, 200)),
        "cutoff":
            time(rng.randint(0, 23), rng.randint(0, 59), 30),
        "booked_at":
            (moment - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "fragile":
            rng.random() < 0.3,
        "depot":
            "hub",
        "note":
            f"leave parcel {i} at door {rng.random()}",
        "tags": ["a", "b"],
    })
  return rows


@pytest.fixture(scope="module")
def plan():
  rows = _rows()
  codecs, fallback = plan_columns(_SCHEMA, profile_table(_SCHEMA, rows),
                                  {"shipment_id"})
  return rows, codecs, fallback


def test_the_model_writes_the_columns_a_distribution_would_sample(plan):
  """Keys, free text, constants and nested columns stay with B.2, and none
    of them is a fallback: only a column B.2 would sample is one."""
  _, codecs, fallback = plan
  assert [(c.name, c.kind) for c in codecs] == [
      ("carrier", "categorical"),
      ("weight_kg", "float"),
      ("fee", "decimal"),
      ("parcels", "integer"),
      ("shipped_at", "temporal"),
      ("packed_at", "temporal"),
      ("due_on", "temporal"),
      ("cutoff", "temporal"),
      ("booked_at", "temporal"),
      ("fragile", "categorical"),
  ]
  assert not fallback


def test_every_reference_row_reads_back_as_it_was_written(plan):
  rows, codecs, _ = plan
  by_name = {c.name: c for c in codecs}
  rng = random.Random(2)
  for row in rows:
    order = list(codecs)
    rng.shuffle(order)
    sentence = encode_row(row, order)
    assert sentence is not None
    typed, reason = parse_sentence(sentence, by_name)
    assert reason == "", (reason, sentence)
    assert typed is not None
    for name, value in typed.items():
      expected = row[name]
      if name in ("shipped_at", "packed_at", "cutoff"):
        expected = expected.replace(microsecond=0)
      if name == "weight_kg" and expected is not None:
        assert value == pytest.approx(expected)
      else:
        assert value == expected, name
        assert type(value) is type(expected), name


def test_a_sentence_is_one_pair_per_column_in_the_given_order(plan):
  rows, codecs, _ = plan
  two = [c for c in codecs if c.name in ("parcels", "fragile")]
  row = {**rows[0], "parcels": 4, "fragile": True}
  assert encode_row(row, two) == "parcels is 4, fragile is True"
  assert encode_row(row, two[::-1]) == "fragile is True, parcels is 4"


def test_null_and_empty_have_their_own_spelling(plan):
  rows, codecs, _ = plan
  by_name = {c.name: c for c in codecs}
  assert by_name["due_on"].encode(None) == "None"
  assert by_name["due_on"].decode("None") == (None, "")
  assert by_name["carrier"].encode("") == "(empty)"
  assert by_name["carrier"].decode("(empty)") == ("", "")
  # A REQUIRED column cannot write a NULL: the row is no training example.
  assert by_name["parcels"].encode(None) is None
  assert encode_row({**rows[0], "parcels": None}, codecs) is None


_GOOD = {
    "carrier": "north",
    "parcels": "3",
    "fee": "12.50",
    "due_on": "2026-03-01",
}


def _sentence(**changes: str) -> str:
  return ", ".join(f"{k} is {v}" for k, v in {**_GOOD, **changes}.items())


@pytest.fixture(scope="module")
def four(plan):
  _, codecs, _ = plan
  return {c.name: c for c in codecs if c.name in _GOOD}


def test_a_good_sentence_is_typed(four):
  typed, reason = parse_sentence(_sentence(), four)
  assert reason == ""
  assert typed == {
      "carrier": "north",
      "parcels": 3,
      "fee": Decimal("12.50"),
      "due_on": date(2026, 3, 1),
  }


@pytest.mark.parametrize(
    "sentence, reason",
    [
        # `parcels 3` is no pair, so it is read as part of the value before.
        ("carrier is north, parcels 3, fee is 12.50, due_on is 2026-03-01",
         "missing_column"),
        ("parcels is 3, carrier is north, due_on 2026, fee is 12.50",
         "missing_column"),
        ("carrier north", "no_separator"),
        (_sentence() + ", colour is red", "unknown_column"),
        (_sentence() + ", parcels is 4", "duplicate_column"),
        ("carrier is north, parcels is 3", "missing_column"),
        (_sentence(parcels="None"), "null:parcels"),
        (_sentence(due_on="None"), ""),
        (_sentence(carrier="north-east"), "domain:carrier"),
        (_sentence(parcels="three"), "type:parcels"),
        (_sentence(parcels="3.0"), "type:parcels"),
        (_sentence(parcels="99999999999999999999"), "type:parcels"),
        (_sentence(parcels="12"), "range:parcels"),
        (_sentence(fee="12.5"), "type:fee"),
        (_sentence(fee="12.500"), "type:fee"),
        (_sentence(fee="1e3"), "type:fee"),
        (_sentence(fee="0.01"), "range:fee"),
        (_sentence(due_on="2026-02-30"), "type:due_on"),
        (_sentence(due_on="2026-3-1"), "type:due_on"),
        (_sentence(due_on="1999-01-01"), "range:due_on"),
        ("", "no_separator"),
    ],
)
def test_a_refused_sentence_names_one_reason(four, sentence, reason):
  typed, why = parse_sentence(sentence, four)
  assert why == reason
  assert (typed is None) == bool(reason)


def test_a_value_that_holds_the_separator_is_one_value(plan):
  _, codecs, _ = plan
  by_name = {c.name: c for c in codecs if c.name in ("carrier", "parcels")}
  typed, reason = parse_sentence("carrier is east, west, parcels is 2", by_name)
  assert (typed, reason) == ({"carrier": "east, west", "parcels": 2}, "")


def test_instants_are_read_in_the_columns_own_type(plan):
  _, codecs, _ = plan
  by_name = {c.name: c for c in codecs}
  assert by_name["shipped_at"].decode("2026-03-05 10:20:30") == (datetime(
      2026, 3, 5, 10, 20, 30, tzinfo=UTC), "")
  assert by_name["packed_at"].decode("2026-03-05 10:20:30") == (datetime(
      2026, 3, 5, 10, 20, 30), "")
  assert by_name["cutoff"].decode("07:08:30") == (time(7, 8, 30), "")
  # An instant kept as text keeps its own format, and is spelled one way.
  assert by_name["booked_at"].decode("2026-03-05T10:20:30Z") == (
      "2026-03-05T10:20:30Z", "")
  assert by_name["booked_at"].decode("2026-3-5T10:20:30Z") == (
      "2026-03-05T10:20:30Z", "")
  assert by_name["booked_at"].decode("05/03/2026")[1] == "type:booked_at"
  for bad in ("2026-03-05", "2026-03-05T10:20:30", "2026-13-05 10:20:30"):
    assert by_name["shipped_at"].decode(bad)[1] == "type:shipped_at"
  assert by_name["shipped_at"].decode(
      "2031-01-01 00:00:00")[1] == "range:shipped_at"


def test_a_float_is_finite_and_inside_the_observed_range(plan):
  rows, codecs, _ = plan
  weight = next(c for c in codecs if c.name == "weight_kg")
  low = min(r["weight_kg"] for r in rows if r["weight_kg"] is not None)
  assert weight.decode(weight.encode(low))[1] == ""
  assert weight.decode("1e-9")[1] == "range:weight_kg"
  assert weight.decode("1e999")[1] == "type:weight_kg"
  assert weight.decode("nan")[1] == "type:weight_kg"
  assert weight.encode(float("inf")) is None


def test_a_sentinel_instant_is_accepted_outside_the_range():
  schema = TableSchema.model_validate({
      "table_info": {
          "table_id": "p.d.t"
      },
      "schema": [{
          "name": "closed_on",
          "type": "DATE",
          "mode": "REQUIRED"
      }],
  })
  rows = [{
      "closed_on": date(2026, 1, 1) + timedelta(days=i)
  } for i in range(40)] + [{
      "closed_on": date(9999, 12, 31)
  }] * 5
  codecs, _ = plan_columns(schema, profile_table(schema, rows), ())
  closed = codecs[0]
  assert closed.decode("9999-12-31") == (date(9999, 12, 31), "")
  assert closed.decode("2026-01-15")[1] == ""
  assert closed.decode("2027-06-01")[1] == "range:closed_on"


def _text_table(values: list[str], name: str = "label"):
  schema = TableSchema.model_validate({
      "table_info": {
          "table_id": "p.d.t"
      },
      "schema": [{
          "name": name,
          "type": "STRING",
          "mode": "NULLABLE"
      }],
  })
  rows = [{name: values[i % len(values)]} for i in range(60)]
  return plan_columns(schema, profile_table(schema, rows), ())


@pytest.mark.parametrize(
    "values",
    [
        ["red", "None"],  # the spelling of NULL
        ["red", "(empty)"],  # the spelling of the empty string
        ["red", " blue"],  # a parser strips it
        ["red", "blue\ngreen"],
        ["red", "blue, size is 4"],  # reads as the start of another pair
    ],
)
def test_values_a_sentence_cannot_carry_leave_the_column_to_b2(values):
  codecs, fallback = _text_table(values)
  assert not codecs
  assert fallback == {"label": serialise.FALLBACK_VALUES}


def test_a_name_a_sentence_cannot_carry_leaves_the_column_to_b2():
  codecs, fallback = _text_table(["red", "blue"], name="unit label")
  assert not codecs
  assert fallback == {"unit label": serialise.FALLBACK_NAME}


def test_importing_the_engine_imports_neither_torch_nor_transformers():
  code = ("import sys, sdfb_core.engines.b4_great.engine, "
          "sdfb_core.engines.b4_great.model, sdfb_core.engines; "
          "assert sdfb_core.engines.get_engine('b4_great'); "
          "sys.exit(any(m in sys.modules for m in ('torch', 'transformers')))")
  assert subprocess.run([sys.executable, "-c", code],
                        check=False).returncode == 0
