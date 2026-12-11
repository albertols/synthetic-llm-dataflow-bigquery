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
"""The fit as a process of its own: its job file, its environment, its
output and its end.

The process here is a stand-in for `sdfb_nemo.train` (a module of that name
in the fit's working directory), so nothing of NeMo is needed; the real one
is tested in `packages/sdfb-nemo`.
"""

# Test module: pytest fixtures and white-box access are intentional.
# pylint: disable=protected-access,redefined-outer-name

from __future__ import annotations

import json
import logging
import sys
import textwrap
import time
from pathlib import Path

import pytest
from sdfb_beam.nemo import trainer as trainer_mod
from sdfb_beam.nemo.launch import plan_table
from sdfb_beam.nemo.trainer import (
    FITTED,
    PYTHON_ENV,
    UNFITTABLE,
    NemoRuntimeMissingError,
    SubprocessTrainer,
    runtime_python,
)

from .conftest import MODEL_COLUMNS, orders_config

_STAND_IN = textwrap.dedent('''
    import json, os, sys, time
    job = json.load(open(sys.argv[sys.argv.index("--job") + 1]))
    mode = os.environ.get("STAND_IN_MODE", "fit")
    print(json.dumps({"event": "nemo_fit_plan", "key": job["key"]}), flush=True)
    print("NeMo says something of its own", flush=True)
    out = job["out_dir"]
    if mode == "sleep":
      time.sleep(60)
    if mode == "orphan":
      # A process the fit started, which outlives it and keeps the pipe.
      import subprocess
      subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    if mode == "crash":
      print("a traceback's last line", file=sys.stderr, flush=True)
      sys.exit(1)
    os.makedirs(out, exist_ok=True)
    seen = {
        "pythonpath": os.environ.get("PYTHONPATH"),
        "rows": sum(1 for _ in open(job["rows_path"])),
        "first": json.loads(open(job["rows_path"]).readline()),
        "job": {k: job[k] for k in ("base_model_dir", "device")},
        "columns": [c["name"] for c in job["spec"]["columns"]],
    }
    json.dump(seen, open(os.path.join(out, "seen.json"), "w"))
    if mode == "unfittable":
      print(json.dumps({"event": "nemo_fit_unfittable", "reason": "too long"}),
            flush=True)
      sys.exit(2)
    print(json.dumps({"event": "nemo_fit_done", "seconds": 0.1}), flush=True)
''')


@pytest.fixture
def plan(adapters_root, rows):
  _, fit = plan_table(
      orders_config(), rows, [], root=adapters_root, client_type="fake")
  return fit.plan


@pytest.fixture
def scratch(tmp_path, monkeypatch) -> Path:
  """A scratch directory holding the stand-in, with this interpreter as the
    NeMo environment's."""
  scratch = tmp_path / "work"
  (scratch / "sdfb_nemo").mkdir(parents=True)
  (scratch / "sdfb_nemo" / "__init__.py").write_text("")
  (scratch / "sdfb_nemo" / "train.py").write_text(_STAND_IN)
  monkeypatch.setenv(PYTHON_ENV, sys.executable)
  return scratch


def _fit(plan, rows, scratch: Path, tmp_path: Path) -> int:
  return SubprocessTrainer(device="cpu").fit(
      plan,
      rows,
      str(tmp_path / "out"),
      base_model_dir="/models/base",
      scratch_dir=str(scratch))


def test_the_fit_is_given_the_rows_as_the_model_is_taught_them(
    plan, rows, scratch, tmp_path, monkeypatch, caplog):
  monkeypatch.setenv("PYTHONPATH", "/somewhere/else")
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    status = _fit(plan, rows, scratch, tmp_path)

  assert status == FITTED
  seen = json.loads((tmp_path / "out" / "seen.json").read_text())
  assert seen["rows"] == len(rows)
  # Only the columns the model writes, as JSON kinds: no key column.
  assert seen["columns"] == MODEL_COLUMNS
  assert seen["first"] == {
      "status": "open",
      "quantity": None,
      "ratio": 0.0,
      "shipped": True
  }
  assert seen["job"] == {"base_model_dir": "/models/base", "device": "cpu"}
  # The workspace's own packages must not shadow the NeMo environment's.
  assert seen["pythonpath"] is None
  # The fit's own events are this log's milestones; NeMo's lines are not.
  assert "nemo_fit_plan" in caplog.text and "nemo_fit_done" in caplog.text
  assert "NeMo says something" not in caplog.text
  assert "NeMo says something" in (scratch / "fit.log").read_text()


def test_a_model_named_relative_to_the_launch_is_found_from_the_scratch(
    plan, rows, scratch, tmp_path, monkeypatch):
  # The local stack names its weights relative to the repository, and the
  # fit runs in a directory of its own.
  (tmp_path / "models" / "tiny").mkdir(parents=True)
  monkeypatch.chdir(tmp_path)

  status = SubprocessTrainer(device="cpu").fit(
      plan, rows, "out", base_model_dir="models/tiny", scratch_dir=str(scratch))

  assert status == FITTED
  seen = json.loads((tmp_path / "out" / "seen.json").read_text())
  assert seen["job"]["base_model_dir"] == str(
      (tmp_path / "models" / "tiny").resolve())


def test_an_unfittable_table_is_an_answer_not_a_failure(plan, rows, scratch,
                                                        tmp_path, monkeypatch,
                                                        caplog):
  monkeypatch.setenv("STAND_IN_MODE", "unfittable")
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    status = _fit(plan, rows, scratch, tmp_path)

  assert status == UNFITTABLE
  assert "nemo_fit_unfittable" in caplog.text
  assert "nemo_fit_failed" not in caplog.text


def test_a_fit_that_dies_says_so_and_its_output_stays_on_the_machine(
    plan, rows, scratch, tmp_path, monkeypatch, caplog):
  monkeypatch.setenv("STAND_IN_MODE", "crash")
  with caplog.at_level(logging.INFO):
    status = _fit(plan, rows, scratch, tmp_path)

  assert status == 1
  assert "nemo_fit_failed" in caplog.text and "timed_out=False" in caplog.text
  # NeMo's own output may quote the data: it is in the scratch file only.
  assert "a traceback's last line" not in caplog.text
  assert "a traceback's last line" in (scratch / "fit.log").read_text()
  assert not (tmp_path / "out").exists()


def test_a_process_the_fit_left_behind_does_not_hold_the_stage(
    plan, rows, scratch, tmp_path, monkeypatch):
  monkeypatch.setenv("STAND_IN_MODE", "orphan")
  started = time.monotonic()

  status = _fit(plan, rows, scratch, tmp_path)

  # The fit succeeded; its child slept on with the pipe open and was ended
  # with the group instead of being waited for.
  assert status == FITTED
  assert time.monotonic() - started < 30


def test_a_fit_past_its_bound_is_ended(plan, rows, scratch, tmp_path,
                                       monkeypatch, caplog):
  monkeypatch.setenv("STAND_IN_MODE", "sleep")
  # The bound is the fit's own cap plus this: one second in all.
  monkeypatch.setattr(trainer_mod, "_SETUP_SECONDS",
                      1 - plan.spec.fit_seconds_cap)
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    status = _fit(plan, rows, scratch, tmp_path)

  assert status not in (FITTED, UNFITTABLE)
  assert "timed_out=True" in caplog.text


def test_a_machine_without_the_environment_says_what_to_do(
    monkeypatch, tmp_path):
  monkeypatch.setenv(PYTHON_ENV, str(tmp_path / "no-such-python"))
  monkeypatch.setattr(trainer_mod, "__file__",
                      str(tmp_path / "a/b/c/d/e/trainer.py"))

  with pytest.raises(NemoRuntimeMissingError) as error:
    runtime_python()

  assert "docker/nemo/Dockerfile" in str(error.value)
  assert "uv sync --project packages/sdfb-nemo" in str(error.value)


def test_the_named_interpreter_is_the_one_used(monkeypatch):
  monkeypatch.setenv(PYTHON_ENV, sys.executable)
  assert runtime_python() == sys.executable
