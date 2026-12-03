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
"""Run one of the repository's BigQuery scripts against the local emulators.

    uv run python scripts/local/on_emulators.py \\
        scripts/e2e/source_synthetic_stats_diff.py --project sdfb-local \\
        --source-fqn sdfb-local.nyc_taxi.trips \\
        --landing-fqn sdfb-local.nyc_taxi_synthetic.trips \\
        --out-json runs/local_loop/stats_diff.json

The validation scripts under `scripts/e2e/` build their own clients from
Application Default Credentials. This wrapper installs the emulator shims
(`emulator_shims.install`: loopback only, anonymous credentials) and then
runs the named script as `__main__`, unchanged, with the arguments that
follow it. What the emulator cannot answer fails as it would for any client:
`docs/LOCAL_STACK.md` lists what each validation step does there.

Design: docs/DESIGN.md §1 Architecture (ADR 0047).
"""

from __future__ import annotations

import runpy
import sys
from pathlib import Path

import emulator_shims

REPO = Path(__file__).resolve().parents[2]


def _refresh_nothing(self, request) -> None:  # pylint: disable=unused-argument
  """An anonymous credential has no token to renew; the scripts' "is ADC
    usable" check calls `refresh` and must find that it is."""


def main(argv: list[str] | None = None) -> int:
  """Install the shims, then run `argv[0]` with the rest as its arguments."""
  argv = sys.argv[1:] if argv is None else argv
  if not argv or argv[0] in ("-h", "--help"):
    print(__doc__)
    return 0 if argv else 2
  script = Path(argv[0])
  if not script.is_absolute():
    script = REPO / script
  if not script.is_file():
    print(f"no such script: {argv[0]}", file=sys.stderr)
    return 2
  emulator_shims.install()
  emulator_shims.require_running()
  from google.auth.credentials import AnonymousCredentials  # pylint: disable=import-outside-toplevel
  AnonymousCredentials.refresh = _refresh_nothing
  # The script imports its siblings by bare name, as when run directly.
  sys.path.insert(0, str(script.parent))
  sys.argv = [str(script), *argv[1:]]
  try:
    runpy.run_path(str(script), run_name="__main__")
  except SystemExit as stop:
    code = stop.code
    return code if isinstance(code, int) else (0 if code is None else 1)
  return 0


if __name__ == "__main__":
  sys.exit(main())
