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
"""Fit a table's adapter ONCE, in its own branch, ahead of generation
(ADR 0054).

`b5_nemo_safe_synthesizer` samples rows from a base model through a LoRA
adapter fine-tuned on the table. Fitted in an engine's `setup()`, as a
per-process fit is, the adapter would be trained once per SDK process (one
per vCPU) and differ in each. Here it is one stage per table: one trigger
element, one fit, one adapter in the store under the key of the fit's spec,
and a side input the launch's generation waits on.

What `process` does for its one element:

    no model column       nothing to fit (a table of few rows, or of keys)
    a manifest in store   nothing to fit: an earlier launch, or an earlier
                          attempt of this bundle, left it; a failed one
                          counts, so a fit a retry cannot cure runs once
    otherwise             take the machine's fit lock, look again, fit, and
                          publish the adapter with its manifest last

The fit happens in `process`, not in `setup`: it is the element's work, a
retried bundle finds what the first attempt published, and a `setup` that
takes an hour is what the runner's documentation warns against. It is the
trainer's subprocess that touches the GPU, never this process.

A fit that fails does not raise, whatever failed: the fit itself, the base
model's pull, the store. It emits its row, the launch goes on, and the
table's own generation requests fail for want of an adapter: one table does
not take a batch of ten with it. The one exception is a model server
already answering on this machine, which is the machine's state and not the
table's.

Design: docs/DESIGN.md §2 Engines; §6 Throughput;
§7 Validation and the dead-letter queue
(ADR 0034, 0054, 0056).
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import time
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.request import urlopen

import apache_beam as beam
from sdfb_core.engines.b5_nemo_safe_synthesizer import (
    AdapterManifest,
    FitPlan,
    log_fit_cut,
)
from sdfb_core.engines.b5_nemo_safe_synthesizer.telemetry import (
    HOST_NAME,
    fit_host,
)
from sdfb_core.observability import log_milestone, milestone_scope
from sdfb_core.telemetry import TelemetryIdentity
from sdfb_core.version import generator_version

from sdfb_beam.gcs import localize_gcs_prefix
from sdfb_beam.handlers.vllm_client import DEFAULT_LOCAL_MODEL_DIR, _PortMutex
from sdfb_beam.io.gce_metadata import read_job_id
from sdfb_beam.nemo.store import AdapterStore
from sdfb_beam.nemo.trainer import FITTED, UNFITTABLE

if TYPE_CHECKING:  # pragma: no cover - typing only
  from collections.abc import Iterator

logger = logging.getLogger(__name__)

# One fit at a time on a machine: a worker has one GPU, and the SDK
# containers of a worker share a loopback, not a filesystem (ADR 0034). The
# port is the lock; the environment can name another, for a machine where
# 8003 is taken and for tests, which must not wait on a real fit.
FIT_LOCK_PORT = 8003
LOCK_PORT_ENV = "SDFB_NEMO_FIT_LOCK_PORT"
_LOCK_HOST = "127.0.0.1"
_LOCK_POLL_SECONDS = 5.0
_LOCK_NOTE_SECONDS = 120.0
# A fit that died for a reason a second attempt may not meet again.
_ATTEMPTS = 2
_PUBLISH_TRIES = 3
_PUBLISH_WAIT_SECONDS = 5.0
_MESSAGE_CHARS = 300

STATUS_FITTED = "fitted"
STATUS_CACHED = "cached"
STATUS_FAILED = "failed"
STATUS_NO_MODEL = "no_model"


def fit_lock_port() -> int:
  """The loopback port that is this machine's fit lock."""
  return int(os.environ.get(LOCK_PORT_ENV) or FIT_LOCK_PORT)


class ModelServerUpError(RuntimeError):
  """A model server holds this machine's GPU: a fit cannot share it."""


class FitAdapterDoFn(beam.DoFn):
  """Fit this table's adapter unless the store already holds it; emit one
    row that says which."""

  def __init__(
      self,
      plan: FitPlan,
      rows: list[dict],
      store: AdapterStore,
      trainer,
      *,
      model_client: Any = None,
      log_table_prefix: str = "",
      scratch_root: str = "",
      origin: TelemetryIdentity | None = None,
  ) -> None:
    """Configure the stage; nothing is read or fitted here.

        Args:
            plan: the table's fit as the launcher planned it. Its key is the
                one the launch gave the model server and the engines, so it
                is carried here and not planned again.
            rows: the reference sample the adapter is fitted on.
            store: where adapters are kept.
            trainer: what fits one: `SubprocessTrainer` (NeMo Safe
                Synthesizer in a process of its own), or the fake.
            model_client: the launch's model client, only asked where its
                server listens: a fit does not run beside a live server.
            log_table_prefix: the table's name in a multi-table launch's log.
            scratch_root: where the fit's scratch directory is made (the
                machine's temporary directory when empty).
            origin: this table's run as the launcher knows it. A fit this
                stage publishes then carries, beside its adapter, which
                launch fitted it (ADR 0056); none is written without it.
        """
    super().__init__()
    self.plan = plan
    self.rows = rows
    self.store = store
    self.trainer = trainer
    self.model_client = model_client
    self.log_table_prefix = log_table_prefix
    self.scratch_root = scratch_root
    self.origin = origin

  def _scope(self):
    prefix = self.log_table_prefix
    return milestone_scope(prefix) if prefix else nullcontext()

  # pylint: disable-next=arguments-renamed  # Beam passes the element positionally
  def process(self, element) -> Iterator[dict]:
    del element  # the single trigger element carries no data
    with self._scope():
      yield self._fit()

  def _fit(self) -> dict:
    plan = self.plan
    table = plan.spec.table
    row = {
        "table": table,
        "key": plan.spec.key(),
        "adapter": plan.spec.adapter_name(),
        "location": self.store.location(plan.spec.store_path()),
    }
    if not plan.columns:
      log_milestone("nemo_fit_skipped", table=table, reason="no model column")
      return {**row, "status": STATUS_NO_MODEL}
    held = self._stored(plan)
    if held is not None:
      return {**row, "status": held}
    lock = _PortMutex(_LOCK_HOST, fit_lock_port())
    self._acquire(lock, table)
    try:
      # Another process of this machine may have fitted it meanwhile.
      held = self._stored(plan)
      if held is not None:
        return {**row, "status": held}
      return {**row, "status": self._train(plan)}
    finally:
      lock.release()

  def _stored(self, plan: FitPlan) -> str | None:
    """`cached` or `failed` when the store holds this fit's manifest."""
    text = self.store.read_manifest(plan.spec.store_path())
    if not text:
      return None
    try:
      manifest = AdapterManifest.model_validate_json(text)
    except ValueError as error:
      # A manifest nobody can read is no manifest: the table is fitted
      # again and the adapter written over it.
      log_milestone(
          "nemo_manifest_unreadable",
          level=logging.WARNING,
          table=plan.spec.table,
          key=plan.spec.key(),
          error=type(error).__name__,
          location=self.store.location(plan.spec.store_path()),
      )
      return None
    log_milestone(
        "nemo_fit_cached",
        table=plan.spec.table,
        key=plan.spec.key(),
        status=manifest.fit.status,
        reason=manifest.fit.reason,
        location=self.store.location(plan.spec.store_path()),
    )
    log_fit_cut(plan.spec.table, manifest)
    return STATUS_CACHED if manifest.fitted else STATUS_FAILED

  def _say_if_cut(self, plan: FitPlan) -> None:
    """`nemo_fit_cut` for the fit this stage just published, read back
        from the store as every worker will read it."""
    try:
      text = self.store.read_manifest(plan.spec.store_path())
      if text:
        log_fit_cut(plan.spec.table, AdapterManifest.model_validate_json(text))
    except Exception:  # pylint: disable=broad-exception-caught
      pass  # a note about the fit, never a reason to lose it

  @staticmethod
  def _acquire(lock: _PortMutex, table: str) -> None:
    waited = noted = 0.0
    while not lock.try_acquire():
      time.sleep(_LOCK_POLL_SECONDS)
      waited += _LOCK_POLL_SECONDS
      if waited - noted >= _LOCK_NOTE_SECONDS:
        noted = waited
        log_milestone(
            "nemo_fit_waiting",
            table=table,
            seconds=round(waited),
            note="another table is being fitted on this machine",
        )

  def _train(self, plan: FitPlan) -> str:
    # The one thing this stage raises for: it is this machine's state, not
    # the table's, and on a worker nothing starts a server before the gate.
    self._refuse_beside_a_server()
    for attempt in range(1, _ATTEMPTS + 1):
      scratch = tempfile.mkdtemp(
          prefix="sdfb-nemo-", dir=self.scratch_root or None)
      started = time.monotonic()
      try:
        status = self._attempt(plan, Path(scratch))
        if status is not None:
          log_milestone(
              "nemo_fit_published",
              table=plan.spec.table,
              key=plan.spec.key(),
              status=status,
              seconds=round(time.monotonic() - started, 1),
              location=self.store.location(plan.spec.store_path()),
          )
          self._say_if_cut(plan)
          return status
      except Exception as error:  # pylint: disable=broad-exception-caught
        # One table's fit must not take the job with it (ADR 0054 D8):
        # every table waits on every fit. The words are this code's own
        # (a column and a type, a path, what to install), never a value.
        log_milestone(
            "nemo_fit_error",
            level=logging.ERROR,
            table=plan.spec.table,
            key=plan.spec.key(),
            error=type(error).__name__,
            message=str(error)[:_MESSAGE_CHARS],
        )
      finally:
        # The scratch directory held the training rows.
        shutil.rmtree(scratch, ignore_errors=True)
      log_milestone(
          "nemo_fit_attempt_failed",
          level=logging.WARNING,
          table=plan.spec.table,
          key=plan.spec.key(),
          attempt=attempt,
          of=_ATTEMPTS,
      )
    # Nothing is stored: the next launch tries again. This one goes on
    # without the table's adapter.
    return STATUS_FAILED

  def _attempt(self, plan: FitPlan, scratch: Path) -> str | None:
    """One fit and its publication: `fitted`, `failed` (a manifest that
        says why is stored), or None when the fit died and left nothing."""
    out_dir = str(scratch / "adapter")
    needs_model = getattr(self.trainer, "needs_base_model", True)
    status = self.trainer.fit(
        plan,
        self.rows,
        out_dir,
        base_model_dir=self._base_model() if needs_model else "",
        scratch_dir=str(scratch / "work"))
    if status not in (FITTED, UNFITTABLE):
      return None
    self._write_host(Path(out_dir))
    # The fit is the expensive part: a store that hiccups is asked again
    # before the adapter is given up.
    for tries_left in reversed(range(_PUBLISH_TRIES)):
      try:
        self.store.publish(plan.spec.store_path(), out_dir)
        break
      except Exception:  # pylint: disable=broad-exception-caught
        if not tries_left:
          raise
        time.sleep(_PUBLISH_WAIT_SECONDS)
    return STATUS_FITTED if status == FITTED else STATUS_FAILED

  def _write_host(self, out_dir: Path) -> None:
    """Leave beside the adapter which launch fitted it (ADR 0056): a file
        `store.publish` carries with the rest, read by whoever lists the
        adapter's jobs. The manifest is the fit's own and is not touched;
        a file that cannot be written is a note lost, never a fit."""
    origin = self.origin
    if origin is None:
      return
    try:
      job_id = read_job_id()[0] if origin.read_job_id else None
      host = fit_host(
          launch_run_id=origin.launch_run_id,
          run_id=origin.run_id,
          job_id=job_id,
          generator_version=generator_version(),
          written_at=datetime.now(tz=UTC).isoformat())
      (out_dir / HOST_NAME).write_text(json.dumps(host), encoding="utf-8")
    except Exception as error:  # pylint: disable=broad-exception-caught
      log_milestone(
          "telemetry_error",
          level=logging.WARNING,
          what="fit_host",
          table=self.plan.spec.table,
          error=type(error).__name__,
      )

  def _base_model(self) -> str:
    """The base model's directory on this machine: where the model client
        pulls it too, so the server that follows finds it there."""
    model_uri = self.plan.spec.base_model
    if model_uri.startswith("gs://"):
      return localize_gcs_prefix(model_uri, DEFAULT_LOCAL_MODEL_DIR)
    return model_uri

  def _refuse_beside_a_server(self) -> None:
    base_url = getattr(self.model_client, "base_url", "")
    if not base_url:
      return
    try:
      with urlopen(f"{base_url}/models", timeout=2) as response:
        up = response.status == 200  # noqa: PLR2004
    except Exception:  # pylint: disable=broad-exception-caught
      return
    if up:
      raise ModelServerUpError(
          f"a model server is answering at {base_url}: a fit needs the "
          "machine's GPU to itself. Stop the server (on the local stack, "
          "the one `scripts/local/stack.sh llm` started) and launch again.")


__all__ = [
    "FIT_LOCK_PORT",
    "LOCK_PORT_ENV",
    "STATUS_CACHED",
    "STATUS_FAILED",
    "STATUS_FITTED",
    "STATUS_NO_MODEL",
    "FitAdapterDoFn",
    "ModelServerUpError",
    "fit_lock_port",
]
