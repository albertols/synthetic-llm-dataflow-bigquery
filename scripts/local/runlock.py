#!/usr/bin/env python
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
"""One measurement at a time on this machine.

The local stack is one BigQuery emulator, one GCS emulator and one model
server. Two launches at once write the same landing tables, and a `--fresh`
run resets the stack under whatever else is running. Several checkouts of
the repository (git worktrees, one per branch being compared) share that one
stack, so the lock is a file outside every checkout:

    with runlock.held("loop sweep --table trips"):
      ...                      # waits its turn; says who it waits for

A process that holds the lock exports `SDFB_RUN_LOCK_HELD`, so the steps it
starts (`loop.py` starts `run_local.py`) do not wait for their own parent.
The lock is advisory (`flock`): it orders the tools that take it, and is
released by the kernel when its holder exits, however it exits.

Design: docs/DESIGN.md §1 Architecture (ADR 0047).
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import sys
import time
from collections.abc import Iterator
from pathlib import Path

LOCK = Path.home() / ".cache" / "sdfb-local" / "run.lock"
HELD = "SDFB_RUN_LOCK_HELD"
POLL_S = 5.0


def holder(path: Path = LOCK) -> str:
  """What the lock's holder wrote about itself, for the one who waits."""
  try:
    return path.read_text(encoding="utf-8").strip() or "another run"
  except OSError:
    return "another run"


@contextlib.contextmanager
def held(what: str,
         path: Path = LOCK,
         poll_s: float = POLL_S) -> Iterator[float]:
  """Hold the machine's run lock for the block; yields the seconds waited.

    A no-op inside a process tree that already holds it. Waiting is said
    once on stderr, with the holder's own description.
    """
  if os.environ.get(HELD):
    yield 0.0
    return
  path.parent.mkdir(parents=True, exist_ok=True)
  started = time.monotonic()
  # Opened for append: a waiter must not truncate the holder's description.
  with path.open("a+", encoding="utf-8") as handle:
    said = False
    while True:
      try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        break
      except BlockingIOError:
        if not said:
          print(
              f"waiting for the local stack: {holder(path)}",
              file=sys.stderr,
              flush=True)
          said = True
        time.sleep(poll_s)
    handle.seek(0)
    handle.truncate()
    since = time.strftime("%H:%M:%SZ", time.gmtime())
    handle.write(f"pid {os.getpid()} since {since}: {what}\n")
    handle.flush()
    os.environ[HELD] = "1"
    try:
      yield time.monotonic() - started
    finally:
      os.environ.pop(HELD, None)
      handle.seek(0)
      handle.truncate()
      fcntl.flock(handle, fcntl.LOCK_UN)
