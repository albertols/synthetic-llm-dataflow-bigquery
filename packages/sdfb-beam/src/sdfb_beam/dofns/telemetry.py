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
"""The job's telemetry rows: built beside the work, loaded best effort
(ADR 0056).

    BuildAdapterFitRowDoFn   one `adapter_fits` row per fit row of the fit
                             stage, read from the adapter store
    serving_row              one `serving_telemetry` row per generation
                             bundle, from what its model client counted and
                             its engine drew (`GenerateRecordsDoFn`)
    LoadTelemetryDoFn        every row of a job for one table, in ONE load
                             job, whose failure is a WARNING

Neither stage is one the job depends on. A row that cannot be built is not
emitted; a load that fails is logged and left. That is why the write is not
`WriteToBigQuery`: its load job failing fails the pipeline, and a table's
update rate, a column of the wrong type or a table dropped mid-job would
then end a generation that had nothing wrong with it.

Design: docs/DESIGN.md §7 Validation and the dead-letter queue
(ADR 0056).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import apache_beam as beam
from apache_beam.transforms import combiners
from sdfb_core.engines.b5_nemo_safe_synthesizer import FitSpec
from sdfb_core.engines.b5_nemo_safe_synthesizer.telemetry import read_fit
from sdfb_core.observability import log_milestone
from sdfb_core.telemetry import (
    ADAPTER_FITS_TABLE,
    SERVING_TELEMETRY_TABLE,
    TelemetryIdentity,
    serving_columns,
    table_row,
)
from sdfb_core.version import generator_version

from sdfb_beam.io.bq_identifiers import validate_table_fqn
from sdfb_beam.io.bq_load import load_json_rows
from sdfb_beam.io.gce_metadata import read_job_id

if TYPE_CHECKING:  # pragma: no cover - typing only
  from collections.abc import Iterator, Mapping

# The tagged output of `GenerateRecordsDoFn` that holds its bundles'
# `serving_telemetry` rows.
SERVING_TAG = "telemetry"


@dataclass(frozen=True)
class Telemetry:
  """The telemetry tables this job writes (ADR 0056). Each name is a live
    table the launcher found with the columns its rows hold, or "" for one
    the job leaves alone (`run_pipeline.telemetry_tables`)."""

  adapter_fits: str = ""
  serving_telemetry: str = ""


def worker_columns(identity: TelemetryIdentity) -> dict[str, Any]:
  """The identity columns only a worker knows: its Dataflow job, asked only
    of a launch that has one, and the version of the code writing the row."""
  job_id = read_job_id()[0] if identity.read_job_id else None
  return {"job_id": job_id, "generator_version": generator_version()}


def serving_row(identity: TelemetryIdentity, worker: Mapping[str, Any], *,
                attempt: str, counted: Mapping[str, Any] | None,
                sampling: Mapping[str, Any] | None) -> dict[str, Any]:
  """A generation bundle's `serving_telemetry` row.

    Args:
        identity: the table's run as the launcher knows it.
        worker: `worker_columns` of the process.
        attempt: the bundle, as its batch milestones name it.
        counted: what the model client counted and its process sampled
            (`drain_telemetry`), or None.
        sampling: what the engine drew (`drain_sampling`), or None.
    """
  return table_row(
      SERVING_TELEMETRY_TABLE,
      serving_columns({
          **identity.columns(),
          **worker,
          "created_at": datetime.now(tz=UTC).isoformat(),
          "attempt": attempt,
          **(sampling or {}),
          **(counted or {}),
      }))


class BuildAdapterFitRowDoFn(beam.DoFn):
  """A fit stage's row, as the `adapter_fits` row of this table and job."""

  def __init__(self, spec: FitSpec, store: Any,
               identity: TelemetryIdentity) -> None:
    """Configure the stage; nothing is read here.

        Args:
            spec: the table's fit spec: its key and what the launch asked.
            store: the adapter store the fit stage published to.
            identity: this table's run as the launcher knows it.
        """
    super().__init__()
    self.spec = spec
    self.store = store
    self.identity = identity
    self._worker: dict[str, Any] | None = None

  def setup(self):
    self._worker = worker_columns(self.identity)

  # pylint: disable-next=arguments-renamed  # Beam passes the element positionally
  def process(self, fit_row) -> Iterator[dict]:
    try:
      if self._worker is None:  # process() without setup() (tests)
        self._worker = worker_columns(self.identity)
      fit = read_fit(
          self.store,
          self.spec,
          str(fit_row.get("status") or ""),
          job_id=self._worker["job_id"],
          launch_run_id=self.identity.launch_run_id)
      yield table_row(
          ADAPTER_FITS_TABLE, {
              **self.identity.columns(),
              **self._worker,
              "created_at": datetime.now(tz=UTC).isoformat(),
              "adapter_location": fit_row.get("location"),
              **fit,
          })
    except Exception as error:  # pylint: disable=broad-exception-caught  # a record of the run, never a part of it
      log_milestone(
          "telemetry_error",
          level=logging.WARNING,
          what="adapter_fit_row",
          table=self.spec.table,
          error=type(error).__name__,
      )


def _load(table_fqn: str, rows: list[dict[str, Any]]) -> None:
  """One load job of ``rows`` into the live table ``table_fqn``.

    The table's own schema types the rows. A value under a name the table
    does not have is ignored, and a row the table refuses is left out:
    either would otherwise refuse every row of the job with it."""
  from google.cloud import bigquery  # pylint: disable=import-outside-toplevel

  job_config = bigquery.LoadJobConfig(
      write_disposition="WRITE_APPEND",
      ignore_unknown_values=True,
      max_bad_records=len(rows))
  load_json_rows(bigquery.Client(), rows, validate_table_fqn(table_fqn),
                 job_config)


class LoadTelemetryDoFn(beam.DoFn):
  """Load a job's rows of one telemetry table; never fail the job for it."""

  def __init__(self, table_fqn: str, table: str) -> None:
    """Args:
            table_fqn: the live table, `project.dataset.table`.
            table: its name in `sdfb_core.telemetry.TABLE_COLUMNS`.
        """
    super().__init__()
    self.table_fqn = table_fqn
    self.table = table

  # pylint: disable-next=arguments-renamed  # Beam passes the element positionally
  def process(self, rows) -> None:
    rows = list(rows or ())
    if not rows:
      return
    started = time.monotonic()
    try:
      _load(self.table_fqn, rows)
    # The rows are a record of the run: losing them loses nothing it made.
    except Exception as error:  # pylint: disable=broad-exception-caught
      log_milestone(
          "telemetry_load_error",
          level=logging.WARNING,
          into=self.table,
          rows=len(rows),
          error=type(error).__name__,
          message=str(error)[:300],
      )
      return
    log_milestone(
        "telemetry_loaded",
        into=self.table,
        rows=len(rows),
        seconds=round(time.monotonic() - started, 1),
    )


def adapter_fit_rows(fit_rows,
                     spec: FitSpec,
                     store: Any,
                     identity: TelemetryIdentity,
                     label_prefix: str = ""):
  """One table's `adapter_fits` row, from its fit branch's row.

    The Reshuffle keeps the two stages apart: fused, the fit's bundle would
    not commit, and the generation behind it not start, until the row was
    built too."""
  return (fit_rows
          | f"{label_prefix}AdapterFitTelemetry" >> beam.Reshuffle()
          | f"{label_prefix}BuildAdapterFitRow" >> beam.ParDo(
              BuildAdapterFitRowDoFn(spec, store, identity)))


def write_telemetry(rows, table_fqn: str, table: str, label: str):
  """Load ``rows`` into ``table_fqn`` in one job, at the end of theirs."""
  return (rows
          | f"{label}List" >> combiners.ToList()
          | f"{label}Load" >> beam.ParDo(LoadTelemetryDoFn(table_fqn, table)))


__all__ = [
    "SERVING_TAG",
    "BuildAdapterFitRowDoFn",
    "LoadTelemetryDoFn",
    "Telemetry",
    "adapter_fit_rows",
    "serving_row",
    "worker_columns",
    "write_telemetry",
]
