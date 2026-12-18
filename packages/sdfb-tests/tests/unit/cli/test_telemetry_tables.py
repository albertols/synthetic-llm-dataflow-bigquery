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
from sdfb_core.telemetry import ADAPTER_FIT_COLUMNS

_RUNS = "proj.quality.validation_runs"
_FITS = "proj.quality.adapter_fits"


def _live(monkeypatch, answer) -> list[str]:
  reads: list[str] = []

  def columns(fqn):
    reads.append(fqn)
    if isinstance(answer, Exception):
      raise answer
    return answer

  monkeypatch.setattr(rp, "read_table_columns", columns)
  return reads


def test_a_live_table_with_every_column_is_written(monkeypatch, caplog):
  reads = _live(monkeypatch, frozenset(ADAPTER_FIT_COLUMNS) | {"added_later"})

  with caplog.at_level(logging.WARNING):
    telemetry = rp.telemetry_tables(_RUNS)

  assert telemetry == Telemetry(adapter_fits=_FITS)
  assert reads == [_FITS]
  assert not caplog.records


def test_the_table_is_found_beside_a_colon_named_validation_runs(monkeypatch):
  reads = _live(monkeypatch, frozenset(ADAPTER_FIT_COLUMNS))

  assert rp.telemetry_tables(
      "proj:quality.validation_runs").adapter_fits == _FITS
  assert reads == [_FITS]


def test_a_table_that_is_not_there_is_left_alone_and_says_how_to_make_it(
    monkeypatch, caplog):
  _live(monkeypatch, LookupError("Not found: Table proj:quality.adapter_fits"))

  with caplog.at_level(logging.WARNING):
    telemetry = rp.telemetry_tables(_RUNS)

  assert telemetry == Telemetry()
  (record,) = caplog.records
  message = record.getMessage()
  assert "telemetry_table_skipped" in message and "unreadable" in message
  assert ("bq mk --table --schema config/bq_schema/synthetic_data_quality/"
          "adapter_fits.schema.json") in message
  assert "proj:quality.adapter_fits" in message


def test_a_narrower_table_is_left_alone_and_names_what_it_lacks(
    monkeypatch, caplog):
  _live(monkeypatch, frozenset(ADAPTER_FIT_COLUMNS) - {"progress", "extras"})

  with caplog.at_level(logging.WARNING):
    telemetry = rp.telemetry_tables(_RUNS)

  assert telemetry == Telemetry()
  message = caplog.records[0].getMessage()
  assert "missing=progress,extras" in message
  assert "bq update --schema" in message


def test_a_launch_with_no_validation_runs_table_asks_nothing(monkeypatch):
  reads = _live(monkeypatch, frozenset(ADAPTER_FIT_COLUMNS))

  assert rp.telemetry_tables("") == Telemetry()
  assert rp.telemetry_tables(None) == Telemetry()
  assert not reads


def test_only_a_launch_that_fits_adapters_asks_about_the_tables(monkeypatch):
  reads = _live(monkeypatch, frozenset(ADAPTER_FIT_COLUMNS))
  args = argparse.Namespace(validation_runs_table=_RUNS)
  plain = SimpleNamespace(adapter_fit=None)
  fitted = SimpleNamespace(adapter_fit=object())

  # b1_rag, b2_library: no question, and the graph they had.
  assert rp._telemetry_for([plain], args) is None
  assert not reads
  assert rp._telemetry_for([plain, fitted],
                           args) == Telemetry(adapter_fits=_FITS)
  assert reads == [_FITS]
