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
"""A fit from a job file to an adapter and its manifest, on a CPU.

Design: docs/DESIGN.md §2 Engines
(ADR 0054).
"""

# Test module: white-box access is intentional.
# pylint: disable=import-outside-toplevel

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import jsonschema
import pytest
from conftest import COLUMNS, rows, run_fit

import sdfb_nemo
from sdfb_nemo import device, guards

SCHEMA = json.loads((Path(sdfb_nemo.__file__).parent /
                     "manifest.schema.json").read_text(encoding="utf-8"))


def _events(stdout: str) -> list[dict]:
  events = []
  for line in stdout.splitlines():
    try:
      parsed = json.loads(line)
    except ValueError:
      continue
    if isinstance(parsed, dict) and str(parsed.get("event",
                                                   "")).startswith("nemo_fit"):
      events.append(parsed)
  return events


def test_a_fit_leaves_an_adapter_and_a_manifest_generation_can_replay(
    job, tmp_path):
  done = run_fit(job, tmp_path)
  assert done.returncode == 0, done.stderr[-3000:]

  out = Path(job["out_dir"])
  assert sorted(p.name for p in out.iterdir()) == [
      "adapter_config.json", "adapter_model.safetensors", "dataset_schema.json",
      "metadata_v2.json", "sdfb_fit_progress.json", "sdfb_manifest.json"
  ]
  manifest = json.loads((out / "sdfb_manifest.json").read_text("utf-8"))
  jsonschema.validate(manifest, SCHEMA)
  assert manifest["key"] == job["key"]
  assert manifest["columns"] == [c["name"] for c in COLUMNS]
  # NeMo's schema prompt, in the template of the model's family.
  assert manifest["prompt"].startswith("[INST] Generate a JSONL dataset")
  assert '"status":<unk>,"quantity":<unk>' in manifest["prompt"]
  assert manifest["base_family"] == "tinyllama"
  assert manifest["context_tokens"] == 1024
  assert 1 <= manifest["records_per_example"] <= 10
  assert 0 < manifest["max_tokens"] <= 1024
  fit = manifest["fit"]
  assert fit["status"] == "fitted"
  assert fit["device"] == "cpu" and fit["precision"] == "fp32"
  assert fit["rows"] == len(rows()) and fit["records"] == 240
  assert fit["optimizer_steps"] >= 1
  assert fit["stopped_by"] == "records"
  adapter = json.loads((out / "adapter_config.json").read_text("utf-8"))
  assert adapter["r"] == 8 and adapter["use_rslora"] is True
  # The curve the manifest keeps the two ends of, under the adapter's key.
  progress = json.loads((out / "sdfb_fit_progress.json").read_text("utf-8"))
  assert progress["progress_version"] == 1 and progress["key"] == job["key"]
  points = progress["points"]
  assert 1 <= len(points) <= 300 and progress["logged"] >= len(points)
  assert points[0]["loss"] == fit["loss_first"]
  assert points[-1]["loss"] == fit["loss_last"]
  # One point a step, in order: the trainer logs a step more than once.
  steps = [p["step"] for p in points]
  assert steps == sorted(set(steps))
  assert all(p["seconds"] >= 0 for p in points)
  assert progress["training"]["gradient_accumulation_steps"] >= 1
  counts = progress["parameters"]
  assert 0 < counts["trainable"] < counts["total"]
  names = [event["event"] for event in _events(done.stdout)]
  # The process says it is up before it imports anything heavy.
  assert names[:2] == ["nemo_fit_start", "nemo_fit_plan"]
  assert names[-1] == "nemo_fit_done"


def test_a_record_longer_than_the_served_context_is_refused_once(job, tmp_path):
  job["spec"]["context_tokens"] = 48
  done = run_fit(job, tmp_path)

  assert done.returncode == 2, done.stderr[-3000:]
  out = Path(job["out_dir"])
  assert [p.name for p in out.iterdir()] == ["sdfb_manifest.json"]
  manifest = json.loads((out / "sdfb_manifest.json").read_text("utf-8"))
  jsonschema.validate(manifest, SCHEMA)
  assert manifest["fit"]["status"] == "failed"
  assert "served context of 48 tokens" in manifest["fit"]["reason"]
  assert _events(done.stdout)[-1]["event"] == "nemo_fit_unfittable"


def test_a_base_model_of_no_known_family_is_refused(job, tmp_path):
  job["spec"]["base_model"] = "gs://bucket/models/llm/v1/"
  done = run_fit(job, tmp_path)

  assert done.returncode == 2, done.stderr[-3000:]
  manifest = json.loads(
      (Path(job["out_dir"]) / "sdfb_manifest.json").read_text("utf-8"))
  assert "names no model family" in manifest["fit"]["reason"]


def test_a_missing_base_model_is_an_error_a_retry_may_cure(job, tmp_path):
  job["base_model_dir"] = str(tmp_path / "not-there")
  done = run_fit(job, tmp_path)

  assert done.returncode == 1
  assert not Path(job["out_dir"]).exists() or not list(
      Path(job["out_dir"]).iterdir())


def test_the_switches_are_set_whatever_the_caller_had(monkeypatch):
  monkeypatch.setenv("HF_HUB_OFFLINE", "0")
  monkeypatch.setenv("NEMO_TELEMETRY_ENABLED", "true")
  monkeypatch.delenv("WANDB_MODE", raising=False)
  guards.apply()
  assert os.environ["HF_HUB_OFFLINE"] == "1"
  assert os.environ["TRANSFORMERS_OFFLINE"] == "1"
  assert os.environ["NEMO_TELEMETRY_ENABLED"] == "false"
  assert os.environ["WANDB_MODE"] == "disabled"


@pytest.mark.parametrize(("capability", "precision"), [
    ((7, 5), device.FP16),
    ((8, 0), device.BF16),
    ((8, 9), device.BF16),
    ((9, 0), device.BF16),
])
def test_precision_follows_the_compute_capability(capability, precision):
  assert device.precision_of(capability) == precision


def test_the_cpu_is_float32_and_not_upstreams_settings():
  chosen = device.choose("cpu")
  assert (chosen.kind, chosen.precision) == (device.CPU, device.FP32)
  assert not chosen.upstream
  with pytest.raises(ValueError, match="unknown device"):
    device.choose("tpu")


def test_the_overrides_exist_on_the_release_this_was_written_against():
  from importlib import metadata

  from sdfb_nemo import backend

  assert metadata.version("nemo-safe-synthesizer") == sdfb_nemo.NEMO_VERSION
  backend.check_overrides()


def test_an_integer_column_with_nulls_stays_integer(tmp_path):
  from sdfb_nemo.fit import read_frame

  path = tmp_path / "rows.jsonl"
  path.write_text(
      "\n".join(json.dumps(row) for row in rows(10)), encoding="utf-8")
  frame = read_frame(path, COLUMNS)

  assert list(frame.columns) == [c["name"] for c in COLUMNS]
  first = json.loads(
      frame.to_json(orient="records", lines=True).splitlines()[0])
  second = json.loads(
      frame.to_json(orient="records", lines=True).splitlines()[1])
  assert first["quantity"] is None
  assert second["quantity"] == 2 and isinstance(second["quantity"], int)


def test_records_per_example_is_what_the_context_holds():
  from sdfb_nemo.fit import UnfittableError, records_per_example

  assert records_per_example({}, 8192, 800, 800) == 9
  assert records_per_example({}, 8192, 100, 50) == 10
  assert records_per_example({"records_per_example": 2}, 8192, 100, 50) == 2
  assert records_per_example({"records_per_example": 8}, 2048, 100, 500) == 3
  with pytest.raises(UnfittableError, match="do not fit"):
    records_per_example({}, 1024, 800, 800)


def test_nemo_refuses_fewer_rows_than_the_generator_plans_a_fit_for():
  # `sdfb_core`'s plan leaves a table of fewer rows to b2_library
  # (`frame.MIN_ROWS`): the number is NeMo's, read here from its own check.
  from nemo_safe_synthesizer.preflight.checks import dataframe

  sizes = [
      check.min_rows
      for check in vars(dataframe).values()
      if getattr(check, "name", None) == "dataset.size"
  ]
  assert sizes == [200]


def test_nemos_families_are_the_ones_the_generator_checks_for():
  from nemo_safe_synthesizer.llm.metadata import ModelMetadata

  from sdfb_nemo.fit import family_of

  for name in sdfb_nemo.FAMILIES:
    assert family_of(f"gs://b/models/{name}/x/v1/").__name__.lower() == name
  # Every family NeMo has, in its order: a ninth would resolve there and be
  # refused by the generator's preflight.
  import inspect

  source = inspect.getsource(ModelMetadata._resolve_model_class)  # pylint: disable=protected-access
  listed = source.split("classes = ", 1)[1].split("\n", 1)[0]
  assert tuple(
      name.strip().lower() for name in listed.split(",")) == sdfb_nemo.FAMILIES
  assert family_of(
      "models/smollm3-3b/v1") is ModelMetadata._resolve_model_class(  # pylint: disable=protected-access
          "SmolLM3")


def test_under_float16_the_trained_parameters_stay_float32():
  import torch

  from sdfb_nemo.backend import keep_trainable_in_float32

  model = torch.nn.Sequential(torch.nn.Linear(4, 4), torch.nn.Linear(4, 2))
  model = model.to(torch.float16)
  for parameter in model[0].parameters():
    parameter.requires_grad = False
  trained = list(model[1].parameters())
  optimizer = torch.optim.AdamW(trained)

  assert keep_trainable_in_float32(model) == 2

  assert {p.dtype for p in model[0].parameters()} == {torch.float16}
  assert {p.dtype for p in model[1].parameters()} == {torch.float32}
  # The optimizer was built before the cast and holds the same objects.
  held = optimizer.param_groups[0]["params"]
  assert all(a is b for a, b in zip(held, trained, strict=True))
  assert keep_trainable_in_float32(model) == 0


def test_running_out_of_memory_is_told_from_other_errors():
  import torch

  from sdfb_nemo.backend import is_out_of_memory

  assert is_out_of_memory(torch.OutOfMemoryError("CUDA out of memory."))
  assert is_out_of_memory(
      RuntimeError("MPS backend out of memory (MPS allocated: 4.74 GiB)"))
  assert not is_out_of_memory(RuntimeError("shape mismatch"))
  assert not is_out_of_memory(FileNotFoundError("out of memory"))


def test_a_fit_that_runs_out_of_memory_starts_again_with_shorter_examples(
    job, monkeypatch, capsys):
  from sdfb_nemo import fit as fitting

  guards.apply()
  real, asked = fitting._train, []  # pylint: disable=protected-access

  def train(*args, per_example, **kwargs):
    asked.append(per_example)
    if len(asked) < 3:
      raise RuntimeError("MPS backend out of memory")
    return real(*args, per_example=per_example, **kwargs)

  monkeypatch.setattr(fitting, "_train", train)

  manifest = fitting.fit(job)

  # Ten records an example, then five, then two: the manifest says what the
  # adapter was trained with, which is what a completion then holds.
  assert asked == [10, 5, 2]
  assert manifest["records_per_example"] == 2
  assert manifest["fit"]["status"] == "fitted"
  shrunk = [
      e for e in _events(capsys.readouterr().out)
      if e["event"] == "nemo_fit_shrunk"
  ]
  assert [(e["was"], e["records_per_example"]) for e in shrunk] == [(10, 5),
                                                                    (5, 2)]


def test_a_number_the_launch_fixed_is_not_shrunk(job, monkeypatch):
  from sdfb_nemo import fit as fitting

  guards.apply()
  job["spec"]["records_per_example"] = 4

  def train(*_args, **_kwargs):
    raise RuntimeError("MPS backend out of memory")

  monkeypatch.setattr(fitting, "_train", train)

  with pytest.raises(RuntimeError, match="out of memory"):
    fitting.fit(job)


def test_an_errors_event_carries_frames_and_only_this_packages_words():
  from sdfb_nemo import fit as fitting
  from sdfb_nemo import train

  def where(call) -> dict:
    try:
      call()
    except Exception as error:  # pylint: disable=broad-exception-caught
      return train._where(error)  # pylint: disable=protected-access
    raise AssertionError("the call did not raise")

  ours = where(lambda: fitting.records_per_example({}, 1024, 800, 800))
  theirs = where(lambda: json.loads("{ a value of the table: 4111-1111"))

  assert ours["error"] == "UnfittableError"
  assert "do not fit" in ours["message"]
  assert "fit.py:" in ours["frames"] and "records_per_example" in ours["frames"]
  # Another library's message may quote the data: its type and frames only.
  assert theirs["error"] == "JSONDecodeError"
  assert theirs["message"] == ""
  assert "decoder.py" in theirs["frames"]


def test_a_long_curve_is_thinned_and_keeps_its_two_ends():
  from sdfb_nemo.backend import curve_points

  curve = [{"step": step, "loss": 1.0 / (step + 1)} for step in range(1000)]
  thinned = curve_points(curve, 300)
  assert len(thinned) == 300
  assert thinned[0]["step"] == 0 and thinned[-1]["step"] == 999
  assert [p["step"] for p in thinned] == sorted({p["step"] for p in thinned})
  assert curve_points(curve[:5], 300) == curve[:5]


def test_a_loss_that_is_not_a_number_is_written_as_null(tmp_path):
  from sdfb_nemo.backend import FitWatch
  from sdfb_nemo.device import choose
  from sdfb_nemo.fit import write_progress

  watch = FitWatch(choose("cpu"), seconds_cap=10, heartbeat_seconds=30)
  watch.curve = [{"step": 1, "loss": float("nan"), "learning_rate": 1e-4}]
  assert write_progress(tmp_path, "0123456789abcdef", watch) is True
  # `json.loads` would read a bare NaN; a strict reader would not.
  text = (tmp_path / "sdfb_fit_progress.json").read_text("utf-8")
  assert "NaN" not in text
  assert json.loads(text)["points"] == [{
      "step": 1,
      "loss": None,
      "learning_rate": 1e-4
  }]


def test_a_curve_that_cannot_be_written_does_not_end_the_fit(tmp_path):
  from sdfb_nemo.backend import FitWatch
  from sdfb_nemo.device import choose
  from sdfb_nemo.fit import write_progress

  watch = FitWatch(choose("cpu"), seconds_cap=10, heartbeat_seconds=30)
  assert write_progress(tmp_path / "no" / "such" / "directory", "k",
                        watch) is False


def test_a_fit_asked_to_stop_writes_where_it_was_and_still_ends(tmp_path):
  stacks = tmp_path / "stacks.txt"
  script = ("import sys, time\n"
            "from pathlib import Path\n"
            "from sdfb_nemo import train\n"
            "train.say_where_it_stops(Path(sys.argv[1]))\n"
            "def stand_still():\n"
            "  print('ready', flush=True)\n"
            "  time.sleep(60)\n"
            "stand_still()\n")
  with subprocess.Popen(
      [sys.executable, "-c", script, str(stacks)],
      stdout=subprocess.PIPE,
      text=True) as process:
    assert process.stdout is not None
    assert process.stdout.readline().strip() == "ready"
    process.send_signal(signal.SIGTERM)
    status = process.wait(timeout=30)

  # Ended by the signal, as a process without the handler would be.
  assert status == -signal.SIGTERM
  written = stacks.read_text(encoding="utf-8")
  assert "Current thread" in written and "in stand_still" in written
