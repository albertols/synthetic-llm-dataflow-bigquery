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
    whitespace_run         is the cut end of a completion that wrote spaces
                           and line breaks until its tokens ran out (a
                           server's guide that lets a record hold them)
    no_record              (a whole completion) is empty: the model ended
                           it before writing anything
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
    landing_type:<column>  holds text the landing table's type cannot hold
                           (a STRING source column that lands as a DATE:
                           `1996-04-00`)

Design: docs/DESIGN.md §2 Engines
(ADR 0054).
"""

from __future__ import annotations

import datetime as dt
import decimal
import json
import math
import re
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
from sdfb_core.validation.landing_type import landing_type_error

INVALID_JSON = "invalid_json"
TRUNCATED = "truncated"
WHITESPACE_RUN = "whitespace_run"
NO_RECORD = "no_record"
# A cut completion that ends in at least this much whitespace was writing
# whitespace when its tokens ran out: a record cut inside a value ends in
# the value.
_RUN_CHARACTERS = 16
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


@dataclass(frozen=True)
class Refused:
  """One stretch of a completion that did not become a record, for the
    engine's diagnostics: why, and where in it the reading stopped.

    ``error`` is the JSON reader's own message when the stretch does not
    parse (`Expecting ',' delimiter`), and ``column`` the last of the
    model's columns the stretch had named before that point: the one whose
    value was being written. ``detail`` is what is wrong with a value that
    parsed and was refused (`month out of range`, `refusal_detail`). None of
    them holds a value. ``text`` is the stretch itself and ``at`` the offset
    in it; the engine shows them only when the launch asks for samples
    (`prompt_debug`).
    """

  reason: str
  error: str = ""
  column: str = ""
  text: str = ""
  at: int = 0
  detail: str = ""


_DECODER = json.JSONDecoder(object_pairs_hook=_unique_pairs)
# How every record starts: where reading goes on after a stretch that did
# not parse.
_RECORD_START = '{"'


def parse_completion(
    text: str,
    columns: Sequence[str],
    *,
    cut: bool,
    refused: list[Refused] | None = None,
) -> tuple[list[dict[str, object]], Counter[str]]:
  """The records of one completion, and a count of what was refused.

    ``cut`` says the completion ended on its token budget: what it was
    writing last is then the start of a record, and is counted as
    ``truncated``, or as ``whitespace_run`` when what it wrote last was
    whitespace. A completion that holds nothing at all is one
    ``no_record``. ``refused``, when given, receives one `Refused` per
    stretch that did not become a record.
    """
  wanted = set(columns)
  records: list[dict[str, object]] = []
  reasons: Counter[str] = Counter()
  held = False
  for parsed, why, at_end, where in _values(text):
    held = True
    cut_here = cut and at_end
    if why == INVALID_JSON:
      reason = _cut_reason(text) if cut_here else INVALID_JSON
    elif why is not None:
      reason = why
    elif not isinstance(parsed, dict):
      reason = NOT_OBJECT
    elif set(parsed) - wanted:
      reason = UNKNOWN_COLUMN
    elif wanted - set(parsed):
      reason = TRUNCATED if cut_here else MISSING_COLUMN
    else:
      records.append(parsed)
      continue
    reasons[reason] += 1
    if refused is not None:
      refused.append(_refused(reason, text, where, columns))
  if not held:
    # Nothing to read: the model ended the completion at once, or wrote
    # whitespace alone until its tokens ran out.
    reason = WHITESPACE_RUN if cut and text else NO_RECORD
    reasons[reason] += 1
    if refused is not None:
      refused.append(Refused(reason=reason, text=text))
  return records, reasons


def _cut_reason(text: str) -> str:
  """Why the cut end of ``text`` is no record: it was writing whitespace,
    or a value."""
  run = len(text) - len(text.rstrip())
  return WHITESPACE_RUN if run >= _RUN_CHARACTERS else TRUNCATED


def _refused(reason: str, text: str, where: tuple[int, int, str, int],
             columns: Sequence[str]) -> Refused:
  start, end, error, position = where
  stretch = text[start:end]
  at = max(0, min(position - start, len(stretch)))
  if reason == WHITESPACE_RUN:
    # Where the whitespace starts: what stands before it is what the model
    # had written when it stopped writing the record.
    at = len(stretch.rstrip())
  return Refused(
      reason=reason,
      error=error,
      column=_last_column(stretch[:at], columns) if error else "",
      text=stretch,
      at=at)


def _last_column(written: str, columns: Sequence[str]) -> str:
  """The last of ``columns`` that ``written`` names as a key."""
  last, found = -1, ""
  for name in columns:
    index = written.rfind(json.dumps(name, ensure_ascii=False) + ":")
    if index > last:
      last, found = index, name
  return found


def _values(
    text: str
) -> Iterator[tuple[object, str | None, bool, tuple[int, int, str, int]]]:
  """What a completion holds, in order: ``(value, None, at_end, where)``
    for each JSON object in it, and for a line that holds none and is other
    JSON; ``(None, reason, at_end, where)`` for a stretch that is not one.
    ``at_end`` says nothing follows it. ``where`` is the stretch in the
    text, ``(start, end, error, position)``: the JSON reader's message and
    how far it read when the stretch did not parse, an empty message when
    it did.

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
    gap_end = len(text) if start < 0 else start
    lines = _whole_lines(
        text, position, gap_end, after_object, before_object=start >= 0)
    for index, (line_start, line_end) in enumerate(lines):
      last = start < 0 and index == len(lines) - 1
      line = text[line_start:line_end]
      try:
        yield json.loads(line), None, last, (line_start, line_end, "",
                                             line_start)
      except ValueError as error:
        yield None, INVALID_JSON, last, (line_start, line_end, _message(error),
                                         line_start + _position(error))
    if start < 0:
      return
    try:
      parsed, end = _DECODER.raw_decode(text, start)
    except ValueError as error:
      reason = (
          DUPLICATE_COLUMN
          if isinstance(error, _DuplicateKeyError) else INVALID_JSON)
      following = text.find(_RECORD_START, start + 1)
      stretch_end = len(text) if following < 0 else following
      yield None, reason, following < 0, (start, stretch_end, _message(error),
                                          _position(error, start))
      if following < 0:
        return
      position, after_object = following, False
      continue
    yield parsed, None, not text[end:].strip(), (start, end, "", start)
    position, after_object = end, True


def _message(error: ValueError) -> str:
  """The JSON reader's message, without the place it gives."""
  if isinstance(error, _DuplicateKeyError):
    return "a column named twice"
  return str(getattr(error, "msg", "")) or type(error).__name__


def _position(error: ValueError, default: int = 0) -> int:
  return int(getattr(error, "pos", default))


def _whole_lines(text: str, start: int, end: int, after_object: bool,
                 before_object: bool) -> list[tuple[int, int]]:
  """The lines of ``text[start:end]``, the text between two objects, that
    hold no part of either, as ``(start, end)`` of each without the space
    around it: what shares a line with an object (a token before or after
    it) is not one of them."""
  lines: list[tuple[int, int]] = []
  position = start
  for piece in text[start:end].split("\n"):
    lines.append((position, position + len(piece)))
    position += len(piece) + 1
  if after_object:
    lines = lines[1:]
  if before_object:
    lines = lines[:-1]
  whole = []
  for line_start, line_end in lines:
    stripped = text[line_start:line_end].strip()
    if stripped:
      offset = text.index(stripped, line_start, line_end)
      whole.append((offset, offset + len(stripped)))
  return whole


@dataclass(frozen=True)
class ColumnCheck:
  """What a value of one column must be to be accepted."""

  column: ModelColumn
  # The JSON values of a categorical column's reference categories.
  domain: frozenset[object] | None
  minimum: float | None
  maximum: float | None
  # The landing table's type where it is not the source column's STRING
  # (`validation.landing_type`): the value must be text that type can hold.
  landing_type: str | None = None


def column_checks(
    columns: Sequence[ModelColumn],
    profiles: Mapping[str, ColumnProfile],
    landing_types: Mapping[str, str] | None = None,
) -> list[ColumnCheck]:
  """Each column's check, from b2_library's profile of it and, where the
    landing table types a STRING column otherwise, from that type
    (``landing_types``, `GenerationContext.landing_types`)."""
  landing_types = landing_types or {}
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
            column=column,
            domain=domain,
            minimum=minimum,
            maximum=maximum,
            landing_type=landing_types.get(column.name)))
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
    kind = _refused_as(check, record[check.column.name])
    if kind is not None:
      return f"{kind}:{check.column.name}"
  return None


def _refused_as(check: ColumnCheck, value: object) -> str | None:
  """The kind of refusal ``value`` earns its column, or None."""
  column = check.column
  if value is None:
    return None if column.nullable else "null"
  if not _of_kind(column.wire, value) or (isinstance(
      value, str) and not _of_calendar(column.bq_type, value)):
    return "type"
  if check.domain is not None and value not in check.domain:
    return "domain"
  if not _in_range(value, check.minimum, check.maximum):
    return "range"
  if (check.landing_type is not None and isinstance(value, str) and
      landing_type_error(check.landing_type, value) is not None):
    # The source contract accepts it and the load would not: eight such
    # dates went to the DLQ as blockers instead of being drawn again
    # (2026-12-15).
    return "landing_type"
  return None


_JSON_KIND = {
    bool: "true or false",
    int: "a number",
    float: "a number",
    str: "text",
    dict: "an object",
    list: "a list",
}
# A date, and a time and an offset where there is one, however many digits
# each part was written with: what `_calendar_fault` reads the parts of.
_CALENDAR = re.compile(
    r"(?P<y>\d+)-(?P<mo>\d+)-(?P<d>\d+)"
    r"(?:[Tt ](?P<h>\d+):(?P<mi>\d+)(?::(?P<s>\d+)(?:\.\d+)?)?)?"
    r"\s*(?P<z>[Zz]|[+-]\d{1,2}(?::?\d{2})?)?")
_CALENDAR_TYPES = frozenset({"DATE", "DATETIME", "TIMESTAMP"})


def refusal_detail(reason: str, record: Mapping[str, object],
                   checks: Sequence[ColumnCheck]) -> str:
  """What is wrong with the value ``reason`` names (`type:<column>`), as a
    kind of fault and never the value: `month out of range`, `no offset`,
    `text for an INT64 column`, `above the reference sample's range`.

    A refused timestamp's shape (`9999-99-99a99:99:99+99:99`) is a
    well-formed one whenever the fault is in its digits, so the shape alone
    did not say why 84 values of one launch were refused (2026-12-17).
    Empty for a reason that names no column, or that says it all
    (`null:`, `domain:`).
    """
  kind, _, name = reason.partition(":")
  check = next((c for c in checks if c.column.name == name), None)
  value = record.get(name) if check is not None else None
  if check is None or value is None:
    return ""
  column = check.column
  if kind == "type" and not _of_kind(column.wire, value):
    written = _JSON_KIND.get(type(value), "a value")
    return f"{written} for a {column.bq_type} column"
  if kind == "type":
    return _calendar_fault(column.bq_type, str(value))
  if kind == "landing_type" and check.landing_type is not None:
    fault = landing_type_error(check.landing_type, str(value)) or ""
    # The check's own words, without the part that can quote a digit.
    return _calendar_fault(check.landing_type,
                           str(value)) or fault.split(" (")[0]
  if kind == "range":
    return _range_fault(value, check.minimum)
  return ""


def _range_fault(value: object, minimum: float | None) -> str:
  try:
    below = minimum is not None and float(str(value)) < minimum
  except ValueError:
    return "not a number"
  side = "below" if below else "above"
  return f"{side} the reference sample's range"


def _calendar_fault(bq_type: str, text: str) -> str:
  """Which part of a date or time ``text`` gets wrong for a ``bq_type``
    column; empty for a type that is none of the three."""
  if bq_type not in _CALENDAR_TYPES:
    return ""
  match = _CALENDAR.fullmatch(text.strip())
  if match is None:
    return f"not written as a {bq_type}"
  faults = (*_date_faults(match), *_time_faults(match),
            *_notation_faults(bq_type, match))
  return next(iter(faults), "not in the notation of its column")


def _date_faults(match: re.Match[str]) -> Iterator[str]:
  year, month, day = int(match["y"]), int(match["mo"]), int(match["d"])
  if not 1 <= year <= dt.MAXYEAR:
    yield "year out of range"
  elif not 1 <= month <= 12:  # noqa: PLR2004 — the months of a year
    yield "month out of range"
  else:
    try:
      dt.date(year, month, day)
    except ValueError:
      yield "day out of range"


def _time_faults(match: re.Match[str]) -> Iterator[str]:
  if match["h"] is None:
    return
  limits = (("hour", match["h"], 23), ("minute", match["mi"], 59),
            ("second", match["s"] or "0", 59))
  for part, written, most in limits:
    if int(written) > most:
      yield f"{part} out of range"
  zone = match["z"]
  if zone and zone not in "Zz":
    digits = zone[1:].replace(":", "")
    if int(digits[:2]) > 23 or int(digits[2:] or 0) > 59:  # noqa: PLR2004
      yield "offset out of range"


def _notation_faults(bq_type: str, match: re.Match[str]) -> Iterator[str]:
  timed, zone = match["h"] is not None, match["z"] is not None
  if bq_type == "DATE" and (timed or zone):
    yield "a time on a DATE"
  if bq_type == "DATETIME" and zone:
    yield "an offset on a DATETIME"
  if bq_type == "TIMESTAMP" and not timed:
    yield "no time of day"
  elif bq_type == "TIMESTAMP" and not zone:
    yield "no offset"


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
    "NO_RECORD",
    "TRUNCATED",
    "UNKNOWN_COLUMN",
    "WHITESPACE_RUN",
    "ColumnCheck",
    "Refused",
    "column_checks",
    "parse_completion",
    "record_schema",
    "refusal",
    "refusal_detail",
    "utc_instants",
    "whole_numbers",
]
