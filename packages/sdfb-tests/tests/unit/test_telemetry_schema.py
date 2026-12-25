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
"""The telemetry tables' contract: the columns a row holds are the committed
schema's, and what reads an adapter's two files reads no weight (ADR 0056).

Design: docs/DESIGN.md §7 Validation and the dead-letter queue
(ADR 0056).
"""
from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest
from sdfb_core.telemetry import (
    ADAPTER_FIT_COLUMNS,
    ADAPTER_FITS_TABLE,
    IDENTITY_COLUMNS,
    REJECTION_REASONS_KEPT,
    SERVING_INTEGER_COLUMNS,
    SERVING_JSON_COLUMNS,
    SERVING_TELEMETRY_COLUMNS,
    SERVING_TELEMETRY_TABLE,
    SERVING_TIME_COLUMNS,
    TABLE_COLUMNS,
    TelemetryIdentity,
    adapter_shape,
    bq_mk_command,
    bq_update_command,
    finite,
    json_text,
    loss_min,
    missing_columns,
    safetensors_header_bytes,
    safetensors_shape,
    schema_path,
    serving_columns,
    sibling_table,
    table_row,
    top_reasons,
)

_ROOT = Path(__file__).resolve().parents[4]
# What `validation_runs` types its own identity columns as.
_VALIDATION_RUNS = _ROOT / "config/bq_schema/synthetic_data_quality/validation_runs.schema.json"


def _fields(table: str) -> list[dict]:
  return json.loads((_ROOT / schema_path(table)).read_text(encoding="utf-8"))


@pytest.mark.parametrize("table", sorted(TABLE_COLUMNS))
def test_a_tables_columns_are_its_schema_files(table):
  assert [f["name"] for f in _fields(table)] == list(TABLE_COLUMNS[table])


@pytest.mark.parametrize("table", sorted(TABLE_COLUMNS))
def test_a_table_opens_with_the_identity_validation_runs_has(table):
  fields = {f["name"]: f for f in _fields(table)}
  runs = {
      f["name"]: f
      for f in json.loads(_VALIDATION_RUNS.read_text(encoding="utf-8"))
  }
  assert list(
      TABLE_COLUMNS[table][:len(IDENTITY_COLUMNS)]) == list(IDENTITY_COLUMNS)
  for column in IDENTITY_COLUMNS:
    # A reader joins the two tables on these: same name, same type.
    assert fields[column]["type"] == runs[column]["type"], column
  assert fields["run_id"]["mode"] == "REQUIRED"
  assert fields["created_at"]["mode"] == "REQUIRED"


@pytest.mark.parametrize("table", sorted(TABLE_COLUMNS))
def test_a_table_is_flat_and_every_other_column_may_be_null(table):
  for field in _fields(table):
    # A nested or repeated column is one the emulator misreads from a file.
    assert field["type"] in {"STRING", "INT64", "FLOAT64", "TIMESTAMP",
                             "BOOL"}, field["name"]
    if field["name"] not in ("run_id", "created_at"):
      assert field["mode"] == "NULLABLE", field["name"]
    assert field["description"], field["name"]


@pytest.mark.parametrize("table", sorted(TABLE_COLUMNS))
def test_no_column_is_a_reserved_word_a_select_would_have_to_quote(table):
  reserved = {"rows", "range", "groups", "values", "column", "by", "window"}
  assert not reserved & set(TABLE_COLUMNS[table])


def test_the_serving_columns_are_typed_as_their_rows_are_converted():
  types = {f["name"]: f["type"] for f in _fields(SERVING_TELEMETRY_TABLE)}

  # `serving_columns` turns a meter's floats, epoch seconds and objects
  # into what these three lists say the table holds: the lists are the
  # schema's, column for column.
  assert {n for n, t in types.items() if t == "INT64"
         } == set(SERVING_INTEGER_COLUMNS)
  assert {n for n, t in types.items() if t == "TIMESTAMP"
         } == {"created_at", *SERVING_TIME_COLUMNS}
  for column in SERVING_JSON_COLUMNS:
    assert types[column] == "STRING", column
  assert types["sampler"] == "BOOL"


def test_a_serving_row_holds_what_a_load_job_takes():
  row = table_row(
      SERVING_TELEMETRY_TABLE,
      serving_columns({
          "run_id": "r1",
          "created_at": "2026-12-18T00:00:00+00:00",
          "process": 4242,
          "requests": 3,
          # The server's counters are floats in its exposition.
          "server_generation_tokens": 1500.0,
          "server_preemptions": None,
          "window_start": 1_797_552_000.0,
          "window_end": 1_797_552_060.5,
          "request_seconds_sum": 12.5,
          "kv_cache_peak": float("nan"),
          "sampler": True,
          "histograms": {
              "ttft": {
                  "sum": 1.5,
                  "count": 3.0,
                  "buckets": {
                      "+Inf": 3.0
                  }
              }
          },
          "rejection_reasons": {
              "no_record": 2
          },
          "timeline": None,
          "not_a_column": 1,
      }))

  assert list(row) == list(SERVING_TELEMETRY_COLUMNS)
  assert row["process"] == 4242 and row["requests"] == 3
  assert row["server_generation_tokens"] == 1500
  assert isinstance(row["server_generation_tokens"], int)
  assert row["server_preemptions"] is None
  assert row["window_start"] == "2026-12-18T00:00:00+00:00"
  assert row["window_end"] == "2026-12-18T00:01:00.500000+00:00"
  assert row["request_seconds_sum"] == 12.5
  # A load job refuses a file that holds NaN.
  assert row["kv_cache_peak"] is None
  assert row["sampler"] is True
  assert json.loads(row["histograms"])["ttft"]["buckets"] == {"+Inf": 3.0}
  assert row["rejection_reasons"] == '{"no_record":2}'
  assert row["timeline"] is None
  assert "not_a_column" not in row
  json.dumps(row, allow_nan=False)


def test_a_value_that_is_not_what_its_column_holds_is_left_out():
  columns = serving_columns({
      "requests": "many",
      "window_start": "yesterday",
      "samples": True,
  })

  assert columns["requests"] is None
  assert columns["window_start"] is None
  # True is not a count.
  assert columns["samples"] is None


def test_a_row_keeps_the_most_frequent_reasons():
  reasons = {f"reason_{i:03d}": i for i in range(1, 81)}

  kept = top_reasons(reasons)

  assert len(kept) == REJECTION_REASONS_KEPT
  assert next(iter(kept)) == "reason_080"
  assert "reason_030" not in kept
  # Ties in name order, and a reason never seen is not one.
  assert list(top_reasons({"b": 2, "a": 2, "c": 0})) == ["a", "b"]


def test_the_tables_sit_beside_validation_runs():
  assert sibling_table("proj.quality.validation_runs",
                       ADAPTER_FITS_TABLE) == "proj.quality.adapter_fits"
  assert sibling_table(
      "proj.quality.validation_runs",
      SERVING_TELEMETRY_TABLE) == "proj.quality.serving_telemetry"
  assert sibling_table("proj:quality.validation_runs",
                       ADAPTER_FITS_TABLE) == "proj:quality.adapter_fits"
  assert sibling_table("", ADAPTER_FITS_TABLE) == ""
  assert sibling_table("validation_runs", ADAPTER_FITS_TABLE) == ""


def test_the_commands_name_the_schema_file_and_the_partition():
  made = bq_mk_command("proj.quality.adapter_fits", ADAPTER_FITS_TABLE)
  assert made == (
      "bq mk --table --schema config/bq_schema/synthetic_data_quality/"
      "adapter_fits.schema.json --time_partitioning_type DAY "
      "--time_partitioning_field created_at proj:quality.adapter_fits")
  assert bq_update_command(
      "proj:quality.adapter_fits", ADAPTER_FITS_TABLE).endswith(
          "adapter_fits.schema.json proj:quality.adapter_fits")


def test_missing_columns_are_named_in_schema_order():
  live = set(ADAPTER_FIT_COLUMNS) - {"progress", "outcome"}
  assert missing_columns(live, ADAPTER_FITS_TABLE) == ["outcome", "progress"]
  assert missing_columns(ADAPTER_FIT_COLUMNS, ADAPTER_FITS_TABLE) == []


def test_a_row_holds_every_column_and_nothing_else():
  row = table_row(
      ADAPTER_FITS_TABLE, {
          "run_id": "r1",
          "loss_last": float("nan"),
          "loss_first": 0.9,
          "not_a_column": "dropped",
      })
  assert list(row) == list(ADAPTER_FIT_COLUMNS)
  assert row["run_id"] == "r1" and row["loss_first"] == 0.9
  # A load job refuses a file that holds NaN.
  assert row["loss_last"] is None
  assert row["progress"] is None


def test_json_text_is_strict_json_with_no_number_that_is_not_one():
  assert finite({
      "a": [1.0, float("inf")],
      "b": float("nan")
  }) == {
      "a": [1.0, None],
      "b": None
  }
  assert json_text({"b": float("nan"), "a": 1}) == '{"a":1,"b":null}'
  assert json_text(None) is None


def test_the_identity_is_the_launchers_half_of_the_identity_columns():
  identity = TelemetryIdentity(
      run_id="r1",
      engine="b5_nemo_safe_synthesizer",
      landing_table="p.d.orders",
      model_uri="gs://b/m",
      launch_run_id="r",
      job_name="sdfb-r",
      config_digest="abc")
  columns = identity.columns()
  # A worker adds its job, its version and the time.
  assert set(columns) | {"job_id", "generator_version", "created_at"
                        } == set(IDENTITY_COLUMNS)
  assert columns["landing_table"] == "p.d.orders"


@pytest.mark.parametrize("flags,method", [
    ({}, "lora"),
    ({
        "use_rslora": True
    }, "rslora"),
    ({
        "use_dora": True,
        "use_rslora": True
    }, "dora"),
])
def test_an_adapters_method_is_its_peft_type_unless_a_flag_names_a_variant(
    flags, method):
  shape = adapter_shape({
      "peft_type": "LORA",
      "r": 32,
      "lora_alpha": 32,
      "lora_dropout": 0.0,
      "target_modules": ["v_proj", "q_proj"],
      "base_model_name_or_path": "/tmp/scratch/tinyllama",
      **flags,
  })
  assert shape == {
      "adapter_method": method,
      "adapter_rank": 32,
      "adapter_alpha": 32.0,
      "adapter_dropout": 0.0,
      "adapter_target_modules": '["q_proj","v_proj"]',
  }


def test_an_adapter_config_that_says_nothing_answers_nothing():
  assert set(adapter_shape({}).values()) == {None}
  # A boolean is not a rank.
  assert adapter_shape({"r": True})["adapter_rank"] is None


def _safetensors(tensors: dict[str, list[int]], weights: bytes = b"") -> bytes:
  header = {"__metadata__": {"format": "pt"}}
  offset = 0
  for name, shape in tensors.items():
    size = 4
    for side in shape:
      size *= side
    header[name] = {
        "dtype": "F32",
        "shape": shape,
        "data_offsets": [offset, offset + size]
    }
    offset += size
  body = json.dumps(header).encode("utf-8")
  return struct.pack("<Q", len(body)) + body + weights


def test_a_weights_files_header_counts_its_tensors_and_parameters():
  data = _safetensors(
      {
          "a.lora_A": [32, 2048],
          "a.lora_B": [2048, 32],
          "scalar": []
      }, b"\x00" * 64)
  needed = safetensors_header_bytes(data)
  assert needed < len(data)
  # The header alone answers: the weights after it are never read.
  assert safetensors_shape(data[:needed]) == {
      "adapter_tensors": 3,
      "trainable_parameters": 32 * 2048 * 2 + 1,
  }


def test_a_header_cut_short_or_not_one_is_refused():
  data = _safetensors({"a": [4, 4]})
  with pytest.raises(ValueError, match="bytes of a"):
    safetensors_shape(data[:20])
  with pytest.raises(ValueError, match="not a safetensors file"):
    safetensors_header_bytes(b"abc")
  with pytest.raises(ValueError, match="not a safetensors file"):
    safetensors_header_bytes(struct.pack("<Q", 0))
  with pytest.raises(ValueError, match="not a safetensors file"):
    safetensors_header_bytes(b"\xff" * 8)


def test_the_lowest_loss_skips_what_is_not_a_number():
  points = [{
      "loss": 0.9
  }, {
      "loss": None
  }, {
      "loss": float("nan")
  }, {
      "loss": 0.4
  }, {
      "step": 3
  }, "not a point"]
  assert loss_min(points) == 0.4
  assert loss_min([]) is None and loss_min(None) is None
