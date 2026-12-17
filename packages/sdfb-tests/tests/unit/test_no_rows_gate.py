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
"""A table that lands none of its rows fails, and holds none (ADR 0039).

A relational launch ended `JOB_STATE_DONE` with two of its five tables
empty and both `PASSED` (2026-12-16): one table's engine produced no valid
row, so its child had no parent key. With no row and no DLQ row the BLOCKER
ratio is 0/0. The landing write replaces a table's rows through its load
job, an empty table has none, and the rows of an earlier launch stayed and
were scored as this one's.

Design: docs/DESIGN.md §4 Relational generation
(ADR 0039).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import ClassVar

import apache_beam as beam
import pytest
from apache_beam.options.pipeline_options import PipelineOptions
from google.api_core import exceptions as api_exceptions
from google.cloud import bigquery as bigquery_module
from sdfb_beam import pipeline as pipeline_mod
from sdfb_beam.dofns import empty_landing
from sdfb_beam.dofns.empty_landing import TruncateEmptyLandingDoFn
from sdfb_beam.io.local_sinks import WriteToJsonLines
from sdfb_beam.pipeline import (
    FkEdgeSpec,
    PipelineConfig,
    TableSpec,
    _BlockerGateDoFn,
    _BuildValidationRunDoFn,
    _emit_fanout_planned,
    _empty_parent,
    build_relational_pipeline,
)
from sdfb_core.contracts import TableSchema
from sdfb_core.engines import register_engine
from sdfb_core.engines.base import GenerationEngine
from sdfb_core.observability import parse_milestone
from sdfb_core.validation import (
    STATUS_FAILED_NO_ROWS,
    STATUS_PASSED,
    TableLandedNoRows,
    Thresholds,
)
from sdfb_tests.fakes import FakeModelClient


class _LandsNothing(GenerationEngine):
  """An engine that produces no row and raises nothing: an adapter that
    writes no valid record."""

  name = "lands_nothing"

  def setup(self, model_client, ctx):
    pass

  def generate_batch(self, n, cfg):
    return iter(())

  def teardown(self):
    pass


register_engine(_LandsNothing.name, _LandsNothing)


def _milestones(caplog, name: str) -> list[dict]:
  found = []
  for record in caplog.records:
    fields = parse_milestone(record.getMessage())
    if fields and fields.get("name") == name:
      found.append({**fields, "level": record.levelno})
  return found


def _one(caplog, name: str) -> dict:
  found = _milestones(caplog, name)
  assert len(found) == 1, found
  return found[0]


# -- the row -------------------------------------------------------------------


def _row(valid_count: int, *, num_rows: int, **sides) -> dict:
  dofn = _BuildValidationRunDoFn(
      record=None,
      row_kwargs={
          "thresholds": Thresholds(env="dev", blocker_failure_ratio=1.0),
          "run_id": "r1-01-child",
          "reference_digest": "d",
          "num_rows": num_rows,
          "reference_table": "p.src.child",
          "landing_table": "p.land.child",
          "engine": "b5_nemo_safe_synthesizer",
          "model_uri": "gs://b/m/",
          "repeat_share_tolerance": 0.05,
      })
  (row,) = dofn.process(None, valid_count=valid_count, dlq_by_rule={}, **sides)
  return row


def test_a_root_that_lands_nothing_fails_and_says_what_it_was_to_land(caplog):
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    row = _row(0, num_rows=2011)
  assert row["status"] == STATUS_FAILED_NO_ROWS
  assert row["status_reason"].startswith("no_rows: none of the 2011 rows")
  said = _one(caplog, "table_landed_no_rows")
  assert said["level"] == logging.ERROR
  assert (said["table"], int(said["planned"])) == ("p.land.child", 2011)
  # Nothing of what it was to land: the shortfall says so too.
  short = _one(caplog, "row_projection_shortfall")
  assert float(
      short["ratio"]) == 0.0 and short["status"] == STATUS_FAILED_NO_ROWS


def test_a_driven_child_is_held_to_the_rows_its_keys_were_drawn_for(caplog):
  """Keys times the mean fan-out projected 35,649 rows and the keys of the
    launch drew 8,396: the table landed every one and read as 24 % landed
    (2026-12-17)."""
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    whole = _row(8396, num_rows=35649, planned=(1000, 830, 8396, 2230))
    half = _row(4000, num_rows=35649, planned=(1000, 830, 8396, 2230))
  assert whole["status"] == half["status"] == STATUS_PASSED
  # The launch's projection stays what the row records.
  assert whole["num_rows_requested"] == 35649
  short = _one(caplog, "row_projection_shortfall")
  assert (int(short["requested"]), int(short["planned"]),
          int(short["valid_count"])) == (35649, 8396, 4000)
  assert float(short["ratio"]) == pytest.approx(0.4764)


def test_keys_that_all_drew_no_child_leave_nothing_to_fail(caplog):
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    row = _row(0, num_rows=3144, planned=(12, 12, 0, 0))
  assert row["status"] == STATUS_PASSED and row["status_reason"] is None
  assert not _milestones(caplog, "row_projection_shortfall")
  assert not _milestones(caplog, "table_landed_no_rows")


def test_a_child_fails_with_the_parent_that_gave_it_no_key():
  parent = {
      "status": STATUS_FAILED_NO_ROWS,
      "valid_count": 0,
      "landing_table": "p.land.parent"
  }
  row = _row(0, num_rows=3144, planned=(0, 0, 0, 0), parent_run=parent)
  assert row["status"] == STATUS_FAILED_NO_ROWS
  assert row["status_reason"].startswith(
      "parent_empty: p.land.parent landed no row")


@pytest.mark.parametrize(
    "parent,expected",
    [
        (None, ""),
        # It had nothing to land either: nothing failed.
        ({
            "status": STATUS_PASSED,
            "valid_count": 0,
            "landing_table": "p.land.parent"
        }, ""),
        # It failed its gate and still gave keys: the child stands alone.
        ({
            "status": "FAILED_BLOCKER",
            "valid_count": 7,
            "landing_table": "p.land.parent"
        }, ""),
        ({
            "status": "FAILED_BLOCKER",
            "valid_count": 0,
            "landing_table": "p.land.parent"
        }, "p.land.parent"),
        ({
            "status": STATUS_FAILED_NO_ROWS,
            "valid_count": 0
        }, "its driving parent"),
    ])
def test_an_empty_parent_is_one_that_failed_with_no_valid_row(parent, expected):
  assert _empty_parent(parent) == expected


# -- the gate ------------------------------------------------------------------

_FAILED_ROW = {
    "status": STATUS_FAILED_NO_ROWS,
    "run_id": "r1-01-child",
    "landing_table": "p.land.child",
    "status_reason": "no_rows: none of the 2011 rows this table was to land",
}


def test_the_gate_fails_the_job_for_a_table_with_no_rows():
  with pytest.raises(TableLandedNoRows, match="child no_rows: none of"):
    list(_BlockerGateDoFn().process(dict(_FAILED_ROW)))
  # A validation_runs table without the reason column: still a failure.
  bare = {k: v for k, v in _FAILED_ROW.items() if k != "status_reason"}
  with pytest.raises(TableLandedNoRows, match="landed none of its rows"):
    list(_BlockerGateDoFn().process(bare))


def test_a_batch_records_the_verdict_instead(caplog):
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    (row,) = _BlockerGateDoFn(fail_job=False).process(dict(_FAILED_ROW))
  assert row["status"] == STATUS_FAILED_NO_ROWS
  recorded = _one(caplog, "blocker_gate_recorded")
  assert recorded["level"] == logging.ERROR
  assert recorded["status"] == STATUS_FAILED_NO_ROWS


# -- the plan a driven child is held to ----------------------------------------


def test_a_draw_under_the_mean_says_so_where_the_plan_is_announced(caplog):
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    _emit_fanout_planned((1000, 830, 8396, 2230),
                         split=35,
                         mean_fanout=35.649,
                         parent="parent",
                         child="child",
                         rows_per_item=35)
    _emit_fanout_planned((1000, 0, 2000, 2),
                         split=0,
                         mean_fanout=2.011,
                         parent="parent",
                         child="other",
                         rows_per_item=16)
  planned = _milestones(caplog, "fk_fanout_planned")
  assert len(planned) == 2
  tail, even = planned[0], planned[1]
  assert (int(tail["rows"]), int(tail["projected_rows"])) == (8396, 35649)
  assert float(tail["drawn_share"]) == pytest.approx(0.2355)
  assert "the mean is carried by a few source keys" in tail["note"]
  assert "drawn_share" not in even and "note" not in even


# -- end to end ----------------------------------------------------------------

_SKEWED = {
    "driving_cols": ["PID"],
    "histogram": {
        "1": 6,
        "3": 1
    },
    "cells": None,
    "exact_cells": False,
}


def _schema(table: str, cols) -> TableSchema:
  return TableSchema.model_validate({
      "table_info": {
          "table_id": f"p.src.{table}"
      },
      "schema": [{
          "name": name,
          "type": bq_type,
          "mode": "REQUIRED"
      } for name, bq_type in cols]
  })


def _specs(out: Path, *, parent_engine: str, **config) -> list[TableSpec]:
  """A root of 30 rows and a child its keys drive, both writing their
    `validation_runs` row to one sink."""
  parent_ref = [{"PID": f"B{i:05d}", "AMT": i} for i in range(30)]
  child_ref = [{"PID": f"X{i}", "V": i} for i in range(30)]
  runs = WriteToJsonLines(str(out / "runs"))

  def cfg(schema, ref, table, engine, **kw):
    return PipelineConfig(
        table_schema=schema,
        engine_name=engine,
        model_client=FakeModelClient(reference_pool=ref),
        run_id=f"no-rows-{table}",
        landing_table=f"p.land.{table}",
        log_table_prefix=table,
        batch_size=10,
        **config,
        **kw)

  return [
      TableSpec(
          config=cfg(
              _schema("parent", [("PID", "STRING"), ("AMT", "INT64")]),
              parent_ref,
              "parent",
              parent_engine,
              num_rows=30,
              pk_columns=("PID",),
              identity_columns=("PID",)),
          reference_rows=parent_ref,
          landing_sink=WriteToJsonLines(str(out / "parent")),
          dlq_sink=WriteToJsonLines(str(out / "dlq_parent")),
          validation_runs_sink=runs),
      TableSpec(
          config=cfg(
              _schema("child", [("PID", "STRING"), ("V", "INT64")]),
              child_ref,
              "child",
              "b2_library",
              num_rows=40,
              uniqueness_mode="streaming",
              fanout=_SKEWED),
          reference_rows=child_ref,
          landing_sink=WriteToJsonLines(str(out / "child")),
          dlq_sink=WriteToJsonLines(str(out / "dlq_child")),
          validation_runs_sink=runs,
          parent_edges=(FkEdgeSpec(
              child_cols=("PID",),
              ref_cols=("PID",),
              parent_landing="p.land.parent",
              parent_table="parent",
              parent_pk=("PID",),
              mode="fanout",
              keys_per_batch=10_000,
              rows_per_batch=10),)),
  ]


def _runs(out: Path) -> dict[str, dict]:
  rows = [
      json.loads(line)
      for path in sorted(out.glob("runs*"))
      for line in path.read_text().splitlines()
      if line
  ]
  return {row["landing_table"].rsplit(".", 1)[-1]: row for row in rows}


def _landed(out: Path, table: str) -> int:
  return sum(1 for path in out.glob(f"{table}*")
             for line in path.read_text().splitlines() if line)


def test_a_parent_that_lands_nothing_fails_and_its_child_with_it(tmp_path):
  specs = _specs(
      tmp_path, parent_engine="lands_nothing", blocker_verdict_only=True)
  with beam.Pipeline(options=PipelineOptions(["--runner=DirectRunner"])) as p:
    build_relational_pipeline(p, specs)

  runs = _runs(tmp_path)
  assert runs["parent"]["status"] == STATUS_FAILED_NO_ROWS
  assert runs["parent"]["status_reason"].startswith(
      "no_rows: none of the 30 rows")
  assert runs["child"]["status"] == STATUS_FAILED_NO_ROWS
  assert runs["child"]["status_reason"].startswith(
      "parent_empty: p.land.parent landed no row")
  # The launch's projection is still what the child's row records.
  assert runs["child"]["num_rows_requested"] == 40


def test_the_job_fails_for_them_after_their_rows_are_written(tmp_path):
  specs = _specs(tmp_path, parent_engine="lands_nothing")
  options = PipelineOptions(["--runner=DirectRunner"])
  with pytest.raises(
      Exception,
      match="no_rows: none of the 30"), beam.Pipeline(options=options) as p:
    build_relational_pipeline(p, specs)


def test_a_child_passes_on_the_rows_its_keys_drew(tmp_path, caplog):
  specs = _specs(tmp_path, parent_engine="b2_library")
  options = PipelineOptions(["--runner=DirectRunner"])
  with caplog.at_level(
      logging.INFO,
      logger="sdfb.milestone"), beam.Pipeline(options=options) as p:
    build_relational_pipeline(p, specs)

  runs = _runs(tmp_path)
  assert runs["parent"]["status"] == runs["child"]["status"] == STATUS_PASSED
  planned = _one(caplog, "fk_fanout_planned")
  # What the keys drew is what landed, and not the 40 the launch projected:
  # held to the 40 the child would read as short of its rows.
  landed = _landed(tmp_path, "child")
  assert int(planned["rows"]) == landed and landed < 40 * 0.9
  assert runs["child"]["num_rows_requested"] == 40
  assert not [
      line for line in _milestones(caplog, "row_projection_shortfall")
      if line["table"].endswith(".child")
  ]


# -- the landing table of a table that landed nothing ---------------------------


class _Table:

  def __init__(self, num_rows):
    self.num_rows = num_rows


class _Job:

  def __init__(self, error: Exception | None):
    self._error = error

  def result(self):
    if self._error is not None:
      raise self._error


class _BigQuery:
  """What the step asks of BigQuery, and what it is told."""

  queries: ClassVar[list[str]] = []
  held: int | None = 0
  missing = False
  refuses: Exception | None = None

  def get_table(self, table):
    if self.missing:
      raise api_exceptions.NotFound(table)
    return _Table(self.held)

  def query(self, sql):
    type(self).queries.append(sql)
    return _Job(self.refuses)


@pytest.fixture(name="bigquery")
def _bigquery(monkeypatch):
  monkeypatch.setattr(bigquery_module, "Client", _BigQuery)
  monkeypatch.setattr(_BigQuery, "queries", [])
  monkeypatch.setattr(_BigQuery, "held", 0)
  monkeypatch.setattr(_BigQuery, "missing", False)
  monkeypatch.setattr(_BigQuery, "refuses", None)
  return _BigQuery


def _truncate(landed: int, table: str = "p:land.child") -> list:
  dofn = TruncateEmptyLandingDoFn(table)
  dofn.setup()
  return list(dofn.process(landed))


def test_a_table_that_landed_nothing_is_emptied_of_another_launchs_rows(
    bigquery, caplog):
  bigquery.held = 2_010_546
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    assert _truncate(0) == ["p.land.child"]
  assert bigquery.queries == ["TRUNCATE TABLE `p.land.child`"]
  said = _one(caplog, "landing_truncated")
  assert said["level"] == logging.WARNING and int(said["rows"]) == 2_010_546


@pytest.mark.parametrize("landed,held,missing", [(5, 9, False), (0, 0, False),
                                                 (0, 9, True)])
def test_a_table_with_rows_of_its_own_or_none_at_all_is_left_alone(
    bigquery, caplog, landed, held, missing):
  bigquery.held, bigquery.missing = held, missing
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    assert not _truncate(landed)
  assert not bigquery.queries
  assert not _milestones(caplog, "landing_truncated")


def test_a_refused_truncate_is_said_and_never_raised(bigquery, caplog):
  bigquery.held = 12
  bigquery.refuses = PermissionError("403 Access Denied: Table p:land.child")
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    assert not _truncate(0)
  failed = _milestones(caplog, "landing_truncate_failed")
  assert len(failed) == 1
  said = failed[0]
  assert said["level"] == logging.ERROR
  assert "roles/bigquery.dataEditor" in said["note"]
  assert said["error"].startswith("PermissionError: ")


def test_only_a_launch_that_replaces_its_table_empties_it(tmp_path, bigquery):
  bigquery.held = 77
  for name, replaces in (("append", False), ("replace", True)):
    specs = _specs(
        tmp_path / name,
        parent_engine="lands_nothing",
        blocker_verdict_only=True,
        truncate_empty_landing=replaces)
    with beam.Pipeline(options=PipelineOptions(["--runner=DirectRunner"])) as p:
      build_relational_pipeline(p, specs)
    emptied = sorted(bigquery.queries)
    assert emptied == ([
        "TRUNCATE TABLE `p.land.child`", "TRUNCATE TABLE `p.land.parent`"
    ] if replaces else [])


def test_the_step_and_the_pipeline_agree_on_the_modules_they_name():
  assert pipeline_mod.TruncateEmptyLandingDoFn is TruncateEmptyLandingDoFn
  assert empty_landing.__all__ == ["TruncateEmptyLandingDoFn"]
