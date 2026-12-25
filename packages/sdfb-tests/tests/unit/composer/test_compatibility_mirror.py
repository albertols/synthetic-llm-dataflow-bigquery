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
"""The Composer DAG's copy of the compatibility registry is the registry's
(ADR 0055), and the DAG moves a launch to the GPU the launcher would.

The DAG folder cannot import sdfb-core, so `composer/sdfb_batches.py` holds
a generated block. What is pinned:

  - the block is what `sdfb_core.compatibility.render_mirror` writes today
    (stale: `uv run python scripts/composer/sync_compatibility.py --fix`)
  - the GPU profiles the DAG launches are the registry's, as master's were
  - `with_compatible_gpu` picks the GPU `sdfb_core.compatibility.resolve`
    picks, for every model of the registry on every profile
  - a compatible GPU is kept, a fake client and an unknown model left alone

Design: docs/DESIGN.md §3 Serving; §8 Configuration
(ADR 0055).
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from sdfb_core.compatibility import Request, registry, render_mirror, resolve
from sdfb_core.compatibility.resolve import MIRROR_BEGIN, MIRROR_END
from sdfb_core.config.model import DTYPE_OF_GPU, GpuProfile
from typing import get_args

_REPO = Path(__file__).resolve().parents[5]
_HELPERS = _REPO / "composer" / "sdfb_batches.py"
_MODELS = "gs://models-bucket/synthetic/models"


def _load():
  spec = importlib.util.spec_from_file_location("sdfb_batches", _HELPERS)
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)
  return module


M = _load()
REG = registry()


def test_the_mirror_is_what_the_registry_renders_today():
  text = _HELPERS.read_text(encoding="utf-8")
  start, end = text.index(MIRROR_BEGIN), text.index(MIRROR_END)
  assert text[start:end + len(MIRROR_END)] == render_mirror(), (
      "composer/sdfb_batches.py holds a stale compatibility mirror: run "
      "`uv run python scripts/composer/sync_compatibility.py --fix`")


def test_the_gpu_profiles_are_the_registrys_and_masters():
  assert set(M.GPU_PROFILES) == set(get_args(GpuProfile)) == set(DTYPE_OF_GPU)
  assert {
      gpu.name: (gpu.machine_type, gpu.accelerator_experiment)
      for gpu in REG.gpus.values()
  } == M.GPU_PROFILES
  # What master's DAG launched, to the character.
  assert M.GPU_PROFILES["l4"] == (
      "g2-standard-8",
      "worker_accelerator=type:nvidia-l4;count:1;install-nvidia-driver")
  assert M.GPU_PROFILES["t4"] == (
      "n1-standard-8", "worker_accelerator=type:nvidia-tesla-t4;count:1;"
      "install-nvidia-driver:5xx")
  assert list(M.GPU_PROFILES) == ["l4", "t4", "a100"]


def _params(gpu: str, client_type: str = "vllm") -> dict:
  return {"gpu": gpu, "client_type": client_type}


def _file(model_uri: str) -> str:
  return f"serving: {{model_uri: '{model_uri}'}}\n"


@pytest.mark.parametrize(
    "model", list(REG.models.values()), ids=lambda m: m.name)
@pytest.mark.parametrize("gpu", list(REG.gpus))
def test_the_dag_picks_the_gpu_the_launcher_picks(model, gpu, deployed):
  uri = f"{_MODELS}/{model.path}/v1/"
  decided = resolve(Request(model_uri=uri, gpu=gpu))
  params, moved = M.with_compatible_gpu(
      _params(gpu), _file(uri), M.load_layers(deployed()))
  assert params["gpu"] == decided.gpu
  assert bool(moved) == (decided.gpu != gpu)
  if moved:
    assert f"gpu {gpu} -> {decided.gpu}" in moved[0] and model.name in moved[0]


@pytest.mark.parametrize(
    "uri, gpu, served",
    [
        (f"{_MODELS}/gemma4/26b-a4b-awq/v1/", "t4", "l4"),
        (f"{_MODELS}/gemma4/26b-a4b-awq/v1/", "a100", "a100"),
        (f"{_MODELS}/other/thing/v1/", "t4", "t4"),
        # A bucket's name decides nothing.
        ("gs://gemma-models/synthetic/models/qwen3/4b-instruct-2507/v1/", "t4",
         "t4"),
        # A checkout's directory is found as its bucket path is.
        ("models/gemma-4-e4b-it/v1", "t4", "l4"),
    ])
def test_a_family_decides_for_a_model_the_registry_does_not_hold(
    uri, gpu, served, deployed):
  layers = M.load_layers(deployed())
  params, _ = M.with_compatible_gpu(_params(gpu), _file(uri), layers)
  assert params["gpu"] == served
  assert resolve(Request(model_uri=uri, gpu=gpu)).gpu == served


def test_the_overlays_model_is_the_launchs_without_a_file(deployed):
  gemma = f"{_MODELS}/gemma4/e4b-it/v1/"
  layers = M.load_layers(deployed(SDFB_MODEL_URI=gemma))
  params, moved = M.with_compatible_gpu(_params("t4"), None, layers)
  assert params["gpu"] == "l4"
  assert "bfloat16 only" in moved[0] and "['l4', 'a100']" in moved[0]
  # The file's model wins over the overlay's, as in the launcher.
  qwen = _file(f"{_MODELS}/qwen3/4b-instruct-2507/v1/")
  assert M.with_compatible_gpu(_params("t4"), qwen, layers)[1] == []


def test_a_fake_client_holds_no_gpu_to_move(deployed):
  layers = M.load_layers(
      deployed(SDFB_MODEL_URI=f"{_MODELS}/gemma4/e4b-it/v1/"))
  params, moved = M.with_compatible_gpu(_params("t4", "fake"), None, layers)
  assert (params["gpu"], moved) == ("t4", [])


def test_a_model_no_profile_runs_is_refused(deployed, monkeypatch):
  gemma = f"{_MODELS}/gemma4/e4b-it/v1/"
  entry = dict(M.COMPATIBILITY["models"]["gemma4e4bit"])
  entry.update(gpus=[], why={"t4": "dtype", "l4": "memory", "a100": "memory"})
  monkeypatch.setitem(M.COMPATIBILITY["models"], "gemma4e4bit", entry)
  with pytest.raises(M.PlanError, match="runs on no GPU profile"):
    M.with_compatible_gpu(
        _params("l4"), _file(gemma), M.load_layers(deployed()))
