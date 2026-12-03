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
  - a within-row rule is kept only when the source obeys it AND columns
    paired at random would not; landed rows are scored against it
  - the export writes the evaluator's fixture: the reference panel sized by
    the launch, the edges of the tables that landed, the source rows read
    from the emulator once per table content
  - the scoreboard reads the evaluator's rows as they are

The loop against the running stack is exercised by
`tests/integration/test_local_stack.py`.

Design: docs/DESIGN.md §1 Architecture (ADR 0047).
"""

# Test module: white-box access is intentional.
# pylint: disable=protected-access,redefined-outer-name

from __future__ import annotations

import datetime
import decimal
import importlib
import json
import sys
from pathlib import Path

import numpy as np
import pyarrow as pa
import pytest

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
# within-row rules
# ---------------------------------------------------------------------------
_FIELDS = [
    {
        "name": "opened",
        "type": "TIMESTAMP",
        "mode": "NULLABLE"
    },
    {
        "name": "closed",
        "type": "TIMESTAMP",
        "mode": "NULLABLE"
    },
    {
        "name": "month",
        "type": "INT64",
        "mode": "NULLABLE"
    },
    {
        "name": "code",
        "type": "STRING",
        "mode": "NULLABLE"
    },
    {
        "name": "label",
        "type": "STRING",
        "mode": "NULLABLE"
    },
    {
        "name": "small",
        "type": "INT64",
        "mode": "NULLABLE"
    },
    {
        "name": "large",
        "type": "INT64",
        "mode": "NULLABLE"
    },
    {
        "name": "a",
        "type": "FLOAT64",
        "mode": "NULLABLE"
    },
    {
        "name": "b",
        "type": "FLOAT64",
        "mode": "NULLABLE"
    },
    {
        "name": "free",
        "type": "FLOAT64",
        "mode": "NULLABLE"
    },
]


@pytest.fixture(scope="module")
def ruled_rows():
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


def _shuffled(rows, seed=5):
  """The same columns, each one in its own order: every marginal kept, every
    link between columns gone."""
  rng = np.random.default_rng(seed)
  names = list(rows[0])
  orders = {name: rng.permutation(len(rows)) for name in names}
  return [{
      name: rows[int(orders[name][i])][name] for name in names
  } for i in range(len(rows))]


def test_the_rules_of_the_source_are_found(checks, ruled_rows):
  found = {(r.kind, r.columns, r.detail)
           for r in checks.discover(ruled_rows, _FIELDS)}
  assert ("ordered", ("opened", "closed"), "") in found
  assert ("null_together", ("a", "b"), "") in found
  assert ("determines", ("code", "label"), "") in found
  assert ("calendar_part", ("opened", "month"), "month") in found


def test_a_rule_independent_columns_keep_anyway_is_not_a_rule(
    checks, ruled_rows):
  """`small <= large` holds on every row and says nothing: the two ranges do
    not overlap, so any pairing of the columns obeys it."""
  pairs = {r.columns for r in checks.discover(ruled_rows, _FIELDS)}
  assert ("small", "large") not in pairs
  assert not any("free" in columns for columns in pairs)


def test_rows_that_keep_the_links_break_no_rule(checks, ruled_rows):
  for item in checks.check(ruled_rows, ruled_rows, _FIELDS):
    assert item["violations"] == pytest.approx(0.0, abs=0.011), item


def test_columns_drawn_on_their_own_break_every_rule(checks, ruled_rows):
  """The defect the loop exists to measure: each column's values are the
    source's, and each rule between columns is broken."""
  scored = {
      (item["kind"], tuple(item["columns"])): item["violations"]
      for item in checks.check(ruled_rows, _shuffled(ruled_rows), _FIELDS)
  }
  assert scored[("ordered", ("opened", "closed"))] > 0.3
  assert scored[("null_together", ("a", "b"))] > 0.1
  assert scored[("determines", ("code", "label"))] > 0.8
  assert scored[("calendar_part", ("opened", "month"))] > 0.7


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
  """A BigQuery client that answers the loop's four questions from memory
    and counts how often whole tables are read."""

  def __init__(self, tables):
    self.tables = tables
    self.whole_reads = []

  def get_table(self, fqn):
    return self.tables[fqn]["table"]

  def query(self, sql):
    fqn = sql.split("`")[1]
    rows = self.tables[fqn]["rows"]
    if "BIT_XOR" in sql:
      return type("J", (), {"result": lambda self: [{
          "n": len(rows),
          "x": 99
      }]})()
    self.whole_reads.append(fqn)
    if "FARM_FINGERPRINT" in sql:
      rows = list(reversed(rows))  # the launch's order, not storage order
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


def test_the_scoreboard_adds_partitions_and_rules(board):
  table = board["tables"]["trips"]
  assert table["partition"]["column"] == "at"
  assert table["partition"]["share_tvd"] == 0.0
  (rule,) = [r for r in table["rules"] if r["kind"] == "ordered"]
  assert rule["columns"] == ["at", "until"]
  assert rule["violations"] > 0.3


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
