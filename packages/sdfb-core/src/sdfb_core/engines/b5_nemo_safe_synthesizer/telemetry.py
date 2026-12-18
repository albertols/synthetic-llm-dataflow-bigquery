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
"""What `b5_nemo_safe_synthesizer` tells `adapter_fits` about a fit
(ADR 0056): the columns its spec, its manifest and the two files beside the
manifest answer.

    sdfb_manifest.json       the fit's report, written by the fit (ADR 0054)
    sdfb_fit_progress.json   the loss curve, the trainer's arguments and the
                             parameter counts, written by the fit
    sdfb_fit_host.json       which launch fitted the adapter, written by the
                             fit stage before it publishes

The last two are records beside an adapter, not parts of it: nothing that
serves or replays an adapter reads them, an adapter fitted before they
existed has neither, and the fit's key does not know them.

Design: docs/DESIGN.md §2 Engines; §7 Validation and the dead-letter queue
(ADR 0054, 0056).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any, Final, Protocol

from sdfb_core.engines.b5_nemo_safe_synthesizer.artifact import (
    MANIFEST_NAME,
    AdapterManifest,
    FitSpec,
)
from sdfb_core.telemetry import (
    ADAPTER_CONFIG_NAME,
    ADAPTER_WEIGHTS_NAME,
    OUTCOME_FAILED,
    OUTCOME_NO_MODEL,
    OUTCOME_REUSED,
    OUTCOME_TRAINED,
    SAFETENSORS_HEAD_BYTES,
    adapter_shape,
    json_text,
    loss_min,
    safetensors_header_bytes,
    safetensors_shape,
)

# `sdfb_nemo.fit.PROGRESS_NAME`; a test holds the two equal.
PROGRESS_NAME: Final = "sdfb_fit_progress.json"
HOST_NAME: Final = "sdfb_fit_host.json"
HOST_VERSION: Final = 1

# What the fit stage says of a table (`sdfb_beam.dofns.adapters.STATUS_*`).
_STATUS_FITTED: Final = "fitted"
_STATUS_CACHED: Final = "cached"
_STATUS_NO_MODEL: Final = "no_model"


def fit_host(*, launch_run_id: str | None, run_id: str | None,
             job_id: str | None, generator_version: str | None,
             written_at: str) -> dict[str, Any]:
  """The document the fit stage leaves beside an adapter it publishes."""
  return {
      "host_version": HOST_VERSION,
      "launch_run_id": launch_run_id,
      "run_id": run_id,
      "job_id": job_id,
      "generator_version": generator_version,
      "written_at": written_at,
  }


def outcome_of(status: str, host: Mapping[str, Any] | None, *,
               job_id: str | None, launch_run_id: str | None) -> str:
  """What a job did about a table's adapter, from the fit stage's status.

    A bundle that is run again finds the adapter its first attempt
    published and reports it as found in the store. The file beside the
    adapter says which launch fitted it, so that job still reads `trained`.
    """
  if status == _STATUS_NO_MODEL:
    return OUTCOME_NO_MODEL
  if status == _STATUS_FITTED:
    return OUTCOME_TRAINED
  if status != _STATUS_CACHED:
    return OUTCOME_FAILED
  host = host or {}
  same_job = bool(job_id) and host.get("job_id") == job_id
  same_launch = (not job_id and not host.get("job_id") and
                 bool(launch_run_id) and
                 host.get("launch_run_id") == launch_run_id)
  return OUTCOME_TRAINED if same_job or same_launch else OUTCOME_REUSED


def fit_columns(spec: FitSpec,
                status: str,
                *,
                manifest: AdapterManifest | None = None,
                progress: Mapping[str, Any] | None = None,
                host: Mapping[str, Any] | None = None,
                job_id: str | None = None,
                launch_run_id: str | None = None) -> dict[str, Any]:
  """The `adapter_fits` columns this engine answers for one table.

    ``manifest``, ``progress`` and ``host`` are what the adapter store holds
    for the fit, each None when it holds none. No column name of the table
    and no value of it is among them: the manifest's prompt stays where it
    is, and the columns the model writes are counted.
    """
  host = host or {}
  progress = progress or {}
  columns: dict[str, Any] = {
      "gpu_profile":
          spec.gpu,
      "outcome":
          outcome_of(status, host, job_id=job_id, launch_run_id=launch_run_id),
      "trained_by_job_id":
          host.get("job_id"),
      "trained_by_launch_run_id":
          host.get("launch_run_id"),
      "trained_generator_version":
          host.get("generator_version"),
      "trained_at":
          host.get("written_at"),
      "adapter_key":
          spec.key(),
      "adapter_name":
          spec.adapter_name(),
      "fit_seconds_cap":
          spec.fit_seconds_cap,
      "context_tokens":
          spec.context_tokens or None,
      "model_columns":
          len(spec.columns),
  }
  points = progress.get("points")
  parameters = progress.get("parameters") or {}
  columns.update({
      "model_parameters": parameters.get("total"),
      "loss_min": loss_min(points),
      "progress": json_text(points) if points else None,
      "training": json_text(progress.get("training") or None),
  })
  if manifest is None:
    return columns
  fit = manifest.fit
  columns.update({
      "fit_status": fit.status,
      "fit_reason": fit.reason or None,
      "fit_seconds": fit.seconds,
      "optimizer_steps": fit.optimizer_steps,
      "planned_steps": fit.planned_steps,
      "stopped_by": fit.stopped_by or None,
      "fit_examples": fit.examples,
      "fit_records": fit.records,
      "fit_rows": fit.rows,
      "loss_first": fit.loss_first,
      "loss_last": fit.loss_last,
      "tokens_per_record_mean": fit.tokens_per_record_mean or None,
      "tokens_per_record_max": fit.tokens_per_record_max or None,
      "peak_memory_gb": fit.peak_memory_gb,
      "device": fit.device or None,
      "precision": fit.precision or None,
      "versions": json_text(dict(manifest.versions) or None),
  })
  if manifest.fitted:
    columns.update({
        "records_per_example":
            manifest.records_per_example,
        "context_tokens":
            manifest.context_tokens or columns["context_tokens"],
        "max_tokens":
            manifest.max_tokens or None,
        "extras":
            json_text({
                "base_family": manifest.base_family,
                "temperature": manifest.temperature,
                "top_p": manifest.top_p,
                "repetition_penalty": manifest.repetition_penalty,
            }),
    })
  return columns


class FitFiles(Protocol):
  """The adapter store, as far as a fit's record needs it."""

  def read_text(self, path: str, name: str) -> str | None:
    """The text of the file ``name`` of the adapter at ``path``, or None."""

  def read_head(self, path: str, name: str, length: int) -> bytes | None:
    """The first ``length`` bytes of that file, or None."""

  def size_of(self, path: str, name: str) -> int | None:
    """That file's size in bytes, or None."""


def _weights_shape(store: FitFiles, path: str) -> dict[str, Any]:
  """The adapter columns its weights file answers, from the file's header
    and its size: no weight is read."""
  head = store.read_head(path, ADAPTER_WEIGHTS_NAME, SAFETENSORS_HEAD_BYTES)
  if head is None:
    return {}
  needed = safetensors_header_bytes(head)
  if needed > len(head):
    head = store.read_head(path, ADAPTER_WEIGHTS_NAME, needed) or b""
  return {
      **safetensors_shape(head),
      "adapter_bytes":
          store.size_of(path, ADAPTER_WEIGHTS_NAME),
  }


def read_fit(store: FitFiles,
             spec: FitSpec,
             status: str,
             *,
             job_id: str | None = None,
             launch_run_id: str | None = None) -> dict[str, Any]:
  """The `adapter_fits` columns of one table's fit, read from the adapter
    store: what `fit_columns` answers, and the adapter's shape from its own
    two files.

    Each file is read on its own, so one that is absent or unreadable costs
    its columns and nothing else; `telemetry_error` then names what failed
    and how. Nothing here raises.
    """
  path = spec.store_path()
  errors: list[str] = []

  def gather(what: str, read: Callable[[], Any]) -> Any:
    try:
      return read()
    except Exception as error:  # pylint: disable=broad-exception-caught  # a record of the fit: what cannot be read is left out, and said
      errors.append(f"{what}:{type(error).__name__}")
      return None

  def document(name: str) -> Any:
    text = store.read_text(path, name)
    return json.loads(text) if text else None

  def manifest_of() -> AdapterManifest | None:
    text = store.read_text(path, MANIFEST_NAME)
    return AdapterManifest.model_validate_json(text) if text else None

  manifest = gather("manifest", manifest_of)
  progress = gather("progress", lambda: document(PROGRESS_NAME))
  host = gather("host", lambda: document(HOST_NAME))
  answered = gather(
      "columns", lambda: fit_columns(
          spec,
          status,
          manifest=manifest,
          progress=progress if isinstance(progress, Mapping) else None,
          host=host if isinstance(host, Mapping) else None,
          job_id=job_id,
          launch_run_id=launch_run_id))
  columns: dict[str, Any] = dict(answered) if answered is not None else {
      "adapter_key": spec.key(),
      "adapter_name": spec.adapter_name(),
  }
  if manifest is not None and manifest.fitted:
    config = gather("adapter_config", lambda: document(ADAPTER_CONFIG_NAME))
    if isinstance(config, Mapping):
      columns.update(
          gather("adapter_shape", lambda: adapter_shape(config)) or {})
    columns.update(gather("weights", lambda: _weights_shape(store, path)) or {})
  columns["telemetry_error"] = ",".join(errors) or None
  return columns


__all__ = [
    "HOST_NAME",
    "HOST_VERSION",
    "PROGRESS_NAME",
    "FitFiles",
    "fit_columns",
    "fit_host",
    "outcome_of",
    "read_fit",
]
