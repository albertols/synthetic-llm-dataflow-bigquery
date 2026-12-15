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
                     milestones here; NeMo's own output stays in a file in
                     the fit's scratch directory, which holds the training
                     rows and is removed with them, since that output may
                     quote the data
    the lifetime     its own process group, ended with this call, the fit's
                     children included; the fit ends itself when this
                     process dies; a wall-clock bound above the fit's own
                     cap; and a bound on its silence, since a fit that says
                     nothing for ten minutes is standing still
    the stop         a fit ended here writes where its threads were (frames,
                     no value) to a file this module reads into the log

Design: docs/DESIGN.md §3 Serving
(ADR 0055).
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import os
import re
import signal
import subprocess
import threading
import time
from pathlib import Path

from sdfb_core.compatibility.facts import checkpoint_facts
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
# A fit that prints nothing for this long is standing still, and is ended:
# while it trains it says where it is every `heartbeat_seconds`, inside an
# optimizer step too, and NeMo logs its own stages before that. The first
# hang seen held a GPU for the whole wall-clock bound (2026-12-11).
_SILENCE_SECONDS = 600.0
_POLL_SECONDS = 5.0
# A fit asked to stop gets this long before it is killed; the thread
# reading its output gets this long to see the pipe close.
_TERM_GRACE_S = 20
_READER_GRACE_S = 30
# The innermost frames named of a fit that was stopped.
_FRAMES = 6
_FRAME = re.compile(
    r'^\s+File "(?P<file>.+)", line (?P<line>\d+) in (?P<name>.+)$')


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

  # The fit stage pulls the base model to this machine before calling `fit`.
  needs_base_model = True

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
    stacks_path = scratch / "stacks.txt"
    job_path.write_text(
        json.dumps({
            "key": plan.spec.key(),
            "spec": _served_spec(plan, base_model_dir),
            "rows_path": str(rows_path),
            # The fit runs in its scratch directory: a model named
            # relative to this process's (a checkout's `models/...`) is
            # resolved here.
            "base_model_dir": str(Path(base_model_dir).resolve()),
            "out_dir": str(Path(out_dir).resolve()),
            "work_dir": str(scratch / "nemo"),
            "device": self.device,
            "heartbeat_seconds": self.heartbeat_seconds,
            "stacks_path": str(stacks_path),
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
    process = subprocess.Popen(  # pylint: disable=consider-using-with
        [python, "-m", "sdfb_nemo.train", "--job",
         str(job_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=environment,
        cwd=str(scratch),
        start_new_session=True,
    )
    # The output is read on a thread of its own: a process the fit started
    # can outlive it and keep the pipe open, and a read to end-of-file on
    # this thread would then never return. The thread runs in this one's
    # context, so its milestones keep the table's scope.
    heard = [started]  # when the fit last printed a line
    reader = threading.Thread(
        target=contextvars.copy_context().run,
        args=(self._follow, process.stdout, log_path, heard),
        name="nemo-fit-output",
        daemon=True)
    reader.start()
    timed_out = silent = False
    try:
      while not (timed_out or silent):
        try:
          process.wait(timeout=_POLL_SECONDS)
          break
        except subprocess.TimeoutExpired:
          now = time.monotonic()
          timed_out = now - started >= bound
          silent = now - heard[0] >= _SILENCE_SECONDS
    finally:
      # Whatever is left of the fit's group ends here: the fit itself when
      # it outlived its bound, and any process it left behind.
      _end_group(process)
      reader.join(timeout=_READER_GRACE_S)
      if process.stdout is not None:
        process.stdout.close()
    status = process.returncode
    seconds = round(time.monotonic() - started, 1)
    if status not in (FITTED, UNFITTABLE):
      # The fit's own output stays in its scratch directory, which holds the
      # training rows and is removed with them: what it printed is NeMo's
      # and may quote the data. Its `nemo_fit_error` event, forwarded above,
      # says where it failed.
      log_milestone(
          "nemo_fit_failed",
          level=logging.ERROR,
          table=plan.spec.table,
          key=plan.spec.key(),
          status=status,
          seconds=seconds,
          timed_out=timed_out,
          silent=silent,
          where=_stopped_at(stacks_path),
      )
    return status

  @staticmethod
  def _follow(stream, log_path: Path, heard: list[float]) -> None:
    """Read the fit's output to its end: its own events become
        milestones, everything goes to ``log_path`` and nowhere else."""
    with log_path.open("w", encoding="utf-8") as log:
      for line in stream:
        heard[0] = time.monotonic()
        log.write(line)
        event = _own_event(line.rstrip("\n"))
        if event is None:
          continue
        name = str(event.pop("event"))
        level = logging.ERROR if name.endswith(
            ("_error", "_unfittable")) else logging.INFO
        log_milestone(name, level=level, **event)


def _served_spec(plan: FitPlan, base_model_dir: str) -> dict:
  """``plan``'s spec as the fit is told it: its context never above the one
    the model server will start with (ADR 0055).

    The server caps `serving.vllm_max_model_len` at the checkpoint's own
    context, tokenizer included; NeMo reads the checkpoint's position limit
    alone. Handing the fit the server's number keeps the two the same for
    every checkpoint, so a completion is never longer than its server
    takes. The adapter's key is the spec's own (`FitSpec.key`), which this
    does not touch: an adapter fitted before is found again.
    """
  spec = plan.spec.model_dump(mode="json")
  facts = checkpoint_facts(base_model_dir)
  native = facts.context if facts is not None else None
  requested = plan.spec.context_tokens
  if native is None or (requested and requested <= native):
    return spec
  if requested:
    log_milestone(
        "nemo_fit_context_capped",
        level=logging.WARNING,
        table=plan.spec.table,
        requested=requested,
        native=native,
        note="the base model's own context is shorter than "
        "serving.vllm_max_model_len: the fit trains inside the model's, and "
        "the server starts with it",
    )
  return {**spec, "context_tokens": native}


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


def _stopped_at(stacks: Path) -> str:
  """Where a fit that was stopped, or died of a fault, was: the innermost
    frames of the thread that took the signal, as `file:line:function`.

    Empty when the fit wrote nothing (it ended by itself, or was killed
    before it could). File names, lines and function names only.
    """
  try:
    text = stacks.read_text(encoding="utf-8", errors="replace")
  except OSError:
    return ""
  frames: list[str] = []
  for line in text.rpartition("Current thread")[2].splitlines()[1:]:
    match = _FRAME.match(line)
    if match is None:
      break
    file, number, function = match.group("file", "line", "name")
    frames.append(f"{Path(file).name}:{number}:{function}")
    if len(frames) == _FRAMES:
      break
  return " < ".join(frames)


def _end_group(process: subprocess.Popen) -> None:
  """End the fit's process group: the fit, when it is still running (it is
    asked first, then killed), and any process it started that outlived it.

    The fit leads a session of its own, so its pid names the group. A group
    with no member left is simply not found.
    """
  if process.poll() is None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
      os.killpg(process.pid, signal.SIGTERM)
    with contextlib.suppress(subprocess.TimeoutExpired):
      process.wait(timeout=_TERM_GRACE_S)
  with contextlib.suppress(ProcessLookupError, PermissionError):
    os.killpg(process.pid, signal.SIGKILL)
  process.wait()


__all__ = [
    "FITTED",
    "PYTHON_ENV",
    "UNFITTABLE",
    "NemoRuntimeMissingError",
    "SubprocessTrainer",
    "runtime_python",
]
