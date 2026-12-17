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
"""The fit stage: one fit per adapter key, whoever asks and however often.
"""

# Test module: white-box access is intentional.
# pylint: disable=protected-access

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from sdfb_beam.dofns import adapters as adapters_mod
from sdfb_beam.dofns.adapters import (
    STATUS_CACHED,
    STATUS_FAILED,
    STATUS_FITTED,
    FitAdapterDoFn,
    ModelServerUpError,
)
from sdfb_beam.nemo.fake_trainer import FakeAdapterTrainer
from sdfb_beam.nemo.launch import plan_table
from sdfb_beam.nemo.trainer import UNFITTABLE
from sdfb_core.engines.b5_nemo_safe_synthesizer import (
    MANIFEST_NAME,
    AdapterManifest,
    failed_manifest,
)

from .conftest import orders_config


class _Counting(FakeAdapterTrainer):
  """The fake trainer, counting its fits and keeping what it was given. It
    stands for a trainer that trains, so it is handed the base model."""

  needs_base_model = True

  def __init__(self, statuses=()) -> None:
    self.calls: list[dict] = []
    self.statuses = list(statuses)

  def fit(self, plan, rows, out_dir, *, base_model_dir="", scratch_dir=""):
    self.calls.append({
        "rows": len(rows),
        "base_model_dir": base_model_dir,
        "scratch_dir": scratch_dir,
    })
    status = self.statuses.pop(0) if self.statuses else 0
    if status == 0:
      return super().fit(plan, rows, out_dir)
    if status == UNFITTABLE:
      Path(out_dir).mkdir(parents=True)
      (Path(out_dir) / MANIFEST_NAME).write_text(
          failed_manifest(plan.spec.key(),
                          "a record is too long").model_dump_json())
    return status


def _stage(adapters_root, rows, trainer, **kwargs):
  _, fit = plan_table(
      orders_config(), rows, [], root=adapters_root, client_type="fake")
  dofn = FitAdapterDoFn(fit.plan, rows, fit.store, trainer, **kwargs)
  return dofn, fit


def _run(dofn) -> dict:
  (row,) = list(dofn.process(None))
  return row


def test_the_first_launch_fits_and_the_next_one_reads(adapters_root, rows,
                                                      caplog):
  trainer = _Counting()
  dofn, fit = _stage(adapters_root, rows, trainer)

  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    first = _run(dofn)
    second = _run(dofn)

  assert first["status"] == STATUS_FITTED
  assert second["status"] == STATUS_CACHED
  assert len(trainer.calls) == 1
  assert trainer.calls[0]["rows"] == len(rows)
  assert trainer.calls[0]["base_model_dir"] == "models/tinyllama-test/v1"
  assert first["adapter"] == fit.plan.spec.adapter_name()
  assert first["location"] == fit.store.location(fit.plan.spec.store_path())
  manifest = AdapterManifest.model_validate_json(
      fit.store.read_manifest(fit.plan.spec.store_path()))
  assert manifest.fitted and manifest.fit.rows == len(rows)
  assert "nemo_fit_published" in caplog.text
  assert "nemo_fit_cached" in caplog.text
  # The scratch directory held the training rows: it is gone.
  assert not Path(trainer.calls[0]["scratch_dir"]).parent.exists()


class _Cut(_Counting):
  """A trainer whose fit the time cap ends at 40 of 100 steps."""

  def fit(self, plan, rows, out_dir, *, base_model_dir="", scratch_dir=""):
    status = super().fit(
        plan,
        rows,
        out_dir,
        base_model_dir=base_model_dir,
        scratch_dir=scratch_dir)
    path = Path(out_dir) / MANIFEST_NAME
    manifest = AdapterManifest.model_validate_json(path.read_text())
    cut = manifest.fit.model_copy(
        update={
            "stopped_by": "seconds",
            "optimizer_steps": 40,
            "planned_steps": 100,
            "records": 25000,
        })
    path.write_text(manifest.model_copy(update={"fit": cut}).model_dump_json())
    return status


def test_a_cut_fit_is_said_once_by_the_stage_that_ran_or_found_it(
    adapters_root, rows, caplog):
  """Once a table and job: every worker process that read the manifest
    said it too, 34 lines for five adapters (2026-12-17)."""
  dofn, fit = _stage(adapters_root, rows, _Cut())

  def said() -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if "name=nemo_fit_cut" in r.getMessage()
    ]

  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    assert _run(dofn)["status"] == STATUS_FITTED
    (fresh,) = said()
    caplog.clear()
    assert _run(dofn)["status"] == STATUS_CACHED
    (cached,) = said()

  for line in (fresh, cached):
    assert f"adapter={fit.plan.spec.adapter_name()}" in line
    assert "fit_steps=40" in line and "planned_steps=100" in line
    # 25,000 records x 40 / 100 steps, a tenth to spare.
    assert "fit_records_in_cap=9000" in line


def test_a_fit_that_ended_by_itself_is_not_said_cut(adapters_root, rows,
                                                    caplog):
  dofn, _ = _stage(adapters_root, rows, _Counting())
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    _run(dofn)
    _run(dofn)
  assert "nemo_fit_cut" not in caplog.text


def test_a_table_that_cannot_be_fitted_is_tried_once(adapters_root, rows):
  trainer = _Counting([UNFITTABLE])
  dofn, fit = _stage(adapters_root, rows, trainer)

  assert _run(dofn)["status"] == STATUS_FAILED
  assert _run(dofn)["status"] == STATUS_FAILED

  assert len(trainer.calls) == 1
  manifest = AdapterManifest.model_validate_json(
      fit.store.read_manifest(fit.plan.spec.store_path()))
  assert not manifest.fitted
  assert manifest.fit.reason == "a record is too long"


def test_a_fit_that_dies_is_tried_again_and_then_given_up(
    adapters_root, rows, caplog):
  trainer = _Counting([1, 1, 0])
  dofn, fit = _stage(adapters_root, rows, trainer)

  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    row = _run(dofn)

  # The job goes on without this table's adapter: no raise, nothing stored,
  # so the next launch fits again.
  assert row["status"] == STATUS_FAILED
  assert len(trainer.calls) == adapters_mod._ATTEMPTS == 2
  assert fit.store.read_manifest(fit.plan.spec.store_path()) is None
  assert caplog.text.count("nemo_fit_attempt_failed") == 2
  assert _run(dofn)["status"] == STATUS_FITTED


def test_a_second_attempt_can_succeed(adapters_root, rows):
  trainer = _Counting([1, 0])
  dofn, _ = _stage(adapters_root, rows, trainer)

  assert _run(dofn)["status"] == STATUS_FITTED
  assert len(trainer.calls) == 2


def test_one_fit_at_a_time_on_a_machine(adapters_root, rows, monkeypatch):
  held = adapters_mod._PortMutex("127.0.0.1", adapters_mod.fit_lock_port())
  assert held.try_acquire()
  trainer = _Counting()
  dofn, fit = _stage(adapters_root, rows, trainer)
  waits = []

  def publish_while_waiting(seconds):
    # The process holding the lock finishes this very fit meanwhile.
    waits.append(seconds)
    out = Path(adapters_root).parent / "theirs"
    FakeAdapterTrainer().fit(fit.plan, rows, str(out))
    fit.store.publish(fit.plan.spec.store_path(), str(out))
    held.release()

  monkeypatch.setattr(adapters_mod.time, "sleep", publish_while_waiting)

  assert _run(dofn)["status"] == STATUS_CACHED
  assert waits and not trainer.calls


class _Up:
  status = 200

  def __enter__(self):
    return self

  def __exit__(self, *_):
    return False


def test_a_fit_does_not_start_beside_a_model_server(adapters_root, rows,
                                                    monkeypatch):

  class _Client:
    base_url = "http://127.0.0.1:8000/v1"

  monkeypatch.setattr(adapters_mod, "urlopen", lambda *_a, **_k: _Up())
  trainer = _Counting()
  dofn, _ = _stage(adapters_root, rows, trainer, model_client=_Client())

  with pytest.raises(ModelServerUpError, match="needs the machine's GPU"):
    _run(dofn)

  assert not trainer.calls
  # The lock is released on the way out: the next attempt is not stuck.
  lock = adapters_mod._PortMutex("127.0.0.1", adapters_mod.fit_lock_port())
  assert lock.try_acquire()
  lock.release()


def test_a_client_with_no_server_does_not_stop_a_fit(adapters_root, rows):
  # The fake client has no address; a vLLM client whose server is down
  # answers nothing.
  dofn, _ = _stage(adapters_root, rows, _Counting(), model_client=object())
  assert _run(dofn)["status"] == STATUS_FITTED


def test_the_lock_is_port_8003_unless_the_environment_names_another(
    monkeypatch, private_fit_lock):
  assert adapters_mod.fit_lock_port() == private_fit_lock
  monkeypatch.delenv(adapters_mod.LOCK_PORT_ENV)
  assert adapters_mod.fit_lock_port() == adapters_mod.FIT_LOCK_PORT == 8003


def test_an_error_in_one_tables_fit_does_not_raise(adapters_root, rows, caplog):

  class _Raising(_Counting):

    def fit(self, plan, rows, out_dir, *, base_model_dir="", scratch_dir=""):
      self.calls.append({})
      raise ValueError("amount: Decimal value in a column of another type")

  trainer = _Raising()
  dofn, fit = _stage(adapters_root, rows, trainer)

  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    row = _run(dofn)

  # Every table waits on every fit: this one fails alone, twice, loudly.
  assert row["status"] == STATUS_FAILED
  assert len(trainer.calls) == 2
  assert caplog.text.count("name=nemo_fit_error") == 2
  assert "error=ValueError" in caplog.text
  assert fit.store.read_manifest(fit.plan.spec.store_path()) is None


def test_a_store_that_hiccups_does_not_cost_the_fit(adapters_root, rows,
                                                    monkeypatch):
  trainer = _Counting()
  dofn, fit = _stage(adapters_root, rows, trainer)
  publish, failures = fit.store.publish, [ConnectionError("reset"), None]

  def flaky(path, source_dir):
    error = failures.pop(0) if failures else None
    if error is not None:
      raise error
    publish(path, source_dir)

  monkeypatch.setattr(dofn.store, "publish", flaky)
  monkeypatch.setattr(adapters_mod.time, "sleep", lambda _s: None)

  assert _run(dofn)["status"] == STATUS_FITTED
  assert len(trainer.calls) == 1


def test_a_manifest_nobody_can_read_is_fitted_over(adapters_root, rows, caplog):
  trainer = _Counting()
  dofn, fit = _stage(adapters_root, rows, trainer)
  fit.store.publish_manifest(fit.plan.spec.store_path(), "{ not json")

  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    row = _run(dofn)

  assert row["status"] == STATUS_FITTED and len(trainer.calls) == 1
  assert "nemo_manifest_unreadable" in caplog.text
  assert AdapterManifest.model_validate_json(
      fit.store.read_manifest(fit.plan.spec.store_path())).fitted


def test_a_trainer_that_trains_nothing_pulls_no_weights(adapters_root, rows,
                                                        monkeypatch):
  pulled = []
  monkeypatch.setattr(adapters_mod, "localize_gcs_prefix",
                      lambda uri, local: pulled.append(uri) or local)
  remote = orders_config(model_uri="gs://bucket/synthetic/models/qwen3/x/v1/")
  _, fit = plan_table(remote, rows, [], root=adapters_root, client_type="fake")
  fake = FitAdapterDoFn(fit.plan, rows, fit.store, FakeAdapterTrainer())
  real = _Counting()
  needs = FitAdapterDoFn(fit.plan, rows, fit.store, real)

  assert _run(fake)["status"] == STATUS_FITTED
  assert not pulled
  fit.store.publish_manifest(fit.plan.spec.store_path(), "{ not json")
  assert _run(needs)["status"] == STATUS_FITTED
  assert pulled == ["gs://bucket/synthetic/models/qwen3/x/v1/"]
  assert real.calls[0]["base_model_dir"] == adapters_mod.DEFAULT_LOCAL_MODEL_DIR
