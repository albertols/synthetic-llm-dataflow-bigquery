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
"""Rules within a row on the offline fixture path (`sdfb-eval run
--fixture_dir`, the real pipeline on the in-process runner): what an
evaluation writes to `evaluation_metrics` for them (ADR 0051 D3).

One run, three invented tables:

  visits   a rule of each kind in the source; landed rows whose columns
           were drawn apart (each column shuffled on its own)
  kept     the same rules, landed rows drawn by the same rules (another
           seed): none is broken
  notes    no rule in the source: no rule row at all, and no failure

Nothing here is real data.

Design: docs/DESIGN.md §11 Evaluation (sdfb-evaluation)
(ADR 0051).
"""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from sdfb_evaluation.beam.privacy import (
    PrivacySpec,
    RowSample,
    rules_block,
)
from sdfb_evaluation.cli.fixture import load_fixture
from sdfb_evaluation.cli.main import main
from sdfb_evaluation.context.plan import Knobs
from sdfb_evaluation.report import store
from sdfb_evaluation.report.render import compare

from .helpers import NOW, write_fixture

ROWS = 240
RATE, WORST = "pair.rule_violation_rate", "table.rule_violation_max"
_VISIT_FIELDS = (
    ("visit_id", "INT64"),
    ("opened", "TIMESTAMP"),
    ("closed", "TIMESTAMP"),
    ("month", "INT64"),
    ("code", "STRING"),
    ("label", "STRING"),
    ("a", "FLOAT64"),
    ("b", "FLOAT64"),
    ("free", "FLOAT64"),
)
_NOTE_FIELDS = (("note_id", "INT64"), ("weight", "FLOAT64"), ("body", "STRING"))


def _schema(fields: tuple[tuple[str, str], ...]) -> list[dict[str, str]]:
  return [{"name": n, "type": t, "mode": "NULLABLE"} for n, t in fields]


SPECS: dict[str, dict[str, Any]] = {
    "visits": {
        "name": "visits",
        "schema": _schema(_VISIT_FIELDS),
        "pk": ["visit_id"]
    },
    "kept": {
        "name": "kept",
        "schema": _schema(_VISIT_FIELDS),
        "pk": ["visit_id"]
    },
    "notes": {
        "name": "notes",
        "schema": _schema(_NOTE_FIELDS),
        "pk": ["note_id"]
    },
}
NAMES = tuple(SPECS)
# A rule of each kind every `visits` source obeys, by its rule_id (it
# obeys others too: a code fixes its label and its month, and the reverse).
RULES = {
    "ordered: opened, closed": ("ordered", "", ["opened", "closed"]),
    "null_together: a, b": ("null_together", "", ["a", "b"]),
    "determines: code, label": ("determines", "", ["code", "label"]),
    "calendar_part (month): opened, month":
        ("calendar_part", "month", ["opened", "month"]),
}


def visits(seed: int, base: int) -> list[dict[str, Any]]:
  """Rows that obey one rule of each kind; `free` is noise."""
  rng = np.random.default_rng(seed)
  rows = []
  for i in range(ROWS):
    opened = datetime.datetime(
        2022, 1 + i % 6, 1 + i % 27, i % 24, tzinfo=datetime.UTC)
    block = i % 9 == 0
    rows.append({
        "visit_id": base + i,
        "opened": opened,
        "closed": opened + datetime.timedelta(minutes=int(rng.integers(1, 90))),
        "month": opened.month,
        "code": f"C{i % 12}",
        "label": f"label of C{i % 12}",
        "a": None if block else float(rng.random()),
        "b": None if block else float(rng.random()),
        "free": float(rng.random()),
    })
  return rows


def drawn_apart(rows: list[dict[str, Any]], seed: int) -> list[dict]:
  """Each content column shuffled on its own: every marginal kept, every
  link between columns gone."""
  rng = np.random.default_rng(seed)
  names = [name for name in rows[0] if name != "visit_id"]
  orders = {name: rng.permutation(len(rows)) for name in names}
  return [{
      "visit_id": row["visit_id"],
      **{
          name: rows[int(orders[name][i])][name] for name in names
      }
  } for i, row in enumerate(rows)]


def notes(seed: int, base: int) -> list[dict[str, Any]]:
  rng = np.random.default_rng(seed)
  return [{
      "note_id": base + i,
      "weight": float(rng.random()),
      "body": f"note {int(rng.integers(0, 10**9))}"
  } for i in range(ROWS)]


@pytest.fixture(scope="module", name="directory")
def fixture_directory(tmp_path_factory) -> Path:
  tmp = tmp_path_factory.mktemp("cli_rules")
  source = {
      "visits": visits(1, 1_000),
      "kept": visits(2, 1_000),
      "notes": notes(3, 1_000),
  }
  synthetic = {
      "visits": drawn_apart(visits(4, 9_000), 5),
      "kept": visits(6, 9_000),
      "notes": notes(7, 9_000),
  }
  return write_fixture(
      tmp / "fixture", source, synthetic, tables=NAMES, specs=SPECS)


@pytest.fixture(scope="module", name="metrics")
def fixture_metrics(directory: Path) -> list[dict[str, Any]]:
  out = directory.parent / "out"
  code = main([
      "run", "--fixture_dir",
      str(directory), "--mode", "exact", "--sink", "local_json",
      "--output_local",
      str(out)
  ])
  assert code in (0, 1)
  (written,) = list(out.iterdir())
  return list(store.read_local(str(written)).metrics)


def _rules(metrics: list[dict[str, Any]], table: str,
           metric_id: str) -> list[dict[str, Any]]:
  return [
      row for row in metrics
      if row["table_name"] == table and row["metric_id"] == metric_id
  ]


def test_each_rule_of_the_source_is_a_pair_row(metrics):
  rows = {
      row["detail"]["rule_id"]: row for row in _rules(metrics, "visits", RATE)
  }
  assert set(RULES) <= set(rows)
  for rule_id, (kind, part, columns) in RULES.items():
    row = rows[rule_id]
    assert [row["column_name"], row["column_name_2"]] == columns[:2]
    assert row["detail"]["rule"] == kind
    assert row["detail"]["rule_detail"] == part
    assert row["detail"]["columns"] == columns
  for rule_id, row in rows.items():
    assert (row["level"], row["family"], row["method"]) == ("pair", "fidelity",
                                                            "sample")
    assert row["detail"]["columns"][:2] == [
        row["column_name"], row["column_name_2"]
    ]
    # The source keeps each rule on every row: its own rate is 0.
    assert row["baseline_value"] == row["source_value"] == 0.0
    assert row["detail"]["support"] == 1.0
    assert row["detail"]["source_rows"] == ROWS
    assert row["detail"]["synthetic_rows"] == ROWS
    assert (row["threshold_warn"], row["threshold_fail"]) == (0.02, 0.05)
    assert row["noise_floor_method"] == "wilson"
    # Columns drawn apart break every rule.
    assert row["value"] > 0.05 and row["status"] == "fail", rule_id
    assert row["ci_low"] <= row["value"] <= row["ci_high"]
    assert row["n_synthetic"] > 0 and row["score"] == 0.0
    assert row["column_kind"] in ("temporal", "categorical", "numeric")


def test_the_worst_rule_is_the_tables_row(metrics):
  rates = _rules(metrics, "visits", RATE)
  (worst,) = _rules(metrics, "visits", WORST)
  top = max(rates, key=lambda row: row["value"])
  assert worst["level"] == "table" and worst["column_name"] is None
  assert worst["value"] == top["value"] and worst["status"] == "fail"
  assert worst["detail"]["rule_id"] == top["detail"]["rule_id"]
  assert worst["baseline_value"] == 0.0
  assert worst["detail"]["rules"] == len(rates) >= len(RULES)
  assert worst["detail"]["rules_counted"] == len(rates)
  assert worst["detail"]["rules_broken"] == len(rates)


def test_landed_rows_that_keep_the_rules_pass(metrics):
  rows = _rules(metrics, "kept", RATE)
  assert {row["detail"]["rule_id"] for row in rows} >= set(RULES)
  assert all(row["value"] == 0.0 and row["status"] == "pass" for row in rows)
  (worst,) = _rules(metrics, "kept", WORST)
  assert (worst["value"], worst["status"]) == (0.0, "pass")
  assert worst["detail"]["rules_broken"] == 0


def test_a_table_whose_source_obeys_no_rule_has_no_rule_row(metrics):
  assert not _rules(metrics, "notes", RATE)
  assert not _rules(metrics, "notes", WORST)
  assert any(row["table_name"] == "notes" for row in metrics)


def test_rule_rows_are_not_pair_trends(metrics):
  """`table.pair_trend_score` reads the planned pairs only: the rule rows
  of `visits` all fail, and its pair trend is the score of the others."""
  (trend,) = [
      row for row in metrics if row["table_name"] == "visits" and
      row["metric_id"] == "table.pair_trend_score"
  ]
  by_pair: dict[tuple[str, str], list[float]] = {}
  for row in metrics:
    if (row["table_name"] == "visits" and row["level"] == "pair" and
        row["metric_id"] != RATE and row["score"] is not None):
      by_pair.setdefault((row["column_name"], row["column_name_2"]),
                         []).append(row["score"])
  assert by_pair
  means = [sum(s) / len(s) for s in by_pair.values()]
  assert trend["value"] == pytest.approx(sum(means) / len(means), abs=1e-6)


def _spec(directory: Path, table: str) -> PrivacySpec:
  plan = load_fixture(str(directory)).plan(
      knobs=Knobs(),
      mode="exact",
      trigger="cli",
      runner="DirectRunner",
      now=NOW,
      evaluation_id="eval-20261206T120000Z-0a1b2c3d")
  (entry,) = [t for t in plan.tables if t.name == table]
  return PrivacySpec.from_table(entry, salt="rules" * 8)


def test_rules_read_the_content_columns_only(directory):
  spec = _spec(directory, "visits")
  assert [name for name, _, _ in spec.rule_columns
         ] == [name for name, _ in _VISIT_FIELDS[1:]]
  assert dict((n, t) for n, t, _ in spec.rule_columns)["opened"] == "TIMESTAMP"


def test_no_source_row_or_a_failure_leaves_the_tables_row_unevaluated(
    directory):
  """Whether the source obeys a rule is then unknown: the table's row
  says why, and there is no pair row to list."""
  spec = _spec(directory, "visits")
  empty = RowSample((), 0, 0, 0)
  for views, failure, reason in (
      ({
          "source": empty,
          "synthetic": empty
      }, None, "no source rows"),
      ({}, None, "no source rows"),
      ({
          "source": empty
      }, "privacy could not be computed", "could not"),
  ):
    (row,) = rules_block(spec, views, failure).metrics
    assert (row.metric_id, row.value) == (WORST, None)
    assert reason in row.detail["reason"]


def test_compare_tells_two_rules_on_one_pair_apart():
  """A code can both fix its label and be NULL on the label's rows: two
  rule rows under one column pair, which `compare` pairs by rule id."""

  def row(rule_id: str, value: float) -> dict[str, Any]:
    return {
        "table_name": "visits",
        "metric_id": RATE,
        "level": "pair",
        "family": "fidelity",
        "column_name": "code",
        "column_name_2": "label",
        "value": value,
        "status": "fail" if value >= 0.05 else "pass",
        "detail": {
            "rule_id": rule_id
        },
    }

  def evaluation(name: str, together: float, fixed: float) -> store.Evaluation:
    return store.Evaluation(name, [{
        "event": "FINAL",
        "status": "SUCCEEDED"
    }], [
        row("null_together: code, label", together),
        row("determines: code, label", fixed),
    ])

  entries = compare(evaluation("a", 0.0, 0.9), evaluation("b", 0.0,
                                                          0.1))["metrics"]
  by_scope = {entry["scope"]: entry for entry in entries}
  assert set(by_scope) == {
      "null_together: code, label", "determines: code, label"
  }
  assert by_scope["determines: code, label"]["a"] == 0.9
  assert by_scope["determines: code, label"]["b"] == 0.1
  assert by_scope["null_together: code, label"]["verdict"] == "="
