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
"""`b5_nemo_safe_synthesizer` with no model and no torch: which columns the
model writes, a row as JSON and back, the key a fit is stored under, and the
engine over a fake completion client.

Design: docs/DESIGN.md §2 Engines; §7 Validation and the dead-letter queue
(ADR 0054, 0056).
"""

# Test module: pytest fixtures and white-box access are intentional.
# pylint: disable=redefined-outer-name,protected-access

from __future__ import annotations

import datetime as dt
import decimal
import json
import logging
import pickle
import sys

import pytest
from sdfb_beam.handlers.fake_client import FakeModelClient
from sdfb_beam.nemo.fake_trainer import fake_manifest
from sdfb_core.config.model import DEFAULT_CONFIG, NemoSettings, ServingSettings
from sdfb_core.contracts import TableSchema
from sdfb_core.engines import GenerationConfig, GenerationContext, get_engine
from sdfb_core.engines.b2_library.fidelity import profile_table
from sdfb_core.engines.b5_nemo_safe_synthesizer import (
    AdapterManifest,
    AdapterUnavailableError,
    B5NemoSafeSynthesizerEngine,
    failed_manifest,
    log_fit_cut,
    plan_fit,
)
from sdfb_core.engines.b2_library.fidelity import ColumnKind
from sdfb_core.engines.b5_nemo_safe_synthesizer import frame, parse
from sdfb_core.engines.base import FINISH_ERROR, Completion
from sdfb_core.observability import parse_milestone

_MODEL_COLUMNS = [
    "status", "amount", "quantity", "ratio", "shipped", "ordered_on",
    "updated_at", "note"
]


def _ddl() -> dict:

  def col(name: str, bq_type: str, mode: str = "NULLABLE") -> dict:
    return {"name": name, "type": bq_type, "mode": mode}

  return {
      "table_info": {
          "table_id": "demo.shop.Orders"
      },
      "schema": [
          col("order_id", "INT64", "REQUIRED"),
          col("customer_id", "INT64", "REQUIRED"),
          col("status", "STRING", "REQUIRED"),
          col("amount", "NUMERIC"),
          col("quantity", "INT64"),
          col("ratio", "FLOAT64"),
          col("shipped", "BOOL"),
          col("ordered_on", "DATE"),
          col("updated_at", "TIMESTAMP"),
          col("note", "STRING"),
          col("region", "STRING"),
          col("tags", "STRING", "REPEATED"),
          col("blob", "BYTES"),
          col("empty", "STRING"),
      ],
      "primary_keys": ["order_id"],
  }


def _rows(n: int = 240) -> list[dict]:
  day = dt.date(2026, 1, 1)
  instant = dt.datetime(2026, 1, 1, 8, 30, tzinfo=dt.UTC)
  rows = []
  for i in range(n):
    rows.append({
        "order_id": i + 1,
        "customer_id": 100 + i % 7,
        "status": ("open", "paid", "void")[i % 3],
        "amount": decimal.Decimal(f"{10 + i}.50"),
        "quantity": None if i % 5 == 0 else 1 + i % 4,
        "ratio": round(0.25 * (i % 9), 2),
        "shipped": i % 2 == 0,
        "ordered_on": day + dt.timedelta(days=i),
        "updated_at": instant + dt.timedelta(hours=7 * i),
        "note": f"a note that is long enough to be text, number {i:03d}",
        "region": "north",
        "tags": ["a", "b"],
        "blob": (b"\x00\x01", b"\x02")[i % 2],
        "empty": None,
    })
  return rows


def _ctx(**updates) -> GenerationContext:
  config = updates.pop("generator_config", DEFAULT_CONFIG)
  base = {
      "table_schema": TableSchema.model_validate(_ddl()),
      "reference_rows": _rows(),
      "reference_digest": "digest-1",
      "pipeline_run_id": "run-1",
      "identity_columns": ["order_id"],
      "pk_columns": ["order_id"],
      "fk_edges": [{
          "cols": ["customer_id"],
          "ref": "customers"
      }],
      "generator_config": config,
  }
  return GenerationContext(**{**base, **updates})


def _config(**nemo) -> object:
  return DEFAULT_CONFIG.model_copy(update={"nemo": NemoSettings(**nemo)})


def _unguided() -> object:
  """The model left to write as it was taught: several records a
    completion, and whatever else it writes."""
  return _config(record_guide="off")


class _Store:
  """An adapter store as the engine knows one: manifests by path."""

  def __init__(self, manifests: dict[str, str]) -> None:
    self.manifests = manifests

  def read_manifest(self, path: str) -> str | None:
    return self.manifests.get(path)


def _fitted_ctx(**updates) -> GenerationContext:
  """A context whose store holds the manifest a fit of it would leave."""
  ctx = _ctx(**updates)
  plan = plan_fit(ctx)
  store = _Store(
      {plan.spec.store_path(): fake_manifest(plan).model_dump_json()})
  return ctx.model_copy(update={"adapter_store": store})


def _client(ctx: GenerationContext) -> FakeModelClient:
  """A fake whose completions are the reference rows as the model is
    taught them."""
  plan = plan_fit(ctx)
  return FakeModelClient(reference_pool=[
      frame.encode_row(row, plan.columns) for row in ctx.reference_rows
  ])


# ---------------------------------------------------------------------------
# which columns the model writes
# ---------------------------------------------------------------------------


def test_the_model_writes_the_columns_nothing_else_owns():
  ctx = _ctx()
  profiles = profile_table(ctx.table_schema, ctx.reference_rows)
  columns, left = frame.plan_model_columns(ctx, profiles)

  assert [c.name for c in columns] == _MODEL_COLUMNS
  assert left == {
      "order_id": frame.LEFT_KEY,
      "customer_id": frame.LEFT_KEY,
      "region": frame.LEFT_CONSTANT,
      "tags": frame.LEFT_TYPE,
      "blob": frame.LEFT_TYPE,
      "empty": frame.LEFT_NO_VALUE,
  }
  by_name = {c.name: c for c in columns}
  assert by_name["amount"].wire == frame.WIRE_STR
  assert by_name["quantity"].wire == frame.WIRE_INT
  assert by_name["ratio"].wire == frame.WIRE_FLOAT
  assert by_name["shipped"].wire == frame.WIRE_BOOL
  assert by_name["updated_at"].wire == frame.WIRE_STR
  assert by_name["status"].nullable is False


def test_a_column_of_one_value_and_nulls_is_the_models():
  # `region` holds one value in every row: b2_library copies it. `flagged`
  # holds one value in a few rows and NULL in the rest: which rows is
  # something the model learns, and b2_library would land it never NULL.
  ddl = _ddl()
  ddl["schema"].append({"name": "flagged", "type": "INT64", "mode": "NULLABLE"})
  rows = [{
      **row, "flagged": 1 if i % 40 == 0 else None
  } for i, row in enumerate(_rows())]
  ctx = _ctx(table_schema=TableSchema.model_validate(ddl), reference_rows=rows)
  profiles = profile_table(ctx.table_schema, ctx.reference_rows)
  assert profiles["flagged"].kind is ColumnKind.CONSTANT

  columns, left = frame.plan_model_columns(ctx, profiles)

  assert [c.name for c in columns] == [*_MODEL_COLUMNS, "flagged"]
  assert left["region"] == frame.LEFT_CONSTANT
  # What the model may write there: the one value, or NULL.
  checks = parse.column_checks(columns, profiles)
  record = frame.encode_row(rows[0], columns)
  assert record["flagged"] == 1 and parse.refusal(record, checks) is None
  assert parse.refusal({**record, "flagged": None}, checks) is None
  assert parse.refusal({**record, "flagged": 2}, checks) == "domain:flagged"


def test_a_column_of_one_value_and_empties_is_the_models():
  # The same two states with an empty string where the other test has NULL:
  # left to b2_library as a constant, the one value landed in every row.
  ddl = _ddl()
  ddl["schema"].append({"name": "marked", "type": "STRING", "mode": "REQUIRED"})
  rows = [{
      **row, "marked": "Y" if i % 40 == 0 else ""
  } for i, row in enumerate(_rows())]
  ctx = _ctx(table_schema=TableSchema.model_validate(ddl), reference_rows=rows)
  profiles = profile_table(ctx.table_schema, ctx.reference_rows)
  assert profiles["marked"].kind is ColumnKind.CATEGORICAL

  columns, left = frame.plan_model_columns(ctx, profiles)

  assert [c.name for c in columns] == [*_MODEL_COLUMNS, "marked"]
  assert "marked" not in left
  checks = parse.column_checks(columns, profiles)
  record = frame.encode_row(rows[1], columns)
  assert record["marked"] == "" and parse.refusal(record, checks) is None
  assert parse.refusal({**record, "marked": "Y"}, checks) is None
  assert parse.refusal({**record, "marked": "N"}, checks) == "domain:marked"


def test_a_table_of_too_few_rows_has_no_model():
  ctx = _ctx(reference_rows=_rows(frame.MIN_ROWS - 1))
  plan = plan_fit(ctx)

  assert not plan.columns
  assert plan.left["status"] == frame.LEFT_FEW_ROWS
  assert plan.left["order_id"] == frame.LEFT_KEY
  # b2_library generates all of it: no adapter is asked for.
  engine = B5NemoSafeSynthesizerEngine()
  engine.setup(_client(_ctx()), ctx)
  assert len(list(engine.generate_batch(4, GenerationConfig(seed=1)))) == 4


def test_free_text_goes_to_the_pool_when_the_config_says_so():
  ctx = _ctx(generator_config=_config(text_columns="pool"))
  profiles = profile_table(ctx.table_schema, ctx.reference_rows)
  columns, left = frame.plan_model_columns(ctx, profiles)

  assert "note" not in [c.name for c in columns]
  assert left["note"] == frame.LEFT_TEXT_POOL


def test_a_driven_child_keeps_its_fanout_columns_out_of_the_model():
  ctx = _ctx(
      fanout={
          "driving_cols": ["customer_id"],
          "histogram": {
              "2": 1
          },
          "cells": {
              "cols": ["status"],
              "rows": [["open"], ["paid"]],
              "counts": [1, 1]
          },
          "exact_cells": False,
      })
  assert {"customer_id", "status"} <= frame.outside_columns(ctx)
  assert "status" not in [c.name for c in plan_fit(ctx).columns]


# ---------------------------------------------------------------------------
# a row as JSON, and back
# ---------------------------------------------------------------------------


def test_every_reference_row_survives_the_way_out_and_back():
  ctx = _ctx()
  plan = plan_fit(ctx)
  profiles = profile_table(ctx.table_schema, ctx.reference_rows)
  checks = parse.column_checks(plan.columns, profiles)
  text = "\n".join(frame.encode_rows(ctx.reference_rows, plan.columns))

  records, reasons = parse.parse_completion(text, _MODEL_COLUMNS, cut=False)

  assert not reasons
  assert len(records) == len(ctx.reference_rows)
  assert [parse.refusal(r, checks) for r in records] == [None] * len(records)
  first = records[0]
  assert first["amount"] == "10.50"
  assert first["quantity"] is None
  assert first["ordered_on"] == "2026-01-01"
  assert first["updated_at"] == "2026-01-01T08:30:00+00:00"
  assert first["shipped"] is True


def test_a_value_its_column_cannot_hold_is_a_defect_not_data():
  column = frame.ModelColumn("quantity", "INT64", frame.WIRE_INT, True)
  assert frame.wire_value(column, decimal.Decimal("3")) == 3
  assert frame.wire_value(column, "4") == 4
  with pytest.raises(ValueError, match="quantity"):
    frame.wire_value(column, 2.5)
  with pytest.raises(ValueError, match="quantity"):
    frame.wire_value(column, True)


def test_a_float_that_json_cannot_write_is_null():
  column = frame.ModelColumn("ratio", "FLOAT64", frame.WIRE_FLOAT, True)
  assert frame.wire_value(column, float("nan")) is None
  assert frame.wire_value(column, float("inf")) is None


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        ('{"a":1,"b":', parse.INVALID_JSON),
        ("[1,2]", parse.NOT_OBJECT),
        ('{"a":1,"a":2,"b":3}', parse.DUPLICATE_COLUMN),
        ('{"a":1,"b":2,"c":3}', parse.UNKNOWN_COLUMN),
        ('{"a":1}', parse.MISSING_COLUMN),
    ],
)
def test_a_line_that_is_not_exactly_a_record_is_refused(line, reason):
  good = '{"a":1,"b":2}'
  records, reasons = parse.parse_completion(
      f"{good}\n{line}\n{good}", ["a", "b"], cut=False)
  assert records == [{"a": 1, "b": 2}] * 2
  assert reasons == {reason: 1}


def test_the_cut_end_of_a_completion_is_truncated_not_invalid():
  text = '{"a":1,"b":2}\n{"a":3,"b'
  records, reasons = parse.parse_completion(text, ["a", "b"], cut=True)
  assert records == [{"a": 1, "b": 2}]
  assert reasons == {parse.TRUNCATED: 1}

  _, uncut = parse.parse_completion(text, ["a", "b"], cut=False)
  assert uncut == {parse.INVALID_JSON: 1}


def test_records_on_one_line_are_each_a_record():
  # An adapter that has not learnt the line break writes whole records with
  # a space between them: each is read as it was written.
  text = ('{"a":1,"b":2} {"a":3,"b":4}{"a":5,"b":6}\n'
          '{"a":7,"b":8}')
  records, reasons = parse.parse_completion(text, ["a", "b"], cut=False)
  assert records == [{
      "a": 1,
      "b": 2
  }, {
      "a": 3,
      "b": 4
  }, {
      "a": 5,
      "b": 6
  }, {
      "a": 7,
      "b": 8
  }]
  assert not reasons


@pytest.mark.parametrize(
    ("broken", "reason"),
    [
        ('{"a":1,"b":"never closed}', parse.INVALID_JSON),
        ('{"a":1,"a":2,"b":3}', parse.DUPLICATE_COLUMN),
        ('{"a":1,"b":2,"c":3}', parse.UNKNOWN_COLUMN),
        ('{"a":1}', parse.MISSING_COLUMN),
    ],
)
def test_a_broken_record_on_a_line_costs_itself_only(broken, reason):
  good = '{"a":1,"b":2}'
  records, reasons = parse.parse_completion(
      f"{good} {broken} {good}", ["a", "b"], cut=False)
  assert records == [{"a": 1, "b": 2}] * 2
  assert reasons == {reason: 1}


def test_the_cut_end_of_a_line_of_records_is_truncated():
  text = '{"a":1,"b":2} {"a":3,"b":4} {"a":5,"b'
  records, reasons = parse.parse_completion(text, ["a", "b"], cut=True)
  assert records == [{"a": 1, "b": 2}, {"a": 3, "b": 4}]
  assert reasons == {parse.TRUNCATED: 1}

  # A broken record that is not the end is not the cut.
  text = '{"a":1,"b":"x} {"a":3,"b":4} {"a":5,"b'
  records, reasons = parse.parse_completion(text, ["a", "b"], cut=True)
  assert records == [{"a": 3, "b": 4}]
  assert reasons == {parse.INVALID_JSON: 1, parse.TRUNCATED: 1}


def test_whitespace_inside_a_record_is_not_part_of_it():
  # A record a model spreads over lines, or one a guide that allows
  # whitespace lets it write, is that record.
  text = ('{"a":1,"b":2}\n'
          '{\n  "a": 3,\n  "b": 4\n}\n'
          '{ "a" : 5 , "b" : 6 } {"a":7,\n"b":8}')
  records, reasons = parse.parse_completion(text, ["a", "b"], cut=False)
  assert [(r["a"], r["b"]) for r in records] == [(1, 2), (3, 4), (5, 6), (7, 8)]
  assert not reasons

  # One that never closes is one stretch, and the cut end when it is last.
  spread = '{"a":1,"b":2}\n{\n  "a": 3,\n  "b'
  records, reasons = parse.parse_completion(spread, ["a", "b"], cut=True)
  assert records == [{"a": 1, "b": 2}]
  assert reasons == {parse.TRUNCATED: 1}


def test_lines_that_hold_no_record_are_counted_each():
  text = 'Here are the rows:\n{"a":1,"b":2}\n[1,2]\nand that is all'
  records, reasons = parse.parse_completion(text, ["a", "b"], cut=False)
  assert records == [{"a": 1, "b": 2}]
  assert reasons == {parse.INVALID_JSON: 2, parse.NOT_OBJECT: 1}

  # No object at all: every line, and the last one is the cut end.
  _, reasons = parse.parse_completion("no\nrecord", ["a", "b"], cut=True)
  assert reasons == {parse.INVALID_JSON: 1, parse.TRUNCATED: 1}


def test_a_brace_inside_a_value_starts_no_record():
  text = '{"a":"{ not a record","b":2} {"a":"x","b":"{\\"a\\":1}"}'
  records, reasons = parse.parse_completion(text, ["a", "b"], cut=False)
  assert [r["a"] for r in records] == ["{ not a record", "x"]
  assert not reasons


def test_tokens_around_an_object_do_not_hide_it():
  records, reasons = parse.parse_completion(
      'assistant {"a":1,"b":2} </s>', ["a", "b"], cut=False)
  assert records == [{"a": 1, "b": 2}] and not reasons


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({
            "status": None
        }, "null:status"),
        ({
            "quantity": "3"
        }, "type:quantity"),
        ({
            "shipped": 1
        }, "type:shipped"),
        ({
            "quantity": True
        }, "type:quantity"),
        ({
            "status": "lost"
        }, "domain:status"),
        ({
            "amount": "1000000.00"
        }, "range:amount"),
        ({
            "ratio": -0.5
        }, "range:ratio"),
    ],
)
def test_a_value_outside_its_column_is_refused_by_name(change, reason):
  ctx = _ctx()
  plan = plan_fit(ctx)
  profiles = profile_table(ctx.table_schema, ctx.reference_rows)
  checks = parse.column_checks(plan.columns, profiles)
  record = frame.encode_row(ctx.reference_rows[1], plan.columns)
  assert parse.refusal(record, checks) is None

  assert parse.refusal({**record, **change}, checks) == reason


# ---------------------------------------------------------------------------
# the key a fit is stored under
# ---------------------------------------------------------------------------


def test_the_key_is_the_same_wherever_it_is_computed():
  assert plan_fit(_ctx()).spec.key() == plan_fit(_ctx()).spec.key()
  spec = plan_fit(_ctx()).spec
  assert len(spec.key()) == 16
  assert spec.adapter_name() == f"b5-orders-{spec.key()[:8]}"
  assert spec.store_path() == f"orders/{spec.key()}"


@pytest.mark.parametrize(
    "nemo",
    [
        {
            "fit_records": 4000
        },
        {
            "fit_seconds_cap": 60
        },
        {
            "records_per_example": 2
        },
        {
            "lora_rank": 16
        },
        {
            "text_columns": "pool"
        },
    ],
)
def test_a_setting_that_shapes_the_fit_moves_the_key(nemo):
  default = plan_fit(_ctx()).spec.key()
  assert plan_fit(_ctx(generator_config=_config(**nemo))).spec.key() != default


@pytest.mark.parametrize(
    "nemo",
    [
        {
            "row_temperature": 0.5
        },
        {
            "sequences_per_request": 8
        },
        {
            "record_guide": "schema"
        },
        {
            "adapters_uri": "gs://bucket/adapters"
        },
    ],
)
def test_a_setting_that_only_shapes_sampling_keeps_the_key(nemo):
  default = plan_fit(_ctx()).spec.key()
  assert plan_fit(_ctx(generator_config=_config(**nemo))).spec.key() == default


def test_the_sample_the_base_model_and_the_served_context_move_the_key():
  default = plan_fit(_ctx()).spec.key()
  assert plan_fit(_ctx(reference_digest="digest-2")).spec.key() != default

  def serving(**changes) -> object:
    return DEFAULT_CONFIG.model_copy(
        update={
            "serving":
                ServingSettings(**{
                    "model_uri": "gs://b/models/smollm3/3b/v1/",
                    **changes
                })
        })

  base = plan_fit(_ctx(generator_config=serving())).spec
  assert base.base_model == "gs://b/models/smollm3/3b/v1/"
  assert base.context_tokens == 8192
  other_model = serving(model_uri="gs://b/models/tinyllama/1.1b/v1/")
  assert plan_fit(_ctx(generator_config=other_model)).spec.key() != base.key()
  shorter = serving(vllm_max_model_len="4096")
  assert plan_fit(_ctx(generator_config=shorter)).spec.key() != base.key()
  t4 = serving(gpu="t4")
  assert plan_fit(_ctx(generator_config=t4)).spec.key() != base.key()
  # ADR 0056: how often the server is read changes what is recorded and no
  # row, so no adapter is fitted again for it.
  unsampled = serving(telemetry_sample_seconds=0)
  assert plan_fit(_ctx(generator_config=unsampled)).spec.key() == base.key()


# ---------------------------------------------------------------------------
# the engine
# ---------------------------------------------------------------------------


def test_the_engine_is_registered_and_imports_no_torch():
  assert get_engine("b5_nemo_safe_synthesizer") is B5NemoSafeSynthesizerEngine
  assert "torch" not in sys.modules or "sdfb_core" not in getattr(
      sys.modules["torch"], "__file__", "")


def test_rows_carry_the_models_values_and_b2s_keys():
  ctx = _fitted_ctx()
  engine = B5NemoSafeSynthesizerEngine()
  engine.setup(_client(ctx), ctx)

  rows = [
      r.model_dump()
      for r in engine.generate_batch(12, GenerationConfig(seed=7))
  ]

  assert len(rows) == 12
  taught = {
      json.dumps(frame.encode_row(row,
                                  plan_fit(ctx).columns), sort_keys=True)
      for row in ctx.reference_rows
  }
  columns = plan_fit(ctx).columns
  for row in rows:
    # The model's columns arrive together, as one reference row holds them.
    assert json.dumps(frame.encode_row(row, columns), sort_keys=True) in taught
    assert row["region"] == "north"
    assert row["empty"] is None
    assert isinstance(row["ordered_on"], dt.date)
    assert isinstance(row["amount"], decimal.Decimal)


def test_the_record_schema_says_what_the_checks_check():
  ctx = _ctx()
  columns = plan_fit(ctx).columns
  profiles = profile_table(ctx.table_schema, ctx.reference_rows)
  schema = parse.record_schema(parse.column_checks(columns, profiles))

  # Every column once, in the order the model was taught, and nothing else.
  assert list(schema["properties"]) == _MODEL_COLUMNS
  assert schema["required"] == _MODEL_COLUMNS
  assert schema["additionalProperties"] is False
  properties = schema["properties"]
  # A category of the sample; null only where the column is NULLABLE.
  assert properties["status"] == {"enum": ["open", "paid", "void"]}
  assert properties["shipped"] == {"enum": [False, True, None]}
  # A number inside the sample's range, whole bounds for an integer; null
  # beside it where the column is NULLABLE.
  null = {"type": "null"}
  assert properties["quantity"] == {
      "anyOf": [{
          "type": "integer",
          "minimum": 1,
          "maximum": 4
      }, null]
  }
  assert properties["ratio"] == {
      "anyOf": [{
          "type": "number",
          "minimum": 0.0,
          "maximum": 2.0
      }, null]
  }
  # A decimal travels as text: its range is `refusal`'s, not the schema's.
  assert properties["amount"] == {"anyOf": [{"type": "string"}, null]}
  # What the schema allows, the checks accept.
  checks = parse.column_checks(columns, profiles)
  for row in ctx.reference_rows[:20]:
    assert parse.refusal(frame.encode_row(row, columns), checks) is None


def test_a_guided_completion_is_one_record_of_the_tables_schema(caplog):
  ctx = _fitted_ctx(generator_config=_config(record_guide="schema"))
  client = _client(ctx)
  engine = B5NemoSafeSynthesizerEngine()
  engine.setup(client, ctx)

  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    rows = list(engine.generate_batch(12, GenerationConfig(seed=7)))

  assert len(rows) == 12
  # Every request carried the record's schema, the same one.
  assert client.schemas_seen and all(client.schemas_seen)
  assert list(client.schemas_seen[0]["properties"]) == _MODEL_COLUMNS
  sampled = next(r.getMessage()
                 for r in caplog.records
                 if "nemo_sampled" in r.getMessage())
  # One record a completion: as many sequences as records drawn.
  assert "guide=schema" in sampled
  assert "sequences=12" in sampled and "drawn=12" in sampled


def test_a_guide_is_the_default_and_off_sends_no_schema():
  """On the same five adapters the share of records accepted went from
    0.00-0.93 to 0.78-0.997 with the guide (2026-12-17)."""
  assert DEFAULT_CONFIG.nemo.record_guide == "schema"
  guided = _fitted_ctx()
  client = _client(guided)
  engine = B5NemoSafeSynthesizerEngine()
  engine.setup(client, guided)
  list(engine.generate_batch(12, GenerationConfig(seed=7)))
  assert client.schemas_seen and all(client.schemas_seen)

  ctx = _fitted_ctx(generator_config=_unguided())
  client = _client(ctx)
  engine = B5NemoSafeSynthesizerEngine()
  engine.setup(client, ctx)
  list(engine.generate_batch(12, GenerationConfig(seed=7)))
  assert client.schemas_seen and not any(client.schemas_seen)


def test_the_same_seed_gives_the_same_rows():
  ctx = _fitted_ctx()

  def run(seed: int) -> list[dict]:
    engine = B5NemoSafeSynthesizerEngine()
    engine.setup(_client(ctx), ctx)
    return [
        r.model_dump()
        for r in engine.generate_batch(9, GenerationConfig(seed=seed))
    ]

  def model_part(rows: list[dict]) -> list[dict]:
    return [{name: row[name] for name in _MODEL_COLUMNS} for row in rows]

  assert model_part(run(3)) == model_part(run(3))
  assert model_part(run(3)) != model_part(run(4))


def test_no_pool_is_built_for_text_the_model_writes():
  ctx = _fitted_ctx()
  client = _client(ctx)
  engine = B5NemoSafeSynthesizerEngine()
  engine.setup(client, ctx)
  assert "note" not in engine._free_text_cols

  list(engine.generate_batch(6, GenerationConfig(seed=1)))

  # Every call the fake saw was a completion: one request for six rows at
  # three records a completion, and no guided-JSON pool call.
  assert client.call_count == 1


class _Garbage(FakeModelClient):
  """A model that never writes a record."""

  def __init__(self) -> None:
    super().__init__(responses=[{}])
    self.sequences = 0

  def complete_text(self, prompt, *, seeds, **_):  # pylint: disable=arguments-differ
    self.sequences += len(seeds)
    return [Completion("no json here", "stop") for _ in seeds]


def test_a_refused_record_is_drawn_again_within_a_bound_and_never_padded():
  ctx = _fitted_ctx(generator_config=_unguided())
  client = _Garbage()
  engine = B5NemoSafeSynthesizerEngine()
  engine.setup(client, ctx)

  rows = list(engine.generate_batch(6, GenerationConfig(seed=1)))

  assert not rows
  # Four draws per row asked, at three records a completion: 8 sequences.
  assert client.sequences == 8


class _HalfValid(FakeModelClient):
  """Every other record names a category the sample does not hold."""

  def __init__(self, pool: list[dict]) -> None:
    super().__init__(reference_pool=pool)
    # Completions asked for, over every request.
    self.call_count_of_seeds = 0

  def complete_text(self, prompt, *, model, seeds, max_tokens, temperature,
                    **kwargs):
    out = []
    for completion in super().complete_text(
        prompt,
        model=model,
        seeds=seeds,
        max_tokens=max_tokens,
        temperature=temperature,
        **kwargs):
      lines = completion.text.splitlines()
      lines[0] = lines[0].replace('"open"', '"lost"').replace(
          '"paid"', '"lost"').replace('"void"', '"lost"')
      out.append(Completion("\n".join(lines), completion.finish_reason))
    self.call_count_of_seeds += len(seeds)
    return out


def test_refused_records_are_made_up_for_by_more_completions():
  ctx = _fitted_ctx(generator_config=_unguided())
  plan = plan_fit(ctx)
  client = _HalfValid(
      [frame.encode_row(row, plan.columns) for row in ctx.reference_rows])
  engine = B5NemoSafeSynthesizerEngine()
  engine.setup(client, ctx)

  rows = list(engine.generate_batch(10, GenerationConfig(seed=5)))

  assert len(rows) == 10
  assert all(r.model_dump()["status"] != "lost" for r in rows)
  assert client.call_count > 1


class _FloatsForIntegers(FakeModelClient):
  """A model taught an integer column as floats, as NeMo Safe Synthesizer
    teaches one that has NULLs: it writes `3.0` for 3."""

  def complete_text(self, prompt, *, model, seeds, max_tokens, temperature,
                    **kwargs):
    out = []
    for completion in super().complete_text(
        prompt,
        model=model,
        seeds=seeds,
        max_tokens=max_tokens,
        temperature=temperature,
        **kwargs):
      lines = []
      for line in completion.text.splitlines():
        record = json.loads(line)
        if isinstance(record.get("quantity"), int):
          record["quantity"] = float(record["quantity"])
        lines.append(json.dumps(record, separators=(",", ":")))
      out.append(Completion("\n".join(lines), completion.finish_reason))
    return out


def test_an_integer_written_as_a_float_is_that_integer(caplog):
  ctx = _fitted_ctx()
  plan = plan_fit(ctx)
  client = _FloatsForIntegers(reference_pool=[
      frame.encode_row(row, plan.columns) for row in ctx.reference_rows
  ])
  engine = B5NemoSafeSynthesizerEngine()
  engine.setup(client, ctx)

  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    rows = [
        r.model_dump()
        for r in engine.generate_batch(12, GenerationConfig(seed=2))
    ]

  assert len(rows) == 12
  assert "type:quantity" not in caplog.text
  quantities = [row["quantity"] for row in rows if row["quantity"] is not None]
  assert quantities and all(isinstance(q, int) for q in quantities)


@pytest.mark.parametrize(
    ("column", "written", "read"),
    [
        ("updated_at", "2026-01-01T10:30:00+02:00",
         "2026-01-01T08:30:00+00:00"),
        ("updated_at", "2026-01-01T08:30:00Z", "2026-01-01T08:30:00+00:00"),
        ("updated_at", "2026-01-01T08:30:00.250000+00:00",
         "2026-01-01T08:30:00.250000+00:00"),
        ("updated_at", "2026-01-01T08:30:00", None),
        ("updated_at", "2026-01-01", None),
        ("ordered_on", "2026-01-03", "2026-01-03"),
        ("ordered_on", "2026-01-03T00:00:00", None),
    ],
)
def test_a_date_or_time_is_read_in_its_columns_notation_or_refused(
    column, written, read):
  # A batch's timestamps are checked as one column downstream: one value
  # in another notation would fail the whole batch, so it is read as the
  # same instant in UTC, or refused when it names no instant.
  columns = plan_fit(_ctx()).columns
  checks = parse.column_checks(columns, {})
  record = frame.encode_row(_rows(1)[0], columns)
  record[column] = written

  out = parse.utc_instants(record, columns)

  if read is None:
    assert parse.refusal(out, checks) == f"type:{column}"
  else:
    assert out[column] == read
    assert parse.refusal(out, checks) is None


def test_a_timestamp_is_taught_as_an_instant_in_utc():
  columns = {c.name: c for c in plan_fit(_ctx()).columns}
  column = columns["updated_at"]
  naive = dt.datetime(2026, 1, 1, 8, 30)
  madrid = dt.datetime(
      2026, 1, 1, 9, 30, tzinfo=dt.timezone(dt.timedelta(hours=1)))

  assert frame.wire_value(column, naive) == "2026-01-01T08:30:00+00:00"
  assert frame.wire_value(column, madrid) == "2026-01-01T08:30:00+00:00"
  assert frame.wire_value(
      column, "2026-01-01T08:30:00Z") == ("2026-01-01T08:30:00+00:00")


def test_a_fraction_in_an_integer_column_is_still_refused():
  columns = plan_fit(_ctx()).columns
  checks = parse.column_checks(columns, {})
  record = frame.encode_row(_rows(1)[0], columns)
  record["quantity"] = 2.5

  assert parse.whole_numbers(record, columns)["quantity"] == 2.5
  assert parse.refusal(parse.whole_numbers(record, columns),
                       checks) == "type:quantity"
  record["quantity"] = 2.0
  kept = parse.whole_numbers(record, columns)
  assert kept["quantity"] == 2 and isinstance(kept["quantity"], int)
  assert parse.refusal(kept, checks) is None


class _OneLost(FakeModelClient):
  """The first completion of every request is lost on the way."""

  def complete_text(self, prompt, *, model, seeds, max_tokens, temperature,
                    **kwargs):
    out = super().complete_text(
        prompt,
        model=model,
        seeds=seeds,
        max_tokens=max_tokens,
        temperature=temperature,
        **kwargs)
    return [Completion("", FINISH_ERROR), *out[1:]]


def test_a_lost_request_is_drawn_again_and_counted(caplog):
  ctx = _fitted_ctx(generator_config=_unguided())
  plan = plan_fit(ctx)
  client = _OneLost(reference_pool=[
      frame.encode_row(row, plan.columns) for row in ctx.reference_rows
  ])
  engine = B5NemoSafeSynthesizerEngine()
  engine.setup(client, ctx)

  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    rows = list(engine.generate_batch(9, GenerationConfig(seed=3)))

  assert len(rows) == 9
  assert "request_error" in caplog.text


def test_a_later_batch_asks_once_for_what_an_earlier_one_learned():
  ctx = _fitted_ctx(generator_config=_unguided())
  plan = plan_fit(ctx)
  pool = [frame.encode_row(row, plan.columns) for row in ctx.reference_rows]
  client = _HalfValid(pool)
  engine = B5NemoSafeSynthesizerEngine()
  engine.setup(client, ctx)

  first = list(engine.generate_batch(12, GenerationConfig(seed=5)))
  requests_of_first = client.call_count
  second = list(engine.generate_batch(12, GenerationConfig(seed=6)))

  # The first batch believed every record and had to ask again; the second
  # sized its request from the share the first one saw.
  assert len(first) == len(second) == 12
  assert requests_of_first > 1
  assert client.call_count - requests_of_first == 1
  # The rows do not depend on what was learned: a fresh engine, which asks
  # in more requests, writes the same second batch.
  fresh = B5NemoSafeSynthesizerEngine()
  fresh.setup(_HalfValid(pool), ctx)
  again = list(fresh.generate_batch(12, GenerationConfig(seed=6)))
  assert [r.model_dump() for r in again] == [r.model_dump() for r in second]


def test_the_engine_hands_over_what_it_drew_and_starts_again():
  ctx = _fitted_ctx(generator_config=_unguided())
  plan = plan_fit(ctx)
  client = _HalfValid(
      [frame.encode_row(row, plan.columns) for row in ctx.reference_rows])
  engine = B5NemoSafeSynthesizerEngine()
  engine.setup(client, ctx)

  # ADR 0056: nothing asked of the model yet, nothing to say.
  assert engine.drain_sampling() is None
  list(engine.generate_batch(10, GenerationConfig(seed=5)))
  list(engine.generate_batch(6, GenerationConfig(seed=6)))
  drawn = engine.drain_sampling()

  assert drawn is not None
  assert drawn["rows_requested"] == 16
  assert drawn["sequences"] == client.call_count_of_seeds
  assert drawn["rows_valid"] >= 16 and drawn["rows_short"] == 0
  # Every record drawn was either accepted or refused for a reason.
  assert drawn["rows_drawn"] == drawn["rows_valid"] + drawn["rows_rejected"]
  assert drawn["rows_rejected"] > 0
  assert sum(drawn["rejection_reasons"].values()) == drawn["rows_rejected"]
  assert drawn["rows_cut"] == 0
  assert drawn["guide"] == "off"
  # What joins the row to its adapter's `adapter_fits` rows.
  assert drawn["adapter_key"] == plan.spec.key()
  assert drawn["adapter_name"] == engine._served
  # Handed over once: the next row starts from nothing.
  assert engine.drain_sampling() is None
  list(engine.generate_batch(3, GenerationConfig(seed=7)))
  assert engine.drain_sampling()["rows_requested"] == 3


def test_an_engine_that_asks_no_model_has_nothing_to_hand_over():
  ctx = _ctx()
  engine = get_engine("b2_library")()
  engine.setup(_client(ctx), ctx)

  list(engine.generate_batch(4, GenerationConfig(seed=1)))

  assert engine.drain_sampling() is None


def test_a_copy_of_the_engine_keeps_its_counts_apart():
  ctx = _fitted_ctx(generator_config=_unguided())
  engine = B5NemoSafeSynthesizerEngine()
  engine.setup(_client(ctx), ctx)
  list(engine.generate_batch(4, GenerationConfig(seed=1)))

  # An engine is copied by pickling (a DoFn's graph): the counts are plain
  # data, and the lock they are added under is the module's.
  copy = pickle.loads(pickle.dumps(engine))

  assert copy._drawn.requested == 4
  assert engine.drain_sampling()["rows_requested"] == 4
  assert copy._drawn.requested == 4


def test_a_table_with_no_adapter_fails_when_asked_for_rows_not_before():
  ctx = _ctx()  # no adapter store
  engine = B5NemoSafeSynthesizerEngine()
  engine.setup(_client(ctx), ctx)  # does not raise

  with pytest.raises(AdapterUnavailableError, match="no adapter"):
    list(engine.generate_batch(2, GenerationConfig(seed=1)))


def test_a_failed_fit_is_no_adapter():
  ctx = _ctx()
  plan = plan_fit(ctx)
  failed = failed_manifest(plan.spec.key(), "a record needs 9000 tokens")
  ctx = ctx.model_copy(update={
      "adapter_store":
          _Store({plan.spec.store_path(): failed.model_dump_json()})
  })
  engine = B5NemoSafeSynthesizerEngine()
  engine.setup(_client(ctx), ctx)

  assert not AdapterManifest.model_validate_json(
      failed.model_dump_json()).fitted
  with pytest.raises(AdapterUnavailableError):
    list(engine.generate_batch(2, GenerationConfig(seed=1)))


class _JsonOnly:
  """A model client that cannot continue a prompt."""

  def generate_json(self, prompt, json_schema, **_):
    del prompt, json_schema
    return []


def test_a_client_that_cannot_continue_a_prompt_is_said_so():
  ctx = _fitted_ctx()
  engine = B5NemoSafeSynthesizerEngine()
  engine.setup(_JsonOnly(), ctx)

  with pytest.raises(AdapterUnavailableError, match="continue a prompt"):
    list(engine.generate_batch(2, GenerationConfig(seed=1)))


def test_the_pool_branch_reads_no_adapter():
  ctx = _fitted_ctx().model_copy(update={"pool_branch": True})
  engine = B5NemoSafeSynthesizerEngine()
  engine.setup(_client(ctx), ctx)
  assert engine._manifest is None and engine._plan is None


def test_a_driven_child_keeps_its_parents_keys():
  ctx = _fitted_ctx(
      fanout={
          "driving_cols": ["customer_id"],
          "histogram": {
              "2": 1
          },
          "cells": None,
          "exact_cells": False,
      })
  engine = B5NemoSafeSynthesizerEngine()
  engine.setup(_client(ctx), ctx)

  rows = [
      r.model_dump() for r in engine.generate_for_keys([(501,), (502,), (
          503,)], GenerationConfig(seed=2, batch_size=64))
  ]

  assert sorted({row["customer_id"] for row in rows}) == [501, 502, 503]
  assert len(rows) == 6
  assert all(row["status"] in {"open", "paid", "void"} for row in rows)


def test_a_column_claimed_after_the_fit_is_parsed_and_never_overwritten():
  ctx = _fitted_ctx()
  plan = plan_fit(ctx)
  # The job has since made `status` a key column (a parent's keys, handed
  # over as a side input, claim their columns). The context carries the
  # launch's key, so the adapter is still found: it writes `status`, and
  # the engine no longer puts it into a row.
  claimed = ctx.model_copy(update={
      "pk_columns": ["order_id", "status"],
      "adapter_key": plan.spec.key(),
  })
  assert plan_fit(claimed).spec.key() != plan.spec.key()
  engine = B5NemoSafeSynthesizerEngine()
  engine.setup(_client(ctx), claimed)

  assert "status" in engine._names
  assert "status" not in [c.name for c in engine._columns]
  assert len(list(engine.generate_batch(3, GenerationConfig(seed=1)))) == 3


# ---------------------------------------------------------------------------
# what a refused record says about itself (ADR 0054 D14)
# ---------------------------------------------------------------------------


def test_a_stretch_that_does_not_parse_says_where_it_broke():
  good = '{"a":1,"b":"x"}'
  # No comma before "b": the reader stops there, with `a` just written.
  broken = '{"a":2 "b":"y"}'
  text = f'{good}\nnot a record\n{broken} {good}'
  refused: list[parse.Refused] = []

  records, reasons = parse.parse_completion(
      text, ["a", "b"], cut=False, refused=refused)

  assert records == [{"a": 1, "b": "x"}, {"a": 1, "b": "x"}]
  assert reasons == {"invalid_json": 2}
  assert len(refused) == 2
  line, record = refused[0], refused[1]
  assert (line.text, line.column) == ("not a record", "")
  assert record.text == broken + " "
  assert record.error == "Expecting ',' delimiter"
  assert record.column == "a" and record.text[record.at:].startswith('"b"')
  # Without the list the parser keeps nothing of what it refused.
  assert parse.parse_completion(
      text, ["a", "b"], cut=False) == (records, reasons)


def test_a_value_the_landing_type_cannot_hold_is_refused():
  ctx = _ctx()
  profiles = profile_table(ctx.table_schema, ctx.reference_rows)
  columns, _ = frame.plan_model_columns(ctx, profiles)
  # `note` is a STRING in the source that lands as a DATE.
  checks = parse.column_checks(columns, profiles, {"note": "DATE"})
  record = frame.encode_row(ctx.reference_rows[0], columns)

  assert parse.refusal({**record, "note": "1996-04-17"}, checks) is None
  assert parse.refusal({
      **record, "note": "1996-04-00"
  }, checks) == "landing_type:note"
  assert parse.refusal({
      **record, "note": "1996-04"
  }, checks) == ("landing_type:note")
  # Without a landing schema the source contract is all there is.
  assert parse.refusal({
      **record, "note": "1996-04-00"
  }, parse.column_checks(columns, profiles)) is None


class _BreaksRecords(FakeModelClient):
  """An adapter that has not learnt the comma before `quantity`: it leaves
    it out of every record but one in ``keep``."""

  keep = 10
  written = 0

  def complete_text(self, prompt, *, model, seeds, max_tokens, temperature,
                    **kwargs):
    out = []
    for completion in super().complete_text(
        prompt,
        model=model,
        seeds=seeds,
        max_tokens=max_tokens,
        temperature=temperature,
        **kwargs):
      lines = completion.text.splitlines()
      for index, line in enumerate(lines):
        self.written += 1
        if self.written % self.keep:
          lines[index] = line.replace(',"quantity":', ' "quantity":')
      out.append(Completion("\n".join(lines), completion.finish_reason))
    return out


def _broken_engine(prompt_debug: str = "off", **manifest_fit):
  ctx = _ctx(prompt_debug=prompt_debug)
  plan = plan_fit(ctx)
  manifest = fake_manifest(plan)
  manifest = manifest.model_copy(
      update={"fit": manifest.fit.model_copy(update=manifest_fit)})
  ctx = ctx.model_copy(update={
      "adapter_store":
          _Store({plan.spec.store_path(): manifest.model_dump_json()})
  })
  client = _BreaksRecords(reference_pool=[
      frame.encode_row(row, plan.columns) for row in ctx.reference_rows
  ])
  engine = B5NemoSafeSynthesizerEngine()
  return engine, client, ctx


def _logged(caplog, name: str) -> list[dict]:
  found = []
  for record in caplog.records:
    fields = parse_milestone(record.getMessage())
    if fields and fields.get("name") == name:
      found.append({**fields, "level": record.levelno})
  return found


def test_a_batch_says_which_json_error_and_which_column_broke_its_records(
    caplog):
  engine, client, ctx = _broken_engine()
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    engine.setup(client, ctx)
    for seed in range(4):
      list(engine.generate_batch(40, GenerationConfig(seed=seed)))

  sampled = _logged(caplog, "nemo_sampled")
  assert sampled
  errors = json.loads(sampled[0]["json_errors"])
  broke_at = json.loads(sampled[0]["broke_at"])
  assert list(errors) == ["Expecting ',' delimiter"]
  # The column whose value had just been written when the reader stopped.
  assert list(broke_at) == ["amount"]
  assert errors["Expecting ',' delimiter"] == broke_at["amount"] > 0
  # Nothing of a record is logged unless the launch asks for samples.
  assert not _logged(caplog, "nemo_refused_sample")
  # Nine records in ten refused: said once, as an error.
  poor = _logged(caplog, "nemo_adapter_poor")
  assert len(poor) == 1 and poor[0]["level"] == logging.ERROR
  assert 0 < float(poor[0]["valid_share"]) < 0.25


@pytest.mark.parametrize("mode", ["redacted", "full"])
def test_samples_of_what_was_refused_are_few_and_masked_unless_full(
    caplog, mode):
  engine, client, ctx = _broken_engine(prompt_debug=mode)
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    engine.setup(client, ctx)
    for seed in range(4):
      list(engine.generate_batch(40, GenerationConfig(seed=seed)))

  samples = _logged(caplog, "nemo_refused_sample")
  # Three of a kind for the table, however many batches refused records.
  assert len(samples) == 3
  for sample in samples:
    assert sample["reason"] == "invalid_json" and sample["column"] == "amount"
    assert sample["mode"] == mode
    text = json.loads(sample["text"])
    letters = {char for char in text if char.isalpha()}
    digits = {char for char in text if char.isdigit()}
    if mode == "redacted":
      assert letters <= {"a"} and digits <= {"9"}
      assert sample["level"] == logging.INFO
      # The shape is kept: the keys are still quoted, the comma is missing.
      assert '" "aaaaaaaa":' in text
    else:
      assert ' "quantity":' in text
      assert sample["level"] == logging.WARNING


def _cut_manifest(**fit):
  plan = plan_fit(_ctx())
  manifest = fake_manifest(plan)
  return plan, manifest.model_copy(
      update={"fit": manifest.fit.model_copy(update=fit)})


def test_a_fit_the_cap_cut_says_so_and_what_would_finish(caplog):
  plan, manifest = _cut_manifest(
      stopped_by="seconds",
      optimizer_steps=1292,
      planned_steps=3125,
      records=25000,
      seconds=3600.0)
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    assert log_fit_cut(plan.spec.table, manifest)

  cut = _logged(caplog, "nemo_fit_cut")
  assert len(cut) == 1 and cut[0]["level"] == logging.WARNING
  assert cut[0]["adapter"] == plan.spec.adapter_name()
  assert int(cut[0]["fit_steps"]) == 1292
  assert int(cut[0]["planned_steps"]) == 3125
  assert float(cut[0]["steps_share"]) == pytest.approx(0.413)
  # 25,000 records x 1,292 / 3,125 steps, a tenth to spare, in hundreds.
  assert int(cut[0]["fit_records_in_cap"]) == 9300


def test_a_fit_that_ended_by_itself_says_nothing(caplog):
  plan, manifest = _cut_manifest()
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    assert not log_fit_cut(plan.spec.table, manifest)
  assert not _logged(caplog, "nemo_fit_cut")


def test_a_worker_process_does_not_say_a_cut_fit_again(caplog):
  """The fit stage says it once a table and job; every process that read
    the manifest said it too, 34 lines for five adapters (2026-12-17)."""
  engine, client, ctx = _broken_engine(
      stopped_by="seconds", optimizer_steps=10, planned_steps=20)
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    engine.setup(client, ctx)
  assert not _logged(caplog, "nemo_fit_cut")
  ready = _logged(caplog, "nemo_ready")
  assert [(line["fit_stopped_by"], line["guide"]) for line in ready
         ] == [("seconds", "schema")]


# ---------------------------------------------------------------------------
# a completion that holds nothing, and one that ran into whitespace
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("text", ["", "\n", "  \n \n"])
def test_a_completion_that_holds_nothing_is_one_no_record(text):
  """One adapter answered 8,000 requests with nothing, and each counted as
    nothing drawn and nothing refused (2026-12-16)."""
  refused: list = []
  records, reasons = parse.parse_completion(
      text, _MODEL_COLUMNS, cut=False, refused=refused)
  assert not records and dict(reasons) == {"no_record": 1}
  assert [(item.reason, item.text) for item in refused] == [("no_record", text)]


def _first_columns(until: str) -> str:
  """A record's start, up to and with the value of ``until``."""
  row = frame.encode_row(_rows(1)[0], plan_fit(_ctx()).columns)
  text = json.dumps(row, separators=(",", ":"))
  key = json.dumps(until) + ":"
  end = text.index(",", text.index(key))
  return text[:end]


def test_a_cut_completion_that_was_writing_whitespace_is_a_whitespace_run():
  """A server left at its defaults lets a guided record hold whitespace,
    and the model wrote it until its tokens ran out on 22 % of one table's
    sequences, 2,462 of 2,468 of them after one number column
    (2026-12-17)."""
  written = _first_columns("ratio")
  refused: list = []
  records, reasons = parse.parse_completion(
      written + "   \n" * 40, _MODEL_COLUMNS, cut=True, refused=refused)

  assert not records and dict(reasons) == {"whitespace_run": 1}
  assert len(refused) == 1
  item = refused[0]
  assert item.column == "ratio" and item.error == "Expecting ',' delimiter"
  # The sample starts where the record stops, not 100 characters into the
  # whitespace.
  assert item.at == len(written) and item.text[:item.at] == written


def test_a_completion_cut_inside_a_value_is_still_truncated():
  written = _first_columns("ratio")
  for tail in ("", " ", "   \n"):
    _, reasons = parse.parse_completion(
        written + tail, _MODEL_COLUMNS, cut=True)
    assert dict(reasons) == {"truncated": 1}, tail
  # Whitespace alone until the tokens ran out is a run too.
  _, reasons = parse.parse_completion(" \n" * 30, _MODEL_COLUMNS, cut=True)
  assert dict(reasons) == {"whitespace_run": 1}
  # Not cut: the same text is a record that does not parse.
  _, reasons = parse.parse_completion(
      written + "   \n" * 40, _MODEL_COLUMNS, cut=False)
  assert dict(reasons) == {"invalid_json": 1}


class _Silent(FakeModelClient):
  """An adapter that ends every completion before writing anything."""

  def __init__(self) -> None:
    super().__init__(responses=[{}])
    self.sequences = 0

  def complete_text(self, prompt, *, seeds, **_):  # pylint: disable=arguments-differ
    self.sequences += len(seeds)
    return [Completion("", "stop") for _ in seeds]


def test_an_adapter_that_writes_nothing_is_said_once_and_asked_no_more(caplog):
  ctx = _fitted_ctx(prompt_debug="redacted")
  client = _Silent()
  engine = B5NemoSafeSynthesizerEngine()
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    engine.setup(client, ctx)
    # Four draws a row: 240 empty completions, past the 200 that decide.
    assert not list(engine.generate_batch(60, GenerationConfig(seed=1)))
    asked = client.sequences
    assert not list(engine.generate_batch(60, GenerationConfig(seed=2)))

  assert asked == 240 and client.sequences == asked
  # An empty completion is a record drawn and refused, by name.
  sampled = _logged(caplog, "nemo_sampled")
  assert sum(int(line["drawn"]) for line in sampled) == 240
  assert all(int(line["valid"]) == 0 for line in sampled)
  assert {key for line in sampled for key in json.loads(line["reasons"])
         } == {"no_record"}
  said = _logged(caplog, "nemo_adapter_poor")
  assert len(said) == 1
  poor = said[0]
  assert poor["level"] == logging.ERROR and poor["sampling"] == "stopped"
  assert int(poor["valid"]) == 0 and int(poor["drawn"]) == 240
  samples = _logged(caplog, "nemo_refused_sample")
  assert len(samples) == 3
  assert {(s["reason"], int(s["length"])) for s in samples} == {("no_record", 0)
                                                               }


def test_a_server_that_does_not_answer_stops_nothing():
  """A request that fails is no record drawn: the adapter is not judged
    by a server that is away."""

  class _Away(_Silent):

    def complete_text(self, prompt, *, seeds, **_):  # pylint: disable=arguments-differ
      self.sequences += len(seeds)
      return [Completion("", FINISH_ERROR) for _ in seeds]

  ctx = _fitted_ctx()
  client = _Away()
  engine = B5NemoSafeSynthesizerEngine()
  engine.setup(client, ctx)
  assert not list(engine.generate_batch(60, GenerationConfig(seed=1)))
  asked = client.sequences
  assert not list(engine.generate_batch(60, GenerationConfig(seed=2)))
  assert client.sequences == 2 * asked


# ---------------------------------------------------------------------------
# what is wrong with a refused value
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("column,value,detail", [
    ("updated_at", "2024-13-05T10:00:00+00:00", "month out of range"),
    ("updated_at", "2024-02-30T10:00:00+00:00", "day out of range"),
    ("updated_at", "2024-02-03T25:00:00+00:00", "hour out of range"),
    ("updated_at", "2024-02-03T10:61:00+00:00", "minute out of range"),
    ("updated_at", "2024-02-03T10:00:00", "no offset"),
    ("updated_at", "2024-02-03", "no time of day"),
    ("updated_at", "2024/02/03 10:00:00+00:00", "not written as a TIMESTAMP"),
    ("ordered_on", "2024-02-03T10:00:00", "a time on a DATE"),
    ("ordered_on", "2024-00-03", "month out of range"),
    ("ordered_on", "2024-2-3", "not in the notation of its column"),
    ("quantity", "seven", "text for a INT64 column"),
    ("note", 7, "a number for a STRING column"),
])
def test_a_refused_value_says_what_is_wrong_with_it_and_not_the_value(
    column, value, detail):
  """84 refused dates and times of one launch were shown as a well-formed
    shape and no reason: the fault was in digits the shape hides
    (2026-12-17)."""
  ctx = _ctx()
  plan = plan_fit(ctx)
  profiles = profile_table(ctx.table_schema, ctx.reference_rows)
  checks = parse.column_checks(plan.columns, profiles)
  record = {
      **frame.encode_row(ctx.reference_rows[0], plan.columns), column: value
  }
  reason = parse.refusal(record, checks)
  assert reason == f"type:{column}"
  said = parse.refusal_detail(reason, record, checks)
  assert said == detail
  assert str(value) not in said


def test_a_value_outside_the_range_or_the_landing_type_says_which_side():
  ctx = _ctx()
  plan = plan_fit(ctx)
  profiles = profile_table(ctx.table_schema, ctx.reference_rows)
  row = frame.encode_row(ctx.reference_rows[0], plan.columns)
  checks = parse.column_checks(plan.columns, profiles)
  for value, side in ((10**9, "above"), (-(10**9), "below")):
    record = {**row, "quantity": value}
    assert parse.refusal(record, checks) == "range:quantity"
    assert parse.refusal_detail(
        "range:quantity", record,
        checks) == (f"{side} the reference sample's range")
  landing = parse.column_checks(plan.columns, profiles, {"note": "DATE"})
  record = {**row, "note": "1996-04-00"}
  assert parse.refusal(record, landing) == "landing_type:note"
  assert parse.refusal_detail("landing_type:note", record,
                              landing) == "day out of range"
  # A reason that says it all, or names no column, adds nothing.
  assert parse.refusal_detail("domain:status", row, checks) == ""
  assert parse.refusal_detail("record_model", row, checks) == ""
