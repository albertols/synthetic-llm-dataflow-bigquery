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

Design: docs/DESIGN.md §3 Serving
(ADR 0055).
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
    import faulthandler, json, os, signal, sys, time
    job = json.load(open(sys.argv[sys.argv.index("--job") + 1]))
    mode = os.environ.get("STAND_IN_MODE", "fit")
    # As the real fit does: where it is, written when it is asked to stop.
    stacks = open(job["stacks_path"], "w")
    faulthandler.register(signal.SIGTERM, file=stacks, all_threads=True,
                          chain=True)
    print(json.dumps({"event": "nemo_fit_plan", "key": job["key"]}), flush=True)
    print("NeMo says something of its own", flush=True)
    out = job["out_dir"]
    def stand_still():
      time.sleep(60)
    if mode == "sleep":
      stand_still()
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
  monkeypatch.setattr(trainer_mod, "_POLL_SECONDS", 0.2)
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    status = _fit(plan, rows, scratch, tmp_path)

  assert status not in (FITTED, UNFITTABLE)
  assert "timed_out=True" in caplog.text and "silent=False" in caplog.text


def test_a_fit_that_says_nothing_is_ended_and_says_where_it_stood(
    plan, rows, scratch, tmp_path, monkeypatch, caplog):
  # Well inside its wall-clock bound, and silent: the first hang seen held
  # the GPU for the whole bound with nothing in the log to say where.
  monkeypatch.setenv("STAND_IN_MODE", "sleep")
  monkeypatch.setattr(trainer_mod, "_SILENCE_SECONDS", 1.0)
  monkeypatch.setattr(trainer_mod, "_POLL_SECONDS", 0.2)
  started = time.monotonic()
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    status = _fit(plan, rows, scratch, tmp_path)

  assert status not in (FITTED, UNFITTABLE)
  assert time.monotonic() - started < 30
  failed = next(r.getMessage()
                for r in caplog.records
                if "nemo_fit_failed" in r.getMessage())
  assert "silent=True" in failed and "timed_out=False" in failed
  # File names, lines and function names: the frame the fit stood in.
  assert "train.py:" in failed and "stand_still" in failed


def test_a_fit_that_ends_by_itself_names_no_frame(plan, rows, scratch, tmp_path,
                                                  monkeypatch, caplog):
  monkeypatch.setenv("STAND_IN_MODE", "crash")
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    _fit(plan, rows, scratch, tmp_path)

  assert "where=''" in caplog.text


def test_only_frames_are_read_from_what_a_stopped_fit_wrote(tmp_path):
  stacks = tmp_path / "stacks.txt"
  stacks.write_text(
      textwrap.dedent("""\
          Thread 0x01 [watch] (most recent call first):
            File "/opt/venv/lib/threading.py", line 1025 in run

          Current thread 0x02 (most recent call first):
            File "/opt/venv/lib/torch/nn/modules/module.py", line 1340 in to
            File "/opt/venv/lib/sdfb_nemo/fit.py", line 262 in _train
            File "/opt/venv/lib/sdfb_nemo/fit.py", line 340 in fit
          """))

  assert trainer_mod._stopped_at(stacks) == (
      "module.py:1340:to < fit.py:262:_train < fit.py:340:fit")
  assert trainer_mod._stopped_at(tmp_path / "none.txt") == ""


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


# -- the fit is told the context its server will start with (ADR 0055) --------
def _base_model(tmp_path: Path, *, context: int, tokenizer: int | None) -> str:
  folder = tmp_path / "base"
  folder.mkdir()
  (folder / "config.json").write_text(
      json.dumps({"max_position_embeddings": context}))
  if tokenizer is not None:
    (folder / "tokenizer_config.json").write_text(
        json.dumps({"model_max_length": tokenizer}))
  return str(folder)


@pytest.mark.parametrize("context, tokenizer, told, said", [
    (2048, 2048, 2048, True),
    (32768, 4096, 4096, True),
    (32768, 131072, 8192, False),
])
def test_the_fit_trains_inside_the_context_the_server_starts_with(
    plan, tmp_path, caplog, context, tokenizer, told, said):
  assert plan.spec.context_tokens == 8192
  base = _base_model(tmp_path, context=context, tokenizer=tokenizer)
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    spec = trainer_mod._served_spec(plan, base)
  assert spec["context_tokens"] == told
  assert ("nemo_fit_context_capped" in caplog.text) == said
  # The key is the plan's own: an adapter fitted before is found again.
  assert {
      k: v for k, v in spec.items() if k != "context_tokens"
  } == {
      k: v
      for k, v in plan.spec.model_dump(mode="json").items()
      if k != "context_tokens"
  }


def test_a_base_model_that_names_no_limit_leaves_the_spec_alone(plan, tmp_path):
  folder = tmp_path / "base"
  folder.mkdir()
  (folder / "config.json").write_text("{}")
  assert trainer_mod._served_spec(
      plan, str(folder)) == plan.spec.model_dump(mode="json")
  assert trainer_mod._served_spec(plan, str(
      tmp_path / "absent")) == plan.spec.model_dump(mode="json")
