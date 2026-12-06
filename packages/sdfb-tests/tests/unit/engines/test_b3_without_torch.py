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
"""`b3_diffusion` where PyTorch is not installed, and everything about it
that needs none (ADR 0052). These run in the default selection: CI has no
PyTorch.

Design: docs/DESIGN.md §2 Engines
(ADR 0052).
"""

# Test module: pytest fixtures and white-box access are intentional.
# pylint: disable=import-outside-toplevel

from __future__ import annotations

import subprocess
import sys

import numpy as np
import pytest
from pydantic import ValidationError
from sdfb_core.config.model import DEFAULT_CONFIG, DiffusionSettings
from sdfb_core.contracts import TableSchema
from sdfb_core.engines import GenerationConfig, GenerationContext, get_engine
from sdfb_core.engines.b3_diffusion import engine as b3_engine
from sdfb_core.engines.b3_diffusion import (
    B3DiffusionEngine,
    TorchMissingError,
    fit,
    model,
    require_torch,
    torch_problem,
)
from sdfb_tests.fakes import FakeModelClient


def _without_torch(monkeypatch):
  """Make `import torch` fail the way it does where it is not installed."""
  real = model.importlib.import_module

  def refuse(name, *args, **kwargs):
    if name == "torch":
      raise ModuleNotFoundError("No module named 'torch'", name="torch")
    return real(name, *args, **kwargs)

  monkeypatch.setattr(model.importlib, "import_module", refuse)


def _ctx() -> GenerationContext:
  schema = TableSchema.model_validate({
      "table_info": {
          "table_id": "p.d.invented"
      },
      "schema": [{
          "name": "amount",
          "type": "FLOAT64",
          "mode": "REQUIRED"
      }, {
          "name": "tier",
          "type": "STRING",
          "mode": "REQUIRED"
      }],
  })
  rows = [{"amount": float(i), "tier": "ab"[i % 2]} for i in range(40)]
  return GenerationContext(
      table_schema=schema,
      reference_rows=rows,
      reference_digest="no-torch",
      pipeline_run_id="no-torch-run")


def test_the_engine_is_registered_and_importing_it_loads_no_torch():
  assert get_engine("b3_diffusion") is B3DiffusionEngine
  assert B3DiffusionEngine.name == "b3_diffusion"
  probe = ("import sys; import sdfb_core.engines; "
           "from sdfb_core.engines.b3_diffusion import B3DiffusionEngine; "
           "B3DiffusionEngine(); "
           "print('torch' in sys.modules, 'apache_beam' in sys.modules)")
  done = subprocess.run([sys.executable, "-c", probe],
                        capture_output=True,
                        text=True,
                        check=True)
  assert done.stdout.split() == ["False", "False"]


def test_the_probe_says_what_to_install(monkeypatch):
  _without_torch(monkeypatch)
  problem = torch_problem()
  assert problem is not None
  assert "PyTorch" in problem and "`embedding` extra" in problem
  assert "uv sync --group dev --extra embedding" in problem
  assert "No module named 'torch'" in problem
  with pytest.raises(TorchMissingError, match="embedding"):
    require_torch()


def test_setup_fails_clearly_and_leaves_the_engine_unset(monkeypatch):
  """No silent fallback to independent sampling: an engine that cannot fit
    its model refuses to start."""
  _without_torch(monkeypatch)
  ctx = _ctx()
  engine = B3DiffusionEngine()
  with pytest.raises(TorchMissingError) as raised:
    engine.setup(FakeModelClient(reference_pool=ctx.reference_rows), ctx)
  assert isinstance(raised.value, RuntimeError)
  assert "b3_diffusion needs PyTorch" in str(raised.value)
  assert "--engine" in str(raised.value)
  with pytest.raises(RuntimeError, match="before setup"):
    list(engine.generate_batch(1, GenerationConfig(seed=1)))


def test_the_pool_branch_fits_nothing_and_needs_no_torch(monkeypatch):
  """The pool branch builds an engine for its free-text pools only. The
    first local sweeps logged `b3_fit` twice per table, once there."""
  _without_torch(monkeypatch)
  seen: list[str] = []
  real = b3_engine.log_milestone

  def spy(name, **fields):
    seen.append(name)
    return real(name, **fields)

  monkeypatch.setattr(b3_engine, "log_milestone", spy)
  ctx = _ctx().model_copy(update={"pool_branch": True})
  engine = B3DiffusionEngine()
  engine.setup(FakeModelClient(reference_pool=ctx.reference_rows), ctx)
  assert "b3_fit_skipped" in seen
  assert "b3_fit" not in seen and "generation_plan" not in seen
  assert not engine.modelled_columns
  engine.teardown()


def test_the_default_settings_are_the_documented_model():
  settings = DEFAULT_CONFIG.diffusion
  assert (settings.layers, settings.hidden_width) == (3, 512)
  assert 50 <= settings.sample_steps <= 100
  assert settings.max_encoded_width <= settings.hidden_width
  assert model.STEPS == 1000


def test_a_row_wider_than_the_hidden_layers_is_refused():
  with pytest.raises(ValidationError, match="must not exceed hidden_width"):
    DiffusionSettings(hidden_width=64, max_encoded_width=65)
  assert DiffusionSettings(
      hidden_width=64, max_encoded_width=64).max_encoded_width == 64


def test_the_fit_seed_follows_the_sample_the_table_and_the_settings():
  settings = DEFAULT_CONFIG.diffusion
  layout = [{"column": "amount", "kind": "number", "features": 1}]
  seed = fit.fit_seed("digest-a", "p.d.t", settings, layout)
  assert seed == fit.fit_seed("digest-a", "p.d.t", settings, layout)
  assert 0 <= seed < 2**63
  others = {
      fit.fit_seed("digest-b", "p.d.t", settings, layout),
      fit.fit_seed("digest-a", "p.d.u", settings, layout),
      fit.fit_seed("digest-a", "p.d.t",
                   settings.model_copy(update={"fit_steps": 7}), layout),
      fit.fit_seed("digest-a", "p.d.t", settings, [{
          **layout[0], "features": 2
      }]),
  }
  assert len(others) == 4 and seed not in others


def test_a_small_sample_is_not_passed_over_without_end():
  settings = DiffusionSettings(fit_steps=3000, batch_rows=512)
  assert fit.planned_steps(10_000, settings) == 3000
  # 2 rows: every step sees both, and 500 passes are 500 steps.
  assert fit.planned_steps(2, settings) == fit.MAX_PASSES
  assert fit.planned_steps(1_000, settings) == 977
  assert fit.planned_steps(10_000,
                           settings.model_copy(update={"fit_steps": 9})) == 9


def test_the_schedule_and_the_steps_the_sampler_visits():
  levels = model.signal_levels()
  assert levels.shape == (model.STEPS,)
  assert np.all(np.diff(levels) < 0)
  assert 0.0 < levels[-1] < 1e-4 and 0.999 < levels[0] < 1.0
  steps = model.sampling_steps(50)
  assert len(steps) == 50 and steps[-1] == 0
  assert steps == sorted(steps, reverse=True)
  assert steps[0] == model.STEPS - 1
  assert model.sampling_steps(1) == [model.STEPS - 1]
  assert model.sampling_steps(5000) == list(range(model.STEPS - 1, -1, -1))
