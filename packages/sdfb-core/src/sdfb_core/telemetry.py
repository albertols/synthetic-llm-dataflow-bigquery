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
"""Model-side telemetry: what a job records about the adapters it trained or
reused and about the model server that wrote its rows (ADR 0056).

    adapter_fits        one row per table of an engine that fine-tunes, in
                        every job that trains its adapter or finds it in the
                        store: the adapter's shape, how its fit went, the
                        loss curve, and which job trained it
    serving_telemetry   one row per generation bundle of such a table and
                        per process: the requests its model client sent and
                        what their answers report, the engine's sampling
                        tally, and, from the one process per worker that
                        samples it, the server's own latency histograms and
                        the GPU

The rows land in `synthetic_data_quality`, beside `validation_runs`, and
carry its identity columns, so a reader joins them to the launch's config
snapshot (ADR 0044) on `run_id`. They are a record of the run and never a
part of it: a table that is absent or narrower is not written to, and a row
that cannot be built or loaded costs the job one WARNING.

Every number of a `serving_telemetry` row is what was gained since the
process's previous row, so a reader sums rows and takes the maximum of the
peaks, whatever it groups by.

This module is the tables' contract: their columns (a test holds them equal
to the committed schema files), the identity a launcher hands a worker, and
the two file formats any PEFT adapter is read through. What an engine knows
of its own fit is that engine's to map (`b5_nemo_safe_synthesizer.telemetry`).

Design: docs/DESIGN.md §7 Validation and the dead-letter queue
(ADR 0044, 0056).
"""

from __future__ import annotations

import json
import math
import struct
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

ADAPTER_FITS_TABLE: Final = "adapter_fits"
SERVING_TELEMETRY_TABLE: Final = "serving_telemetry"
SCHEMA_DIR: Final = "config/bq_schema/synthetic_data_quality"
PARTITION_FIELD: Final = "created_at"

# The columns `validation_runs` has too: what a reader joins and filters on.
IDENTITY_COLUMNS: tuple[str, ...] = (
    "run_id",
    "created_at",
    "launch_run_id",
    "job_id",
    "job_name",
    "generator_version",
    "config_digest",
    "engine",
    "landing_table",
    "model_uri",
)

ADAPTER_FIT_COLUMNS: tuple[str, ...] = (
    *IDENTITY_COLUMNS,
    "gpu_profile",
    "outcome",
    "trained_by_job_id",
    "trained_by_launch_run_id",
    "trained_generator_version",
    "trained_at",
    "adapter_key",
    "adapter_name",
    "adapter_location",
    "adapter_method",
    "adapter_rank",
    "adapter_alpha",
    "adapter_dropout",
    "adapter_target_modules",
    "adapter_tensors",
    "trainable_parameters",
    "model_parameters",
    "adapter_bytes",
    "fit_status",
    "fit_reason",
    "fit_seconds",
    "fit_seconds_cap",
    "optimizer_steps",
    "planned_steps",
    "stopped_by",
    "fit_examples",
    "fit_records",
    "fit_rows",
    "records_per_example",
    "loss_first",
    "loss_last",
    "loss_min",
    "tokens_per_record_mean",
    "tokens_per_record_max",
    "peak_memory_gb",
    "device",
    "precision",
    "context_tokens",
    "max_tokens",
    "model_columns",
    "progress",
    "training",
    "versions",
    "extras",
    "telemetry_error",
)

SERVING_TELEMETRY_COLUMNS: tuple[str, ...] = (
    *IDENTITY_COLUMNS,
    "worker",
    "process",
    "attempt",
    "window_start",
    "window_end",
    "adapter_key",
    "adapter_name",
    "requests",
    "request_failures",
    "request_seconds_sum",
    "request_seconds_max",
    "prompt_tokens",
    "completion_tokens",
    "usage_missing",
    "rows_requested",
    "sequences",
    "rows_drawn",
    "rows_valid",
    "rows_rejected",
    "rows_cut",
    "rows_short",
    "rejection_reasons",
    "guide",
    "sampler",
    "samples",
    "sample_errors",
    "server_prompt_tokens",
    "server_generation_tokens",
    "server_preemptions",
    "histograms",
    "kv_cache_peak",
    "requests_running_peak",
    "requests_waiting_peak",
    "gpu_utilisation_peak",
    "gpu_memory_used_peak_mib",
    "gpu_memory_total_mib",
    "timeline",
    "server",
    "extras",
    "telemetry_error",
)

TABLE_COLUMNS: Mapping[str, tuple[str, ...]] = {
    ADAPTER_FITS_TABLE: ADAPTER_FIT_COLUMNS,
    SERVING_TELEMETRY_TABLE: SERVING_TELEMETRY_COLUMNS,
}

# The `serving_telemetry` columns a load job types as INTEGER, TIMESTAMP and
# STRING-holding-JSON: what a meter and an engine hand over as floats,
# epoch seconds and objects.
SERVING_INTEGER_COLUMNS: tuple[str, ...] = (
    "process",
    "requests",
    "request_failures",
    "prompt_tokens",
    "completion_tokens",
    "usage_missing",
    "rows_requested",
    "sequences",
    "rows_drawn",
    "rows_valid",
    "rows_rejected",
    "rows_cut",
    "rows_short",
    "samples",
    "sample_errors",
    "server_prompt_tokens",
    "server_generation_tokens",
    "server_preemptions",
)
SERVING_TIME_COLUMNS: tuple[str, ...] = ("window_start", "window_end")
SERVING_JSON_COLUMNS: tuple[str, ...] = (
    "rejection_reasons",
    "histograms",
    "timeline",
    "server",
    "extras",
)
# The reasons a row keeps of an engine's refusals: the most frequent ones.
REJECTION_REASONS_KEPT: Final = 50

# `adapter_fits.outcome`.
OUTCOME_TRAINED: Final = "trained"
OUTCOME_REUSED: Final = "reused"
OUTCOME_FAILED: Final = "failed"
OUTCOME_NO_MODEL: Final = "no_model"

# The two files every PEFT adapter directory holds.
ADAPTER_CONFIG_NAME: Final = "adapter_config.json"
ADAPTER_WEIGHTS_NAME: Final = "adapter_model.safetensors"
# A safetensors file opens with its header's length (8 bytes, little endian)
# and the header itself, JSON. An adapter's is tens of kilobytes; this much
# is asked for first, and the exact length after it when it is longer.
SAFETENSORS_HEAD_BYTES: Final = 64 * 1024
_SAFETENSORS_HEADER_MAX: Final = 16 * 1024 * 1024
_LENGTH = struct.Struct("<Q")
_METADATA_KEY = "__metadata__"


@dataclass(frozen=True)
class TelemetryIdentity:
  """What the launcher knows of one table's run, for its telemetry rows.
    A worker adds its job id, its generator version and the row's time.
    Pickled into the DoFns that build the rows."""

  run_id: str
  engine: str
  landing_table: str
  model_uri: str | None = None
  launch_run_id: str | None = None
  job_name: str | None = None
  config_digest: str | None = None
  # Only a launch on Dataflow has a job id to read (the GCE metadata
  # server); anywhere else the question costs a second and has no answer.
  read_job_id: bool = False

  def columns(self) -> dict[str, Any]:
    """The identity columns the launcher fills."""
    return {
        "run_id": self.run_id,
        "launch_run_id": self.launch_run_id,
        "job_name": self.job_name,
        "config_digest": self.config_digest,
        "engine": self.engine,
        "landing_table": self.landing_table,
        "model_uri": self.model_uri,
    }


def schema_path(table: str) -> str:
  """The committed schema file of a telemetry table, from the repo's root."""
  return f"{SCHEMA_DIR}/{table}.schema.json"


def sibling_table(validation_runs_table: str, table: str) -> str:
  """``table`` in the dataset ``validation_runs_table`` is in, or "" when
    that name holds no dataset. The telemetry tables are named after the one
    the launch already has a flag for, so no template gains a parameter."""
  dataset, dot, _ = validation_runs_table.strip().rpartition(".")
  return f"{dataset}.{table}" if dot and dataset else ""


def missing_columns(live: Collection[str], table: str) -> list[str]:
  """The columns of ``table`` a live table lacks, in schema order."""
  have = set(live)
  return [c for c in TABLE_COLUMNS[table] if c not in have]


def bq_mk_command(table_fqn: str, table: str) -> str:
  """The one command that creates a telemetry table as its rows expect it."""
  target = table_fqn if ":" in table_fqn else table_fqn.replace(".", ":", 1)
  return (f"bq mk --table --schema {schema_path(table)} "
          f"--time_partitioning_type DAY "
          f"--time_partitioning_field {PARTITION_FIELD} {target}")


def bq_update_command(table_fqn: str, table: str) -> str:
  """The one command that adds the columns an existing table lacks: the
    committed schema is a superset, so `bq update` only appends."""
  target = table_fqn if ":" in table_fqn else table_fqn.replace(".", ":", 1)
  return f"bq update --schema {schema_path(table)} {target}"


def finite(value: Any) -> Any:
  """``value`` with every number that is not finite replaced by None, at any
    depth: a load job refuses a file that holds `NaN`, and a loss can be one."""
  if isinstance(value, float):
    return value if math.isfinite(value) else None
  if isinstance(value, Mapping):
    return {key: finite(item) for key, item in value.items()}
  if isinstance(value, (list, tuple)):
    return [finite(item) for item in value]
  return value


def json_text(value: Any) -> str | None:
  """``value`` as the JSON text a STRING column holds; None stays NULL."""
  if value is None:
    return None
  return json.dumps(
      finite(value), sort_keys=True, separators=(",", ":"), allow_nan=False)


def table_row(table: str, values: Mapping[str, Any]) -> dict[str, Any]:
  """A row of ``table``: every column of its schema, in order, NULL where
    ``values`` says nothing, and nothing the schema does not name. A value
    under an unknown name is dropped here so that it never reaches a load
    job, which would refuse the whole file for it."""
  return {column: finite(values.get(column)) for column in TABLE_COLUMNS[table]}


def serving_columns(values: Mapping[str, Any]) -> dict[str, Any]:
  """``values`` as a `serving_telemetry` row holds them: whole numbers as
    integers, epoch seconds as UTC timestamps, objects as JSON text. A value
    that is not what its column holds is left out: the row is still one."""
  columns: dict[str, Any] = dict(values)
  for name in SERVING_INTEGER_COLUMNS:
    columns[name] = _number(finite(columns.get(name)), int)
  for name in SERVING_TIME_COLUMNS:
    seconds = _number(finite(columns.get(name)), float)
    columns[name] = None if seconds is None else datetime.fromtimestamp(
        seconds, tz=UTC).isoformat()
  for name in SERVING_JSON_COLUMNS:
    value = columns.get(name)
    columns[name] = value if isinstance(value, str) else json_text(value)
  return columns


def top_reasons(reasons: Mapping[str, int],
                kept: int = REJECTION_REASONS_KEPT) -> dict[str, int]:
  """The ``kept`` most frequent of ``reasons``, most frequent first; ties
    in name order, so the same counts give the same text."""
  ranked = sorted(reasons.items(), key=lambda item: (-item[1], item[0]))
  return {reason: int(count) for reason, count in ranked[:kept] if count}


def adapter_shape(config: Mapping[str, Any]) -> dict[str, Any]:
  """The adapter columns a PEFT `adapter_config.json` answers.

    The method is the PEFT type unless a flag names a variant of it: rsLoRA
    scales the update by alpha over the root of the rank, DoRA splits it
    into a magnitude and a direction. A base quantised for training (QLoRA)
    is not in this file: the adapter it leaves is a LoRA like any other.
    """
  method = str(config.get("peft_type") or "").lower() or None
  if config.get("use_dora"):
    method = "dora"
  elif config.get("use_rslora"):
    method = "rslora"
  modules = config.get("target_modules")
  if isinstance(modules, str):
    modules = [modules]
  return {
      "adapter_method":
          method,
      "adapter_rank":
          _number(config.get("r"), int),
      "adapter_alpha":
          _number(config.get("lora_alpha"), float),
      "adapter_dropout":
          _number(config.get("lora_dropout"), float),
      "adapter_target_modules":
          json_text(sorted(str(m) for m in modules)) if modules else None,
  }


def _number(value: Any, kind: type) -> Any:
  if isinstance(value, bool) or not isinstance(value, (int, float)):
    return None
  return kind(value)


def safetensors_header_bytes(head: bytes) -> int:
  """How many bytes of a safetensors file hold its length and its header,
    read from the file's first eight. ValueError when they are not that."""
  if len(head) < _LENGTH.size:
    raise ValueError("fewer than eight bytes: not a safetensors file")
  (length,) = _LENGTH.unpack_from(head)
  if not 0 < length <= _SAFETENSORS_HEADER_MAX:
    raise ValueError(f"a header of {length} bytes: not a safetensors file")
  return _LENGTH.size + int(length)


def safetensors_shape(head: bytes) -> dict[str, int]:
  """How many tensors a safetensors file holds and how many parameters they
    add up to, from the bytes `safetensors_header_bytes` counted. The header
    names every tensor with its shape; no weight is read."""
  end = safetensors_header_bytes(head)
  if len(head) < end:
    raise ValueError(f"{len(head)} bytes of a {end}-byte header")
  header = json.loads(head[_LENGTH.size:end].decode("utf-8"))
  tensors = parameters = 0
  for name, entry in header.items():
    if name == _METADATA_KEY:
      continue
    tensors += 1
    parameters += math.prod(int(side) for side in entry["shape"])
  return {"adapter_tensors": tensors, "trainable_parameters": parameters}


def loss_min(points: Any) -> float | None:
  """The lowest finite loss among a curve's points, or None."""
  losses = [
      float(point["loss"])
      for point in points or ()
      if isinstance(point, Mapping) and isinstance(
          point.get("loss"), (int, float)) and math.isfinite(point["loss"])
  ]
  return min(losses) if losses else None


__all__ = [
    "ADAPTER_CONFIG_NAME",
    "ADAPTER_FITS_TABLE",
    "ADAPTER_FIT_COLUMNS",
    "ADAPTER_WEIGHTS_NAME",
    "IDENTITY_COLUMNS",
    "OUTCOME_FAILED",
    "OUTCOME_NO_MODEL",
    "OUTCOME_REUSED",
    "OUTCOME_TRAINED",
    "PARTITION_FIELD",
    "REJECTION_REASONS_KEPT",
    "SAFETENSORS_HEAD_BYTES",
    "SCHEMA_DIR",
    "SERVING_INTEGER_COLUMNS",
    "SERVING_JSON_COLUMNS",
    "SERVING_TELEMETRY_COLUMNS",
    "SERVING_TELEMETRY_TABLE",
    "SERVING_TIME_COLUMNS",
    "TABLE_COLUMNS",
    "TelemetryIdentity",
    "adapter_shape",
    "bq_mk_command",
    "bq_update_command",
    "finite",
    "json_text",
    "loss_min",
    "missing_columns",
    "safetensors_header_bytes",
    "safetensors_shape",
    "schema_path",
    "serving_columns",
    "sibling_table",
    "table_row",
    "top_reasons",
]
