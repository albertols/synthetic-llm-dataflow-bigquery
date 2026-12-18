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
"""Which telemetry tables a launch writes: the ones that are live with the
columns their rows hold, and no other (ADR 0056). A project that has not
created them launches as it did before they existed.

Design: docs/DESIGN.md §7 Validation and the dead-letter queue
(ADR 0056).
"""

# Test module: white-box access is intentional.
# pylint: disable=protected-access

from __future__ import annotations

import argparse
import logging
from types import SimpleNamespace

import sdfb_beam.cli.run_pipeline as rp
from sdfb_beam.dofns.telemetry import Telemetry
from sdfb_core.telemetry import (
    ADAPTER_FIT_COLUMNS,
    SERVING_TELEMETRY_COLUMNS,
)

_RUNS = "proj.quality.validation_runs"
_FITS = "proj.quality.adapter_fits"
_SERVING = "proj.quality.serving_telemetry"
_BOTH = {
    _FITS: frozenset(ADAPTER_FIT_COLUMNS),
    _SERVING: frozenset(SERVING_TELEMETRY_COLUMNS),
}


def _live(monkeypatch, answers) -> list[str]:
  """Stand in for the live tables: ``answers`` holds each table's columns,
    or the error reading it raises; one answer is every table's."""
  reads: list[str] = []

  def columns(fqn):
    reads.append(fqn)
    answer = answers.get(fqn) if isinstance(answers, dict) else answers
    if answer is None:
      raise LookupError(f"Not found: Table {fqn}")
    if isinstance(answer, Exception):
      raise answer
    return answer

  monkeypatch.setattr(rp, "read_table_columns", columns)
  return reads


def test_live_tables_with_every_column_are_written(monkeypatch, caplog):
  reads = _live(monkeypatch, {
      name: columns | {"added_later"} for name, columns in _BOTH.items()
  })

  with caplog.at_level(logging.WARNING):
    telemetry = rp.telemetry_tables(_RUNS)

  assert telemetry == Telemetry(adapter_fits=_FITS, serving_telemetry=_SERVING)
  assert reads == [_FITS, _SERVING]
  assert not caplog.records


def test_the_tables_are_found_beside_a_colon_named_validation_runs(monkeypatch):
  reads = _live(monkeypatch, _BOTH)

  telemetry = rp.telemetry_tables("proj:quality.validation_runs")

  assert (telemetry.adapter_fits, telemetry.serving_telemetry) == (_FITS,
                                                                   _SERVING)
  assert reads == [_FITS, _SERVING]


def test_each_table_stands_alone(monkeypatch, caplog):
  # A project that created `adapter_fits` and not yet `serving_telemetry`.
  _live(monkeypatch, {_FITS: _BOTH[_FITS]})

  with caplog.at_level(logging.WARNING):
    telemetry = rp.telemetry_tables(_RUNS)

  assert telemetry == Telemetry(adapter_fits=_FITS)
  (record,) = caplog.records
  message = record.getMessage()
  assert "telemetry_table_skipped" in message and _SERVING in message
  assert ("bq mk --table --schema config/bq_schema/synthetic_data_quality/"
          "serving_telemetry.schema.json") in message


def test_tables_that_are_not_there_are_left_alone_and_say_how_to_make_them(
    monkeypatch, caplog):
  _live(monkeypatch, {})

  with caplog.at_level(logging.WARNING):
    telemetry = rp.telemetry_tables(_RUNS)

  assert telemetry == Telemetry()
  fits, serving = (record.getMessage() for record in caplog.records)
  assert "telemetry_table_skipped" in fits and "unreadable" in fits
  assert ("bq mk --table --schema config/bq_schema/synthetic_data_quality/"
          "adapter_fits.schema.json") in fits
  assert "proj:quality.adapter_fits" in fits
  assert "proj:quality.serving_telemetry" in serving


def test_a_narrower_table_is_left_alone_and_names_what_it_lacks(
    monkeypatch, caplog):
  _live(
      monkeypatch, {
          _FITS: _BOTH[_FITS] - {"progress", "extras"},
          _SERVING: _BOTH[_SERVING] - {"histograms"},
      })

  with caplog.at_level(logging.WARNING):
    telemetry = rp.telemetry_tables(_RUNS)

  assert telemetry == Telemetry()
  fits, serving = (record.getMessage() for record in caplog.records)
  assert "missing=progress,extras" in fits
  assert "bq update --schema" in fits
  assert "missing=histograms" in serving


def test_a_launch_with_no_validation_runs_table_asks_nothing(monkeypatch):
  reads = _live(monkeypatch, _BOTH)

  assert rp.telemetry_tables("") == Telemetry()
  assert rp.telemetry_tables(None) == Telemetry()
  assert not reads


def test_only_a_launch_that_fits_adapters_asks_about_the_tables(monkeypatch):
  reads = _live(monkeypatch, _BOTH)
  args = argparse.Namespace(validation_runs_table=_RUNS)
  plain = SimpleNamespace(adapter_fit=None)
  fitted = SimpleNamespace(adapter_fit=object())

  # b1_rag, b2_library: no question, and the graph they had.
  assert rp._telemetry_for([plain], args) is None
  assert not reads
  assert rp._telemetry_for([plain, fitted], args) == Telemetry(
      adapter_fits=_FITS, serving_telemetry=_SERVING)
  assert reads == [_FITS, _SERVING]
