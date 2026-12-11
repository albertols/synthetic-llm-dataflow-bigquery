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
"""`python -m sdfb_nemo.train --job job.json`: fit one table.

The generator's fit stage runs this in a process of its own, with this
project's interpreter (`SDFB_NEMO_PYTHON` on a worker,
`packages/sdfb-nemo/.venv` in a checkout). Its exit status is the answer:

    0   fitted: the adapter and its manifest are in the job's `out_dir`
    2   this table cannot be fitted as asked, and a retry would not change
        it (a record longer than the context, a base model of no known
        family, the accelerator's memory): a manifest with
        `fit.status = failed` is in `out_dir`, so the stage does not train
        again
    1   anything else (a missing file, a killed process): nothing is left,
        and a retry may succeed

Lines on stdout that are JSON objects with an `event` named `nemo_fit_*`
are this package's: the caller turns them into its own log entries. The
rest of the output is NeMo Safe Synthesizer's and stays on the machine. An
error's event carries its type and the frames it passed through, and its
message only when this package raised it: another library's may quote the
data. A fit that is asked to stop, or dies of a fault, writes where each of
its threads was to the job's `stacks_path`: frames again, and no value.

Design: docs/DESIGN.md §2 Engines
(ADR 0054).
"""

from __future__ import annotations

import argparse
import faulthandler
import json
import os
import signal
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import TextIO

from sdfb_nemo import guards

FITTED = 0
FAILED = 1
UNFITTABLE = 2
_PARENT_POLL_SECONDS = 5.0
# The innermost frames an error's event names.
_FRAMES = 6
# The file `say_where_it_stops` writes to: open for the life of the process.
_STACKS: list[TextIO] = []


def _end_with_parent() -> None:
  """End this process and what it started once its caller is gone.

    A worker whose SDK process is killed must not leave a fit holding the
    GPU. The caller starts the fit in a session of its own, so the group is
    this fit and its children only.
    """
  parent = os.getppid()

  def watch() -> None:
    while os.getppid() == parent:
      time.sleep(_PARENT_POLL_SECONDS)
    if os.getpgrp() == os.getpid():
      os.killpg(0, signal.SIGKILL)
    os._exit(FAILED)  # pylint: disable=protected-access

  threading.Thread(target=watch, name="parent-watch", daemon=True).start()


def say_where_it_stops(path: Path) -> None:
  """Have this process write where each of its threads is, to ``path``, when
    it is asked to stop (SIGTERM) or dies of a fault.

    A fit that hangs is ended by its caller, and without this nothing says
    where it was: the first one seen stood still for forty-five minutes
    between its plan and its first step (2026-12-11). The handler is the
    interpreter's own, so it runs while the main thread is inside a library
    call; it writes file names, lines and function names, and the process
    then ends as it would have.
    """
  handle = path.open("w", encoding="utf-8")
  _STACKS.append(handle)
  faulthandler.enable(file=handle, all_threads=True)
  faulthandler.register(
      signal.SIGTERM, file=handle, all_threads=True, chain=True)


def _where(error: BaseException) -> dict[str, str]:
  """What may leave the machine about an error: its type and the frames it
    passed through, and its words only when this package raised it.

    NeMo's, pandas' or torch's message can quote a value of the table; a
    file name, a line and a function name cannot. The whole traceback is on
    stderr, which stays in the fit's scratch directory.
    """
  frames = traceback.extract_tb(error.__traceback__)
  trail = " < ".join(f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}"
                     for frame in reversed(frames[-_FRAMES:]))
  ours = bool(frames) and f"{os.sep}sdfb_nemo{os.sep}" in frames[-1].filename
  return {
      "error": type(error).__name__,
      "frames": trail,
      "message": str(error) if ours else "",
  }


def main(argv: list[str] | None = None) -> int:
  parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
  parser.add_argument("--job", required=True, type=Path)
  args = parser.parse_args(argv)
  job = json.loads(args.job.read_text(encoding="utf-8"))
  _end_with_parent()
  if job.get("stacks_path"):
    say_where_it_stops(Path(job["stacks_path"]))
  # Before the imports below, which on a cold worker read gigabytes from
  # the image and print nothing: the caller's log says the process is up,
  # and its watch on the fit's silence starts from here.
  print(json.dumps({"event": "nemo_fit_start", "key": job["key"]}), flush=True)

  # Before NeMo Safe Synthesizer, or anything of Hugging Face's, is imported.
  guards.apply()
  from nemo_safe_synthesizer import errors as nemo_errors  # pylint: disable=import-outside-toplevel

  from sdfb_nemo import fit as fitting  # pylint: disable=import-outside-toplevel
  from sdfb_nemo.backend import say  # pylint: disable=import-outside-toplevel

  # What NeMo raises for an input it will never accept.
  unfittable = (fitting.UnfittableError, nemo_errors.DataError,
                nemo_errors.ParameterError, nemo_errors.GenerationError)
  try:
    fitting.fit(job)
  except unfittable as error:
    # The words of this package's own refusals hold token counts and
    # setting names, never a value. NeMo's may quote the data, so only the
    # kind of error leaves the machine; its text is on stderr, here.
    own = isinstance(error, fitting.UnfittableError)
    reason = str(error) if own else (
        f"NeMo Safe Synthesizer refused the table ({type(error).__name__}); "
        "the fit's own output on the worker says why")
    traceback.print_exc()
    out_dir = Path(job["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / fitting.MANIFEST_NAME).write_text(
        json.dumps(fitting.failed_manifest(job["key"], reason), indent=1),
        encoding="utf-8")
    say("nemo_fit_unfittable", key=job["key"], reason=reason)
    return UNFITTABLE
  except Exception as error:  # pylint: disable=broad-exception-caught
    traceback.print_exc()
    if "out of memory" in str(error).lower():
      # The same table on the same GPU runs out again: the settings must
      # change, and they are part of the key, so the next launch fits anew.
      reason = (
          "the fit ran out of accelerator memory: lower "
          "nemo.records_per_example or serving.vllm_max_model_len, or fit "
          "on a larger GPU")
      out_dir = Path(job["out_dir"])
      out_dir.mkdir(parents=True, exist_ok=True)
      for left in out_dir.iterdir():
        left.unlink()
      (out_dir / fitting.MANIFEST_NAME).write_text(
          json.dumps(fitting.failed_manifest(job["key"], reason), indent=1),
          encoding="utf-8")
      say("nemo_fit_unfittable", key=job["key"], reason=reason)
      return UNFITTABLE
    say("nemo_fit_error", key=job["key"], **_where(error))
    return FAILED
  return FITTED


if __name__ == "__main__":
  sys.exit(main())
