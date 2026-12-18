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
"""An adapter's `adapter_fits` row, read from what the adapter store holds:
a fit of today, a fit of before the curve was kept, a fit that failed, and
a store that cannot be read (ADR 0056).

Design: docs/DESIGN.md §7 Validation and the dead-letter queue
(ADR 0056).
"""

# Test module: pytest fixtures and white-box access are intentional.
# pylint: disable=protected-access,redefined-outer-name

from __future__ import annotations

import json
import logging
import struct
from pathlib import Path

import pytest
from google.cloud import bigquery
from sdfb_beam.dofns import adapters as adapters_dofns
from sdfb_beam.dofns import telemetry as telemetry_dofns
from sdfb_beam.dofns.adapters import (
    STATUS_CACHED,
    STATUS_FAILED,
    STATUS_FITTED,
    STATUS_NO_MODEL,
    FitAdapterDoFn,
)
from sdfb_beam.dofns.telemetry import BuildAdapterFitRowDoFn, LoadTelemetryDoFn
from sdfb_beam.nemo.fake_trainer import FAKE_LOSSES, FakeAdapterTrainer
from sdfb_beam.nemo.launch import plan_table
from sdfb_core.engines.b5_nemo_safe_synthesizer import (
    MANIFEST_NAME,
    failed_manifest,
)
from sdfb_core.engines.b5_nemo_safe_synthesizer.telemetry import (
    HOST_NAME,
    PROGRESS_NAME,
    fit_host,
    outcome_of,
    read_fit,
)
from sdfb_core.telemetry import (
    ADAPTER_FIT_COLUMNS,
    ADAPTER_FITS_TABLE,
    TelemetryIdentity,
)

from .conftest import orders_config

_IDENTITY = TelemetryIdentity(
    run_id="nemo-run",
    engine="b5_nemo_safe_synthesizer",
    landing_table="demo.land.orders",
    model_uri="models/tinyllama-test/v1",
    launch_run_id="nemo",
    config_digest="0123456789ab")
_ADAPTER_CONFIG = {
    "peft_type": "LORA",
    "r": 32,
    "lora_alpha": 32,
    "lora_dropout": 0.0,
    "use_rslora": True,
    "target_modules": ["q_proj", "k_proj", "v_proj", "o_proj"],
}


def _weights() -> bytes:
  header = json.dumps({
      "__metadata__": {
          "format": "pt"
      },
      "l0.lora_A": {
          "dtype": "F32",
          "shape": [32, 64],
          "data_offsets": [0, 8192]
      },
      "l0.lora_B": {
          "dtype": "F32",
          "shape": [64, 32],
          "data_offsets": [8192, 16384]
      },
  }).encode("utf-8")
  return struct.pack("<Q", len(header)) + header + b"\x00" * 16384


@pytest.fixture
def fit(adapters_root, rows):
  _, planned = plan_table(
      orders_config(), rows, [], root=adapters_root, client_type="fake")
  return planned


def _publish(fit, rows, *, origin=_IDENTITY, files=True) -> str:
  """Fit and publish through the stage; then add the two files a real
    adapter has and the fake has not."""
  dofn = FitAdapterDoFn(
      fit.plan, rows, fit.store, FakeAdapterTrainer(), origin=origin)
  (row,) = list(dofn.process(None))
  if files:
    directory = Path(fit.store.location(fit.plan.spec.store_path()))
    (directory / "adapter_config.json").write_text(json.dumps(_ADAPTER_CONFIG))
    (directory / "adapter_model.safetensors").write_bytes(_weights())
  return row["status"]


def test_a_published_fit_names_the_launch_that_fitted_it(fit, rows):
  assert _publish(fit, rows) == STATUS_FITTED

  host = json.loads(fit.store.read_text(fit.plan.spec.store_path(), HOST_NAME))
  assert host["host_version"] == 1
  assert host["launch_run_id"] == "nemo" and host["run_id"] == "nemo-run"
  # Not on Dataflow: nobody asks the metadata server for a job.
  assert host["job_id"] is None
  assert host["generator_version"] and host["written_at"]


def test_without_an_origin_no_host_file_is_left(fit, rows):
  _publish(fit, rows, origin=None, files=False)

  path = fit.plan.spec.store_path()
  assert fit.store.read_text(path, HOST_NAME) is None
  assert fit.store.read_manifest(path) is not None


def test_a_host_file_that_cannot_be_written_does_not_lose_the_fit(
    fit, rows, monkeypatch, caplog):

  def refuse(**_):
    raise OSError("disk")

  monkeypatch.setattr(adapters_dofns, "fit_host", refuse)
  with caplog.at_level(logging.WARNING, logger="sdfb.milestone"):
    assert _publish(fit, rows, files=False) == STATUS_FITTED

  assert "telemetry_error" in caplog.text and "what=fit_host" in caplog.text
  assert fit.store.read_manifest(fit.plan.spec.store_path()) is not None


def test_the_row_of_a_fit_holds_its_shape_its_report_and_its_curve(fit, rows):
  _publish(fit, rows)

  columns = read_fit(
      fit.store, fit.plan.spec, STATUS_FITTED, launch_run_id="nemo")

  assert columns["telemetry_error"] is None
  assert columns["outcome"] == "trained"
  assert columns["adapter_key"] == fit.plan.spec.key()
  assert columns["adapter_name"] == fit.plan.spec.adapter_name()
  assert columns["trained_by_launch_run_id"] == "nemo"
  assert columns["gpu_profile"] == fit.plan.spec.gpu
  assert columns["fit_seconds_cap"] == fit.plan.spec.fit_seconds_cap
  # The adapter's own two files: the config and the weights' header.
  assert columns["adapter_method"] == "rslora"
  assert columns["adapter_rank"] == 32
  assert json.loads(columns["adapter_target_modules"]) == [
      "k_proj", "o_proj", "q_proj", "v_proj"
  ]
  assert columns["adapter_tensors"] == 2
  assert columns["trainable_parameters"] == 2 * 32 * 64
  assert columns["adapter_bytes"] == len(_weights())
  # The manifest's report.
  assert columns["fit_status"] == "fitted"
  assert columns["stopped_by"] == "records"
  assert columns["fit_rows"] == len(rows)
  assert columns["loss_first"] == FAKE_LOSSES[0]
  assert columns["loss_last"] == FAKE_LOSSES[-1]
  # The curve file.
  points = json.loads(columns["progress"])
  assert [p["loss"] for p in points] == list(FAKE_LOSSES)
  assert columns["loss_min"] == min(FAKE_LOSSES)
  assert columns["model_parameters"] == 1_000_000
  assert json.loads(columns["training"])["gradient_accumulation_steps"] == 8
  assert json.loads(columns["versions"])["runtime"] == fit.plan.spec.runtime
  # A count, never the names: the prompt stays in the manifest.
  assert columns["model_columns"] == len(fit.plan.spec.columns)
  text = json.dumps(columns)
  for name in (column.name for column in fit.plan.spec.columns):
    assert f'"{name}"' not in text


def test_an_adapter_fitted_before_the_curve_was_kept_is_a_row_all_the_same(
    fit, rows):
  _publish(fit, rows, origin=None)
  directory = Path(fit.store.location(fit.plan.spec.store_path()))
  (directory / PROGRESS_NAME).unlink()

  columns = read_fit(
      fit.store, fit.plan.spec, STATUS_CACHED, launch_run_id="later")

  assert columns["telemetry_error"] is None
  assert columns["outcome"] == "reused"
  assert columns["trained_by_launch_run_id"] is None
  assert columns["progress"] is None and columns["loss_min"] is None
  assert columns["model_parameters"] is None
  assert columns["fit_status"] == "fitted"
  assert columns["trainable_parameters"] == 2 * 32 * 64


def test_a_failed_fit_is_a_row_with_its_reason_and_no_adapter(fit):
  path = fit.plan.spec.store_path()
  fit.store.publish_manifest(
      path,
      failed_manifest(fit.plan.spec.key(),
                      "a record is too long").model_dump_json())

  columns = read_fit(fit.store, fit.plan.spec, STATUS_FAILED)

  assert columns["outcome"] == "failed"
  assert columns["fit_status"] == "failed"
  assert columns["fit_reason"] == "a record is too long"
  assert columns.get("adapter_rank") is None
  assert columns["telemetry_error"] is None


def test_a_table_with_nothing_in_the_store_is_a_row_of_its_plan(fit):
  columns = read_fit(fit.store, fit.plan.spec, STATUS_NO_MODEL)

  assert columns["outcome"] == "no_model"
  assert columns["adapter_key"] == fit.plan.spec.key()
  assert columns.get("fit_status") is None
  assert columns["telemetry_error"] is None


def test_a_file_that_cannot_be_read_costs_its_columns_and_is_named(fit, rows):
  _publish(fit, rows)
  directory = Path(fit.store.location(fit.plan.spec.store_path()))
  (directory / PROGRESS_NAME).write_text("{not json")
  (directory / "adapter_model.safetensors").write_bytes(b"nope")

  columns = read_fit(fit.store, fit.plan.spec, STATUS_CACHED)

  assert columns["telemetry_error"] == (
      "progress:JSONDecodeError,weights:ValueError")
  # What could be read is there.
  assert columns["fit_status"] == "fitted"
  assert columns["adapter_rank"] == 32
  assert columns["progress"] is None
  assert columns.get("trainable_parameters") is None


def test_a_store_that_raises_leaves_an_identity_only_row(fit):

  class Broken:

    def read_text(self, path, name):
      raise PermissionError(name)

    def read_head(self, path, name, length):
      raise PermissionError(name)

    def size_of(self, path, name):
      raise PermissionError(name)

  columns = read_fit(Broken(), fit.plan.spec, STATUS_CACHED)

  assert columns["adapter_key"] == fit.plan.spec.key()
  assert columns["outcome"] == "reused"
  assert columns["telemetry_error"] == ("manifest:PermissionError,"
                                        "progress:PermissionError,"
                                        "host:PermissionError")


@pytest.mark.parametrize(
    "status,host,job,launch,outcome",
    [
        (STATUS_FITTED, None, None, None, "trained"),
        (STATUS_NO_MODEL, None, None, None, "no_model"),
        (STATUS_FAILED, None, None, None, "failed"),
        ("something new", None, None, None, "failed"),
        (STATUS_CACHED, None, "job-2", "b", "reused"),
        (STATUS_CACHED, {
            "job_id": "job-1"
        }, "job-2", "b", "reused"),
        # A bundle run again finds what its first attempt published.
        (STATUS_CACHED, {
            "job_id": "job-2"
        }, "job-2", "b", "trained"),
        (STATUS_CACHED, {
            "launch_run_id": "a"
        }, None, "b", "reused"),
        (STATUS_CACHED, {
            "launch_run_id": "b"
        }, None, "b", "trained"),
        # Same launch id, but one side ran on Dataflow and the other did not.
        (STATUS_CACHED, {
            "launch_run_id": "b",
            "job_id": "job-1"
        }, None, "b", "reused"),
    ])
def test_the_outcome_says_whether_this_launch_fitted_the_adapter(
    status, host, job, launch, outcome):
  assert outcome_of(status, host, job_id=job, launch_run_id=launch) == outcome


def test_the_host_document_is_what_the_row_reads_back():
  host = fit_host(
      launch_run_id="b",
      run_id="b-01-orders",
      job_id="job-2",
      generator_version="0.14.0-x-abc1234",
      written_at="2026-12-17T10:00:00+00:00")
  assert set(host) == {
      "host_version", "launch_run_id", "run_id", "job_id", "generator_version",
      "written_at"
  }


def test_the_stage_stamps_the_row_and_holds_every_column(fit, rows):
  status = _publish(fit, rows)
  dofn = BuildAdapterFitRowDoFn(fit.plan.spec, fit.store, _IDENTITY)
  dofn.setup()

  (row,) = list(
      dofn.process({
          "status": status,
          "location": fit.store.location(fit.plan.spec.store_path())
      }))

  assert list(row) == list(ADAPTER_FIT_COLUMNS)
  assert row["run_id"] == "nemo-run" and row["launch_run_id"] == "nemo"
  assert row["engine"] == "b5_nemo_safe_synthesizer"
  assert row["landing_table"] == "demo.land.orders"
  assert row["config_digest"] == "0123456789ab"
  assert row["job_id"] is None and row["generator_version"]
  assert row["created_at"].endswith("+00:00")
  assert row["outcome"] == "trained"
  assert row["adapter_location"].endswith(fit.plan.spec.store_path())
  # Every value is one a JSON load job takes.
  json.dumps(row, allow_nan=False)


def test_a_row_that_cannot_be_built_is_a_warning_and_no_row(
    fit, monkeypatch, caplog):

  def refuse(*_, **__):
    raise RuntimeError("no")

  monkeypatch.setattr(telemetry_dofns, "read_fit", refuse)
  dofn = BuildAdapterFitRowDoFn(fit.plan.spec, fit.store, _IDENTITY)
  with caplog.at_level(logging.WARNING, logger="sdfb.milestone"):
    assert not list(dofn.process({"status": STATUS_FITTED}))

  assert "telemetry_error" in caplog.text
  assert "what=adapter_fit_row" in caplog.text


def test_the_load_is_one_job_and_says_what_it_loaded(monkeypatch, caplog):
  loaded: list[tuple[str, list[dict]]] = []
  monkeypatch.setattr(telemetry_dofns, "_load",
                      lambda table, rows: loaded.append((table, rows)))
  dofn = LoadTelemetryDoFn("p.d.adapter_fits", ADAPTER_FITS_TABLE)
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    assert dofn.process([{"run_id": "a"}, {"run_id": "b"}]) is None
    # A job with no row sends no job.
    assert dofn.process([]) is None

  assert loaded == [("p.d.adapter_fits", [{"run_id": "a"}, {"run_id": "b"}])]
  assert "telemetry_loaded" in caplog.text and "rows=2" in caplog.text


def test_a_load_that_fails_is_a_warning_and_nothing_else(monkeypatch, caplog):

  def refuse(table, rows):
    raise RuntimeError("rateLimitExceeded: too many table updates")

  monkeypatch.setattr(telemetry_dofns, "_load", refuse)
  dofn = LoadTelemetryDoFn("p.d.adapter_fits", ADAPTER_FITS_TABLE)
  with caplog.at_level(logging.WARNING, logger="sdfb.milestone"):
    assert dofn.process([{"run_id": "a"}]) is None

  assert "telemetry_load_error" in caplog.text
  assert "into=adapter_fits" in caplog.text and "rows=1" in caplog.text


def test_a_load_ignores_what_the_table_does_not_know(monkeypatch):
  seen: dict = {}

  class Client:

    def __init__(self):
      pass

  def record(client, rows, table, job_config):
    seen.update(client=client, rows=rows, table=table, config=job_config)

  monkeypatch.setattr(bigquery, "Client", Client)
  monkeypatch.setattr(telemetry_dofns, "load_json_rows", record)

  telemetry_dofns._load("p.d.adapter_fits", [{"run_id": "a"}])

  assert isinstance(seen["client"], Client)
  assert seen["table"] == "p.d.adapter_fits"
  assert seen["config"].write_disposition == "WRITE_APPEND"
  # One odd value must not refuse every row of the job.
  assert seen["config"].ignore_unknown_values is True
  assert seen["config"].max_bad_records == 1
  assert seen["config"].schema in (None, [])


def test_the_manifest_is_the_fits_own_and_no_record_touches_it(fit, rows):
  _publish(fit, rows)
  directory = Path(fit.store.location(fit.plan.spec.store_path()))

  manifest = json.loads((directory / MANIFEST_NAME).read_text())
  # Neither the origin nor the curve is in it: a manifest that stopped
  # validating would be read as no manifest, and the adapter fitted again.
  assert "origin" not in manifest and "points" not in manifest
  assert sorted(p.name for p in directory.iterdir()) == [
      "adapter_config.json", "adapter_model.safetensors", HOST_NAME,
      PROGRESS_NAME, MANIFEST_NAME
  ]
