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
and drawn again by the engine (ADR 0054 D7).

A completion is read as a sequence of JSON objects. NeMo Safe Synthesizer
teaches one a line; an adapter that has not learnt the line break writes
them one after another on a line, with a space between, and each of those
is still a whole record, read as it was written. On the first table this
was seen on, two records in three were on such lines (2026-12-11). The
whitespace inside a record is not part of it either: a record a model
spreads over lines, or one a server's guide lets hold spaces, is that
record.

    reason                 the object, or the stretch of text
    invalid_json           does not parse
    truncated              is the cut end of a completion that ran out of
                           tokens
    not_object             parses to something that is not an object
    duplicate_column       names a column twice
    unknown_column         names a column the model does not write
    missing_column         leaves one out
    null:<column>          holds null where the column is REQUIRED
    type:<column>          holds a value of another kind, or a date or
                           time in another notation than its column's
                           (a TIMESTAMP with no offset)
    domain:<column>        holds a category the reference sample has not
    range:<column>         holds a number outside the reference sample's

Design: docs/DESIGN.md §2 Engines
(ADR 0054).
"""

from __future__ import annotations

import datetime as dt
import decimal
import json
import math
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass

from sdfb_core.engines.b2_library.fidelity import ColumnKind, ColumnProfile
from sdfb_core.engines.b5_nemo_safe_synthesizer.frame import (
    WIRE_BOOL,
    WIRE_FLOAT,
    WIRE_INT,
    WIRE_STR,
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


_DECODER = json.JSONDecoder(object_pairs_hook=_unique_pairs)
# How every record starts: where reading goes on after a stretch that did
# not parse.
_RECORD_START = '{"'


def parse_completion(
    text: str,
    columns: Sequence[str],
    *,
    cut: bool,
) -> tuple[list[dict[str, object]], Counter[str]]:
  """The records of one completion, and a count of what was refused.

    ``cut`` says the completion ended on its token budget: what it was
    writing last is then the start of a record, and is counted as
    ``truncated``.
    """
  wanted = set(columns)
  records: list[dict[str, object]] = []
  reasons: Counter[str] = Counter()
  for parsed, reason, at_end in _values(text):
    cut_here = cut and at_end
    if reason == INVALID_JSON:
      reasons[TRUNCATED if cut_here else INVALID_JSON] += 1
    elif reason is not None:
      reasons[reason] += 1
    elif not isinstance(parsed, dict):
      reasons[NOT_OBJECT] += 1
    elif set(parsed) - wanted:
      reasons[UNKNOWN_COLUMN] += 1
    elif wanted - set(parsed):
      reasons[TRUNCATED if cut_here else MISSING_COLUMN] += 1
    else:
      records.append(parsed)
  return records, reasons


def _values(text: str) -> Iterator[tuple[object, str | None, bool]]:
  """What a completion holds, in order: ``(value, None, at_end)`` for each
    JSON object in it, and for a line that holds none and is other JSON;
    ``(None, reason, at_end)`` for a stretch that is not one. ``at_end``
    says nothing follows it.

    Objects are read where they start, whatever stands between them or
    inside them: a line break, a space where the model left the line break
    out, a token it put before or after, the whitespace a server's guide
    lets a record hold. After a stretch that does not parse, reading goes
    on at the next record's start, so one broken record costs itself and
    not the ones written after it.
    """
  position, after_object = 0, False
  while True:
    start = text.find("{", position)
    gap = text[position:] if start < 0 else text[position:start]
    lines = _whole_lines(gap, after_object, before_object=start >= 0)
    for index, line in enumerate(lines):
      last = start < 0 and index == len(lines) - 1
      try:
        yield json.loads(line), None, last
      except ValueError:
        yield None, INVALID_JSON, last
    if start < 0:
      return
    try:
      parsed, end = _DECODER.raw_decode(text, start)
    except ValueError as error:
      reason = (
          DUPLICATE_COLUMN
          if isinstance(error, _DuplicateKeyError) else INVALID_JSON)
      following = text.find(_RECORD_START, start + 1)
      yield None, reason, following < 0
      if following < 0:
        return
      position, after_object = following, False
      continue
    yield parsed, None, not text[end:].strip()
    position, after_object = end, True


def _whole_lines(gap: str, after_object: bool,
                 before_object: bool) -> list[str]:
  """The lines of the text between two objects that hold no part of either:
    what shares a line with an object (a token before or after it) is not
    one of them."""
  pieces = gap.split("\n")
  if after_object:
    pieces = pieces[1:]
  if before_object:
    pieces = pieces[:-1]
  return [piece.strip() for piece in pieces if piece.strip()]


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


_JSON_TYPE = {
    WIRE_STR: "string",
    WIRE_INT: "integer",
    WIRE_FLOAT: "number",
    WIRE_BOOL: "boolean",
}


def record_schema(checks: Sequence[ColumnCheck]) -> dict[str, object]:
  """The JSON Schema of one record, for a server that can hold a completion
    to a schema (`nemo.record_guide: schema`).

    It says what `refusal` checks as far as a schema says it: every column
    once, in the order the model was taught; each value of its column's
    JSON kind, or null where the column is NULLABLE; a category of the
    reference sample where the column has a domain; a number inside the
    reference sample's range. The first guided launch had the categories
    without the ranges, and lost nearly every record of a wide table to two
    number columns (2026-12-12). What a schema does not say (a decimal or a
    timestamp written as text, what the table's record model checks) is
    still `refusal`'s and the record model's.
    """
  properties: dict[str, object] = {}
  for check in checks:
    column = check.column
    if check.domain is not None:
      # A fixed order: the schema's text is what a server caches a guide by.
      values: list[object] = sorted(
          check.domain, key=lambda value: (type(value).__name__, str(value)))
      if column.nullable:
        values.append(None)
      properties[column.name] = {"enum": values}
      continue
    value: dict[str, object] = {"type": _JSON_TYPE[column.wire]}
    value.update(_bounds(check))
    properties[column.name] = ({
        "anyOf": [value, {
            "type": "null"
        }]
    } if column.nullable else value)
  return {
      "type": "object",
      "properties": properties,
      "required": [check.column.name for check in checks],
      "additionalProperties": False,
  }


def _bounds(check: ColumnCheck) -> dict[str, object]:
  """`minimum` and `maximum` of a number column, as `refusal` holds them:
    whole numbers for an integer column, so the guide allows no integer the
    range check refuses."""
  wire = check.column.wire
  if wire not in (WIRE_INT, WIRE_FLOAT):
    return {}
  bounds: dict[str, object] = {}
  if check.minimum is not None:
    bounds["minimum"] = (
        math.ceil(check.minimum) if wire == WIRE_INT else check.minimum)
  if check.maximum is not None:
    bounds["maximum"] = (
        math.floor(check.maximum) if wire == WIRE_INT else check.maximum)
  return bounds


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


def utc_instants(record: Mapping[str, object],
                 columns: Sequence[ModelColumn]) -> dict[str, object]:
  """``record`` with a TIMESTAMP the model wrote with another offset, or
    with `Z`, as the same instant in UTC, written as the model was taught.

    The pipeline checks a batch's timestamps as one column, and a column
    whose values do not share one notation fails as a whole, every row of
    the batch with it: one value in 2,000 sent 2,000 rows to the DLQ on the
    card payments (2026-12-12). A timestamp with no offset names no instant
    and is not read here; `refusal` refuses it.
    """
  out = dict(record)
  for column in columns:
    value = out.get(column.name)
    if column.bq_type == "TIMESTAMP" and isinstance(value, str):
      instant = _instant(value)
      if instant is not None:
        out[column.name] = instant.astimezone(dt.UTC).isoformat()
  return out


def _instant(text: str) -> dt.datetime | None:
  """``text`` as an instant: an ISO 8601 date and time with an offset."""
  try:
    parsed = dt.datetime.fromisoformat(text)
  except ValueError:
    return None
  return parsed if parsed.tzinfo is not None else None


def _of_calendar(bq_type: str, text: str) -> bool:
  """Whether ``text`` is a value of a DATE, DATETIME or TIMESTAMP column in
    the notation its other values share: a date; a date and time with no
    offset; a date and time with one."""
  if bq_type == "TIMESTAMP":
    return _instant(text) is not None
  try:
    if bq_type == "DATE":
      dt.date.fromisoformat(text)
      return len(text) == len("2019-03-22")
    if bq_type == "DATETIME":
      return dt.datetime.fromisoformat(text).tzinfo is None
  except ValueError:
    return False
  return True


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
    if isinstance(value, str) and not _of_calendar(column.bq_type, value):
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
    "record_schema",
    "refusal",
    "utc_instants",
    "whole_numbers",
]
