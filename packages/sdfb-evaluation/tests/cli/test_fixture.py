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
"""The offline planner behind `--fixture_dir` (`context.offline`,
`cli.fixture`) against the real one: the plan it makes from rows in
memory is the plan `build_plan` makes from the same rows through
BigQuery (here `PlanBq`, which answers the planning SQL from its text,
an implementation of its own).

Design: docs/designs/2026-07-07-evaluation-framework-design.md

Design: docs/DESIGN.md §11 Evaluation (sdfb-evaluation)
(ADR 0051).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from unit.context.plan_fakes import (
    QDS,
    REFERENCE_N,
    RUN_IDS,
    SCHEMAS,
    TABLES,
    PlanBq,
    thelook_launch,
    thelook_models,
    thelook_rows,
)

from sdfb_evaluation.beam import relational
from sdfb_evaluation.cli.fixture import load_fixture
from sdfb_evaluation.context import offline
from sdfb_evaluation.context.plan import (
    ATOM_TOP_K,
    DICTIONARY_TOP_K,
    Knobs,
    build_plan,
    evaluation_key,
    kinds_from_schema,
    planning_outputs,
    table_roles,
)
from sdfb_evaluation.context.relationships import Edge
from sdfb_evaluation.types import ColumnKind

from .helpers import NOW, write_fixture

NAMES = ("users", "orders")
SPECS: dict[str, dict[str, Any]] = {
    "users": {
        "name": "users",
        "schema": SCHEMAS["users"],
        "pk": ["id"],
        "identity": ["email"],
    },
    "orders": {
        "name": "orders",
        "schema": SCHEMAS["orders"],
        "pk": ["order_id"],
        "edges": [{
            "cols": ["user_id"],
            "ref": "users",
            "ref_cols": ["id"]
        }],
    },
}
# what the two planners must agree on, column by column. Left out, by
# design: the 1,001-point quantile grids between their ends and the
# atoms — `PlanBq` picks a quantile by nearest rank and breaks top-k
# ties by text, the offline planner by inverted CDF and canonical value
# (BigQuery's own APPROX_ functions promise neither)
_COLUMN_FIELDS = ("name", "bq_type", "mode", "kind", "is_key",
                  "day_granularity", "census", "value_sample_rate",
                  "dictionary", "literal_ok", "source_distinct",
                  "detection_dictionary", "synthetic_distinct", "census_head",
                  "avg_len")


@pytest.fixture(scope="module", name="rows")
def fixture_rows_() -> dict[str, dict[str, list[dict]]]:
  return {"source": thelook_rows(1), "synthetic": thelook_rows(2)}


@pytest.fixture(scope="module", name="directory")
def fixture_directory(tmp_path_factory, rows) -> Path:
  tmp = tmp_path_factory.mktemp("cli_fixture")
  return write_fixture(
      tmp / "fixture",
      rows["source"],
      rows["synthetic"],
      tables=NAMES,
      panel=REFERENCE_N,
      specs=SPECS)


def _real_plan(rows):
  bq = PlanBq(source=rows["source"], landing=rows["synthetic"])
  launch = thelook_launch(bq, tables=TABLES[:2], run_ids=RUN_IDS[:2])
  plan = build_plan(
      launch=launch,
      models=thelook_models(),
      bq=bq,
      knobs=Knobs(temp_dataset=QDS),
      mode="exact",
      trigger="cli",
      runner="DirectRunner",
      now=NOW)
  return plan, launch


def test_fixture_rows_come_back_with_the_clients_types(directory, rows):
  fixture = load_fixture(str(directory))
  users, orders = fixture.tables
  assert users.source_rows == rows["source"]["users"]  # DATE, TIMESTAMP, None
  assert orders.synthetic_rows == rows["synthetic"]["orders"]
  assert users.edges == () and orders.edges == (Edge(
      cols=("user_id",), ref="users", ref_cols=("id",)),)
  assert (users.pk, users.identity, users.panel_rows) == (("id",), ("email",),
                                                          REFERENCE_N)


def test_the_fixture_plan_agrees_with_build_plan(directory, rows):
  """One parity for the whole offline planner: tables, roles, keys,
  edges, row counts, pairs and — per column — everything the two
  planners derive from the same rows."""
  real, launch = _real_plan(rows)
  fixture = load_fixture(str(directory))
  offline_plan = fixture.plan(
      knobs=Knobs(),
      mode="exact",
      trigger="cli",
      runner="DirectRunner",
      now=NOW,
      evaluation_id="eval-20260914T080000Z-0badc0de")
  wanted = {t.name: t for t in real.tables if t.role != "external"}
  assert [t.name for t in offline_plan.tables] == list(wanted) == list(NAMES)
  for planned in offline_plan.tables:
    table = wanted[planned.name]
    assert (planned.role, planned.pk, planned.identity,
            planned.edges) == (table.role, table.pk, table.identity,
                               table.edges), planned.name
    assert (planned.rows_source,
            planned.rows_synthetic) == (table.rows_source, table.rows_synthetic)
    assert planned.scope.mode == table.scope.mode == "table"
    assert planned.scope.ok and planned.scope.expected_rows == (
        table.scope.expected_rows)
    assert planned.evaluated and planned.skip_reason is None
    for mine, theirs in zip(planned.columns, table.columns, strict=True):
      for name in _COLUMN_FIELDS:
        assert getattr(mine,
                       name) == getattr(theirs,
                                        name), (planned.name, mine.name, name)
      for name in ("mean_src", "std_src"):
        assert getattr(mine, name) == pytest.approx(getattr(theirs, name))
      for side in ("quantiles_src", "quantiles_syn"):
        grid, other = getattr(mine, side), getattr(theirs, side)
        assert (grid is None) == (other is None), (mine.name, side)
        if grid is not None:  # the same ends, the same number of points
          assert (len(grid), grid[0], grid[-1]) == (len(other), other[0],
                                                    other[-1])
    assert planned.pairs == table.pairs
    assert len(planned.panel.r_rows) == len(table.panel.r_rows) == REFERENCE_N
    assert planned.panel.verified and planned.panel.e_n == table.panel.e_n
  assert offline_plan.skip_reason is None and not offline_plan.prepare_sql
  assert offline_plan.mode == real.mode
  assert offline_plan.knobs.key_dict() == real.knobs.key_dict()
  # one definition each of the key, the roles and the top-k sizes
  assert evaluation_key(launch, "exact", real.knobs) == real.evaluation_key
  assert evaluation_key(launch, "sampled", real.knobs) != real.evaluation_key
  assert table_roles({t.name: t.edges for t in offline_plan.tables}) == {
      "users": "root",
      "orders": "driven"
  }
  tops = {
      output.sql.rsplit(", ", 1)[1].rstrip(")")
      for table in real.tables
      for output in planning_outputs(table.columns)
      if output.stat == "top"
  }
  assert tops == {str(ATOM_TOP_K), str(DICTIONARY_TOP_K)}


def test_offline_statistics_have_the_planning_selects_shape(rows):
  """`context.offline.planning_stats` returns what `parse_planning`
  returns: the statistics each column's planning SELECT asks for, no
  more (a key column stops after its distinct count)."""
  real, _ = _real_plan(rows)
  orders = next(t for t in real.tables if t.name == "orders")
  keys = frozenset({"order_id", "user_id"})
  stats = offline.planning_stats(SCHEMAS["orders"], rows["source"]["orders"],
                                 keys)
  assert stats["rows"] == len(rows["source"]["orders"])
  asked: dict[str, set[str]] = {}
  for output in planning_outputs(orders.columns):
    asked.setdefault(output.column, set()).add(output.stat)
  for name, wanted in asked.items():
    given = {k for k, v in stats["columns"][name].items() if v is not None}
    assert given <= wanted, name
    assert wanted - given <= {"avg_len"}, name  # None for an all-NULL column
  assert set(stats["columns"]["order_id"]) == {"null", "distinct"}


def test_offline_statistics_take_their_type_names_from_the_planner():
  """One definition of which types are numbers, times, booleans, text
  and not scalars at all: a type the planner counts only NULLs of
  (`GEOGRAPHY`, `INTERVAL`, `RANGE` beside `RECORD` and `JSON`) gets no
  other statistic here, and every alias is planned like its type."""
  fields = [{
      "name": name,
      "type": bq_type,
      "mode": "NULLABLE"
  } for name, bq_type in (("spot", "GEOGRAPHY"), ("gap", "INTERVAL"),
                          ("span", "RANGE"), ("blob", "JSON"), ("n", "INTEGER"),
                          ("x", "FLOAT"), ("d", "DECIMAL"), ("flag", "BOOLEAN"),
                          ("raw", "BYTES"))]
  rows = [{
      "spot": "POINT(1 2)",
      "gap": "0-0 1 0:0:0",
      "span": "[2026-01-01, 2026-02-01)",
      "blob": {
          "a": 1
      },
      "n": 3,
      "x": 0.5,
      "d": 2,
      "flag": True,
      "raw": b"ab",
  },
          dict.fromkeys(f["name"] for f in fields)]
  stats = offline.planning_stats(fields, rows)["columns"]
  asked: dict[str, set[str]] = {}
  for output in planning_outputs(kinds_from_schema(fields, keys=())):
    asked.setdefault(output.column, set()).add(output.stat)
  for name in ("spot", "gap", "span", "blob"):
    assert asked[name] == {"null"} and stats[name] == {"null": 1}, name
  for name in ("n", "x", "d", "flag", "raw"):
    assert set(stats[name]) == asked[name], name


def test_a_malformed_fixture_says_what_is_wrong(directory, tmp_path):
  with pytest.raises(ValueError, match=r"fixture\.json"):
    load_fixture(str(tmp_path))
  broken = tmp_path / "broken"
  broken.mkdir()
  manifest = json.loads((directory / "fixture.json").read_text())
  manifest["tables"][0]["primary_key"] = ["id"]
  (broken / "fixture.json").write_text(json.dumps(manifest))
  with pytest.raises(ValueError, match="primary_key"):
    load_fixture(str(broken))
  del manifest["tables"][0]["primary_key"]
  (broken / "fixture.json").write_text(json.dumps(manifest))
  with pytest.raises(ValueError, match=r"users\.source\.json"):
    load_fixture(str(broken))
  for name in NAMES:
    for side in ("source", "synthetic"):
      path = directory / f"{name}.{side}.json"
      (broken / path.name).write_text(path.read_text())
  load_fixture(str(broken))
  cells = json.loads((broken / "users.source.json").read_text())
  cells[0]["age"] = "about forty"
  (broken / "users.source.json").write_text(json.dumps(cells))
  with pytest.raises(ValueError, match="'age'") as info:
    load_fixture(str(broken))
  assert "about forty" not in str(info.value)  # the column, never the value


# --- a fixture that carries its launch (the local loop's history) -----------

_BASE = "loop-20261203T120000Z"
_VERSION = "0.8.0-feat-local-inner-loop-2a5d511"
_SNAPSHOT = {
    "config_version": 1,
    "values": {
        "generation": {
            "engine": "b1_rag",
            "num_rows": 60,
            "seed": 7,
            "similarity": 0.5
        },
        "io": {
            "write_disposition": "overwrite"
        },
    },
}


def _launch_rows(directory: Path,
                 digests: dict[str, str],
                 snapshot: dict | None = None) -> list[dict]:
  """The rows a relational launch of the fixture's two tables writes."""
  plain = load_fixture(str(directory))
  return [{
      "run_id": f"{_BASE}-{index:02d}-{table.name}",
      "landing_table": table.landing_table,
      "reference_table": table.source_table,
      "reference_digest": digests[table.name],
      "valid_count": len(table.synthetic_rows),
      "num_rows_requested": 60,
      "status": "PASSED",
      "created_at": f"2026-12-03T12:00:{30 + index}.000000Z",
      "launched_at": "2026-12-03T12:00:00.000000Z",
      "engine": "b1_rag",
      "env": "dev",
      "seed": "7",
      "similarity": 0.5,
      "generator_version": _VERSION,
      "config_digest": "0123456789ab",
      "config": json.dumps(snapshot or _SNAPSHOT),
      "relationships_uri": "config/relationships/example.yaml",
      "relationships_digest": "feedfacecafe",
  } for index, table in enumerate(plain.tables)]


def _own_digests(directory: Path) -> dict[str, str]:
  """What the generator would have recorded: each panel's own digest."""
  plan = load_fixture(str(directory)).plan(
      knobs=Knobs(),
      mode="sampled",
      trigger="cli",
      runner="DirectRunner",
      now=NOW,
      evaluation_id="eval-x")
  return {t.name: t.reference_digest for t in plan.tables}


def _linked(tmp_path,
            rows,
            directory,
            *,
            digests=None,
            launch=None,
            snapshot=None):
  runs = _launch_rows(directory, digests or _own_digests(directory), snapshot)
  extra: dict[str, Any] = {"validation_runs": runs}
  if launch is not None:
    extra["launch"] = launch
  return write_fixture(
      tmp_path / "linked",
      rows["source"],
      rows["synthetic"],
      tables=NAMES,
      panel=REFERENCE_N,
      specs=SPECS,
      extra=extra)


def _plan(directory: Path):
  return load_fixture(str(directory)).plan(
      knobs=Knobs(),
      mode="sampled",
      trigger="cli",
      runner="DirectRunner",
      now=NOW,
      evaluation_id="eval-20261203T120100Z-0a1b2c3d")


def test_a_fixture_without_runs_is_still_a_manual_launch(directory):
  plan = _plan(directory)
  seed = plan.registry_seed()
  assert seed["params_source"] == "manual"
  assert seed["base_run_id"] is None and seed["generator_version"] is None
  assert seed["relationship_model"] == "fixture"
  assert seed["run_ids"] == [f"{plan.evaluation_id}-{name}" for name in NAMES]


def test_a_fixture_with_its_runs_is_the_launch_it_scores(
    tmp_path, rows, directory):
  """The evaluation names the generation: base run id, each table's own
  run id, the generator's version, its configuration digest and snapshot,
  the relationship model, the launch's times."""
  linked = _linked(
      tmp_path,
      rows,
      directory,
      launch={
          "model_name": "example",
          "model_sha": "feedfacecafe",
          "started_at": "2026-12-03T12:00:00Z",
          "finished_at": "2026-12-03T12:00:40Z",
      })
  plan = _plan(linked)
  seed = plan.registry_seed()
  run_ids = [f"{_BASE}-{i:02d}-{name}" for i, name in enumerate(NAMES)]
  assert seed["base_run_id"] == _BASE
  assert seed["run_ids"] == run_ids
  assert [t["run_id"] for t in seed["tables"]] == run_ids
  assert seed["params_source"] == "validation_runs"
  assert seed["generator_version"] == _VERSION
  assert seed["generator_config_digest"] == "0123456789ab"
  assert seed["generation_params"] == _SNAPSHOT
  assert seed["relationship_model"] == "example"
  assert seed["relationship_model_sha"] == "feedfacecafe"
  assert seed["generation_started_at"].startswith("2026-12-03T12:00:00")
  assert seed["generation_finished_at"].startswith("2026-12-03T12:00:40")
  # No Dataflow job ran: the job fields stay empty, the link is the run ids.
  assert seed["generation_job_id"] is None
  # The typed filter columns come from the snapshot, not from the fixture.
  assert (seed["engine"], seed["seed"],
          seed["num_rows_requested"]) == ("b1_rag", "7", 60)
  # Each panel is the reference sample the generator digested.
  assert all(t["reference_verified"] for t in seed["tables"])
  # The plan itself is the manual fixture's: same tables, same columns.
  manual = _plan(directory)
  assert [t.encoding_plan_digest for t in plan.tables
         ] == [t.encoding_plan_digest for t in manual.tables]


def test_a_column_the_launch_asked_a_model_for_is_planned_as_text(
    tmp_path, rows, directory):
  """ADR 0051: the launch's record says how each column was generated, and
  a column routed to the model's pool is text for the evaluation that
  scores it, where the statistics alone read a closed list."""
  manual = _plan(directory)
  table = manual.tables[0]
  column = next(c for c in table.columns
                if c.kind is ColumnKind.CATEGORICAL and c.bq_type == "STRING")
  snapshot = {
      **_SNAPSHOT, "derived": {
          "generation_plan": {
              table.landing_table: {
                  column.name: "freetext_llm_pool"
              }
          }
      }
  }
  plan = _plan(_linked(tmp_path, rows, directory, snapshot=snapshot))
  kinds = {c.name: c.kind for c in plan.tables[0].columns}
  assert kinds[column.name] is ColumnKind.TEXT
  assert {
      name: kind for name, kind in kinds.items() if name != column.name
  } == {
      c.name: c.kind for c in table.columns if c.name != column.name
  }
  # The other table's plan names no column of this one: nothing moves.
  assert plan.tables[1].encoding_plan_digest == manual.tables[
      1].encoding_plan_digest
  assert plan.tables[0].encoding_plan_digest != table.encoding_plan_digest


def test_a_fixtures_pools_are_the_launchs_under_its_digest_and_key(
    tmp_path, rows, directory):
  """The pool tests run offline on the pools the launch stored: those under
  the table's reference digest, and under the store key its record states
  when it states one. A fixture without pools has none to give."""
  assert load_fixture(str(directory)).free_text_pools(_plan(directory)) is None
  digests = _own_digests(directory)
  name = NAMES[0]

  def pool(column, digest, key="models/m/v1"):
    return {
        "column": column,
        "values": ["a", "b"],
        "target": 2,
        "reference_digest": digest,
        "model_uri": key
    }

  runs = _launch_rows(directory, digests)
  extra = {
      "validation_runs":
          runs,
      "freetext_pools": [
          pool("street", digests[name]),
          pool("other_table", "0" * 64),
          pool("street", digests[name], key="models/m/v1+cfg.abc")
      ]
  }
  linked = write_fixture(
      tmp_path / "pooled",
      rows["source"],
      rows["synthetic"],
      tables=NAMES,
      panel=REFERENCE_N,
      specs=SPECS,
      extra=extra)
  fixture = load_fixture(str(linked))
  found = fixture.free_text_pools(_plan(linked))
  assert found is not None
  # No key on record: every pool under the table's digest, the later row of
  # a column winning, and nothing stored under another digest.
  assert set(found) == {name} and set(found[name]) == {"street"}
  assert found[name]["street"].model_uri == "models/m/v1+cfg.abc"
  keyed = {
      **_SNAPSHOT, "derived": {
          "cache_keys": {
              "freetext_pools": "models/m/v1"
          }
      }
  }
  extra["validation_runs"] = _launch_rows(directory, digests, keyed)
  again = write_fixture(
      tmp_path / "keyed",
      rows["source"],
      rows["synthetic"],
      tables=NAMES,
      panel=REFERENCE_N,
      specs=SPECS,
      extra=extra)
  keyed_pools = load_fixture(str(again)).free_text_pools(_plan(again))
  assert keyed_pools is not None
  assert keyed_pools[name]["street"].model_uri == "models/m/v1"


def test_malformed_pools_are_refused(tmp_path, rows):
  bad = write_fixture(
      tmp_path / "bad",
      rows["source"],
      rows["synthetic"],
      tables=NAMES,
      specs=SPECS,
      extra={"freetext_pools": [{
          "column": "street"
      }]})
  with pytest.raises(ValueError, match="freetext_pools must be a list"):
    load_fixture(str(bad))


def test_a_panel_that_is_not_the_generators_sample_is_not_verified(
    tmp_path, rows, directory):
  digests = dict.fromkeys(NAMES, "0" * 64)
  plan = _plan(_linked(tmp_path, rows, directory, digests=digests))
  for table in plan.tables:
    assert table.panel is not None and not table.panel.verified
    assert "not the rows the generator sampled" in str(table.panel.reason)
  assert not any(
      t["reference_verified"] for t in plan.registry_seed()["tables"])


def test_a_malformed_launch_says_what_is_wrong(tmp_path, rows, directory):
  runs = _launch_rows(directory, _own_digests(directory))

  def load(name: str, extra: dict[str, Any]):
    return load_fixture(
        str(
            write_fixture(
                tmp_path / name,
                rows["source"],
                rows["synthetic"],
                tables=NAMES,
                specs=SPECS,
                extra=extra)))

  with pytest.raises(ValueError, match="validation_runs must be a list"):
    load("a", {"validation_runs": [{"run_id": "x"}]})
  with pytest.raises(ValueError, match="it has none"):
    load("b", {"launch": {"model_name": "example"}})
  with pytest.raises(ValueError, match="parameters go under params"):
    load("c", {"validation_runs": runs, "launch": {"params": {}}})
  # A launch field is checked as a manual launch's is.
  bad = load("d", {"validation_runs": runs, "launch": {"started_at": "noon"}})
  with pytest.raises(ValueError, match="started_at"):
    bad.plan(
        knobs=Knobs(),
        mode="sampled",
        trigger="cli",
        runner="DirectRunner",
        now=NOW,
        evaluation_id="eval-x")


def test_a_sampled_fixture_says_how_much_of_each_table_it_holds(
    tmp_path, rows, directory):
  """The local loop evaluates a large table on a uniform sample: the plan
  carries the table's true counts and the rate read, and the row count
  test compares the true count with what the launch promised."""
  plain = load_fixture(str(directory))
  users, orders = plain.tables
  specs = {
      "users": {
          **SPECS["users"], "rows_source": 10 * len(users.source_rows),
          "rows_synthetic": 4 * len(users.synthetic_rows)
      },
      "orders": SPECS["orders"],
  }
  sampled = write_fixture(
      tmp_path / "sampled",
      rows["source"],
      rows["synthetic"],
      tables=NAMES,
      panel=REFERENCE_N,
      specs=specs)
  first, second = _plan(sampled).tables
  assert first.rows_source == 10 * len(users.source_rows)
  assert first.rows_synthetic == 4 * len(users.synthetic_rows)
  assert first.sample_rate_source == pytest.approx(0.1)
  assert first.sample_rate_synthetic == pytest.approx(0.25)
  assert first.scope.expected_rows == 4 * len(users.synthetic_rows)
  entry = first.registry_entry()
  assert entry["sampled"] is True
  # A table whose files are whole is as before.
  assert (second.sample_rate_source, second.sample_rate_synthetic) == (1.0, 1.0)
  assert second.rows_synthetic == len(orders.synthetic_rows)
  # The columns are planned from the same rows either way.
  assert first.encoding_plan_digest == _plan(
      directory).tables[0].encoding_plan_digest


def test_a_closed_sample_is_read_whole_by_the_relational_pass(
    tmp_path, rows, directory):
  """The local loop's closed sample keeps every child of every kept parent:
  the edge between two closed tables is read as whole, so orphans and
  fan-out are measured; the tables' other passes still see the sample."""
  plain = load_fixture(str(directory))
  users, orders = plain.tables

  def counted(closed: bool) -> dict[str, dict[str, Any]]:
    flag = {"closed": True} if closed else {}
    return {
        "users": {
            **SPECS["users"], "rows_source": 3 * len(users.source_rows),
            "rows_synthetic": 3 * len(users.synthetic_rows),
            **flag
        },
        "orders": {
            **SPECS["orders"], "rows_source": 2 * len(orders.source_rows),
            "rows_synthetic": 2 * len(orders.synthetic_rows),
            **flag
        },
    }

  def edge_rates(name: str, closed: bool):
    tables = _plan(
        write_fixture(
            tmp_path / name,
            rows["source"],
            rows["synthetic"],
            tables=NAMES,
            panel=REFERENCE_N,
            specs=counted(closed))).tables
    planned = relational.plan_edges(tables)
    assert len(planned) == 1
    spec = planned[0][0]
    return tables, [
        (s.child_rate, s.parent_rate) for s in (spec.source, spec.synthetic)
    ]

  tables, rates = edge_rates("closed", True)
  assert rates == [(1.0, 1.0), (1.0, 1.0)]
  assert all(t.closed_sample for t in tables)
  assert tables[0].sample_rate_source == pytest.approx(1 / 3)
  _, rates = edge_rates("open", False)
  assert rates == [(0.5, pytest.approx(1 / 3))] * 2
  with pytest.raises(ValueError, match="closed must be true or false"):
    load_fixture(
        str(
            write_fixture(
                tmp_path / "bad",
                rows["source"],
                rows["synthetic"],
                tables=NAMES,
                specs={
                    "users": {
                        **SPECS["users"], "closed": "yes"
                    },
                    "orders": SPECS["orders"]
                })))


def test_a_tables_count_cannot_be_smaller_than_its_file(tmp_path, rows):
  specs = {
      "users": {
          **SPECS["users"], "rows_source": 1
      },
      "orders": SPECS["orders"]
  }
  with pytest.raises(ValueError, match="rows_source is the table's row count"):
    load_fixture(
        str(
            write_fixture(
                tmp_path / "short",
                rows["source"],
                rows["synthetic"],
                tables=NAMES,
                specs=specs)))


def test_a_linked_table_is_measured_against_what_its_launch_promised(
    tmp_path, rows, directory):
  runs = _launch_rows(directory, _own_digests(directory))
  runs[0]["valid_count"] = 2 * runs[0]["valid_count"]
  linked = write_fixture(
      tmp_path / "promised",
      rows["source"],
      rows["synthetic"],
      tables=NAMES,
      panel=REFERENCE_N,
      specs=SPECS,
      extra={"validation_runs": runs})
  first = _plan(linked).tables[0]
  assert first.scope.expected_rows == 2 * first.rows_synthetic
