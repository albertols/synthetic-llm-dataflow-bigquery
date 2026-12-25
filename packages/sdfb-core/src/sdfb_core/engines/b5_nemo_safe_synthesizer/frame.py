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
"""Which columns the fine-tuned model writes, and a row as the JSON it learns.

NeMo Safe Synthesizer trains on one JSON object per row. This module decides
which columns go into that object and how each value is written, in ONE
direction: a reference row to JSON text. The way back is `parse.py`, and the
two are tested as a pair, so what the model is taught is what the engine can
read.

A column is the model's unless something else owns it:

  keys          primary keys, identity columns, the columns of every declared
                edge, a driven child's fan-out cells, adopted candidate keys
                (ADR 0031, 0036, 0037, 0046): never the model's
  constants     one value in every sampled row: b2_library copies it, and
                it would only cost tokens in every row. One value in some
                rows and NULL in the others is two states, and the model's;
                so is one value in some rows and an empty string in the
                others, which b2_library's profile calls a category
  no value      NULL on every sampled row
  few rows      every column, when the reference sample is under `MIN_ROWS`:
                NeMo Safe Synthesizer does not train on less
  other types   JSON, BYTES, GEOGRAPHY, nested and REPEATED columns
  free text     when `nemo.text_columns` is `pool`

The plan is a pure function of the launch's own facts (the schema, the
reference sample, the relationship model, the config), because it is
computed three times and must agree: by the launcher, which names the
adapter before the job; by the fit stage, before any parent has landed; and
by every worker that generates.

Design: docs/DESIGN.md §4 Relational generation
(ADR 0031).
"""

from __future__ import annotations

import datetime as dt
import decimal
import json
import math
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass

from sdfb_core.engines.b2_library.fidelity import ColumnKind, ColumnProfile
from sdfb_core.engines.base import GenerationContext
from sdfb_core.engines.fanout import FanoutPlan

# How a column's values travel as JSON. Decimals and instants are strings:
# a NUMERIC keeps its scale, and a timestamp is written once, by this module.
WIRE_INT = "int"
WIRE_FLOAT = "float"
WIRE_BOOL = "bool"
WIRE_STR = "str"

_WIRE_OF_TYPE = {
    "STRING": WIRE_STR,
    "INT64": WIRE_INT,
    "INTEGER": WIRE_INT,
    "FLOAT64": WIRE_FLOAT,
    "FLOAT": WIRE_FLOAT,
    "NUMERIC": WIRE_STR,
    "BIGNUMERIC": WIRE_STR,
    "BOOL": WIRE_BOOL,
    "BOOLEAN": WIRE_BOOL,
    "DATE": WIRE_STR,
    "DATETIME": WIRE_STR,
    "TIME": WIRE_STR,
    "TIMESTAMP": WIRE_STR,
}

# Why a column is left to b2_library (`nemo_columns_left`).
LEFT_KEY = "key"
LEFT_TYPE = "type"
LEFT_CONSTANT = "constant"
LEFT_NO_VALUE = "no_value"
LEFT_TEXT_POOL = "text_pool"
LEFT_FEW_ROWS = "few_rows"

# NeMo Safe Synthesizer refuses to train on fewer rows (its `dataset.size`
# preflight check; a test in `packages/sdfb-nemo` reads the number from it).
# A table whose reference sample is smaller has no model: b2_library
# generates all of it, as it would under its own name.
MIN_ROWS = 200

TEXT_COLUMNS_POOL = "pool"


@dataclass(frozen=True)
class ModelColumn:
  """One column the model writes."""

  name: str
  bq_type: str
  wire: str
  nullable: bool


def outside_columns(ctx: GenerationContext) -> frozenset[str]:
  """The columns the key machinery owns, whatever their type."""
  outside = {*ctx.identity_columns, *ctx.pk_columns}
  outside.update(ctx.table_schema.primary_keys or ())
  outside.update(ctx.fk_pools)
  for edge in ctx.fk_edges:
    outside.update(edge.get("cols") or ())
  for pool in ctx.fk_key_pools:
    outside.update(pool.get("cols") or ())
  for key in ctx.candidate_keys:
    outside.update(key.get("cols") or ())
  if ctx.fanout:
    outside.update(FanoutPlan.from_payload(ctx.fanout).columns)
  return frozenset(outside)


def plan_model_columns(
    ctx: GenerationContext,
    profiles: Mapping[str, ColumnProfile],
    *,
    min_rows: int = MIN_ROWS,
) -> tuple[list[ModelColumn], dict[str, str]]:
  """The columns the model writes, in schema order, and every other
    column with the reason it is left to b2_library."""
  outside = outside_columns(ctx)
  text_to_pool = ctx.generator_config.nemo.text_columns == TEXT_COLUMNS_POOL
  few_rows = len(ctx.reference_rows) < min_rows
  columns: list[ModelColumn] = []
  left: dict[str, str] = {}
  for field in ctx.table_schema.columns:
    name = field.name
    profile = profiles.get(name)
    wire = _WIRE_OF_TYPE.get(field.bq_type)
    if name in outside:
      left[name] = LEFT_KEY
    elif wire is None or field.is_repeated:
      left[name] = LEFT_TYPE
    elif few_rows:
      left[name] = LEFT_FEW_ROWS
    elif profile is None or not _has_value(ctx.reference_rows, name):
      left[name] = LEFT_NO_VALUE
    elif profile.kind is ColumnKind.CONSTANT and not _sometimes_null(profile):
      left[name] = LEFT_CONSTANT
    elif text_to_pool and profile.kind is ColumnKind.FREE_TEXT:
      left[name] = LEFT_TEXT_POOL
    else:
      columns.append(
          ModelColumn(
              name=name,
              bq_type=field.bq_type,
              wire=wire,
              nullable=field.is_nullable))
  return columns, left


def _sometimes_null(profile: ColumnProfile) -> bool:
  """Whether a column of one value is NULL in some rows and not in others.

    It then has two states, and which rows hold which is something a row
    model learns from the other columns. Left to b2_library it landed its
    value in every row: a column NULL in 99.7 % of the source came out
    never NULL (2026-12-11).
    """
  return profile.nullable and 0.0 < profile.null_fraction < 1.0


def _has_value(rows: Sequence[Mapping[str, object]], name: str) -> bool:
  return any(row.get(name) is not None for row in rows)


def wire_value(column: ModelColumn, value: object) -> object:
  """``value`` as the JSON scalar the model is taught for ``column``.

    Raises:
      ValueError: a value its column's type cannot hold. The reference
        sample was read from that column, so this is a defect, not data.
    """
  if value is None:
    return None
  if column.bq_type == "TIMESTAMP" and isinstance(value, (dt.datetime, str)):
    return _instant(value)
  if column.wire == WIRE_STR:
    return _text(value)
  try:
    if column.wire == WIRE_BOOL:
      return _boolean(value)
    if column.wire == WIRE_INT:
      return _integer(value)
    return _number(value)
  except (TypeError, ValueError, decimal.InvalidOperation) as error:
    raise ValueError(f"{column.name}: {type(value).__name__} value in a "
                     f"{column.bq_type} column") from error


def _instant(value: dt.datetime | str) -> str:
  """A TIMESTAMP as the model is taught it: an instant in UTC, with its
    offset. BigQuery's TIMESTAMP is an instant in UTC whatever the client
    hands back, so a value with no offset is read as UTC; the engine
    refuses a timestamp the model writes without one
    (`parse.utc_instants`). Text that is no date and time is a defect of
    the sample, raised as one."""
  if isinstance(value, str):
    value = dt.datetime.fromisoformat(value)
  if value.tzinfo is None:
    value = value.replace(tzinfo=dt.UTC)
  return value.astimezone(dt.UTC).isoformat()


def _boolean(value: object) -> bool:
  if isinstance(value, bool):
    return value
  if isinstance(value, str) and value.lower() in {"true", "false"}:
    return value.lower() == "true"
  raise TypeError("not a boolean")


def _integer(value: object) -> int:
  if isinstance(value, bool):
    raise TypeError("a boolean is not an integer")
  if isinstance(value, int):
    return value
  if isinstance(value, (float, decimal.Decimal, str)):
    number = decimal.Decimal(str(value))
    if number == number.to_integral_value():
      return int(number)
  raise TypeError("not an integer")


def _number(value: object) -> float | None:
  if isinstance(value, bool):
    raise TypeError("a boolean is not a number")
  if isinstance(value, (int, float, decimal.Decimal, str)):
    number = float(value)
    # JSON has no NaN or infinity; BigQuery's FLOAT64 does.
    return number if math.isfinite(number) else None
  raise TypeError("not a number")


def _text(value: object) -> str:
  if isinstance(value, str):
    return value
  if isinstance(value, decimal.Decimal):
    return format(value, "f")
  if isinstance(value, (dt.datetime, dt.date, dt.time)):
    return value.isoformat()
  if isinstance(value, bool):
    return "true" if value else "false"
  return str(value)


def encode_row(row: Mapping[str, object],
               columns: Sequence[ModelColumn]) -> dict[str, object]:
  """One reference row as the JSON object the model learns: the model's
    columns only, in their order."""
  return {
      column.name: wire_value(column, row.get(column.name)) for column in columns
  }


def encode_rows(rows: Iterable[Mapping[str, object]],
                columns: Sequence[ModelColumn]) -> Iterator[str]:
  """Each row as one line of compact JSON, for the fit's input file."""
  for row in rows:
    yield json.dumps(
        encode_row(row, columns), ensure_ascii=False, separators=(",", ":"))


__all__ = [
    "LEFT_CONSTANT",
    "LEFT_FEW_ROWS",
    "LEFT_KEY",
    "LEFT_NO_VALUE",
    "LEFT_TEXT_POOL",
    "LEFT_TYPE",
    "MIN_ROWS",
    "WIRE_BOOL",
    "WIRE_FLOAT",
    "WIRE_INT",
    "WIRE_STR",
    "ModelColumn",
    "encode_row",
    "encode_rows",
    "outside_columns",
    "plan_model_columns",
    "wire_value",
]
