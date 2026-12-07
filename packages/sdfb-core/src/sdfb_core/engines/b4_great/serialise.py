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
"""Rows as sentences, and sentences back as typed rows (ADR 0053).

A row is written as ``column is value, column is value, ...`` and a sampled
sentence is read back into typed values, or refused with one reason:

  no_separator      a part has no `` is ``
  unknown_column    a part names a column the model does not write
  duplicate_column  a column is written twice
  missing_column    a column is not written
  null:<column>     ``None`` in a column that is not nullable
  type:<column>     the text is not a value of the column's type
  domain:<column>   a categorical value the reference rows do not hold
  range:<column>    a number or an instant outside the observed range

A refused sentence is never repaired: the engine draws another one.

One `ColumnCodec` per column the model writes holds what both directions
need. It is built from the column's schema field and its B.2 profile
(`b2_library.fidelity`), so a value read back has the type and the support
B.2's own samplers give that column: a categorical value is one of the
reference rows' values, a number is inside the observed range and has the
declared scale, an instant is inside the profile's range (or is one of its
sentinels) and is rendered the way B.2 renders it.

Pure Python: no torch, no transformers, no NumPy call. Importing this
module needs only sdfb-core's base dependencies.

Design: docs/DESIGN.md §2 Engines
(ADR 0053).
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, cast

from sdfb_core.contracts.schema import FieldSchema, TableSchema
from sdfb_core.engines.b2_library.fidelity import ColumnKind, ColumnProfile
from sdfb_core.engines.b2_library.temporal import (
    VT_DATE,
    VT_DATETIME_UTC,
    VT_STR,
    VT_TIME,
    from_epoch,
    to_epoch,
)

# The sentence grammar (Borisov et al., the GReaT encoding).
NAME_SEPARATOR = " is "
PAIR_SEPARATOR = ", "
# How a NULL and an empty string are written. A categorical column one of
# whose values is written the same way is left to B.2's sampler.
NULL_TEXT = "None"
EMPTY_TEXT = "(empty)"

KIND_CATEGORICAL = "categorical"
KIND_INTEGER = "integer"
KIND_FLOAT = "float"
KIND_DECIMAL = "decimal"
KIND_TEMPORAL = "temporal"

# Why a column that B.2 would sample from a distribution is not written by
# the model (`plan_columns`): the milestone `great_columns_fallback` names
# these columns.
FALLBACK_NAME = "unserialisable_name"
FALLBACK_VALUES = "unserialisable_values"

# Scalar types whose values a sentence can carry and a parser can check.
_MODEL_BQ_TYPES = frozenset({
    "STRING", "INTEGER", "INT64", "FLOAT", "FLOAT64", "NUMERIC", "BIGNUMERIC",
    "BOOLEAN", "BOOL", "DATE", "DATETIME", "TIME", "TIMESTAMP"
})
_INT64_MIN, _INT64_MAX = -(2**63), 2**63 - 1
# Significant digits a FLOAT is written with.
_FLOAT_DIGITS = 10

_INTEGER_RE = re.compile(r"-?\d{1,19}")
_FLOAT_RE = re.compile(r"-?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_TIME_RE = re.compile(r"(\d{2}):(\d{2}):(\d{2})")
_DATETIME_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})")
# Where one pair ends and the next begins: a separator followed by a name.
_PAIR_SPLIT_RE = re.compile(r", (?=\S+ is )")
_NAME_RE = re.compile(r"\S+")


def _category_text(value: object) -> str:
  if isinstance(value, str):
    return value if value else EMPTY_TEXT
  return str(value)


def _datetime_text(moment: datetime) -> str:
  # Written by hand: strftime("%Y") does not pad a year below 1000 on
  # every platform.
  return (f"{moment.year:04d}-{moment.month:02d}-{moment.day:02d} "
          f"{moment.hour:02d}:{moment.minute:02d}:{moment.second:02d}")


def _decimal_text(value: object, scale: int) -> str:
  exponent = Decimal(1).scaleb(-scale) if scale > 0 else Decimal(1)
  quantized = Decimal(str(value)).quantize(exponent, rounding=ROUND_HALF_UP)
  return format(quantized, "f")


@dataclass(frozen=True)
class ColumnCodec:
  """How one column is written into a sentence and read back."""

  name: str
  kind: str
  nullable: bool
  # KIND_INTEGER / KIND_FLOAT / KIND_DECIMAL: the observed range, inclusive.
  # KIND_TEMPORAL: the profile's epoch range (units per b2 `temporal`).
  # Both as this codec writes them (`_as_written`).
  minimum: float | None = None
  maximum: float | None = None
  # KIND_DECIMAL: places after the point, exactly.
  scale: int = 0
  # KIND_CATEGORICAL: how each reference value is written -> the value.
  domain: Mapping[str, object] = field(default_factory=dict)
  # KIND_TEMPORAL: b2's value type and, for strings, their strftime format.
  temporal_type: str = ""
  temporal_format: str | None = None
  # KIND_TEMPORAL: values accepted outside the range (year 1 / 9999).
  sentinels: frozenset = frozenset()

  def encode(self, value: object) -> str | None:
    """The text of ``value``, or None when this column cannot write it."""
    if value is None:
      return NULL_TEXT if self.nullable else None
    try:
      text = self._encode(value)
    except (ArithmeticError, AttributeError, TypeError, ValueError):
      return None
    if self.kind == KIND_CATEGORICAL and text not in self.domain:
      return None
    return text

  def _encode(self, value: object) -> str:
    if self.kind == KIND_CATEGORICAL:
      return _category_text(value)
    if self.kind == KIND_INTEGER:
      if isinstance(value, bool):
        raise TypeError("a boolean is not an integer value")
      return str(value if isinstance(value, int) else int(Decimal(str(value))))
    if self.kind == KIND_FLOAT:
      number = float(cast(Any, value))
      if not math.isfinite(number):
        raise ValueError("not a finite number")
      return format(number, f".{_FLOAT_DIGITS}g")
    if self.kind == KIND_DECIMAL:
      return _decimal_text(value, self.scale)
    return self._encode_temporal(value)

  def _encode_temporal(self, value: object) -> str:
    if self.temporal_type == VT_STR:
      # Checked, then written as it is: the format is the column's own.
      to_epoch(value, VT_STR, self.temporal_format)
      return cast("str", value)
    if self.temporal_type == VT_DATE:
      return cast("date", value).isoformat()
    if self.temporal_type == VT_TIME:
      moment = cast("time", value)
      return f"{moment.hour:02d}:{moment.minute:02d}:{moment.second:02d}"
    stamp = cast("datetime", value)
    if self.temporal_type == VT_DATETIME_UTC:
      stamp = stamp.astimezone(UTC)
    return _datetime_text(stamp)

  def decode(self, text: str) -> tuple[object, str]:
    """``(value, "")``, or ``(None, reason)`` when the text is refused."""
    if text == NULL_TEXT:
      return None, "" if self.nullable else f"null:{self.name}"
    if self.kind == KIND_CATEGORICAL:
      known = text in self.domain
      return self.domain.get(text), "" if known else f"domain:{self.name}"
    try:
      value, position = self._decode(text)
    except (ArithmeticError, TypeError, ValueError):
      return None, f"type:{self.name}"
    outside = ((self.minimum is not None and position < self.minimum) or
               (self.maximum is not None and position > self.maximum))
    if outside and value not in self.sentinels:
      return None, f"range:{self.name}"
    return value, ""

  def _decode(self, text: str) -> tuple[object, float]:
    """The typed value and where it sits on the column's range axis."""
    if self.kind == KIND_INTEGER:
      if not _INTEGER_RE.fullmatch(text):
        raise ValueError(text)
      whole = int(text)
      if not _INT64_MIN <= whole <= _INT64_MAX:
        raise ValueError(text)
      return whole, float(whole)
    if self.kind == KIND_FLOAT:
      if not _FLOAT_RE.fullmatch(text):
        raise ValueError(text)
      number = float(text)
      if not math.isfinite(number):
        raise ValueError(text)
      return number, number
    if self.kind == KIND_DECIMAL:
      fraction = rf"\.\d{{{self.scale}}}" if self.scale > 0 else ""
      if not re.fullmatch(rf"-?\d+{fraction}", text):
        raise ValueError(text)
      try:
        exact = Decimal(text)
      except InvalidOperation as exc:
        raise ValueError(text) from exc
      return exact, float(exact)
    return self._decode_temporal(text)

  def _decode_temporal(self, text: str) -> tuple[object, float]:
    kind, fmt = self.temporal_type, self.temporal_format
    if kind == VT_STR:
      # Read under the column's format and rendered again by b2, so the
      # value has the column's one spelling.
      epoch = to_epoch(text, VT_STR, fmt)
      return from_epoch(epoch, VT_STR, fmt), epoch
    if kind == VT_DATE:
      if not (match := _DATE_RE.fullmatch(text)):
        raise ValueError(text)
      day = date(int(match[1]), int(match[2]), int(match[3]))
      return day, to_epoch(day, VT_DATE, None)
    if kind == VT_TIME:
      if not (match := _TIME_RE.fullmatch(text)):
        raise ValueError(text)
      clock = time(int(match[1]), int(match[2]), int(match[3]))
      return clock, to_epoch(clock, VT_TIME, None)
    if not (match := _DATETIME_RE.fullmatch(text)):
      raise ValueError(text)
    year, month, day_of_month, hour, minute, second = (
        int(part) for part in match.groups())
    stamp = datetime(year, month, day_of_month, hour, minute, second)
    if kind == VT_DATETIME_UTC:
      stamp = stamp.replace(tzinfo=UTC)
    return stamp, to_epoch(stamp, kind, None)


def _reads_back_as_one_value(text: str) -> bool:
  """Whether ``text`` survives the sentence grammar as one value: nothing
  a parser strips, no line break, and no `, name is ` that would be read as
  the start of the next pair."""
  return (text == text.strip() and "\n" not in text and "\r" not in text and
          not _PAIR_SPLIT_RE.search(text))


def _as_written(codec: ColumnCodec) -> ColumnCodec:
  """``codec`` with its range widened to what it writes for the bounds
  themselves: a FLOAT keeps ten significant digits and an instant whole
  seconds, so the observed minimum, written and read back, can sit just
  below itself."""
  low, high = codec.minimum, codec.maximum
  for bound in (codec.minimum, codec.maximum):
    if bound is None:
      continue
    value: object = bound
    if codec.kind == KIND_TEMPORAL:
      value = from_epoch(bound, codec.temporal_type, codec.temporal_format)
    text = codec.encode(value)
    if text is None or text == NULL_TEXT:
      continue
    try:
      # The codec's own reader, on its own text.
      _, position = codec._decode(text)  # pylint: disable=protected-access
    except (ArithmeticError, TypeError, ValueError):
      continue
    low = position if low is None else min(low, position)
    high = position if high is None else max(high, position)
  return replace(codec, minimum=low, maximum=high)


def _categorical_codec(col: FieldSchema,
                       profile: ColumnProfile) -> ColumnCodec | None:
  domain: dict[str, object] = {}
  for value in profile.categories:
    text = _category_text(value)
    reserved = text == NULL_TEXT or (text == EMPTY_TEXT and value != "")
    if reserved or text in domain or not _reads_back_as_one_value(text):
      return None
    domain[text] = value
  return ColumnCodec(
      name=col.name,
      kind=KIND_CATEGORICAL,
      nullable=col.is_nullable,
      domain=domain)


def _numeric_codec(col: FieldSchema, profile: ColumnProfile) -> ColumnCodec:
  kind = KIND_FLOAT
  if profile.is_integer:
    kind = KIND_INTEGER
  elif profile.decimal_scale is not None:
    kind = KIND_DECIMAL
  return _as_written(
      ColumnCodec(
          name=col.name,
          kind=kind,
          nullable=col.is_nullable,
          minimum=profile.minimum,
          maximum=profile.maximum,
          scale=profile.decimal_scale or 0))


def _temporal_codec(col: FieldSchema, profile: ColumnProfile) -> ColumnCodec:
  return _as_written(
      ColumnCodec(
          name=col.name,
          kind=KIND_TEMPORAL,
          nullable=col.is_nullable,
          minimum=profile.minimum,
          maximum=profile.maximum,
          temporal_type=cast("str", profile.temporal_value_type),
          temporal_format=profile.temporal_format,
          sentinels=frozenset(
              value for value, _ in profile.temporal_sentinels)))


def plan_columns(
    schema: TableSchema,
    profiles: Mapping[str, ColumnProfile],
    outside: Iterable[str],
) -> tuple[list[ColumnCodec], dict[str, str]]:
  """The columns the model can write, in schema order, and the columns it
  could have written but cannot, each with its reason.

  ``outside`` names what other machinery owns whatever its type: keys,
  foreign keys, a driven child's columns, identity columns. A column that is
  nested or REPEATED, free text, a constant, or of a type a sentence does
  not carry is left out silently too: B.2 generates all of those. Only a
  column B.2 would sample from a distribution appears in the second result.
  """
  owned = frozenset(outside)
  codecs: list[ColumnCodec] = []
  fallback: dict[str, str] = {}
  for col in schema.columns:
    profile = profiles.get(col.name)
    if (profile is None or col.name in owned or col.is_repeated or
        col.is_struct or col.bq_type not in _MODEL_BQ_TYPES):
      continue
    if profile.kind is ColumnKind.CATEGORICAL:
      if not profile.categories:
        continue  # a driven child's placeholder: the keys fill it
      codec = _categorical_codec(col, profile)
    elif profile.kind is ColumnKind.NUMERIC:
      codec = _numeric_codec(col, profile)
    elif profile.kind is ColumnKind.TEMPORAL:
      codec = _temporal_codec(col, profile)
    else:
      continue  # CONSTANT is copied, FREE_TEXT is the model pool's
    if not _NAME_RE.fullmatch(col.name) or NAME_SEPARATOR in col.name:
      fallback[col.name] = FALLBACK_NAME
    elif codec is None:
      fallback[col.name] = FALLBACK_VALUES
    else:
      codecs.append(codec)
  return codecs, fallback


def encode_pair(codec: ColumnCodec, value: object) -> str | None:
  """``name is value`` for one column, or None when it cannot be written."""
  text = codec.encode(value)
  return None if text is None else f"{codec.name}{NAME_SEPARATOR}{text}"


def encode_row(row: Mapping[str, object],
               order: Sequence[ColumnCodec]) -> str | None:
  """The sentence of ``row`` with its columns in ``order``, or None when a
  value cannot be written (the row is then not a training example)."""
  pairs = []
  for codec in order:
    pair = encode_pair(codec, row.get(codec.name))
    if pair is None:
      return None
    pairs.append(pair)
  return PAIR_SEPARATOR.join(pairs)


def parse_sentence(
    text: str,
    codecs: Mapping[str, ColumnCodec],
) -> tuple[dict[str, object] | None, str]:
  """``(typed row, "")``, or ``(None, reason)`` for a refused sentence."""
  written: dict[str, str] = {}
  for part in _PAIR_SPLIT_RE.split(text.strip()):
    name, separator, value = part.partition(NAME_SEPARATOR)
    if not separator:
      return None, "no_separator"
    name, value = name.strip(), value.strip()
    if name not in codecs:
      return None, "unknown_column"
    if name in written:
      return None, "duplicate_column"
    written[name] = value
  if len(written) != len(codecs):
    return None, "missing_column"
  typed: dict[str, object] = {}
  for name, codec in codecs.items():
    value_of, reason = codec.decode(written[name])
    if reason:
      return None, reason
    typed[name] = value_of
  return typed, ""
