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
"""The local inner loop (`scripts/local/loop.py`, `row_checks.py`,
`skew_scenarios.py`), offline.

No network, emulator or evaluator: the tables are built in memory. What is
pinned:

  - a skew scenario is a seeded choice of real rows, skewed the way its name
    says, and the same request gives the same table
  - the rules within a row are read from the evaluator's
    `pair.rule_violation_rate` rows, under the reading names sweeps kept
    on disk are compared by
  - the export writes the evaluator's fixture: the reference panel sized by
    the launch, the edges of the tables that landed, the source rows read
    from the emulator once per table content
  - the scoreboard reads the evaluator's rows as they are

The loop against the running stack is exercised by
`tests/integration/test_local_stack.py`.

Design: docs/DESIGN.md §1 Architecture; §11 Evaluation (sdfb-evaluation)
(ADR 0047, 0051).
"""

# Test module: white-box access is intentional.
# pylint: disable=protected-access,redefined-outer-name

from __future__ import annotations

import datetime
import decimal
import importlib
import json
import re
import sys
import time
from pathlib import Path

import numpy as np
import pyarrow as pa
import pytest
from google.api_core import exceptions
from sdfb_core import seeding

_REPO = Path(__file__).resolve().parents[5]
_LOCAL = _REPO / "scripts" / "local"
_DAY0 = datetime.datetime(2022, 3, 1)
_FULL_DAYS = 12
_ROWS_PER_DAY = 1_100
# Fewer than either half of the calendar holds of its own regime's trips.
_ASKED = 1_600


def _load(name: str):
  if str(_LOCAL) not in sys.path:
    sys.path.insert(0, str(_LOCAL))
  return importlib.import_module(name)


@pytest.fixture(scope="module")
def scenarios():
  return _load("skew_scenarios")


@pytest.fixture(scope="module")
def checks():
  return _load("row_checks")


@pytest.fixture(scope="module")
def loop():
  return _load("loop")


@pytest.fixture(autouse=True)
def _no_machine_lock(monkeypatch):
  """A test never waits for the machine's run lock (`runlock.py`): a loop
    run of another checkout may hold it for an hour. The variable is what a
    step started by the lock's holder sees."""
  monkeypatch.setenv("SDFB_RUN_LOCK_HELD", "1")


@pytest.fixture(scope="module")
def base(scenarios):
  """Twelve full days of trips and three stray dates, every row numbered."""
  rng = np.random.default_rng(3)
  n = _FULL_DAYS * _ROWS_PER_DAY
  day = np.repeat(np.arange(_FULL_DAYS), _ROWS_PER_DAY)
  second = rng.integers(0, 86_400, size=n)
  pickup = [
      _DAY0 + datetime.timedelta(days=int(d), seconds=int(s))
      for d, s in zip(day, second, strict=True)
  ]
  strays = [datetime.datetime(2009, 1, 1, 5), datetime.datetime(2022, 7, 4, 9)]
  pickup += [*strays, datetime.datetime(2022, 7, 5, 9)]
  n = len(pickup)
  # 200 zones, a few common and most rare, as the real column is.
  zone = rng.zipf(1.3, size=n) % 200
  payment = rng.choice(["1", "2"], size=n, p=[0.7, 0.3])
  distance = rng.gamma(2.0, 1.5, size=n).round(2)
  block = rng.random(n) < 0.03
  return pa.table({
      "row_id":
          pa.array(range(n), pa.int64()),
      scenarios.PARTITION_COLUMN:
          pa.array(pickup, pa.timestamp("us")),
      scenarios.ZONE_COLUMN:
          pa.array([str(z) for z in zone]),
      "payment_type":
          pa.array(payment.tolist()),
      "trip_distance":
          pa.array([decimal.Decimal(f"{d:.2f}") for d in distance],
                   pa.decimal128(38, 9)),
      **{
          name: pa.array([None if b else 1 for b in block], pa.int64())
          for name in scenarios.NULL_BLOCK
      },
  })


# ---------------------------------------------------------------------------
# skew scenarios
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name", [
    "trips", "trips_hot_days", "trips_heavy_zone", "trips_regime", "trips_tiny"
])
def test_a_scenario_is_a_seeded_choice_of_real_rows(scenarios, base, name):
  rows = 14 if name == "trips_tiny" else _ASKED
  first = scenarios.build(name, base, rows)
  again = scenarios.build(name, base, rows)
  assert first.equals(again)
  ids = first.column("row_id").to_pylist()
  assert len(ids) == len(set(ids)) == rows
  # Real rows only: each one is the base row of its number.
  assert first.to_pylist() == base.take(pa.array(ids)).to_pylist()
  stamps = first.column(scenarios.PARTITION_COLUMN).to_pylist()
  assert stamps == sorted(stamps)


def test_scenarios_do_not_share_their_rows(scenarios, base):
  """Each scenario has its own stream: two even samples are not the same
    sample under two names."""
  even = scenarios.build("trips", base, 14)
  tiny = scenarios.build("trips_tiny", base, 14)
  assert even.column("row_id").to_pylist() != tiny.column("row_id").to_pylist()


def test_hot_days_puts_most_rows_in_a_few_partitions(scenarios, base):
  even = scenarios.shape(scenarios.build("trips", base, _ASKED))
  hot = scenarios.shape(scenarios.build("trips_hot_days", base, _ASKED))
  assert even.top_partition_share < 0.15
  assert hot.top_partition_share > 0.3
  # Every stray date keeps its one row: partitions of a single row.
  assert hot.single_row_partitions >= 3
  assert hot.partitions == _FULL_DAYS + 3


def test_heavy_zone_has_one_dominant_code_and_a_tail_of_singletons(
    scenarios, base):
  heavy = scenarios.shape(scenarios.build("trips_heavy_zone", base, _ASKED))
  assert heavy.top_zone_share == pytest.approx(scenarios.HEAVY_ZONE_SHARE)
  assert heavy.single_row_zones >= scenarios.SINGLETON_ZONES


def test_regime_splits_the_calendar_into_two_populations(scenarios, base):
  table = scenarios.build("trips_regime", base, _ASKED)
  rows = table.to_pylist()
  middle = _DAY0 + datetime.timedelta(days=_FULL_DAYS // 2)
  early = {r["payment_type"] for r in rows if r["pickup_datetime"] < middle}
  late = {r["payment_type"] for r in rows if r["pickup_datetime"] >= middle}
  assert early == {"2"} and late == {"1"}
  longest_early = max(
      r["trip_distance"] for r in rows if r["pickup_datetime"] < middle)
  shortest_late = min(
      r["trip_distance"] for r in rows if r["pickup_datetime"] >= middle)
  assert longest_early < shortest_late


def test_the_null_block_is_measured_as_one_pattern(scenarios, base):
  shape = scenarios.shape(scenarios.build("trips", base, _ASKED))
  assert 0.0 < shape.null_block_share < 0.1


def test_every_pinned_file_is_public_and_every_scenario_described(scenarios):
  for name in scenarios.SNAPSHOT:
    assert scenarios.url(name).startswith(
        "https://storage.googleapis.com/data-analytics-demos/")
  assert set(scenarios.SCENARIOS) >= {"trips", "trips_tiny"}
  assert all(scenario.about for scenario in scenarios.SCENARIOS.values())
  assert scenarios.PARTITION_COLUMN in scenarios.DESCRIPTIONS
  assert set(scenarios.NULL_BLOCK) <= set(scenarios.DESCRIPTIONS)


def test_a_scenario_schema_carries_descriptions_and_numeric(scenarios, base):
  fields = {f["name"]: f for f in scenarios.schema(base)}
  assert fields["trip_distance"]["type"] == "NUMERIC"
  assert fields[scenarios.PARTITION_COLUMN]["type"] == "TIMESTAMP"
  assert fields[scenarios.PARTITION_COLUMN]["description"]
  # A column the dictionary does not know gets no description, not an error.
  assert "description" not in fields["row_id"]


def test_decimals_are_written_as_exact_text():
  public_data = _load("public_data")
  table = pa.table({
      "amount":
          pa.array([decimal.Decimal("12.500000000"), None],
                   pa.decimal128(38, 9))
  })
  assert list(public_data.ndjson_rows(table)) == [{
      "amount": "12.5"
  }, {
      "amount": None
  }]


def test_seeding_knows_the_scenarios_and_where_they_land(scenarios):
  seed = _load("seed_emulators")
  assert seed.LANDING_FOR[scenarios.SOURCE_DATASET] == scenarios.LANDING_DATASET
  assert seed.ALL_SCENARIOS not in scenarios.SCENARIOS


# ---------------------------------------------------------------------------
# partitions (the rules within a row are the evaluator's now, ADR 0051 D3:
# their tests are in packages/sdfb-evaluation/tests/unit/test_rules.py)
# ---------------------------------------------------------------------------
def test_partition_skew_compares_the_spread_over_days(checks):

  def day(d):
    return datetime.datetime(2022, 3, d, 12)

  source = [{"at": day(1)}] * 8 + [{"at": day(2)}] * 2
  same = [{"at": day(1)}] * 4 + [{"at": day(2)}]
  flat = [{"at": day(1)}] * 5 + [{"at": day(2)}] * 5 + [{"at": None}]
  assert checks.partition_skew(source, same, "at")["share_tvd"] == 0.0
  skew = checks.partition_skew(source, flat, "at")
  assert skew["share_tvd"] == pytest.approx(0.3)
  assert skew["top_share_source"] == pytest.approx(0.8)
  assert skew["top_share_synthetic"] == pytest.approx(0.5)
  assert skew["partitions_source"] == skew["partitions_synthetic"] == 2


# ---------------------------------------------------------------------------
# the loop
# ---------------------------------------------------------------------------
class _Table:

  def __init__(self, fields, partition=None):
    self.schema = [
        type("F", (), {
            "name": n,
            "field_type": t,
            "mode": "NULLABLE"
        }) for n, t in fields
    ]
    self.time_partitioning = (
        type("P", (), {"field": partition}) if partition else None)


class _Client:
  """A BigQuery client that answers the loop's questions from memory and
    counts how often a table's rows are read."""

  def __init__(self, tables):
    self.tables = tables
    self.whole_reads = []

  def get_table(self, fqn):
    return self.tables[fqn]["table"]

  def query(self, sql):
    fqn = sql.split("FROM `", 1)[1].split("`", 1)[0]
    rows = self.tables[fqn]["rows"]
    if "BIT_XOR" in sql:
      return type("J", (), {"result": lambda self: [{
          "n": len(rows),
          "x": 99
      }]})()
    if "COUNT(*) AS n" in sql and "GROUP BY" not in sql:
      return type("J", (), {"result": lambda self: [{"n": len(rows)}]})()
    if "GROUP BY day" in sql:
      days: dict[str, int] = {}
      for row in rows:
        day = row["joined"].date().isoformat()
        days[day] = days.get(day, 0) + 1
      counted = [_Row({"day": day, "n": n}) for day, n in days.items()]
      return type("J", (), {"__iter__": lambda self: iter(counted)})()
    self.whole_reads.append(fqn)
    if "FARM_FINGERPRINT" in sql:
      rows = list(reversed(rows))  # the launch's order, not storage order
    if " LIMIT " in sql:
      rows = rows[:int(sql.rsplit(" LIMIT ", 1)[1])]
    result = [_Row(row) for row in rows]
    return type("J", (), {
        "result": lambda self: result,
        "__iter__": lambda self: iter(result)
    })()


class _Row(dict):

  def items(self):  # pylint: disable=useless-parent-delegation
    return super().items()


@pytest.fixture
def emulated(loop, tmp_path, monkeypatch):
  monkeypatch.setattr(loop, "SOURCES", tmp_path / "_sources")
  users = [("id", "INT64"), ("joined", "TIMESTAMP")]
  orders = [("order_id", "INT64"), ("user_id", "INT64"), ("total", "NUMERIC")]
  when = datetime.datetime(2022, 3, 1, 8, tzinfo=datetime.UTC)
  return _Client({
      "sdfb-local.src.users": {
          "table": _Table(users, partition="joined"),
          "rows": [{
              "id": i,
              "joined": when
          } for i in range(5)],
      },
      "sdfb-local.land.users": {
          "table": _Table(users),
          "rows": [{
              "id": i,
              "joined": when
          } for i in range(3)],
      },
      "sdfb-local.src.orders": {
          "table":
              _Table(orders),
          "rows": [{
              "order_id": i,
              "user_id": i % 5,
              "total": decimal.Decimal("9.50")
          } for i in range(8)],
      },
      "sdfb-local.land.orders": {
          "table":
              _Table(orders),
          "rows": [{
              "order_id": i,
              "user_id": i % 3,
              "total": None
          } for i in range(4)],
      },
  })


def _export(loop, client, out, tables, relationships=None):
  return loop.export(
      client,
      out,
      tables=tables,
      source_dataset="src",
      landing_dataset="land",
      engine="b1_rag",
      reference_rows=6,
      relationships=relationships)


def test_the_export_is_the_evaluators_fixture(loop, emulated, tmp_path):
  meta = _export(loop, emulated, tmp_path / "fx", ["users"])
  manifest = json.loads((tmp_path / "fx" / "fixture.json").read_text())
  (spec,) = manifest["tables"]
  assert manifest["params"] == {"engine": "b1_rag"}
  assert spec["source_table"] == "sdfb-local.src.users"
  assert spec["landing_table"] == "sdfb-local.land.users"
  # The reference panel is the launch's sample: no larger than the source.
  assert spec["panel_rows"] == 5
  source = json.loads((tmp_path / "fx" / "users.source.json").read_text())
  # In the launch's reference order, with timestamps as ISO-8601 text.
  assert [row["id"] for row in source] == [4, 3, 2, 1, 0]
  assert source[0]["joined"] == "2022-03-01T08:00:00+00:00"
  assert meta["users"] == {
      "fields": spec["schema"],
      "partition_column": "joined",
      "rows_source": 5,
      "rows_synthetic": 3,
  }


def test_the_fixture_carries_the_launchs_pools(loop, emulated, tmp_path):
  """The pool store's rows go to the evaluator with the rows they shaped:
    the emulator loses them at its next reset."""
  pool = {
      "column": "name",
      "values": ["Linden walk", "Old market road"],
      "target": 2,
      "reference_digest": "d1",
      "model_uri": "models/m/v1",
      "stagnated": False,
      "attempts": 1
  }
  loop.export(
      emulated,
      tmp_path / "fx",
      tables=["users"],
      source_dataset="src",
      landing_dataset="land",
      engine="b1_rag",
      reference_rows=6,
      relationships=None,
      pool_rows=[pool])
  manifest = json.loads((tmp_path / "fx" / "fixture.json").read_text())
  assert manifest["freetext_pools"] == [pool]
  _export(loop, emulated, tmp_path / "plain", ["users"])
  assert "freetext_pools" not in json.loads(
      (tmp_path / "plain" / "fixture.json").read_text())


def test_a_source_table_is_read_from_the_emulator_once(loop, emulated,
                                                       tmp_path):
  """The emulator keeps every query result, and a whole source table is its
    largest: a second run on the same rows reads only what landed."""
  _export(loop, emulated, tmp_path / "one", ["users"])
  _export(loop, emulated, tmp_path / "two", ["users"])
  assert emulated.whole_reads.count("sdfb-local.src.users") == 1
  assert emulated.whole_reads.count("sdfb-local.land.users") == 2
  assert (tmp_path / "one" /
          "users.source.json").read_text() == (tmp_path / "two" /
                                               "users.source.json").read_text()


def test_a_relational_export_keeps_keys_and_the_edges_that_landed(
    loop, emulated, tmp_path, monkeypatch):
  model = tmp_path / "model.yaml"
  model.write_text("""
model: t
tables:
  users:
    pk: [id]
    identity: [id]
  orders:
    pk: [order_id]
    fk:
      - cols: [user_id]
        ref: users
        ref_cols: [id]
      - cols: [order_id]
        ref: shipments
        ref_cols: [order_id]
  shipments:
    pk: [order_id]
""")
  monkeypatch.setattr(loop, "REPO", tmp_path)
  _export(loop, emulated, tmp_path / "fx", ["orders", "users"], "model.yaml")
  tables = json.loads((tmp_path / "fx" / "fixture.json").read_text())["tables"]
  # Parents first, and no edge to a table that is not in the export.
  assert [t["name"] for t in tables] == ["users", "orders"]
  assert tables[0]["pk"] == ["id"] and tables[0]["identity"] == ["id"]
  assert tables[1]["edges"] == [{
      "cols": ["user_id"],
      "ref": "users",
      "ref_cols": ["id"],
      "enforced": True
  }]
  landed = json.loads((tmp_path / "fx" / "orders.synthetic.json").read_text())
  assert landed[0] == {"order_id": 0, "user_id": 0, "total": None}
  source = json.loads((tmp_path / "fx" / "orders.source.json").read_text())
  assert source[0]["total"] == "9.50"


def test_the_launch_is_run_local_with_the_reference_limit(loop):
  args, passthrough = loop.parse_args([
      "run", "--table", "trips", "--source_dataset", "nyc_taxi", "--engine",
      "b2_library", "--reference_rows", "4000", "--", "--client_type=fake"
  ])
  assert args.landing_dataset == "nyc_taxi_synthetic"
  argv = loop.launch_argv(args, "loop-x", passthrough)
  assert argv[1].endswith("scripts/local/run_local.py")
  assert argv[argv.index("--engine") + 1] == "b2_library"
  assert argv[argv.index("--run_id") + 1] == "loop-x"
  # After the separator, so they win over the launcher's own flags.
  split = argv.index("--")
  assert argv[split +
              1:] == ["--reference_rows_limit=4000", "--client_type=fake"]


def _metric(metric, value, status="fail", column=None, baseline=None):
  return {
      "table_name": "trips",
      "metric_id": metric,
      "value": value,
      "status": status,
      "baseline_value": baseline,
      "column_name": column,
  }


def _rule(kind, columns, value, *, part="", support=1.0, status="fail"):
  """A `pair.rule_violation_rate` row as the evaluator writes it."""
  detail = f" ({part})" if part else ""
  names = ", ".join(columns)
  return {
      **_metric(
          "pair.rule_violation_rate",
          value,
          status=status,
          column=columns[0],
          baseline=round(1 - support, 9)),
      "column_name_2":
          columns[1],
      "detail": {
          "rule": kind,
          "rule_detail": part,
          "columns": list(columns),
          "rule_id": f"{kind}{detail}: {names}",
          "support": support,
          "chance": 0.5123456789,
      },
  }


@pytest.fixture
def board(loop, tmp_path):
  """A scoreboard built from a hand-written evaluation of one table."""
  fields = [{
      "name": "at",
      "type": "TIMESTAMP",
      "mode": "NULLABLE"
  }, {
      "name": "until",
      "type": "TIMESTAMP",
      "mode": "NULLABLE"
  }]
  at = datetime.datetime(2022, 3, 1, 8)
  source = [{
      "at": (at + datetime.timedelta(hours=i)).isoformat(),
      "until": (at + datetime.timedelta(hours=i + 1)).isoformat()
  } for i in range(40)]
  landed = [{
      "at": row["at"],
      "until": source[(i * 7) % 40]["until"]
  } for i, row in enumerate(source)]
  fixture = tmp_path / "fixture"
  fixture.mkdir()
  (fixture / "trips.source.json").write_text(json.dumps(source))
  (fixture / "trips.synthetic.json").write_text(json.dumps(landed))
  digest = tmp_path / loop.DIGEST_DIR / "real"
  digest.mkdir(parents=True)
  (digest / "evaluation_digest.json").write_text(
      json.dumps({
          "pairs": {
              "by_kind": [{
                  "metric_id": "pair.spearman_delta",
                  "source_dependent": 3,
                  "source_dependent_fail": 3,
                  "invented": 0
              }, {
                  "metric_id": "pair.spearman_delta",
                  "source_dependent": 2,
                  "source_dependent_fail": 1,
                  "invented": 1
              }]
          }
      }))
  report = {
      "evaluation_id":
          "eval-1",
      "status":
          "SUCCEEDED",
      "metrics": [
          _metric("table.corr_max_delta", 0.99, baseline=0.1),
          _metric("table.detection_auc", 0.999, baseline=0.5),
          _metric("row.exact_match_rate", 0.0, status="pass"),
          _metric("table.fidelity_score", 0.7, status="warn"),
          _metric("pair.spearman_delta", 0.9),
          _metric("pair.spearman_delta", 0.01, status="pass"),
          _metric("column.psi", 2.0, column="at"),
          _metric("column.psi", 0.0, status="pass", column="until"),
          {
              **_metric("table.corr_max_delta", 0.5), "table_name": "other"
          },
          _rule("null_together", ("a", "b", "c"), None, status="not_evaluated"),
          _rule("ordered", ("at", "until"), 0.4512345678),
          # As `sdfb-eval report` may hand it: the detail as JSON text.
          {
              **_rule(
                  "calendar_part", ("at", "hour"),
                  0.0,
                  part="hour",
                  support=0.995,
                  status="pass"), "detail":
                  json.dumps(
                      _rule(
                          "calendar_part", ("at", "hour"),
                          0.0,
                          part="hour",
                          support=0.995)["detail"])
          },
      ],
  }
  meta = {
      "trips": {
          "fields": fields,
          "partition_column": "at",
          "rows_source": 40,
          "rows_synthetic": 40
      }
  }
  header = {"run": "r1", "engine": "b1_rag", "num_rows": 40}
  return loop.scoreboard(tmp_path, report, meta, header)


def test_the_scoreboard_reads_the_evaluators_rows_as_they_are(board):
  table = board["tables"]["trips"]
  assert table["structure"]["table.corr_max_delta"] == {
      "value": 0.99,
      "status": "fail",
      "baseline": 0.1
  }
  assert table["privacy"]["row.exact_match_rate"]["status"] == "pass"
  assert table["scores"] == {"table.fidelity_score": 0.7}
  assert table["pairs"]["pair.spearman_delta"] == {"graded": 2, "fail": 1}
  assert table["columns"] == {
      "column.psi": {
          "fail": 1,
          "of": 2,
          "columns": ["at"]
      }
  }
  # Summed over the digest's kind pairs.
  assert board["dependence"]["pair.spearman_delta"] == {
      "source_dependent": 5,
      "lost": 4,
      "invented": 1
  }


def test_the_scoreboard_adds_partitions_and_reads_the_rules(board):
  """The rules are the evaluator's `pair.rule_violation_rate` rows, in the
    shape the scoreboard always gave them: worst first, a rule no landed
    row was counted against last."""
  table = board["tables"]["trips"]
  assert table["partition"]["column"] == "at"
  assert table["partition"]["share_tvd"] == 0.0
  assert table["rules"] == [{
      "kind": "ordered",
      "columns": ["at", "until"],
      "detail": "",
      "source_support": 1.0,
      "chance": 0.512346,
      "violations": 0.451235,
  }, {
      "kind": "calendar_part",
      "columns": ["at", "hour"],
      "detail": "hour",
      "source_support": 0.995,
      "chance": 0.512346,
      "violations": 0.0,
  }, {
      "kind": "null_together",
      "columns": ["a", "b", "c"],
      "detail": "",
      "source_support": 1.0,
      "chance": 0.512346,
      "violations": None,
  }]


def test_the_rule_readings_keep_their_names(loop, board):
  """Sweeps kept on disk are compared by reading name: a rule read from
    the evaluator is the line the loop's own count was."""
  flat = loop._flat(board)
  assert flat["trips · rule broken · ordered: at, until"] == 0.451235
  assert flat["trips · rule broken · calendar_part (hour): at, hour"] == 0.0
  assert flat["trips · rule broken · null_together: a, b, c"] is None
  assert flat["trips · rules broken (of 3)"] == 1
  assert flat["trips · worst rule violation"] == 0.451235


def test_the_scoreboard_renders_and_compares(loop, board):
  text = loop.render(board)
  assert "# r1" in text and "`table.corr_max_delta`" in text
  assert "ordered: `at` , `until`" in text
  better = json.loads(json.dumps(board))
  better["run"] = "r2"
  better["tables"]["trips"]["structure"]["table.corr_max_delta"]["value"] = 0.19
  better["tables"]["trips"]["rules"][0]["violations"] = 0.0
  compared = loop.render_compare(board, better)
  assert "| trips · table.corr_max_delta | 0.9900 | 0.1900 | -0.8000 |" in compared
  assert "| reading | r1 | r2 | change |" in compared


def test_a_cell_is_written_as_the_fixture_format_reads_it(loop):
  stamp = datetime.datetime(2022, 3, 1, 8, 30, tzinfo=datetime.UTC)
  assert loop.json_cell(stamp) == "2022-03-01T08:30:00+00:00"
  assert loop.json_cell(datetime.date(2022, 3, 1)) == "2022-03-01"
  assert loop.json_cell(decimal.Decimal("12.50")) == "12.50"
  assert loop.json_cell(b"\x00\x01") == "AAE="
  assert loop.json_cell([decimal.Decimal("1.5"), None]) == ["1.5", None]
  assert loop.json_cell("x") == "x"


# --- the launch travels with the evaluation, and both are kept --------------

_LAUNCH = "loop-20261203T120000Z"


def _run_rows(tables=("users", "orders")) -> list[dict]:
  """What a relational launch records in `validation_runs`."""
  return [{
      "run_id": f"{_LAUNCH}-{index:02d}-{name}",
      "landing_table": f"sdfb-local.land.{name}",
      "valid_count": 3 + index,
      "launched_at": "2026-12-03T12:00:00+00:00",
      "created_at": f"2026-12-03T12:00:{20 + index}+00:00",
      "generator_version": "0.8.0-feat-x-abc1234",
      "config_digest": "0123456789ab",
      "relationships_digest": "feedfacecafe",
  } for index, name in enumerate(tables)]


def test_a_launchs_rows_are_asked_for_by_parameter(loop):
  """The run id is bound, never written into the SQL; a relational
    launch's per-table rows are its own."""
  asked = {}

  class _Client:

    def query(self, sql, job_config=None):
      asked["sql"], asked["params"] = sql, job_config.query_parameters
      when = datetime.datetime(2026, 12, 3, 12, tzinfo=datetime.UTC)
      rows = [_Row({"run_id": f"{_LAUNCH}-00-users", "created_at": when})]
      return type("J", (), {"result": lambda self: rows})()

  rows = loop.launch_rows(_Client(), _LAUNCH)
  assert _LAUNCH not in asked["sql"]
  assert "run_id = @run OR STARTS_WITH(run_id, CONCAT(@run, '-'))" in asked[
      "sql"]
  (param,) = asked["params"]
  assert (param.name, param.value) == ("run", _LAUNCH)
  # Cells as JSON writes them: the ledger and the fixture are files.
  assert rows == [{
      "run_id": f"{_LAUNCH}-00-users",
      "created_at": "2026-12-03T12:00:00+00:00"
  }]


def test_a_launchs_telemetry_is_asked_for_table_by_table(loop):
  """ADR 0056: the rows a launch recorded about its adapters and its model
    server are read as its `validation_runs` rows are, and a table the
    emulator does not have costs the run nothing."""
  asked = []

  class _Client:

    def query(self, sql, job_config=None):
      table = sql.split("`")[1].rsplit(".", 1)[1]
      asked.append((table, job_config.query_parameters[0].value))
      if table == "serving_telemetry":
        raise exceptions.NotFound("Table serving_telemetry is not there")
      rows = [_Row({"run_id": _LAUNCH, "outcome": "trained"})]
      return type("J", (), {"result": lambda self: rows})()

  rows = loop.telemetry_rows(_Client(), _LAUNCH)

  assert asked == [("adapter_fits", _LAUNCH), ("serving_telemetry", _LAUNCH)]
  assert rows == {
      "adapter_fits": [{
          "run_id": _LAUNCH,
          "outcome": "trained"
      }],
      "serving_telemetry": [],
  }


def test_the_tables_a_launch_landed_are_read_off_its_rows(loop):
  rows = [
      *_run_rows(), {
          "run_id": "x",
          "landing_table": "sdfb-local.other.users"
      }, {
          "run_id": "y",
          "landing_table": "sdfb-local.land.users"
      }
  ]
  assert loop.landed_tables(rows, "land") == ["users", "orders"]
  assert loop.landed_tables([], "land") == []


def test_a_closed_export_is_marked_and_claims_no_panel(loop, emulated, tmp_path,
                                                       monkeypatch):
  """`--eval_roots`: the kept users and every order that hangs from them,
    each table marked closed so the evaluator measures the edge, and no
    reference panel the kept rows are not."""
  (tmp_path / "model.yaml").write_text(
      "model: t\ntables:\n  users:\n    pk: [id]\n  orders:\n"
      "    pk: [order_id]\n    fk:\n      - cols: [user_id]\n"
      "        ref: users\n        ref_cols: [id]\n")
  monkeypatch.setattr(loop, "REPO", tmp_path)
  meta = loop.export(
      emulated,
      tmp_path / "fx",
      tables=["orders", "users"],
      source_dataset="src",
      landing_dataset="land",
      engine="b1_rag",
      reference_rows=6,
      relationships="model.yaml",
      eval_roots=2)
  users, orders = json.loads(
      (tmp_path / "fx" / "fixture.json").read_text())["tables"]
  assert users["closed"] is orders["closed"] is True
  assert users["panel_rows"] == orders["panel_rows"] == 0
  kept = json.loads((tmp_path / "fx" / "users.source.json").read_text())
  hanging = json.loads((tmp_path / "fx" / "orders.source.json").read_text())
  # The launch's first two users (reversed storage order) and their orders.
  assert {row["id"] for row in kept} == {4, 3}
  assert {row["user_id"] for row in hanging} == {4, 3}
  assert len(hanging) == 2
  assert meta["orders"]["closed_roots"] == 2
  # Exported whole, nothing is marked.
  _export(loop, emulated, tmp_path / "whole", ["orders", "users"], "model.yaml")
  assert not any("closed" in t
                 for t in json.loads((tmp_path / "whole" /
                                      "fixture.json").read_text())["tables"])


def test_the_fixture_carries_the_launch_it_is_evaluated_for(
    loop, emulated, tmp_path, monkeypatch):
  model = tmp_path / "model.yaml"
  model.write_text("model: retail\ntables:\n  users:\n    pk: [id]\n")
  monkeypatch.setattr(loop, "REPO", tmp_path)
  rows = _run_rows(("users",))
  loop.export(
      emulated,
      tmp_path / "fx",
      tables=["users"],
      source_dataset="src",
      landing_dataset="land",
      engine="b1_rag",
      reference_rows=6,
      relationships="model.yaml",
      launch=rows)
  manifest = json.loads((tmp_path / "fx" / "fixture.json").read_text())
  assert manifest["validation_runs"] == rows
  assert manifest["launch"] == {
      "started_at": "2026-12-03T12:00:00+00:00",
      "finished_at": "2026-12-03T12:00:20+00:00",
      "model_name": "retail",
      "model_sha": "feedfacecafe",
  }
  # Without a launch (`eval` on rows that were already there) the fixture
  # is the manual one it always was.
  plain = _export(loop, emulated, tmp_path / "plain", ["users"])
  assert plain
  assert set(json.loads(
      (tmp_path / "plain" /
       "fixture.json").read_text())) == {"project", "params", "tables"}


def test_a_single_table_launch_names_no_model(loop):
  fields = loop.launch_fields(_run_rows(("users",)), None)
  assert set(fields) == {"started_at", "finished_at"}
  assert loop.launch_fields([], None) == {}


def test_a_launcher_flag_is_read_in_either_spelling(loop):
  assert loop._flag(["--client_type=fake", "--seed=7"], "seed") == "7"
  assert loop._flag(["--seed", "9", "--x"], "seed") == "9"
  assert loop._flag(["--seedling=3"], "seed") is None
  assert loop._flag([], "seed") is None


def test_emulator_memory_is_read_in_mebibytes(loop):
  assert loop.MemoryPeak.parse("1.935GiB / 7.738GiB") == pytest.approx(1981.44)
  assert loop.MemoryPeak.parse("818MiB / 7.738GiB") == 818
  assert loop.MemoryPeak.parse("512KiB / 1GiB") == 0.5
  assert loop.MemoryPeak.parse("") is None


def _facts(loop, rows):
  args, passthrough = loop.parse_args([
      "run", "--table", "users", "--source_dataset", "src", "--label", "a",
      "--", "--client_type=fake", "--seed=7"
  ])
  header = {
      "run": "r1",
      "run_id": _LAUNCH,
      "engine": "b1_rag",
      "num_rows": 5000,
      "source_dataset": "src",
      "landing_dataset": "land",
      "reference_rows": 10000,
      "flags": passthrough,
      "seconds": {
          "launch": 2.0,
          "export": 1.0
      },
      "emulator_peak_mib": 900,
  }
  board = {
      "evaluation_id": "eval-1",
      "status": "SUCCEEDED",
      "dependence": {
          "pair.spearman_delta": {
              "lost": 18,
              "source_dependent": 18,
              "invented": 0
          }
      },
      "tables": {
          "users": {
              "rows_synthetic": 40
          }
      },
  }
  report = {"evaluation": {"overall_score": 0.84, "relationship_model": None}}
  return loop.facts_of(header, args, report, board, rows, None)


def test_the_ledger_facts_say_what_ran_and_what_it_cost(loop):
  facts = _facts(loop, _run_rows())
  assert facts["generator_version"] == "0.8.0-feat-x-abc1234"
  assert facts["config_digest"] == "0123456789ab"
  assert (facts["seed"], facts["table"], facts["label"]) == ("7", "users", "a")
  # Rows the launch says it landed, over the seconds the launch took.
  assert facts["rows_landed"] == 7 and facts["rows_per_second"] == 3.5
  assert facts["headline"] == {
      "status": "SUCCEEDED",
      "overall_score": 0.84,
      "rank_pairs": [18, 18, 0]
  }
  assert facts["emulator_peak_mib"] == 900
  # With no row of the launch, the landed tables' own counts.
  assert _facts(loop, [])["rows_landed"] == 40
  assert _facts(loop, [])["generator_version"] is None


def _kept(loop, tmp_path, monkeypatch, rows, serve, telemetry=None):
  """`keep` on a run directory, with the ledger in a temporary directory
    and the history instance stood in for."""
  history = loop.history
  monkeypatch.setattr(history, "LEDGER", tmp_path / "ledger")
  monkeypatch.setattr(history, "client", serve)
  run_dir = tmp_path / "runs" / "r1"
  written = run_dir / "evaluation" / "eval-1" / "evaluation_data_history"
  written.mkdir(parents=True, exist_ok=True)
  final = {
      "evaluation_id":
          "eval-1",
      "event":
          "FINAL",
      "base_run_id":
          _LAUNCH,
      "generator_version":
          "v",
      "tables": [{
          "name": "users",
          "run_id": f"{_LAUNCH}-00-users",
          "role": "isolated"
      }],
  }
  (written / "0005-final.jsonl").write_text(json.dumps(final) + "\n")
  if telemetry is None:
    return loop.keep("r1", run_dir, rows, {"run": "r1"})
  return loop.keep("r1", run_dir, rows, {"run": "r1"}, telemetry)


def test_a_run_without_its_launch_stays_in_the_ledger_unpublished(
    loop, tmp_path, monkeypatch):

  def never():
    raise AssertionError("an unlinked run must not reach the history")

  line = _kept(loop, tmp_path, monkeypatch, [], never)
  assert line.startswith("history: kept in the ledger, not published")
  assert "no validation_runs row" in line
  assert (tmp_path / "ledger" / "r1" / "run.json").is_file()


def test_a_linked_run_is_published(loop, tmp_path, monkeypatch):
  inserted = []
  created = []

  class _Served:
    """A history instance that already has its tables."""
    project = "sdfb-local"

    def list_datasets(self):
      return [type("D", (), {"dataset_id": "synthetic_data_quality"})()]

    def list_tables(self, dataset):
      del dataset
      return [type("T", (), {"table_id": "evaluation_data_history"})()]

    def query(self, sql, job_config=None):
      del sql, job_config
      return type("J", (), {"result": lambda self: []})()

    def create_table(self, table):
      created.append(table.table_id)

    def insert_rows_json(self, fqn, rows):
      inserted.append((fqn.rsplit(".", 1)[1], len(rows)))
      return []

  line = _kept(loop, tmp_path, monkeypatch, _run_rows(("users",)), _Served)
  assert line.startswith("history: published")
  assert ("validation_runs", 1) in inserted
  assert inserted[-1] == ("evaluation_data_history", 1)
  assert not created

  # ADR 0056: with the launch's telemetry, the same run keeps and publishes
  # it too, into tables this history did not have.
  inserted.clear()
  run = f"{_LAUNCH}-00-users"
  line = _kept(
      loop, tmp_path, monkeypatch, _run_rows(("users",)), _Served, {
          "adapter_fits": [{
              "run_id": run,
              "outcome": "reused"
          }],
          "serving_telemetry": [{
              "run_id": run,
              "requests": 4
          }] * 3,
      })
  assert line.startswith("history: published")
  assert ("adapter_fits", 1) in inserted and ("serving_telemetry",
                                              3) in inserted
  assert created == ["adapter_fits", "serving_telemetry"]
  kept = tmp_path / "ledger" / "r1" / "generation"
  assert len((kept / "serving_telemetry.jsonl").read_text().splitlines()) == 3


def test_a_history_that_does_not_answer_costs_the_run_nothing(
    loop, tmp_path, monkeypatch):

  def down():
    raise ConnectionRefusedError("no history instance")

  line = _kept(loop, tmp_path, monkeypatch, _run_rows(("users",)), down)
  assert "the run history does not answer (ConnectionRefusedError)" in line
  assert "stack.sh up" in line
  # The entry is in the ledger all the same: `up` will serve it.
  assert (tmp_path / "ledger" / "r1" / "generation" /
          "validation_runs.jsonl").is_file()


# --- seeds --------------------------------------------------------------------


def test_a_sweep_runs_each_seed_and_keeps_their_spread(loop, tmp_path,
                                                       monkeypatch, capsys):
  monkeypatch.setattr(loop, "RUNS", tmp_path)
  seen = []

  def run_once(args, passthrough, sweep=None):
    seed = int(loop._flag(passthrough, "seed"))
    seen.append((seed, sweep, args.fresh, list(passthrough)))
    return {
        "run": f"run-{seed}",
        "dependence": {
            "pair.spearman_delta": {
                "lost": 18
            }
        },
        "tables": {
            "trips": {
                "structure": {
                    "table.detection_auc": {
                        # 0.995, 0.996, 0.997: one step per run.
                        "value": 0.994 + len(seen) / 1000
                    }
                },
                "privacy": {},
                "rules": [],
                "columns": {},
            }
        },
    }

  monkeypatch.setattr(loop, "run_once", run_once)
  assert loop.main([
      "sweep", "--table", "trips", "--source_dataset", "nyc_taxi", "--seeds",
      "3", "--first_seed", "5", "--fresh", "--label", "base", "--",
      "--client_type=fake"
  ]) == 0
  assert [seed for seed, *_ in seen] == loop.sweep_seeds(5, 3)
  (name,) = loop.sweeps.names(tmp_path)
  assert name.endswith("-trips-b1_rag-base")
  # Every run of the sweep knows it, starts clean, and keeps the caller's flags.
  assert all(sweep == name and fresh for _, sweep, fresh, _ in seen)
  assert seen[0][3] == ["--client_type=fake", "--seed=5"]
  sweep = loop.sweeps.load(tmp_path, name)
  assert sweep["seeds"] == loop.sweep_seeds(5, 3)
  assert sweep["runs"] == [f"run-{seed}" for seed in loop.sweep_seeds(5, 3)]
  auc = sweep["readings"]["trips · table.detection_auc"]
  assert auc["n"] == 3 and auc["mean"] == pytest.approx(0.996)
  assert auc["sd"] == pytest.approx(0.001)
  assert "3 seeds" in capsys.readouterr().out
  # The sweep becomes the reference for its table and engine.
  assert loop.main(["baseline", "set", name]) == 0
  assert loop.sweeps.baselines(tmp_path) == {"trips/b1_rag": name}
  assert loop.main(["baseline", "show"]) == 0
  assert f"trips/b1_rag: {name}" in capsys.readouterr().out


def test_a_sweeps_seeds_do_not_replay_each_others_batches(loop):
  """A sweep's seeds follow one another, and the pipeline derives a
    batch's seed from the pair (seed, batch id). When it added the two,
    seeds 1 and 2 landed the same rows but for a batch at each end
    (measured: 4,976 of 5,000) and a sweep read a spread a tenth of the
    real one."""
  seeds = loop.sweep_seeds(1, 5)
  assert seeds == [1, 2, 3, 4, 5]
  # A launch of a million rows, sixteen to a batch.
  batches = 1_000_000 // 16
  drawn = [{
      seeding.derive_seeded_batch_seed(seed, batch) for batch in range(batches)
  } for seed in seeds]
  assert not any(a & b for i, a in enumerate(drawn) for b in drawn[i + 1:])


def _fake_runs(loop, monkeypatch, value):
  """`run_once` replaced by a scoreboard with one reading, `value` of the
    run's ordinal; returns the list of runs made."""
  made = []

  def run_once(args, passthrough, sweep=None):
    del args, sweep
    made.append(list(passthrough))
    return {
        "run": f"run-{len(made)}",
        "dependence": {},
        "tables": {
            "trips": {
                "structure": {
                    "table.detection_auc": {
                        "value": value(len(made))
                    }
                },
                "privacy": {},
                "rules": [],
                "columns": {},
            }
        },
    }

  monkeypatch.setattr(loop, "run_once", run_once)
  return made


def test_a_sweep_can_be_judged_against_the_baseline_when_it_ends(
    loop, tmp_path, monkeypatch, capsys):
  """`sweep --against baseline`: the engine change's sweep, then what moved
    against the reference of its table and engine, in one command."""
  monkeypatch.setattr(loop, "RUNS", tmp_path)
  sweep = [
      "sweep", "--table", "trips", "--source_dataset", "nyc_taxi", "--seeds",
      "3"
  ]
  # No baseline yet: said before a single launch is paid for.
  made = _fake_runs(loop, monkeypatch, lambda n: 0.99 + n / 1000)
  with pytest.raises(SystemExit, match="no baseline for trips/b1_rag"):
    loop.main([*sweep, "--against", "baseline"])
  assert not made
  assert loop.main([*sweep, "--label", "base"]) == 0
  (base,) = loop.sweeps.names(tmp_path)
  assert loop.main(["baseline", "set", base]) == 0
  capsys.readouterr()
  # The change: the reading drops far below the baseline's spread.
  _fake_runs(loop, monkeypatch, lambda n: 0.60 + n / 1000)
  time.sleep(1.1)  # a sweep is named by the second it starts in
  assert loop.main([*sweep, "--label", "change", "--against", "baseline"]) == 0
  out = capsys.readouterr().out
  assert f"A = sweep {base} (3 seeds)" in out
  # One reading changed; the counts that are 0 on both sides did not.
  assert re.search(r"1 of \d+ readings moved", out)
  assert re.search(r"trips · table\.detection_auc .* moved", out)


def test_a_sweep_sets_the_seed_itself(loop):
  with pytest.raises(SystemExit, match="sets --seed itself"):
    loop.main(["sweep", "--table", "trips", "--", "--seed=3"])


def test_a_baseline_must_be_a_sweep_that_exists(loop, tmp_path, monkeypatch):
  monkeypatch.setattr(loop, "RUNS", tmp_path)
  with pytest.raises(SystemExit, match="no sweep 'nope'"):
    loop.main(["baseline", "set", "nope"])


def test_compare_judges_against_the_spread_when_one_side_is_a_sweep(
    loop, board, tmp_path, monkeypatch, capsys):
  monkeypatch.setattr(loop, "RUNS", tmp_path)
  flat = loop._flat(board)
  key = "trips · table.corr_max_delta"
  flats = [{**flat, key: flat[key] + delta} for delta in (-0.01, 0.0, 0.01)]
  loop.sweeps.save(
      tmp_path, {
          "sweep": "base",
          "table": "trips",
          "engine": "b1_rag",
          "runs": ["a", "b", "c"],
          "readings": loop.sweeps.summarise(flats),
      })
  better = json.loads(json.dumps(board))
  better["run"] = "r2"
  better["tables"]["trips"]["structure"]["table.corr_max_delta"]["value"] = 0.19
  (tmp_path / "r2").mkdir()
  (tmp_path / "r2" / "scoreboard.json").write_text(json.dumps(better))
  assert loop.main(["compare", "base", "r2", "--moved"]) == 0
  out = capsys.readouterr().out
  assert "A = sweep base (3 seeds)" in out and "B = run r2" in out
  moved = [line for line in out.splitlines() if line.endswith("moved")]
  assert len(moved) == 1 and moved[0].startswith(key)


def test_two_single_runs_are_compared_without_a_verdict(loop, board, tmp_path,
                                                        monkeypatch, capsys):
  monkeypatch.setattr(loop, "RUNS", tmp_path)
  for name in ("r1", "r2"):
    (tmp_path / name).mkdir()
    (tmp_path / name / "scoreboard.json").write_text(
        json.dumps({
            **board, "run": name
        }))
  assert loop.main(["compare", "r1", "r2"]) == 0
  out = capsys.readouterr().out
  assert "| reading | r1 | r2 | change |" in out
  assert "Neither is a sweep" in out


# --- large tables: a sample for the evaluator, the whole by SQL --------------


def test_a_small_table_goes_to_the_evaluator_whole(loop):
  assert loop.sample_size(24_000, 100_000, 10_000) == 24_000
  # Never fewer than the reference sample and its holdout.
  assert loop.sample_size(1_000_000, 5_000, 10_000) == 20_000
  assert loop.sample_size(1_000_000, 100_000, 10_000) == 100_000
  assert loop.sample_size(1_000_000, 0, 10_000) == 1_000_000


def test_a_large_table_is_sampled_and_says_so(loop, emulated, tmp_path):
  """Above the cap each side is a uniform sample (the first rows by the
    launch's own row hash), the manifest carries the tables' true counts,
    and the partition spread is counted over the whole tables."""
  meta = loop.export(
      emulated,
      tmp_path / "fx",
      tables=["users"],
      source_dataset="src",
      landing_dataset="land",
      engine="b1_rag",
      reference_rows=1,
      relationships=None,
      eval_rows=2)
  (spec,) = json.loads((tmp_path / "fx" / "fixture.json").read_text())["tables"]
  assert (spec["rows_source"], spec["rows_synthetic"]) == (5, 3)
  source = json.loads((tmp_path / "fx" / "users.source.json").read_text())
  landed = json.loads((tmp_path / "fx" / "users.synthetic.json").read_text())
  # The first rows in reference order: the panel is still the launch's.
  assert [row["id"] for row in source] == [4, 3]
  assert len(landed) == 2
  users = meta["users"]
  assert (users["rows_source"], users["rows_synthetic"]) == (5, 3)
  assert users["rows_evaluated"] == [2, 2]
  assert users["whole"]["partition"] == {
      "column": "joined",
      "days_source": 1,
      "days_synthetic": 1,
      "share_tvd": 0.0,
      "top_day": "2022-03-01",
      "top_share_source": 1.0,
      "top_share_synthetic": 1.0,
  }


def test_a_table_under_the_cap_is_exported_as_before(loop, emulated, tmp_path):
  meta = loop.export(
      emulated,
      tmp_path / "fx",
      tables=["users"],
      source_dataset="src",
      landing_dataset="land",
      engine="b1_rag",
      reference_rows=6,
      relationships=None,
      eval_rows=100)
  (spec,) = json.loads((tmp_path / "fx" / "fixture.json").read_text())["tables"]
  assert "rows_source" not in spec and "rows_synthetic" not in spec
  assert "rows_evaluated" not in meta["users"] and "whole" not in meta["users"]


def test_a_relational_launch_is_never_sampled(loop, emulated, tmp_path,
                                              monkeypatch):
  """Rows sampled table by table would lose the parents their children
    point at: every foreign key would look broken."""
  model = tmp_path / "model.yaml"
  model.write_text("model: t\ntables:\n  users:\n    pk: [id]\n")
  monkeypatch.setattr(loop, "REPO", tmp_path)
  meta = loop.export(
      emulated,
      tmp_path / "fx",
      tables=["users"],
      source_dataset="src",
      landing_dataset="land",
      engine="b1_rag",
      reference_rows=1,
      relationships="model.yaml",
      eval_rows=2)
  assert "rows_evaluated" not in meta["users"]
  source = json.loads((tmp_path / "fx" / "users.source.json").read_text())
  assert len(source) == 5


def test_a_sampled_table_says_so_on_the_scoreboard(loop, board):
  sampled = json.loads(json.dumps(board))
  trips = sampled["tables"]["trips"]
  trips["rows_source"], trips["rows_synthetic"] = 1_000_000, 1_000_000
  trips["rows_evaluated"] = [100_000, 100_000]
  trips["whole"] = {
      "partition": {
          "column": "at",
          "days_source": 59,
          "days_synthetic": 59,
          "share_tvd": 0.041,
          "top_day": "2022-03-05",
          "top_share_source": 0.0229,
          "top_share_synthetic": 0.0251,
      }
  }
  text = loop.render(sampled)
  assert "1,000,000 source rows, 1,000,000 landed." in text
  assert "Evaluated on a uniform sample: 100,000 source rows" in text
  assert "Over the whole tables, by `at`: 59 days landed for 59" in text
  assert "share distance 0.041" in text
  assert "Evaluated on a uniform sample" not in loop.render(board)


# --- what a step cost in memory ----------------------------------------------


def test_peak_memory_is_read_in_the_platforms_unit(loop):
  assert loop.peak_mib(2 * 1024**3, "darwin") == 2048
  assert loop.peak_mib(2 * 1024**2, "linux") == 2048


def test_a_step_notes_its_seconds_and_its_peak_memory(loop, tmp_path, capsys):
  peaks: dict[str, int] = {}
  seconds = loop._step("launch", [sys.executable, "-c", "print('rows landed')"],
                       tmp_path / "launch.log", peaks)
  assert seconds > 0
  assert peaks["launch"] > 0
  # The last line: in a process that has gRPC loaded, the forked child may
  # write a few lines of its own before it becomes the step.
  assert (tmp_path / "launch.log").read_text().splitlines()[-1] == "rows landed"
  assert "launch: " in capsys.readouterr().out


def test_a_step_that_fails_stops_the_loop_with_its_last_lines(
    loop, tmp_path, capsys):
  peaks: dict[str, int] = {}
  with pytest.raises(loop.StepFailedError, match=r"launch failed \(exit 3\)"):
    loop._step("launch", [
        sys.executable, "-c", "import sys; print('no such table'); sys.exit(3)"
    ], tmp_path / "launch.log", peaks)
  assert "no such table" in capsys.readouterr().err
  assert not peaks


# --- what `--fresh` seeds -----------------------------------------------------


@pytest.mark.parametrize("dataset, table, rows, users, seeded", [
    ("nyc_taxi", "trips", None, None, ["--scenario", "trips"]),
    ("nyc_taxi", "trips", 250_000, None,
     ["--scenario", "trips", "--rows", "250000"]),
    ("thelook_ecommerce", "order_items", None, 0,
     ["--public", "--users", "0", "--replace"]),
    ("thelook_ecommerce", "order_items", None, None, None),
    ("synthetic_source", "customers", None, None, None),
])
def test_a_fresh_run_seeds_the_source_it_is_about_to_read(
    loop, tmp_path, monkeypatch, dataset, table, rows, users, seeded):
  """A reset brings back the fixtures and the default public subset. A skew
    scenario is added (at the size asked for), and the public tables are
    reloaded only when a size is asked of them."""
  steps = []

  def step(name, argv, log, peaks=None):
    del log, peaks
    steps.append((name, list(argv)))
    return 1.0

  monkeypatch.setattr(loop, "_step", step)
  seconds = loop.fresh_stack(
      dataset, table, tmp_path / "reset.log", rows, users=users)
  assert steps[0] == ("reset", [str(loop.STACK), "reset"])
  if seeded is None:
    assert len(steps) == 1 and set(seconds) == {"reset"}
    return
  (_, argv) = steps[1]
  assert argv[1].endswith("seed_emulators.py") and argv[2:] == seeded
  assert set(seconds) == {"reset", "seed"}


def test_the_emulators_peak_starts_again_after_a_reset(loop):
  """A run that resets the emulator must not count what the run before it
    left there, nor a sample that was on its way when the reset ended."""
  memory = loop.MemoryPeak()
  memory.note(1_600.4, epoch=0)
  assert memory.peak == 1_600
  memory.restart()
  assert memory.peak is None
  memory.note(1_700.0, epoch=0)  # sampled before the reset, arrived after
  assert memory.peak is None
  memory.note(410.2, epoch=1)
  memory.note(None, epoch=1)
  memory.note(380.0, epoch=1)
  assert memory.peak == 410


def test_a_fresh_run_says_when_the_emulators_are_new(loop, tmp_path,
                                                     monkeypatch):
  order = []
  monkeypatch.setattr(
      loop,
      "_step",
      lambda name, argv, log, peaks=None: order.append(name) or 1.0)
  loop.fresh_stack(
      "nyc_taxi",
      "trips",
      tmp_path / "reset.log",
      after_reset=lambda: order.append("counting from here"))
  assert order == ["reset", "counting from here", "seed"]


def test_each_rule_and_the_largest_partition_are_readings_of_their_own(
    loop, board):
  """A sweep keeps a mean and a spread per reading, and `compare` a verdict:
    a change that mends one rule has to show as that rule's line, not only
    as the worst of them."""
  trips = json.loads(json.dumps(board))
  table = trips["tables"]["trips"]
  table["rules"] = [{
      "kind": "ordered",
      "columns": ["starts", "ends"],
      "detail": "",
      "source_support": 0.999,
      "violations": 0.41,
  }, {
      "kind": "null block",
      "columns": ["a", "b"],
      "detail": "2 columns",
      "source_support": 1.0,
      "violations": 0.0,
  }]
  table["partition"] = {
      "column": "at",
      "partitions_source": 3,
      "partitions_synthetic": 3,
      "top_share_source": 0.4,
      "top_share_synthetic": 0.03,
      "share_tvd": 0.7,
  }
  table["whole"] = {"partition": {"share_tvd": 0.25}}
  flat = loop._flat(trips)
  assert flat["trips · rule broken · ordered: starts, ends"] == 0.41
  assert flat["trips · rule broken · null block (2 columns): a, b"] == 0.0
  assert flat["trips · largest partition's share"] == 0.03
  assert flat["trips · partition share distance"] == 0.7
  assert flat["trips · partition share distance, whole tables"] == 0.25
  assert flat["trips · rules broken (of 2)"] == 1
  assert flat["trips · worst rule violation"] == 0.41
