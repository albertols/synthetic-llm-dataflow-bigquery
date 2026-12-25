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
"""The worker image of `b5_nemo_safe_synthesizer`: the project's image plus
the environment NeMo Safe Synthesizer fine-tunes in, and how a launch finds
it.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from apache_beam.options.pipeline_options import PipelineOptions, WorkerOptions
from sdfb_beam.cli.run_pipeline import configure_pipeline_options
from sdfb_beam.nemo import launch, trainer
from sdfb_core.engines.b5_nemo_safe_synthesizer import ENGINE_NAME

_ROOT = Path(__file__).resolve().parents[5]
_NEMO = _ROOT / "docker" / "nemo" / "Dockerfile"
_MAIN = _ROOT / "docker" / "Dockerfile"
_GCP = _ROOT / "public_cloud" / "deploy" / "gcp"
_BASE = "registry.example/ns/sdfb-python:main-abc1234"
_NEMO_IMAGE = "registry.example/ns/sdfb-python-nemo:main-abc1234"


def _instructions(path: Path) -> list[str]:
  """The file's instructions, comments dropped and continuations joined."""
  text = re.sub(r"\\\n", " ", path.read_text(encoding="utf-8"))
  return [
      re.sub(r"\s+", " ", line).strip()
      for line in text.splitlines()
      if line.strip() and not line.lstrip().startswith("#")
  ]


def test_it_is_the_projects_image_and_one_more_environment():
  instructions = _instructions(_NEMO)
  froms = [i for i in instructions if i.startswith("FROM ")]
  # One stage, on the image docker/Dockerfile builds: every engine still runs.
  assert froms == ["FROM ${BASE_IMAGE}"]
  assert instructions[0] == "ARG BASE_IMAGE"
  # Nothing of the base image's contract is restated.
  for untouched in ("ENTRYPOINT", "ENV PYTHONPATH", "ENV FLEX_TEMPLATE",
                    "pip install"):
    assert not [i for i in instructions if untouched in i], untouched
  assert instructions[-1] == "WORKDIR /workspace"


def test_the_environment_is_the_runtimes_own_lock():
  instructions = _instructions(_NEMO)
  syncs = [i for i in instructions if i.startswith("RUN uv sync")]
  assert syncs == [
      "RUN uv sync --frozen --no-dev --no-install-project",
      "RUN uv sync --frozen --no-dev",
  ]
  copies = [i for i in instructions if i.startswith("COPY ")]
  # The dependency layer changes with the lock, not with the sources.
  assert "packages/sdfb-nemo/uv.lock" in copies[0]
  assert copies[1] == "COPY packages/sdfb-nemo/src src"
  assert instructions.index(syncs[0]) < instructions.index(copies[1])
  # The base image's interpreter, never a downloaded one.
  assert any("UV_PYTHON_DOWNLOADS=never" in i for i in instructions)
  for path in ("pyproject.toml", "uv.lock", "README.md", "src/sdfb_nemo"):
    assert (_ROOT / "packages" / "sdfb-nemo" / path).exists(), path


def test_the_fit_stage_finds_the_interpreter_the_image_names():
  (env,) = [
      i for i in _instructions(_NEMO)
      if i.startswith(f"ENV {trainer.PYTHON_ENV}=")
  ]
  assert env == f'ENV {trainer.PYTHON_ENV}="/opt/sdfb-nemo/.venv/bin/python"'


def test_the_build_fails_when_the_environment_cannot_fit():
  (check,) = [
      i for i in _instructions(_NEMO) if i.startswith("RUN PYTHONPATH= ")
  ]
  # Without the generator's PYTHONPATH, as the fit stage runs it, with the
  # offline switches set before the training stack is imported.
  assert check.index("guards.apply()") < check.index("import importlib")
  for part in ("backend.check_overrides()", "sdfb_nemo.NEMO_VERSION", "torch",
               "peft"):
    assert part in check, part
  assert '"${SDFB_NEMO_PYTHON}"' in check


def test_the_launchers_image_bakes_where_the_nemo_image_is():
  main = _instructions(_MAIN)
  assert 'ARG SDFB_NEMO_SDK_CONTAINER_IMAGE_ARG=""' in main
  assert (f"ENV {launch.NEMO_IMAGE_ENV}=$SDFB_NEMO_SDK_CONTAINER_IMAGE_ARG"
          in main)
  # Declared late: a per-commit value never invalidates the `uv sync` layer.
  sync = next(
      i for i, line in enumerate(main) if line.startswith("RUN uv sync"))
  assert main.index('ARG SDFB_NEMO_SDK_CONTAINER_IMAGE_ARG=""') > sync
  # The image built FROM it inherits the value: declaring it again would
  # reset it to empty in a build that passes no argument.
  assert not [i for i in _instructions(_NEMO) if launch.NEMO_IMAGE_ENV in i]


def test_a_b5_launch_pins_its_workers_to_the_nemo_image(monkeypatch):
  monkeypatch.setenv(launch.IMAGE_ENV, _BASE)
  monkeypatch.setenv(launch.NEMO_IMAGE_ENV, _NEMO_IMAGE)

  b5 = PipelineOptions(["--runner=DataflowRunner"])
  configure_pipeline_options(b5, "DataflowRunner", "r1", engine=ENGINE_NAME)
  other = PipelineOptions(["--runner=DataflowRunner"])
  configure_pipeline_options(other, "DataflowRunner", "r1", engine="b1_rag")
  explicit = PipelineOptions(
      ["--runner=DataflowRunner", "--sdk_container_image=other/image:1"])
  configure_pipeline_options(
      explicit, "DataflowRunner", "r1", engine=ENGINE_NAME)

  assert b5.view_as(WorkerOptions).sdk_container_image == _NEMO_IMAGE
  assert other.view_as(WorkerOptions).sdk_container_image == _BASE
  assert explicit.view_as(WorkerOptions).sdk_container_image == "other/image:1"


def test_a_deployment_with_one_image_is_told_what_its_workers_need(
    monkeypatch, caplog):
  monkeypatch.setenv(launch.IMAGE_ENV, _BASE)
  monkeypatch.delenv(launch.NEMO_IMAGE_ENV, raising=False)
  options = PipelineOptions(["--runner=DataflowRunner"])

  with caplog.at_level("WARNING", logger="sdfb.milestone"):
    configure_pipeline_options(
        options, "DataflowRunner", "r1", engine=ENGINE_NAME)

  assert options.view_as(WorkerOptions).sdk_container_image == _BASE
  assert "nemo_worker_image_unset" in caplog.text
  assert "docker/nemo/Dockerfile" in caplog.text


def test_the_personal_build_stacks_the_two_images():
  nemo = yaml.safe_load(
      (_GCP / "cloudbuild" / "build_nemo_image.yaml").read_text())
  args = " ".join(nemo["steps"][0]["args"])
  assert "-f=docker/nemo/Dockerfile" in args
  assert "--build-arg=BASE_IMAGE=${_IMAGE_URI}" in args
  assert nemo["images"] == ["${_NEMO_IMAGE_URI}"]
  main = yaml.safe_load((_GCP / "cloudbuild" / "build_image.yaml").read_text())
  assert ("--build-arg=SDFB_NEMO_SDK_CONTAINER_IMAGE_ARG=${_NEMO_IMAGE_URI}"
          in main["steps"][0]["args"])
  # A build that does not pass it bakes no coordinate, not a wrong one.
  assert main["substitutions"]["_NEMO_IMAGE_URI"] == ""
