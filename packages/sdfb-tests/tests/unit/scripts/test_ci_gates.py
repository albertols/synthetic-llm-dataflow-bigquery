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
"""The local gate runner (`scripts/ci/run_gates.py`).

It exists so that "the gates pass" is one command with one verdict. What is
pinned here is what makes that verdict trustworthy:

  - the gates are the CI workflow's own `run:` steps, not a copy of them
  - a gate's verdict is its own exit status, as GitHub would see it
  - a gate that could not run, or a run of a subset, never reads as "all
    passed"

No gate of the real workflow is run here; the runs below use a workflow file
written by the test.
"""

# Test module: fixtures are redefined as arguments on purpose.
# pylint: disable=redefined-outer-name

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
import yaml

_REPO = Path(__file__).resolve().parents[5]
_SCRIPT = _REPO / "scripts" / "ci" / "run_gates.py"


@pytest.fixture(scope="module")
def gates():
  spec = importlib.util.spec_from_file_location("run_gates", _SCRIPT)
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)
  return module


@pytest.fixture
def workflow(gates) -> Path:
  """The real CI workflow. A checkout without it (a downstream copy that
    keeps its own CI and ignores `ci.yml`) has no gates to compare against."""
  if not gates.WORKFLOW.is_file():
    pytest.skip(f"no {gates.WORKFLOW.relative_to(_REPO)} in this checkout")
  return gates.WORKFLOW


def _workflow(tmp_path: Path, steps: list[dict]) -> Path:
  path = tmp_path / "ci.yml"
  path.write_text(
      yaml.safe_dump({
          "env": {
              "SHARED": "from-workflow"
          },
          "jobs": {
              "checks": {
                  "steps": [{
                      "uses": "actions/checkout@v5"
                  }, *steps]
              }
          }
      }))
  return path


def _run(gates, tmp_path, steps: list[dict]) -> list:
  loaded = gates.load_gates(_workflow(tmp_path, steps))
  return [
      gates.run_gate(gate, index, logs=tmp_path / "logs", cwd=tmp_path)
      for index, gate in enumerate(loaded, start=1)
  ]


def test_the_gates_are_the_workflow_s_own_run_steps(gates, workflow):
  document = yaml.safe_load(workflow.read_text())
  steps = [(job, step.get("name", ""), step["run"])
           for job, body in document["jobs"].items()
           for step in body["steps"]
           if "run" in step]
  loaded = gates.load_gates()
  assert [(g.job, g.name, g.run) for g in loaded
         ] == [step for step in steps if step[:2] not in gates.LEFT_OUT]
  commands = "\n".join(gate.run for gate in loaded)
  for gate in ("ruff check", "yapf --diff", "pylint", "mypy", "pytest",
               "precheck.py", "headers.py"):
    assert gate in commands


def test_a_step_left_out_is_a_step_the_workflow_still_has(gates, workflow):
  """A renamed step would otherwise start running, or stop, unnoticed."""
  document = yaml.safe_load(workflow.read_text())
  steps = {(job, step.get("name", ""))
           for job, body in document["jobs"].items()
           for step in body["steps"]}
  assert set(gates.LEFT_OUT) <= steps
  assert all(gates.LEFT_OUT.values())


def test_a_gate_s_verdict_is_its_own_exit_status(gates, tmp_path):
  passed, failed, missing = _run(gates, tmp_path, [
      {
          "name": "fine",
          "run": "echo ok"
      },
      {
          "name": "broken",
          "run": "echo before\nexit 7\necho after"
      },
      {
          "name": "no such tool",
          "run": "sdfb-definitely-not-installed --version"
      },
  ])
  assert (passed.status, passed.code) == (gates.PASS, 0)
  assert (failed.status, failed.code) == (gates.FAIL, 7)
  assert (missing.status, missing.code) == (gates.NOT_RUN, 127)
  # Not equality: in a process that has loaded gRPC (this suite, through
  # Beam), its fork handlers write their own lines into the child's output.
  lines = failed.log.read_text().splitlines()
  assert "before" in lines
  assert "after" not in lines
  assert "    before" in gates.tail(failed.log).splitlines()


def test_a_step_stops_at_its_first_failing_command(gates, tmp_path):
  """`bash -e`, as on a runner: a later command cannot turn a step green."""
  (result,) = _run(gates, tmp_path, [{
      "name": "two commands",
      "run": "false\necho reached"
  }])
  assert result.status == gates.FAIL
  assert "reached" not in result.log.read_text().splitlines()


def test_a_gate_sees_the_workflow_s_environment_and_a_frozen_uv(
    gates, tmp_path):
  (result,) = _run(gates, tmp_path, [{
      "name": "env",
      "run": "echo $SHARED $OWN $UV_FROZEN",
      "env": {
          "OWN": "from-step"
      }
  }])
  assert "from-workflow from-step 1" in result.log.read_text().splitlines()


def _result(gates, status: str):
  gate = gates.Gate("checks", status, "true", {})
  return gates.Result(gate, status, 0, 0.0, None)


def test_only_a_full_green_run_says_all_passed(gates):
  green = [_result(gates, gates.PASS)] * 3
  assert gates.verdict(green, 3) == (0, "ALL 3 GATES PASSED")


def test_a_failure_wins_over_everything_else(gates):
  results = [
      _result(gates, gates.PASS),
      _result(gates, gates.FAIL),
      _result(gates, gates.NOT_RUN)
  ]
  code, line = gates.verdict(results, 3)
  assert code == 1
  assert line == "FAILED: 1 passed, 1 failed, 1 not run"


@pytest.mark.parametrize("status", ["NOT RUN", "SKIPPED"])
def test_a_gate_that_did_not_run_makes_the_verdict_incomplete(gates, status):
  code, line = gates.verdict(
      [_result(gates, gates.PASS),
       _result(gates, status)], 2)
  assert code == 3
  assert line.startswith("INCOMPLETE: 1 passed, 0 failed")
  assert "ALL" not in line


def test_a_green_subset_is_not_the_whole(gates):
  code, line = gates.verdict([_result(gates, gates.PASS)] * 2, 17)
  assert code == 3
  assert line == ("INCOMPLETE: 2 passed, 0 failed, 0 not run "
                  "(a subset: 2 of the workflow's 17 gates)")


def test_the_command_runs_what_it_is_asked_and_reports_the_rest(
    gates, tmp_path, monkeypatch, capsys):
  workflow = _workflow(tmp_path, [{
      "name": "fine",
      "run": "echo ok"
  }, {
      "name": "broken",
      "run": "exit 4"
  }, {
      "name": "slow",
      "run": "echo slow"
  }])
  monkeypatch.setattr(gates, "LOGS", tmp_path / "logs")
  monkeypatch.setattr(gates, "REPO", tmp_path)
  argv = ["--workflow", str(workflow)]
  assert gates.main([*argv, "--list"]) == 0
  assert "checks · broken" in capsys.readouterr().out
  assert gates.main(argv) == 1
  out = capsys.readouterr().out
  assert "exit 4; log: logs/02-checks-broken.log" in out
  assert out.rstrip().endswith("FAILED: 2 passed, 1 failed, 0 not run")
  assert gates.main([*argv, "--skip", "broken"]) == 3
  out = capsys.readouterr().out
  assert out.rstrip().endswith(
      "INCOMPLETE: 2 passed, 0 failed, 0 not run, 1 skipped by request")
  assert gates.main([*argv, "--only", "fine"]) == 3
  assert "a subset: 1 of the workflow's 3 gates" in capsys.readouterr().out
  with pytest.raises(SystemExit):
    gates.main([*argv, "--only", "nothing-matches-this"])
