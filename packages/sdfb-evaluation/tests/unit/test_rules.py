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
"""Rules within a row (`stats.rules`, ADR 0051 D3): what is discovered on
invented rows, and how landed rows are counted against it.

These are the local loop's tests of `scripts/local/row_checks.py`, moved
here with the code (the loop now reads the evaluator's rows), plus what
the port pins of its own: the counts behind a rate, the source's own
mapping, the calendar on the evaluator's temporal scale.

Design: docs/DESIGN.md §11 Evaluation (sdfb-evaluation)
(ADR 0051).
"""

from __future__ import annotations

import datetime

import numpy as np
import pytest

from sdfb_evaluation.canonical import numeric_value
from sdfb_evaluation.stats import rules

_FIELDS = [{
    "name": name,
    "type": kind,
    "mode": "NULLABLE"
} for name, kind in (
    ("opened", "TIMESTAMP"),
    ("closed", "TIMESTAMP"),
    ("month", "INT64"),
    ("code", "STRING"),
    ("label", "STRING"),
    ("small", "INT64"),
    ("large", "INT64"),
    ("a", "FLOAT64"),
    ("b", "FLOAT64"),
    ("free", "FLOAT64"),
)]
_TYPES = rules.scalar_types(_FIELDS)


@pytest.fixture(scope="module", name="ruled_rows")
def fixture_ruled_rows() -> list[dict]:
  """Rows that obey one rule of each kind, and one that only looks like a
  rule (`small` <= `large`, whose ranges do not overlap)."""
  rng = np.random.default_rng(11)
  rows = []
  for i in range(600):
    opened = datetime.datetime(2022, 1 + i % 6, 1 + i % 27, i % 24)
    block = i % 9 == 0
    rows.append({
        "opened": opened,
        "closed": opened + datetime.timedelta(minutes=int(rng.integers(1, 90))),
        "month": opened.month,
        "code": f"C{i % 12}",
        "label": f"label of C{i % 12}",
        "small": int(rng.integers(0, 10)),
        "large": int(rng.integers(1_000, 2_000)),
        "a": None if block else float(rng.random()),
        "b": None if block else float(rng.random()),
        "free": float(rng.random()),
    })
  return rows


def _shuffled(rows: list[dict], seed: int = 5) -> list[dict]:
  """The same columns, each one in its own order: every marginal kept,
  every link between columns gone."""
  rng = np.random.default_rng(seed)
  names = list(rows[0])
  orders = {name: rng.permutation(len(rows)) for name in names}
  return [{
      name: rows[int(orders[name][i])][name] for name in names
  } for i in range(len(rows))]


def _columns(rows: list[dict]) -> dict[str, list]:
  return rules.columns_of(rows, _TYPES)


def _rates(source: list[dict], landed: list[dict]) -> dict:
  src, syn = _columns(source), _columns(landed)
  return {
      (r.kind, r.columns): rules.violations(r, src, syn).rate
      for r in rules.discover(src, _TYPES)
  }


def test_the_rules_of_the_source_are_found(ruled_rows):
  found = {(r.kind, r.columns, r.detail)
           for r in rules.discover(_columns(ruled_rows), _TYPES)}
  assert ("ordered", ("opened", "closed"), "") in found
  assert ("null_together", ("a", "b"), "") in found
  assert ("determines", ("code", "label"), "") in found
  assert ("calendar_part", ("opened", "month"), "month") in found


def test_a_rule_independent_columns_keep_anyway_is_not_a_rule(ruled_rows):
  """`small <= large` holds on every row and says nothing: the two ranges
  do not overlap, so any pairing of the columns obeys it."""
  pairs = {r.columns for r in rules.discover(_columns(ruled_rows), _TYPES)}
  assert ("small", "large") not in pairs
  assert not any("free" in columns for columns in pairs)


def test_rows_that_keep_the_links_break_no_rule(ruled_rows):
  for rule, rate in _rates(ruled_rows, ruled_rows).items():
    assert rate == pytest.approx(0.0, abs=0.011), rule


def test_columns_drawn_on_their_own_break_every_rule(ruled_rows):
  """The defect the metric exists to measure: each column's values are
  the source's, and each rule between columns is broken."""
  scored = _rates(ruled_rows, _shuffled(ruled_rows))
  assert scored[("ordered", ("opened", "closed"))] > 0.3
  assert scored[("null_together", ("a", "b"))] > 0.1
  assert scored[("determines", ("code", "label"))] > 0.8
  assert scored[("calendar_part", ("opened", "month"))] > 0.7


def test_a_rule_is_kept_only_above_its_support():
  """`a <= b` broken on 2 % of the rows the two columns share is not a
  rule (the support is 0.98); on 0.5 % it is, and the source's own rate
  is the share it breaks."""
  for broken, kept in ((10, False), (2, True)):
    a = list(range(400))
    b = [x + 5 for x in a]
    for i in range(broken):
      b[i] = a[i] - 1
    src = {"a": a, "b": b}
    found = rules.discover(src, {"a": "INT64", "b": "INT64"})
    assert (rules.Rule(rules.ORDERED, ("a", "b"), "", 1 - broken / 400, 0.0)[:3]
            in [r[:3] for r in found]) is kept
    if kept:
      (rule,) = [r for r in found if r.columns == ("a", "b")]
      assert rules.violations(rule, src, src) == rules.Tally(broken, 400)


def test_a_tally_counts_the_rows_a_rule_applies_to():
  rule = rules.Rule(rules.ORDERED, ("a", "b"), "", 1.0, 0.5)
  landed = {"a": [1, 2, None, 4], "b": [2, 1, 3, None]}
  tally = rules.violations(rule, landed, landed)
  assert tally == rules.Tally(broken=1, applies=2)
  assert tally.rate == 0.5
  assert rules.violations(rule, landed, {"a": [None], "b": [1]}).rate is None
  together = rules.Rule(rules.NULL_TOGETHER, ("a", "b"), "", 1.0, 0.5)
  assert rules.violations(together, landed, landed) == rules.Tally(
      broken=2, applies=4)
  assert rules.violations(together, landed, {"a": [], "b": []}).rate is None


def test_a_determined_value_is_judged_by_the_sources_own_mapping():
  """Each value of `code` maps to the label the SOURCE gives it most often
  (a tie: the pair seen first); a landed code the source never holds is
  not counted."""
  rule = rules.Rule(rules.DETERMINES, ("code", "label"), "", 1.0, 0.5)
  source = {
      "code": ["x", "x", "x", "y", "y", None],
      "label": ["X", "X", "Z", "Y1", "Y2", "N"],
  }
  landed = {
      "code": ["x", "x", "y", "y", "new", None],
      "label": ["X", "Z", "Y1", "Y2", "X", "X"],
  }
  # x -> X (2 of 3), y -> Y1 (a tie, seen first); "new" and NULL not counted
  assert rules.violations(rule, source, landed) == rules.Tally(2, 4)
  assert rules.violations(rule, source, source) == rules.Tally(2, 5)


def test_a_calendar_part_is_read_in_utc_on_the_evaluators_scale():
  """A temporal cell arrives as UNIX microseconds (what the encoder hands
  a row sample) or as the client's `datetime`/`date`: one scale, the
  same parts, before 1970 too."""
  stamps = [
      datetime.datetime(1969, 12, 31, 23, 30, tzinfo=datetime.UTC),
      datetime.datetime(2022, 2, 28, 5, tzinfo=datetime.UTC),
      datetime.datetime(2024, 2, 29, 0, 15),  # a naive DATETIME is UTC
  ]
  for part, want in (("year", [1969, 2022, 2024]), ("month", [12, 2, 2]),
                     ("day", [31, 28, 29]), ("hour", [23, 5, 0])):
    rule = rules.Rule(rules.CALENDAR_PART, ("at", "n"), part, 1.0, 0.0)
    for cells in (stamps, [numeric_value(s) for s in stamps]):
      assert rules.violations(rule, {}, {
          "at": cells,
          "n": want
      }) == rules.Tally(0, 3), part
  day = rules.Rule(rules.CALENDAR_PART, ("on", "n"), "day", 1.0, 0.0)
  dates = [datetime.date(1960, 3, 1), datetime.date(2023, 12, 31)]
  assert rules.violations(day, {}, {
      "on": dates,
      "n": [1, 30]
  }) == rules.Tally(1, 2)


def test_a_date_has_no_hour_and_a_date_orders_with_a_timestamp():
  """A DATE column yields no `hour` rule; its microseconds are a
  TIMESTAMP's, so an order between the two is found."""
  rng = np.random.default_rng(3)
  days = [
      datetime.date(2023, 1, 1) + datetime.timedelta(days=int(d))
      for d in rng.integers(0, 300, size=400)
  ]
  stamps = [
      datetime.datetime(d.year, d.month, d.day, tzinfo=datetime.UTC) +
      datetime.timedelta(hours=int(h))
      for d, h in zip(days, rng.integers(1, 48, size=400), strict=True)
  ]
  columns = {"on": days, "at": stamps, "zero": [0] * 400}
  found = rules.discover(columns, {
      "on": "DATE",
      "at": "TIMESTAMP",
      "zero": "INT64"
  })
  assert ("ordered", ("on", "at"),
          "") in {(r.kind, r.columns, r.detail) for r in found}
  assert not [r for r in found if r.columns == ("on", "zero")]


def test_a_rule_has_a_label_unique_within_its_table():
  rule = rules.Rule(rules.CALENDAR_PART, ("opened", "month"), "month", 1.0, 0.1)
  assert rule.label == "calendar_part (month): opened, month"
  together = rules.Rule(rules.NULL_TOGETHER, ("a", "b", "c"), "", 1.0, 0.9)
  assert together.label == "null_together: a, b, c"


def test_too_few_rows_or_no_scalar_column_hold_no_rule(ruled_rows):
  assert not rules.discover(_columns(ruled_rows[:4]), _TYPES)
  assert not rules.discover({"tags": [["a"], ["b"]] * 10}, {"tags": "JSON"})
  assert rules.scalar_types([{
      "name": "tags",
      "type": "STRING",
      "mode": "REPEATED"
  }, {
      "name": "at",
      "type": "time"
  }, {
      "name": "n",
      "type": "integer"
  }]) == {
      "n": "INTEGER"
  }


def test_an_unknown_kind_is_refused():
  with pytest.raises(ValueError, match="unknown rule kind"):
    rules.violations(
        rules.Rule("sorted", ("a", "b"), "", 1.0, 0.0), {}, {
            "a": [1],
            "b": [2]
        })
