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
"""`b3_diffusion`'s encoding: a row to a vector and back (ADR 0052).

NumPy only, so these run in the default selection. Every row here is
invented.

Design: docs/DESIGN.md §2 Engines
(ADR 0052).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import numpy as np
import pytest
from sdfb_core.codegen import derive_record_model
from sdfb_core.contracts import TableSchema
from sdfb_core.engines.b2_library.fidelity import profile_table
from sdfb_core.engines.b3_diffusion import encoding

_ROWS = 600
_T0 = datetime(2026, 3, 1, 8, 0, tzinfo=UTC)
_COLUMNS = [
    ("amount", "FLOAT64", "REQUIRED", {}),
    ("units", "INT64", "REQUIRED", {}),
    ("price", "NUMERIC", "NULLABLE", {
        "precision": 9,
        "scale": 2
    }),
    ("rate", "NUMERIC", "REQUIRED", {}),
    ("tier", "STRING", "REQUIRED", {
        "max_length": 8
    }),
    ("region", "STRING", "NULLABLE", {}),
    ("active", "BOOL", "REQUIRED", {}),
    ("opened_on", "DATE", "REQUIRED", {}),
    ("seen_at", "TIMESTAMP", "NULLABLE", {}),
]


def _schema(columns=tuple(_COLUMNS)) -> TableSchema:
  return TableSchema.model_validate({
      "table_info": {
          "table_id": "p.d.invented"
      },
      "schema": [{
          "name": name,
          "type": bq_type,
          "mode": mode,
          **extra
      } for name, bq_type, mode, extra in columns],
  })


def _rows(n: int = _ROWS) -> list[dict]:
  rng = np.random.default_rng(5)
  tiers = ["bronze", "silver", "gold"]
  out = []
  for i in range(n):
    out.append({
        "amount":
            float(rng.gamma(2.0, 40.0)),
        "units":
            int(rng.integers(1, 6)),
        "price":
            None if i % 4 == 0 else Decimal(f"{rng.uniform(5, 900):.2f}"),
        "rate":
            Decimal(f"{rng.uniform(0, 1):.4f}"),
        "tier":
            tiers[int(rng.choice(3, p=[0.6, 0.3, 0.1]))],
        "region":
            None if i % 5 == 0 else f"R{int(rng.integers(0, 40)):02d}",
        "active":
            bool(rng.random() < 0.7),
        "opened_on":
            date(2025, 1, 1) + timedelta(days=int(rng.integers(0, 400))),
        "seen_at": (None if i % 3 == 0 else _T0 +
                    timedelta(seconds=int(rng.integers(0, 86_400 * 30)))),
    })
  return out


def _encoder(rows, schema=None, *, max_categories=32, max_width=512):
  schema = schema or _schema()
  profiles = profile_table(schema, rows)
  return encoding.fit_encoder(
      schema.columns,
      profiles,
      rows,
      max_categories=max_categories,
      max_width=max_width)


def test_a_row_survives_the_round_trip():
  """Encoding the sample and decoding it gives the sample back: every
    category, every NULL, every tied number and instant exactly, and a
    number seen once as itself."""
  rows = _rows()
  # A slot for each of the 40 regions: none shares one.
  encoder = _encoder(rows, max_categories=64)
  assert not encoder.left_out and not encoder.not_encoded
  matrix = encoder.encode(rows, np.random.default_rng(1))
  assert matrix.shape == (len(rows), encoder.width)
  assert matrix.dtype == np.float32
  back = encoder.decode(matrix, np.random.default_rng(2))
  for name in ("units", "price", "rate", "tier", "region", "active",
               "opened_on", "seen_at"):
    assert back[name] == [row[name] for row in rows], name
  assert back["amount"] == pytest.approx([row["amount"] for row in rows])


def test_encoding_is_reproducible_and_scores_are_standard_normal():
  rows = _rows()
  encoder = _encoder(rows)
  first = encoder.encode(rows, np.random.default_rng(1))
  again = encoder.encode(rows, np.random.default_rng(1))
  assert np.array_equal(first, again)
  # `units` has five values and every row ties: its scores still fill the
  # normal, which is what the diffusion model is fitted on.
  start = sum(c.width for c in encoder.codecs[:encoder.names.index("units")])
  scores = first[:, start]
  assert abs(float(scores.mean())) < 0.1
  assert 0.9 < float(scores.std()) < 1.1
  assert len(np.unique(scores)) > len(rows) // 2


def test_null_flags_only_where_the_sample_has_nulls():
  """One flag per column that holds NULLs. A REQUIRED column has none, and
    neither has a NULLABLE one the sample never left empty: they cannot
    come back NULL whatever the model returns."""
  rows = _rows()
  encoder = _encoder(rows)
  flags = {codec.name: codec.null_flag for codec in encoder.codecs}
  assert flags == {
      "amount": False,
      "units": False,
      "price": True,
      "rate": False,
      "tier": False,
      "region": True,
      "active": False,
      "opened_on": False,
      "seen_at": True,
  }
  noise = np.random.default_rng(3).standard_normal(
      (2000, encoder.width)).astype("float32")
  decoded = encoder.decode(noise, np.random.default_rng(4))
  for name, flagged in flags.items():
    holds_null = any(v is None for v in decoded[name])
    assert holds_null == flagged, name


def test_null_rate_is_what_the_flag_says():
  rows = _rows()
  encoder = _encoder(rows)
  matrix = encoder.encode(rows, np.random.default_rng(1))
  back = encoder.decode(matrix, np.random.default_rng(2))
  for name in ("price", "region", "seen_at"):
    expected = sum(row[name] is None for row in rows)
    assert sum(v is None for v in back[name]) == expected, name


def test_any_vector_decodes_to_type_range_and_scale():
  """Whatever the model returns, the decoded values are the column's own:
    its Python type, inside the observed range, at the declared scale, one
    of the observed categories. Every decoded row passes the record
    model."""
  rows = _rows()
  schema = _schema()
  encoder = _encoder(rows, schema)
  rng = np.random.default_rng(9)
  # Far wider than anything a fitted model returns.
  wild = (rng.standard_normal((3000, encoder.width)) * 4.0).astype("float32")
  decoded = encoder.decode(wild, np.random.default_rng(10))

  def seen(name):
    return [row[name] for row in rows if row[name] is not None]

  for name, kind in (("amount", float), ("units", int), ("price", Decimal),
                     ("rate", Decimal), ("opened_on", date), ("seen_at",
                                                              datetime)):
    values = [v for v in decoded[name] if v is not None]
    # The exact type: a datetime is a date, a bool an int.
    assert {type(v) for v in values} == {kind}, name
    assert min(seen(name)) <= min(values), name
    assert max(values) <= max(seen(name)), name
  assert all(v.as_tuple().exponent == -2 for v in decoded["price"] if v)
  # No declared scale: the most decimals the sample shows.
  assert all(-v.as_tuple().exponent <= 4 for v in decoded["rate"])
  assert set(decoded["tier"]) <= {"bronze", "silver", "gold"}
  assert set(decoded["active"]) <= {True, False}
  assert {v for v in decoded["region"] if v is not None} <= set(seen("region"))
  assert all(v.tzinfo is not None for v in decoded["seen_at"] if v)
  # Whole seconds in the sample, whole seconds out.
  assert all(v.microsecond == 0 for v in decoded["seen_at"] if v)

  record = derive_record_model(schema)
  for i in range(len(wild)):
    record.model_validate({name: values[i] for name, values in decoded.items()})


def test_a_number_seen_once_decodes_between_its_neighbours():
  """Away from a sample value's own score the decoder interpolates: a
    new value, between two the sample holds, never a third row's."""
  rows = [{"x": float(v)} for v in (10.0, 20.0, 40.0, 80.0)]
  schema = _schema([("x", "FLOAT64", "REQUIRED", {})])
  encoder = _encoder(rows, schema)
  codec = encoder.codecs[0]
  scores = codec.scores(
      np.asarray([10.0, 20.0, 40.0, 80.0]), np.random.default_rng(0))
  assert codec.values(scores) == pytest.approx([10.0, 20.0, 40.0, 80.0])
  between = codec.values((scores[:-1] + scores[1:]) / 2.0)
  for value, (low, high) in zip(
      between, [(10.0, 20.0), (20.0, 40.0), (40.0, 80.0)], strict=True):
    assert low < value < high
  assert codec.values(np.asarray([-6.0, 6.0])) == [10.0, 80.0]


def test_a_repeated_value_is_never_interpolated_towards():
  """Price points, flags stored as numbers, placeholder dates: a value the
    sample repeats comes back as it is or not at all."""
  rows = [{"x": float(v)} for v in [0.0] * 50 + [9.99] * 30 + [19.99] * 20]
  schema = _schema([("x", "FLOAT64", "REQUIRED", {})])
  encoder = _encoder(rows, schema)
  scores = np.linspace(-5.0, 5.0, 4001)
  values = encoder.codecs[0].values(scores)
  assert set(values) == {0.0, 9.99, 19.99}
  shares = {v: values.count(v) / len(values) for v in set(values)}
  # Evenly spaced scores are not evenly spaced uniforms; the order is kept.
  assert values == sorted(values)
  assert shares[0.0] > shares[19.99]


def test_placeholder_dates_come_back_verbatim_or_not_at_all():
  far = date(9999, 12, 31)
  rows = [{"d": date(2026, 1, 1) + timedelta(days=i)} for i in range(60)]
  # Fewer than 21 distinct values would make the column a category.
  rows += [{"d": far}]
  schema = _schema([("d", "DATE", "REQUIRED", {})])
  encoder = _encoder(rows, schema)
  assert encoder.codecs[0].kind == "instant"
  values = encoder.codecs[0].values(np.linspace(-6.0, 6.0, 5001))
  assert far in values
  assert all(v == far or v <= date(2026, 3, 1) for v in values)


def test_more_values_than_slots_share_the_last_slot():
  """Above `max_categories` the most frequent values keep a slot each; the
    rest share one and come back in their own proportions."""
  rng = np.random.default_rng(11)
  shares = np.asarray([30.0] * 3 + [1.0] * 9)
  codes = rng.choice(12, size=6000, p=shares / shares.sum())
  rows = [{"code": f"C{int(c):02d}"} for c in codes]
  schema = _schema([("code", "STRING", "REQUIRED", {})])
  encoder = _encoder(rows, schema, max_categories=4)
  codec = encoder.codecs[0]
  assert codec.slots == 4 and codec.width == 4
  assert set(codec.values) == {"C00", "C01", "C02"}
  assert set(codec.rest) == {f"C{i:02d}" for i in range(3, 12)}
  matrix = encoder.encode(rows, np.random.default_rng(1))
  back = encoder.decode(matrix, np.random.default_rng(2))["code"]
  # A frequent value is itself; a rare one is one of the rare ones.
  for value, row in zip(back, rows, strict=True):
    if row["code"] in codec.values:
      assert value == row["code"]
    else:
      assert value in codec.rest
  rare = [v for v in back if v in codec.rest]
  counts = np.asarray([rare.count(v) for v in codec.rest]) / len(rare)
  assert counts.max() < 2.5 * counts.min()


def test_the_width_cap_leaves_columns_out_in_schema_order():
  rows = _rows()
  schema = _schema()
  full = _encoder(rows, schema)
  widths = {codec.name: codec.width for codec in full.codecs}
  # `region` is the widest: 32 slots, and a NULL flag of its own. A cap that
  # holds every other column, with room to spare, still has none for it.
  assert widths["region"] == 32
  assert full.width == sum(widths.values()) + len(full.null_blocks)
  capped = _encoder(rows, schema, max_width=full.width - 33 + 5)
  assert capped.left_out == ("region",)
  assert "region" not in capped.names
  # A narrower column after the one left out still gets in.
  assert capped.names[-1] == "seen_at"
  # Its values are drawn elsewhere, and its NULLs still decided here: the
  # flag costs one feature, and there is room for that.
  assert capped.flag_only == ("region",)
  assert capped.width == full.width - widths["region"]
  # Three features: `price` needs two (its score and a flag) after the
  # first two columns took theirs, and `rate`, one feature, takes the last.
  # Nothing is left for a flag of the columns left out.
  tiny = _encoder(rows, schema, max_width=3)
  assert tiny.names == ("amount", "units", "rate")
  assert set(tiny.left_out) == set(widths) - {"amount", "units", "rate"}
  assert not tiny.null_blocks and not tiny.flag_only


def test_bounds_and_layout_describe_the_vector():
  rows = _rows()
  encoder = _encoder(rows)
  low, high = encoder.bounds()
  assert low.shape == high.shape == (encoder.width,)
  assert np.array_equal(low, -high)
  matrix = encoder.encode(rows, np.random.default_rng(1))
  assert np.all(matrix >= low) and np.all(matrix <= high)
  layout = encoder.layout()
  values = [entry for entry in layout if entry["kind"] != "null_flag"]
  assert [entry["column"] for entry in values] == list(encoder.names)
  # The NULL flags come after every value feature, one per block.
  assert [entry["column"] for entry in layout[len(values):]
         ] == ["price", "region", "seen_at"]
  assert sum(entry["features"] for entry in layout) == encoder.width
  kinds = {entry["column"]: entry["kind"] for entry in values}
  assert kinds["amount"] == "number" and kinds["tier"] == "category"
  assert kinds["opened_on"] == "instant" and kinds["seen_at"] == "instant"


def test_nested_columns_are_not_encoded():
  schema = TableSchema.model_validate({
      "table_info": {
          "table_id": "p.d.nested"
      },
      "schema": [{
          "name": "n",
          "type": "INT64",
          "mode": "REQUIRED"
      }, {
          "name": "tags",
          "type": "STRING",
          "mode": "REPEATED"
      }, {
          "name": "address",
          "type": "RECORD",
          "mode": "NULLABLE",
          "fields": [{
              "name": "city",
              "type": "STRING"
          }]
      }],
  })
  rows = [{
      "n": i,
      "tags": ["a", "b"][:i % 3],
      "address": {
          "city": f"city {i % 4}"
      }
  } for i in range(30)]
  profiles = profile_table(schema, rows)
  by_name = {c.name: c for c in schema.columns}
  assert encoding.supported(by_name["n"], profiles["n"])
  assert not encoding.supported(by_name["tags"], profiles["tags"])
  assert not encoding.supported(by_name["address"], profiles["address"])


def _drifted(encoder, reference: np.ndarray, seed: int) -> np.ndarray:
  """What a model with marginals of its own might return: the sample's
    rows with every score stretched and shifted, every NULL flag pushed
    towards NULL, and the first slot of every category favoured."""
  rng = np.random.default_rng(seed)
  out = reference[rng.integers(0, len(reference), 6000)].astype("float64")
  out += rng.normal(0.0, 0.3, out.shape)
  start = 0
  for codec in encoder.codecs:
    if isinstance(codec, encoding.NumberCodec):
      out[:, start] = out[:, start] * 1.6 + 0.5
    else:
      out[:, start] += 2.4
    start += codec.width
  out[:, start:] += 0.9
  return out.astype("float32")


def test_calibration_gives_back_the_samples_marginals():
  """The decoder is fitted to the model's own output: its NULL rates, its
    category shares and the spread of its numbers come back as the
    sample's, where a face-value reading passes the model's drift on."""
  rows = _rows(3000)
  encoder = _encoder(rows)
  reference = encoder.encode(rows, np.random.default_rng(1))
  calibration = encoder.calibration(_drifted(encoder, reference, 2), reference)
  assert set(calibration.cuts) == {"price", "region", "seen_at"}
  assert set(calibration.offsets) == {"tier", "region", "active"}
  assert set(calibration.scores) == {
      "amount", "units", "price", "rate", "opened_on", "seen_at"
  }
  fresh = _drifted(encoder, reference, 3)
  plain = encoder.decode(fresh, np.random.default_rng(4))
  fixed = encoder.decode(fresh, np.random.default_rng(4), calibration)

  def null_rate(values):
    return sum(v is None for v in values) / len(values)

  def share(values, wanted):
    held = [v for v in values if v is not None]
    return sum(v == wanted for v in held) / len(held)

  def median(values):
    return float(np.median([float(v) for v in values if v is not None]))

  for name in ("price", "region", "seen_at"):
    truth = null_rate([row[name] for row in rows])
    assert abs(null_rate(fixed[name]) - truth) < 0.02, name
    assert null_rate(plain[name]) - truth > 0.2, name
  for name, wanted in (("tier", "bronze"), ("tier", "gold"), ("active", True)):
    truth = share([row[name] for row in rows], wanted)
    assert abs(share(fixed[name], wanted) - truth) < 0.02, (name, wanted)
  # At face value the favoured first slot takes nearly every row.
  assert share(plain["tier"], "bronze") > 0.9
  assert share(plain["active"], True) > 0.9
  for name in ("amount", "price"):
    truth = median([row[name] for row in rows])
    assert abs(median(fixed[name]) - truth) < 0.05 * truth, name
    assert median(plain[name]) > 1.2 * truth, name
  # Calibrated or not, a value is the column's own.
  record = derive_record_model(_schema())
  for i in range(200):
    record.model_validate({name: values[i] for name, values in fixed.items()})


def test_calibrating_on_the_sample_itself_changes_nothing():
  rows = _rows()
  encoder = _encoder(rows, max_categories=64)
  reference = encoder.encode(rows, np.random.default_rng(1))
  calibration = encoder.calibration(reference, reference)
  assert all(np.allclose(o, 0.0) for o in calibration.offsets.values())
  back = encoder.decode(reference, np.random.default_rng(2), calibration)
  for name in ("units", "price", "tier", "region", "active", "opened_on",
               "seen_at"):
    assert back[name] == [row[name] for row in rows], name


def _block_rows(n: int = 500) -> list[dict]:
  """A code and its label NULL on the same rows, a note NULL on others."""
  rows = []
  for i in range(n):
    absent = i % 3 == 0
    rows.append({
        "n": i % 17,
        "code": None if absent else f"K{i % 4}",
        "label": None if absent else ["low", "mid", "high", "top"][i % 4],
        "note": None if i % 7 == 0 else f"an invented note, number {i}",
        "stamp": None if absent else float(i),
    })
  return rows


_BLOCK_COLUMNS = (
    ("n", "INT64", "REQUIRED", {}),
    ("code", "STRING", "NULLABLE", {}),
    ("label", "STRING", "NULLABLE", {}),
    ("note", "STRING", "NULLABLE", {}),
    ("stamp", "FLOAT64", "NULLABLE", {}),
)


def test_columns_null_on_the_same_rows_share_one_flag():
  """A NULL block is one feature: its columns cannot come back NULL on
    different rows, whatever the model returns."""
  rows = _block_rows()
  schema = _schema(_BLOCK_COLUMNS)
  by_name = {c.name: c for c in schema.columns}
  profiles = profile_table(schema, rows)
  encoder = encoding.fit_encoder(
      [by_name[n] for n in ("n", "code", "label", "stamp")],
      profiles,
      rows,
      max_categories=32,
      max_width=64)
  assert encoder.null_blocks == (("code", "label", "stamp"),)
  # n: 1, code: 4, label: 4, stamp: 1, and ONE flag for the three.
  assert encoder.width == 11
  noise = np.random.default_rng(6).standard_normal(
      (3000, encoder.width)).astype("float32")
  decoded = encoder.decode(noise, np.random.default_rng(7))
  gone = [
      [v is None for v in decoded[name]] for name in ("code", "label", "stamp")
  ]
  assert gone[0] == gone[1] == gone[2]
  assert 0 < sum(gone[0]) < len(gone[0])
  matrix = encoder.encode(rows, np.random.default_rng(1))
  back = encoder.decode(matrix, np.random.default_rng(2))
  assert back["code"] == [row["code"] for row in rows]
  assert back["label"] == [row["label"] for row in rows]


def test_a_column_drawn_elsewhere_keeps_its_null_flag_in_the_model():
  """`note` is free text: its values are not the model's. Its NULLs are:
    the flag is a feature of the row, and `null_masks` returns where the
    model put them."""
  rows = _block_rows()
  schema = _schema(_BLOCK_COLUMNS)
  by_name = {c.name: c for c in schema.columns}
  profiles = profile_table(schema, rows)
  encoder = encoding.fit_encoder(
      [by_name[n] for n in ("n", "code")],
      profiles,
      rows,
      max_categories=32,
      max_width=64,
      # `label` and `stamp` join the block `code` opened, at no cost.
      flag_only=[by_name[n] for n in ("label", "note", "stamp")])
  assert encoder.names == ("n", "code")
  assert encoder.null_blocks == (("code", "label", "stamp"), ("note",))
  assert encoder.flag_only == ("label", "stamp", "note")
  assert encoder.width == 1 + 4 + 2
  matrix = encoder.encode(rows, np.random.default_rng(1))
  masks = encoder.null_masks(matrix)
  for name in ("code", "label", "note", "stamp"):
    assert masks[name].tolist() == [row[name] is None for row in rows], name
  assert set(encoder.decode(matrix, np.random.default_rng(2))) == {"n", "code"}
  # Calibrated on a model that is NULL too often, the rates are the sample's.
  drifted = matrix.astype("float64") + np.random.default_rng(3).normal(
      0.0, 0.4, matrix.shape)
  drifted[:, encoder.value_width:] += 0.8
  calibration = encoder.calibration(drifted.astype("float32"), matrix)
  fixed = encoder.null_masks(drifted.astype("float32"), calibration)
  plain = encoder.null_masks(drifted.astype("float32"))
  truth = sum(row["note"] is None for row in rows) / len(rows)
  assert abs(float(fixed["note"].mean()) - truth) < 0.01
  assert float(plain["note"].mean()) - truth > 0.1
