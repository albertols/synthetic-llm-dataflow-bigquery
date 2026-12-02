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
"""Run the CI workflow's gates on this machine, each with its own exit status.

    uv run python scripts/ci/run_gates.py              # every gate of ci.yml
    uv run python scripts/ci/run_gates.py --list
    uv run python scripts/ci/run_gates.py --only pylint --only ruff
    uv run python scripts/ci/run_gates.py --skip terraform

The gates are not retyped here. They are the `run:` steps of
`.github/workflows/ci.yml`, read from that file and run the way GitHub runs
them (`bash -e`, from the repository root), one after another. So this is
what a push will run, and a step added to the workflow is run here too.

Each gate's output goes to its own file under `runs/gates/` (gitignored) and
its verdict is the exit status of the gate itself:

    PASS      exit 0
    FAIL      any other status; the end of its log is printed
    NOT RUN   status 127, command not found: a tool the workflow installs
              is not on this machine (terraform, typically)

The last line and the exit status say which of three things happened, and a
run of a subset says so and can never read as the whole:

    0   every gate of the workflow passed
    1   at least one gate failed
    3   none failed, but at least one was not run or was skipped by request

Why this exists: on 2026-12-01 a commit was pushed with "all gates pass" and
failed in CI on a pylint message. The local check had been `pylint … | tail`,
whose exit status is the pager's, not the linter's. One command with one
verdict leaves no pipe to misread.

Two steps of the workflow are left out, with the reason printed by `--list`.
`uv` is run frozen (`UV_FROZEN=1`): running the gates must not rewrite
`uv.lock`, which a newer local uv does when a pyproject has changed.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import NamedTuple

import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = REPO / ".github" / "workflows" / "ci.yml"
LOGS = REPO / "runs" / "gates"

# Steps of the workflow that are not gates on a developer's machine.
LEFT_OUT: dict[tuple[str, str], str] = {
    ("lint-and-test", "Sync workspace"):
        "this environment is used as it is: a plain sync would remove the "
        "extras installed in it",
    ("lint-and-test", "Pytest summary"): "prints a line and checks nothing",
}

PASS, FAIL, NOT_RUN, SKIPPED = "PASS", "FAIL", "NOT RUN", "SKIPPED"
COMMAND_NOT_FOUND = 127
LOG_TAIL_LINES = 25

EXIT_PASSED, EXIT_FAILED, EXIT_INCOMPLETE = 0, 1, 3


class Gate(NamedTuple):
  """One `run:` step of the workflow."""
  job: str
  name: str
  run: str
  env: dict[str, str]

  @property
  def label(self) -> str:
    return f"{self.job} · {self.name}"


class Result(NamedTuple):
  """What one gate did."""
  gate: Gate
  status: str
  code: int | None
  seconds: float
  log: Path | None


def load_gates(workflow: Path = WORKFLOW) -> list[Gate]:
  """Every `run:` step of `workflow`, in order, minus `LEFT_OUT`."""
  document = yaml.safe_load(workflow.read_text(encoding="utf-8"))
  shared = {k: str(v) for k, v in (document.get("env") or {}).items()}
  gates = []
  for job, body in document["jobs"].items():
    job_env = {k: str(v) for k, v in (body.get("env") or {}).items()}
    for step in body["steps"]:
      name = step.get("name", "")
      if "run" not in step or (job, name) in LEFT_OUT:
        continue
      step_env = {k: str(v) for k, v in (step.get("env") or {}).items()}
      gates.append(Gate(job, name, step["run"], shared | job_env | step_env))
  return gates


def _matches(gate: Gate, needles: list[str]) -> bool:
  text = f"{gate.label}\n{gate.run}".lower()
  return any(needle.lower() in text for needle in needles)


def run_gate(gate: Gate,
             index: int,
             logs: Path = LOGS,
             cwd: Path = REPO) -> Result:
  """Run `gate` as GitHub runs a step; its verdict is its own exit status."""
  logs.mkdir(parents=True, exist_ok=True)
  slug = re.sub(r"[^a-z0-9]+", "-", gate.name.lower()).strip("-")
  log = logs / f"{index:02d}-{gate.job}-{slug}.log"
  # Frozen: a gate run must not rewrite uv.lock.
  env = os.environ | gate.env | {"UV_FROZEN": "1"}
  started = time.monotonic()
  with log.open("wb") as out:
    code = subprocess.run(["bash", "-e", "-c", gate.run],
                          cwd=cwd,
                          env=env,
                          stdout=out,
                          stderr=subprocess.STDOUT,
                          check=False).returncode
  status = {0: PASS, COMMAND_NOT_FOUND: NOT_RUN}.get(code, FAIL)
  return Result(gate, status, code, time.monotonic() - started, log)


def tail(log: Path, lines: int = LOG_TAIL_LINES) -> str:
  """The end of a gate's log, indented."""
  text = log.read_text(encoding="utf-8", errors="replace").splitlines()
  return "\n".join(f"    {line}" for line in text[-lines:])


def verdict(results: list[Result], total: int) -> tuple[int, str]:
  """The exit status and the one line that sums up `results`.

    `total` is how many gates the workflow has: fewer results than that is
    a subset, and is named as one.
    """
  counts = {
      status: sum(r.status == status for r in results)
      for status in (PASS, FAIL, NOT_RUN, SKIPPED)
  }
  ran_all = len(results) == total and not counts[SKIPPED]
  if ran_all and counts[PASS] == total:
    return EXIT_PASSED, f"ALL {total} GATES PASSED"
  parts = [
      f"{counts[PASS]} passed", f"{counts[FAIL]} failed",
      f"{counts[NOT_RUN]} not run"
  ]
  if counts[SKIPPED]:
    parts.append(f"{counts[SKIPPED]} skipped by request")
  line = ", ".join(parts)
  if len(results) != total:
    line += f" (a subset: {len(results)} of the workflow's {total} gates)"
  if counts[FAIL]:
    return EXIT_FAILED, "FAILED: " + line
  return EXIT_INCOMPLETE, "INCOMPLETE: " + line


def _show(result: Result) -> None:
  if result.status == SKIPPED:
    print(f"{SKIPPED:<8}        {result.gate.label}", flush=True)
    return
  print(
      f"{result.status:<8}{result.seconds:6.1f}s  {result.gate.label}",
      flush=True)
  if result.status != PASS and result.log is not None:
    log = result.log
    shown = log.relative_to(REPO) if log.is_relative_to(REPO) else log
    print(f"  exit {result.code}; log: {shown}")
    print(tail(log), flush=True)


def main(argv: list[str] | None = None) -> int:
  """Run the gates and return the verdict's exit status."""
  parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
  parser.add_argument(
      "--only",
      action="append",
      default=[],
      metavar="TEXT",
      help="run only the gates whose job, name or command contains TEXT "
      "(repeatable); the verdict then says it is a subset")
  parser.add_argument(
      "--skip",
      action="append",
      default=[],
      metavar="TEXT",
      help="leave out the gates that contain TEXT (repeatable); they are "
      "listed as skipped and the verdict is INCOMPLETE")
  parser.add_argument(
      "--list", action="store_true", help="print the gates and stop")
  parser.add_argument("--workflow", type=Path, default=WORKFLOW)
  args = parser.parse_args(sys.argv[1:] if argv is None else argv)

  gates = load_gates(args.workflow)
  if args.list:
    for gate in gates:
      print(gate.label)
    for (job, name), why in LEFT_OUT.items():
      print(f"(left out) {job} · {name}: {why}")
    return 0
  chosen = [g for g in gates if not args.only or _matches(g, args.only)]
  if not chosen:
    parser.error("no gate matches --only")
  results = []
  for index, gate in enumerate(chosen, start=1):
    if args.skip and _matches(gate, args.skip):
      result = Result(gate, SKIPPED, None, 0.0, None)
    else:
      result = run_gate(gate, index, LOGS, REPO)
    _show(result)
    results.append(result)
  code, line = verdict(results, len(gates))
  print()
  for result in results:
    if result.status != PASS:
      print(f"  {result.status:<8} {result.gate.label}")
  print(line)
  return code


if __name__ == "__main__":
  sys.exit(main())
