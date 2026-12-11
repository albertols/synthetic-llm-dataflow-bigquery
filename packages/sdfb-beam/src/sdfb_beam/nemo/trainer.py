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
"""One table's fit as a process of its own, in the NeMo environment.

NeMo Safe Synthesizer cannot be imported by a worker: it pins another
pandas, torch and transformers than this workspace, it replaces the root
logger's handlers, and a CUDA context opened in the SDK harness is never
released. So the fit is `python -m sdfb_nemo.train --job job.json`, run with
the interpreter of `packages/sdfb-nemo` (`SDFB_NEMO_PYTHON` in the worker
image, that project's `.venv` in a checkout), and this module is its caller:

    the job file     the fit's spec, the training rows as JSON lines, where
                     the base model is and where to write
    the environment  the caller's, without PYTHONPATH: the workspace's own
                     packages must not shadow the NeMo environment's
    the log          the lines the fit marks as its own (`nemo_fit_*`) become
                     milestones here; NeMo's own output stays in a file on
                     the machine, and its tail is logged only when a fit dies
    the lifetime     its own process group, ended with this call; the fit
                     ends itself when this process dies; and a wall-clock
                     bound above the fit's own cap
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import signal
import subprocess
import threading
import time
from collections import deque
from pathlib import Path

from sdfb_core.engines.b5_nemo_safe_synthesizer import FitPlan, encode_rows
from sdfb_core.observability import log_milestone

logger = logging.getLogger(__name__)

PYTHON_ENV = "SDFB_NEMO_PYTHON"
# The fit's exit statuses (`sdfb_nemo.train`).
FITTED = 0
UNFITTABLE = 2
_OWN_EVENTS = "nemo_fit"
# Beyond the fit's own cap: loading the base model, tokenising, saving.
_SETUP_SECONDS = 1800
_TAIL_LINES = 40


class NemoRuntimeMissingError(RuntimeError):
  """This machine has no NeMo environment to fit with."""


def runtime_python() -> str:
  """The interpreter of the NeMo environment on this machine.

    Raises:
      NemoRuntimeMissingError: neither `SDFB_NEMO_PYTHON` nor a checkout's
        `packages/sdfb-nemo/.venv` holds one.
    """
  named = os.environ.get(PYTHON_ENV, "")
  # .../packages/sdfb-beam/src/sdfb_beam/nemo/trainer.py -> the repository
  checkout = (
      Path(__file__).resolve().parents[5] / "packages" / "sdfb-nemo" / ".venv" /
      "bin" / "python")
  for candidate in (named, str(checkout)):
    if candidate and Path(candidate).is_file():
      return candidate
  named = named or "not set"
  raise NemoRuntimeMissingError(
      "b5_nemo_safe_synthesizer needs the NeMo Safe Synthesizer environment "
      f"to fit a table: ${PYTHON_ENV} is {named} and {checkout} does not "
      "exist. On Dataflow, launch with the worker image built from "
      "docker/nemo/Dockerfile; in a checkout, run "
      "`uv sync --project packages/sdfb-nemo`.")


class SubprocessTrainer:
  """Fits one table by running `sdfb_nemo.train` and waiting for it."""

  def __init__(self,
               *,
               device: str = "auto",
               heartbeat_seconds: float = 30.0) -> None:
    self.device = device
    self.heartbeat_seconds = heartbeat_seconds

  def fit(
      self,
      plan: FitPlan,
      rows: list[dict],
      out_dir: str,
      *,
      base_model_dir: str,
      scratch_dir: str,
  ) -> int:
    """Fit ``plan`` on ``rows``; return the fit's exit status.

        `FITTED`: ``out_dir`` holds the adapter and its manifest.
        `UNFITTABLE`: ``out_dir`` holds a manifest that says why, and a
        retry would not change it. Anything else: nothing was left.
        """
    python = runtime_python()
    scratch = Path(scratch_dir)
    scratch.mkdir(parents=True, exist_ok=True)
    rows_path = scratch / "rows.jsonl"
    rows_path.write_text(
        "\n".join(encode_rows(rows, plan.columns)), encoding="utf-8")
    job_path = scratch / "job.json"
    job_path.write_text(
        json.dumps({
            "key": plan.spec.key(),
            "spec": plan.spec.model_dump(mode="json"),
            "rows_path": str(rows_path),
            # The fit runs in its scratch directory: a model named
            # relative to this process's (a checkout's `models/...`) is
            # resolved here.
            "base_model_dir": str(Path(base_model_dir).resolve()),
            "out_dir": str(Path(out_dir).resolve()),
            "work_dir": str(scratch / "nemo"),
            "device": self.device,
            "heartbeat_seconds": self.heartbeat_seconds,
        }),
        encoding="utf-8")
    environment = {
        name: value
        for name, value in os.environ.items()
        if name not in {"PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"}
    }
    environment["PYTHONNOUSERSITE"] = "1"
    environment["PYTHONUNBUFFERED"] = "1"
    log_path = scratch / "fit.log"
    bound = plan.spec.fit_seconds_cap + _SETUP_SECONDS
    started = time.monotonic()
    # Its own session, so the whole group can be ended; the fit itself
    # watches for this process's death (`sdfb_nemo.train`).
    with subprocess.Popen(
        [python, "-m", "sdfb_nemo.train", "--job",
         str(job_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=environment,
        cwd=str(scratch),
        start_new_session=True,
    ) as process:
      timer = threading.Timer(bound, _kill_group, args=(process,))
      timer.daemon = True
      timer.start()
      try:
        tail = self._follow(process, log_path)
        status = process.wait()
      finally:
        timer.cancel()
        _kill_group(process)
    seconds = round(time.monotonic() - started, 1)
    if status not in (FITTED, UNFITTABLE):
      log_milestone(
          "nemo_fit_failed",
          level=logging.ERROR,
          table=plan.spec.table,
          key=plan.spec.key(),
          status=status,
          seconds=seconds,
          timed_out=seconds >= bound,
      )
      logger.error("The fit's last lines (%s):\n%s", log_path, "\n".join(tail))
    return status

  @staticmethod
  def _follow(process: subprocess.Popen, log_path: Path) -> list[str]:
    """Read the fit's output to its end: its own events become
        milestones, everything goes to ``log_path``, the tail is returned."""
    tail: deque[str] = deque(maxlen=_TAIL_LINES)
    assert process.stdout is not None
    with log_path.open("w", encoding="utf-8") as log:
      for line in process.stdout:
        log.write(line)
        text = line.rstrip("\n")
        event = _own_event(text)
        if event is None:
          tail.append(text)
          continue
        name = str(event.pop("event"))
        level = logging.ERROR if name.endswith(
            ("_error", "_unfittable")) else logging.INFO
        log_milestone(name, level=level, **event)
    return list(tail)


def _own_event(line: str) -> dict | None:
  if not line.startswith("{"):
    return None
  try:
    parsed = json.loads(line)
  except ValueError:
    return None
  if isinstance(parsed, dict) and str(parsed.get("event",
                                                 "")).startswith(_OWN_EVENTS):
    return parsed
  return None


def _kill_group(process: subprocess.Popen) -> None:
  """End the fit and everything it started, if it is still there."""
  if process.poll() is not None:
    return
  try:
    os.killpg(process.pid, signal.SIGTERM)
  except ProcessLookupError:
    return
  try:
    process.wait(timeout=20)
  except subprocess.TimeoutExpired:
    with contextlib.suppress(ProcessLookupError):
      os.killpg(process.pid, signal.SIGKILL)


__all__ = [
    "FITTED",
    "PYTHON_ENV",
    "UNFITTABLE",
    "NemoRuntimeMissingError",
    "SubprocessTrainer",
    "runtime_python",
]
