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
"""A completion as the records it holds, and why the others were refused.

The fine-tuned model writes one JSON object per line. A line becomes a
record only when it is exactly that: valid JSON, an object, each of the
model's columns once and nothing else. Then each value must be of its
column's kind, and inside what the reference sample holds for a category or
a number. Nothing is repaired: a refused record is counted under a reason
and drawn again by the engine (ADR 0054 D6).

    reason                 the line
    invalid_json           does not parse
    truncated              is the cut end of a completion that ran out of
                           tokens
    not_object             parses to something that is not an object
    duplicate_column       names a column twice
    unknown_column         names a column the model does not write
    missing_column         leaves one out
    null:<column>          holds null where the column is REQUIRED
    type:<column>          holds a value of another kind
    domain:<column>        holds a category the reference sample has not
    range:<column>         holds a number outside the reference sample's

Design: docs/DESIGN.md §2 Engines
(ADR 0054).
"""

from __future__ import annotations

import decimal
import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from sdfb_core.engines.b2_library.fidelity import ColumnKind, ColumnProfile
from sdfb_core.engines.b5_nemo_safe_synthesizer.frame import (
    WIRE_BOOL,
    WIRE_FLOAT,
    WIRE_INT,
    ModelColumn,
    wire_value,
)

INVALID_JSON = "invalid_json"
TRUNCATED = "truncated"
NOT_OBJECT = "not_object"
DUPLICATE_COLUMN = "duplicate_column"
UNKNOWN_COLUMN = "unknown_column"
MISSING_COLUMN = "missing_column"


class _DuplicateKeyError(ValueError):
  """A JSON object named a key twice."""


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
  record: dict[str, object] = {}
  for key, value in pairs:
    if key in record:
      raise _DuplicateKeyError(key)
    record[key] = value
  return record


def parse_completion(
    text: str,
    columns: Sequence[str],
    *,
    cut: bool,
) -> tuple[list[dict[str, object]], Counter[str]]:
  """The records of one completion, and a count of the lines refused.

    ``cut`` says the completion ended on its token budget: its last line is
    then the start of a record, and is counted as ``truncated``.
    """
  wanted = set(columns)
  records: list[dict[str, object]] = []
  reasons: Counter[str] = Counter()
  lines = [line.strip() for line in text.splitlines()]
  lines = [line for line in lines if line]
  for position, line in enumerate(lines):
    last_of_cut = cut and position == len(lines) - 1
    try:
      parsed = json.loads(_object_text(line), object_pairs_hook=_unique_pairs)
    except _DuplicateKeyError:
      reasons[DUPLICATE_COLUMN] += 1
      continue
    except ValueError:
      reasons[TRUNCATED if last_of_cut else INVALID_JSON] += 1
      continue
    if not isinstance(parsed, dict):
      reasons[NOT_OBJECT] += 1
    elif set(parsed) - wanted:
      reasons[UNKNOWN_COLUMN] += 1
    elif wanted - set(parsed):
      reasons[TRUNCATED if last_of_cut else MISSING_COLUMN] += 1
    else:
      records.append(parsed)
  return records, reasons


def _object_text(line: str) -> str:
  """The line from its first brace to its last: a model may put a token
    before or after the object, and an object is still an object."""
  start, end = line.find("{"), line.rfind("}")
  return line[start:end + 1] if 0 <= start < end else line


@dataclass(frozen=True)
class ColumnCheck:
  """What a value of one column must be to be accepted."""

  column: ModelColumn
  # The JSON values of a categorical column's reference categories.
  domain: frozenset[object] | None
  minimum: float | None
  maximum: float | None


def column_checks(
    columns: Sequence[ModelColumn],
    profiles: Mapping[str, ColumnProfile],
) -> list[ColumnCheck]:
  """Each column's check, from b2_library's profile of it."""
  checks = []
  for column in columns:
    profile = profiles.get(column.name)
    domain = None
    minimum = maximum = None
    if profile is not None and profile.kind is ColumnKind.CATEGORICAL:
      domain = frozenset(
          wire_value(column, category) for category in profile.categories)
    elif profile is not None and profile.kind is ColumnKind.NUMERIC:
      minimum, maximum = profile.minimum, profile.maximum
    elif (profile is not None and profile.kind is ColumnKind.CONSTANT and
          profile.constant_value is not None):
      # A column of one value the model writes because some rows are NULL.
      domain = frozenset({wire_value(column, profile.constant_value)})
    checks.append(
        ColumnCheck(
            column=column, domain=domain, minimum=minimum, maximum=maximum))
  return checks


def whole_numbers(record: Mapping[str, object],
                  columns: Sequence[ModelColumn]) -> dict[str, object]:
  """``record`` with an integer column's value as an integer where the
    model wrote it as a float without a fraction (`3.0`).

    NeMo Safe Synthesizer teaches an integer column that has NULLs as
    floats, so that is how the model writes it. `3.0` is the integer 3 in
    another notation, not a value outside the column's type; `3.5` in an
    integer column is left as it is, and refused.
    """
  out = dict(record)
  for column in columns:
    value = out.get(column.name)
    if (column.wire == WIRE_INT and isinstance(value, float) and
        value.is_integer()):
      out[column.name] = int(value)
  return out


def refusal(record: Mapping[str, object],
            checks: Sequence[ColumnCheck]) -> str | None:
  """Why ``record`` is refused, or None when every value is acceptable."""
  for check in checks:
    column = check.column
    value = record[column.name]
    if value is None:
      if not column.nullable:
        return f"null:{column.name}"
      continue
    if not _of_kind(column.wire, value):
      return f"type:{column.name}"
    if check.domain is not None and value not in check.domain:
      return f"domain:{column.name}"
    if not _in_range(value, check.minimum, check.maximum):
      return f"range:{column.name}"
  return None


def _of_kind(wire: str, value: object) -> bool:
  if wire == WIRE_BOOL:
    return isinstance(value, bool)
  if isinstance(value, bool):
    return False
  if wire == WIRE_INT:
    return isinstance(value, int)
  if wire == WIRE_FLOAT:
    return isinstance(value, (int, float))
  return isinstance(value, str)


def _in_range(value: object, minimum: float | None,
              maximum: float | None) -> bool:
  if minimum is None and maximum is None:
    return True
  try:
    number = float(decimal.Decimal(str(value)))
  except (decimal.InvalidOperation, ValueError):
    return False
  if minimum is not None and number < minimum:
    return False
  return maximum is None or number <= maximum


__all__ = [
    "DUPLICATE_COLUMN",
    "INVALID_JSON",
    "MISSING_COLUMN",
    "NOT_OBJECT",
    "TRUNCATED",
    "UNKNOWN_COLUMN",
    "ColumnCheck",
    "column_checks",
    "parse_completion",
    "refusal",
    "whole_numbers",
]
