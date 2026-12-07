#!/usr/bin/env python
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
"""How landed rows spread over the day partitions of a table, against the
source: a count the evaluator's catalogue does not hold, for the local
loop's scoreboard (`loop.py`).

The rules the source obeys within a row (an order between two columns,
columns NULL on the same rows, a value that fixes another, a calendar part
of a timestamp) were counted here too; they are evaluator metrics now
(`pair.rule_violation_rate`, `table.rule_violation_max`, ADR 0051 D3), so
an evaluation of a Dataflow run has them, and the scoreboard reads them
from the evaluation.

Pure Python over rows held in memory: no engine code is imported.

Design: docs/DESIGN.md §1 Architecture; §11 Evaluation (sdfb-evaluation)
(ADR 0047, 0051).
"""

from __future__ import annotations

import datetime
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

Rows = Sequence[Mapping[str, Any]]


def partition_shares(rows: Rows, column: str) -> dict[str, float]:
  """Each day of `column` with its share of the rows that have one."""
  days = Counter()
  for row in rows:
    value = row.get(column)
    if value is not None:
      day = value.date() if isinstance(value, datetime.datetime) else value
      days[str(day)] += 1
  total = sum(days.values())
  return {day: count / total for day, count in days.items()} if total else {}


def partition_skew(source: Rows, landed: Rows, column: str) -> dict[str, Any]:
  """How the rows spread over the day partitions of `column`, both sides,
    and the total variation distance between the two spreads."""
  left, right = partition_shares(source,
                                 column), partition_shares(landed, column)
  days = set(left) | set(right)
  tvd = 0.5 * sum(abs(left.get(d, 0.0) - right.get(d, 0.0)) for d in days)
  return {
      "column": column,
      "partitions_source": len(left),
      "partitions_synthetic": len(right),
      "top_share_source": round(max(left.values(), default=0.0), 6),
      "top_share_synthetic": round(max(right.values(), default=0.0), 6),
      "share_tvd": round(tvd, 6),
  }
