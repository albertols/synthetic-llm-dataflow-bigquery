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
"""The local stack's run history (`scripts/local/history.py`), offline.

No emulator: the ledger is a temporary directory and the history instance a
recording client. What is pinned:

  - a ledger entry holds the launch's rows, the evaluator's files and the
    loop's facts, and reads back as written
  - an evaluation is published only with the generation it scored: an entry
    whose evaluation does not name its launch's runs is refused, with the
    reason
  - publishing loads nothing twice, and the registry row goes in last
  - a launch's telemetry rows (ADR 0056) are kept beside its
    `validation_runs` rows and published once, into tables an older history
    gains on the way
  - the views are the evaluator's own, for the history's project

The history against the running stack is exercised by
`tests/integration/test_local_stack.py`.

Design: docs/DESIGN.md §1 Architecture (ADR 0047).
"""

# Test module: white-box access is intentional.
# pylint: disable=protected-access,redefined-outer-name

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[5]
_LOCAL = _REPO / "scripts" / "local"
_RUN = "20261203T120000Z-trips-b1_rag"
_EVALUATION = "eval-20261203T120100Z-0a1b2c3d"
_LAUNCH = "loop-20261203T120000Z"


def _load(name: str):
  if str(_LOCAL) not in sys.path:
    sys.path.insert(0, str(_LOCAL))
  return importlib.import_module(name)


@pytest.fixture
def history():
  return _load("history")


def _registry(event: str, **over) -> dict:
  row = {
      "evaluation_id": _EVALUATION,
      "event": event,
      "status": "RUNNING" if event == "RUNNING" else "SUCCEEDED",
      "base_run_id": _LAUNCH,
      "run_ids": [_LAUNCH],
      "generator_version": "0.8.0-feat-x-abc1234",
      "generator_config_digest": "0123456789ab",
      "tables": [{
          "name": "trips",
          "run_id": _LAUNCH,
          "role": "isolated"
      }],
  }
  row.update(over)
  return row


def _evaluation_files(root: Path, final: dict | None) -> Path:
  """An evaluator output directory, as its `local_json` sink writes it."""
  out = root / "evaluation" / _EVALUATION

  def write(table: str, name: str, rows: list[dict]) -> None:
    (out / table).mkdir(parents=True, exist_ok=True)
    (out / table / name).write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

  write("evaluation_data_history", "0001-driver-running.jsonl",
        [_registry("RUNNING")])
  if final is not None:
    write("evaluation_data_history", "0005-final.jsonl", [final])
  write("evaluation_metrics", "0002-metrics.jsonl", [{
      "evaluation_id": _EVALUATION,
      "metric_id": f"m{i}"
  } for i in range(3)])
  write("evaluation_profiles", "0003-profiles.jsonl", [{
      "evaluation_id": _EVALUATION,
      "profile_kind": "histogram"
  }])
  return out


def _entry(history, tmp_path, *, runs=None, final="default", telemetry=None):
  final_row = _registry("FINAL") if final == "default" else final
  rows = [{
      "run_id": _LAUNCH,
      "landing_table": "sdfb-local.nyc_taxi_synthetic.trips",
      "engine": "b1_rag"
  }] if runs is None else runs
  return history.record(
      _RUN,
      validation_runs=rows,
      evaluation=_evaluation_files(tmp_path / "loop", final_row),
      facts={
          "run": _RUN,
          "engine": "b1_rag",
          "generator_version": "0.8.0-feat-x-abc1234",
          "config_digest": "0123456789ab",
          "seed": 7,
          "rows_landed": 5000,
          "rows_per_second": 412.6,
          "seconds": {
              "launch": 12.1
          },
          "emulator_peak_mib": 900,
          "headline": {
              "status": "SUCCEEDED",
              "overall_score": 0.8812,
              "rank_pairs": [18, 18, 0]
          },
      },
      telemetry=telemetry,
      ledger=tmp_path / "ledger")


class _History:
  """A stand-in for the history instance: remembers what was inserted, and
    which tables it was asked to create."""

  project = "sdfb-local"

  def __init__(self, has=()):
    self.tables: dict[str, list[dict]] = {}
    self.order: list[str] = []
    self.has = list(has)
    self.created: list[str] = []

  def list_tables(self, dataset):
    del dataset
    return [type("T", (), {"table_id": name})() for name in self.has]

  def create_table(self, table):
    self.has.append(table.table_id)
    self.created.append(table.table_id)

  def insert_rows_json(self, fqn, rows):
    table = fqn.rsplit(".", 1)[1]
    self.tables.setdefault(table, []).extend(rows)
    self.order.append(table)
    return []

  def query(self, sql, job_config=None):
    table = sql.split("`")[1].rsplit(".", 1)[1]
    column = sql.split("SELECT DISTINCT ")[1].split(" AS v")[0]
    wanted = set(job_config.query_parameters[0].values)
    held = [{
        "v": row[column]
    } for row in self.tables.get(table, []) if row.get(column) in wanted]
    return type("_Job", (), {"result": staticmethod(lambda: held)})()


# --- the ledger ---------------------------------------------------------------


def test_an_entry_reads_back_what_the_run_produced(history, tmp_path):
  entry = _entry(history, tmp_path)
  assert [e.run for e in history.entries(tmp_path / "ledger")] == [_RUN]
  assert [r["run_id"] for r in entry.generation()] == [_LAUNCH]
  # The registry's two events in the order their files were written.
  assert [r["event"] for r in entry.evaluation("evaluation_data_history")
         ] == ["RUNNING", "FINAL"]
  assert len(entry.evaluation("evaluation_metrics")) == 3
  assert entry.evaluation("evaluation_row_flags") == []
  assert entry.final()["status"] == "SUCCEEDED"
  assert entry.facts()["rows_per_second"] == 412.6


def test_recording_a_run_again_replaces_its_entry(history, tmp_path):
  _entry(history, tmp_path)
  entry = _entry(history, tmp_path, runs=[{"run_id": "another"}])
  assert [r["run_id"] for r in entry.generation()] == ["another"]
  assert len(history.entries(tmp_path / "ledger")) == 1


def test_a_missing_entry_is_said(history, tmp_path):
  with pytest.raises(SystemExit, match="no ledger entry nope"):
    history.entry("nope", tmp_path / "ledger")
  assert history.entries(tmp_path / "nowhere") == []


# --- an evaluation goes with its generation, or not at all -------------------


def test_a_linked_entry_has_nothing_to_report(history, tmp_path):
  assert history.unlinked(_entry(history, tmp_path)) == []


@pytest.mark.parametrize("change,reason", [
    ({
        "runs": []
    }, "no validation_runs row"),
    ({
        "final": None
    }, "no FINAL registry row"),
    ({
        "final": _registry("FINAL", base_run_id=None)
    }, "no base_run_id"),
    ({
        "final": _registry("FINAL", generator_version=None)
    }, "no generator_version"),
    ({
        "final":
            _registry(
                "FINAL",
                tables=[{
                    "name": "trips",
                    "run_id": f"{_EVALUATION}-trips",
                    "role": "isolated"
                }])
    }, "is not a run of the launch"),
])
def test_an_unlinked_entry_says_why_and_is_refused(history, tmp_path, change,
                                                   reason):
  entry = _entry(history, tmp_path, **change)
  assert any(reason in line for line in history.unlinked(entry))
  with pytest.raises(history.UnlinkedError, match=_RUN):
    history.publish(entry, _History())


def test_a_table_the_launch_did_not_generate_needs_no_run(history, tmp_path):
  final = _registry(
      "FINAL",
      tables=[{
          "name": "trips",
          "run_id": _LAUNCH,
          "role": "isolated"
      }, {
          "name": "zones",
          "run_id": None,
          "role": "external"
      }])
  assert history.unlinked(_entry(history, tmp_path, final=final)) == []


# --- publishing ---------------------------------------------------------------


def test_publishing_loads_each_table_once_and_the_registry_last(
    history, tmp_path):
  entry = _entry(history, tmp_path)
  bq = _History()
  assert history.publish(entry, bq) == {
      "validation_runs": 1,
      "adapter_fits": 0,
      "serving_telemetry": 0,
      "evaluation_data_history": 2,
      "evaluation_metrics": 3,
      "evaluation_profiles": 1,
      "evaluation_row_flags": 0,
  }
  assert bq.order[0] == "validation_runs"
  assert bq.order[-1] == "evaluation_data_history"
  # A second publish of the same entry adds nothing.
  assert history.publish(entry, bq) == dict.fromkeys(
      ("validation_runs", "adapter_fits", "serving_telemetry",
       "evaluation_data_history", "evaluation_metrics", "evaluation_profiles",
       "evaluation_row_flags"), 0)
  assert len(bq.tables["evaluation_metrics"]) == 3
  assert len(bq.tables["validation_runs"]) == 1
  # A launch that recorded no telemetry asks the history for no table.
  assert not bq.created


def _telemetry() -> dict:
  """What a launch that fits an adapter records (ADR 0056)."""
  return {
      "adapter_fits": [{
          "run_id": _LAUNCH,
          "outcome": "trained",
          "adapter_key": "0a1b2c3d4e5f6071"
      }],
      "serving_telemetry": [{
          "run_id": _LAUNCH,
          "requests": 12,
          "sampler": True
      }, {
          "run_id": _LAUNCH,
          "requests": 9,
          "sampler": False
      }],
  }


def test_a_launchs_telemetry_is_kept_beside_its_runs(history, tmp_path):
  entry = _entry(history, tmp_path, telemetry=_telemetry())

  assert [r["outcome"] for r in entry.telemetry("adapter_fits")] == ["trained"]
  assert [r["requests"] for r in entry.telemetry("serving_telemetry")
         ] == [12, 9]
  # An entry kept before the tables existed, or of a launch that fits
  # nothing, has no file and reads as no row.
  plain = _entry(history, tmp_path, telemetry={"adapter_fits": []})
  assert plain.telemetry("adapter_fits") == []
  assert not (plain.directory / "generation" / "adapter_fits.jsonl").exists()


def test_telemetry_is_published_once_into_tables_an_older_history_gains(
    history, tmp_path):
  entry = _entry(history, tmp_path, telemetry=_telemetry())
  # A history started before ADR 0056: it has no table for these rows.
  bq = _History(has=["validation_runs", "evaluation_data_history"])

  loaded = history.publish(entry, bq)

  assert (loaded["adapter_fits"], loaded["serving_telemetry"]) == (1, 2)
  assert bq.created == ["adapter_fits", "serving_telemetry"]
  # After the launch's own rows, before the evaluation's.
  assert bq.order[:3] == [
      "validation_runs", "adapter_fits", "serving_telemetry"
  ]
  assert bq.order[-1] == "evaluation_data_history"
  again = history.publish(entry, bq)
  assert (again["adapter_fits"], again["serving_telemetry"]) == (0, 0)
  assert len(bq.tables["serving_telemetry"]) == 2
  assert bq.created == ["adapter_fits", "serving_telemetry"]


def test_large_tables_go_in_by_batches(history, tmp_path, monkeypatch):
  monkeypatch.setattr(history, "INSERT_ROWS", 2)
  bq = _History()
  history.publish(_entry(history, tmp_path), bq)
  assert bq.order.count("evaluation_metrics") == 2  # 3 rows, 2 per request


def test_a_failed_insert_stops_the_publish(history, tmp_path):
  bq = _History()
  bq.insert_rows_json = lambda fqn, rows: [{"index": 0, "errors": ["bad"]}]
  with pytest.raises(SystemExit, match="publishing to"):
    history.publish(_entry(history, tmp_path), bq)


# --- what the history serves --------------------------------------------------


def test_the_views_are_the_evaluators_own_for_this_project(history):
  statements = history.view_statements("sdfb-local")
  assert len(statements) == 2
  latest = statements[0]
  assert latest.startswith(
      "CREATE OR REPLACE VIEW `sdfb-local.synthetic_data_quality."
      "evaluation_latest`")
  assert "QUALIFY ROW_NUMBER()" in latest
  assert "--" not in latest and "{" not in latest


def test_the_history_client_only_ever_targets_this_machine(history):
  with pytest.raises(ValueError, match="loopback"):
    history.client("http://10.1.2.3:9051")


def test_the_listing_says_what_ran_on_which_code_and_what_it_cost(
    history, tmp_path):
  _entry(history, tmp_path)
  header, line = history.listing(history.entries(tmp_path /
                                                 "ledger")).splitlines()
  assert header.split()[:3] == ["run", "engine", "version"]
  cells = line.split()
  assert cells[0] == _RUN
  # The branch and commit, without the base version.
  assert "feat-x-abc1234" in cells
  assert "0123456789ab" in cells
  assert "0.881" in cells
  assert "18 of 18" in line
  assert "413" in cells  # rows per second, rounded


def test_the_history_is_read_by_table_engine_or_code_version(history, tmp_path):
  """`loop.py history --version feat-x` is how a branch's runs are read
    apart from another's: the version names the branch and the commit."""
  _entry(history, tmp_path)
  found = history.entries(tmp_path / "ledger")
  assert history.matching(found) == found
  assert history.matching(found, engine="b1_rag", version="feat-x") == found
  assert history.matching(found, version="abc1234") == found
  assert not history.matching(found, version="feat-y")
  assert not history.matching(found, engine="b2_library")
  assert not history.matching(found, table="orders")


def test_the_ledger_and_the_host_are_read_when_they_are_used(
    history, tmp_path, monkeypatch):
  """Regression: both were bound when the module was imported, so a caller
    that pointed the module elsewhere (a test, with a temporary ledger)
    still wrote to the real one."""
  elsewhere = tmp_path / "elsewhere"
  monkeypatch.setattr(history, "LEDGER", elsewhere)
  written = history.record(
      _RUN,
      validation_runs=[{
          "run_id": _LAUNCH
      }],
      evaluation=_evaluation_files(tmp_path / "loop", _registry("FINAL")),
      facts={"run": _RUN})
  assert written.directory == elsewhere / _RUN
  assert [e.run for e in history.entries()] == [_RUN]
  assert history.entry(_RUN).directory == elsewhere / _RUN
  monkeypatch.setattr(history, "HOST", "http://127.0.0.1:9999")
  assert history.client()._connection.API_BASE_URL == "http://127.0.0.1:9999"
