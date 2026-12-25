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
"""The diffusion model of `b3_diffusion`: schedule, denoiser, sampler.

A Gaussian diffusion over the encoded row (`encoding.py`), in the manner of
TabDDPM (ADR 0052):

  forward    a row `x0` is noised in `STEPS` = 1,000 steps on the cosine
             schedule: `x_t = sqrt(a_t) x0 + sqrt(1 - a_t) eps`
  denoiser   an MLP that reads `x_t` and the step and predicts `eps`; the
             loss is the squared error of that prediction. The step enters
             as a sinusoidal embedding added to the first hidden layer; the
             activations are SiLU
  sampler    DDIM with no added noise: from pure noise at the last step, a
             few dozen of the 1,000 steps, each one the row the denoiser
             implies (clamped to the range the features can take) moved
             back to a lower noise level

**What the MLP is asked for.** Not the noise itself. The prediction is
`sqrt(1 - a_t) x_t + sqrt(a_t) f`, with `f` the MLP's output plus one linear
map straight from its input (`skip.weight`, zero at the start). At high
noise the noise is nearly `x_t`, and at low noise it is `x_t` minus the row,
scaled up: either way an MLP alone has to carry its whole input through
hidden layers barely wider than it. On an invented table of 100 columns (457
features, hidden width 512) the plain MLP implied rows further from the
truth than the column means from step 700 up, and the scores it sampled were
2.8 times too wide. With the first term alone the mean error of a pair's
correlation was 0.056; with both it is 0.008 (ADR 0052, D4).

The denoiser is a dictionary of tensors and two functions, not an
`nn.Module`: it is initialised from a seeded generator, moved between
devices and pickled as plain data.

PyTorch is imported inside the functions that use it: importing this module
needs NumPy only, and `torch_problem` says why PyTorch cannot be used here.

Design: docs/DESIGN.md §2 Engines
(ADR 0052).
"""

# Heavy or optional dependencies are imported lazily, where they are used.
# pylint: disable=import-outside-toplevel

from __future__ import annotations

import importlib
import math
from typing import Any

import numpy as np

# Noise levels the model is fitted on.
STEPS = 1000
# Offset of the cosine schedule (Nichol and Dhariwal 2021, section 3.2).
_COSINE_OFFSET = 0.008
# No step removes more than this share of what is left of the signal.
_BETA_MAX = 0.999
# Width of the sinusoidal step embedding.
STEP_FEATURES = 128
_MAX_PERIOD = 10_000.0

_INSTALL_HINT = (
    "b3_diffusion needs PyTorch, which this environment does not have. It "
    "ships with the `embedding` extra of sdfb-beam: install it with "
    "`uv sync --group dev --extra embedding` (a GPU image: `--package "
    "sdfb-beam --extra gpu --extra embedding`), or launch with another "
    "--engine.")


class TorchMissingError(RuntimeError):
  """PyTorch cannot be imported where `b3_diffusion` has to run."""


def torch_problem() -> str | None:
  """Why PyTorch cannot be used in this process, or None when it can.

    Cheap after the first call (the import is cached). A launcher can ask
    before it submits a job; the engine asks in `setup()`.
    """
  try:
    importlib.import_module("torch")
  except Exception as exc:  # pylint: disable=broad-exception-caught
    # Not only ImportError: a broken install fails in its own ways.
    return f"{_INSTALL_HINT} ({type(exc).__name__}: {exc})"
  return None


def require_torch() -> Any:
  """The `torch` module, or `TorchMissingError` with what to install."""
  problem = torch_problem()
  if problem is not None:
    raise TorchMissingError(problem)
  return importlib.import_module("torch")


def signal_levels(steps: int = STEPS) -> np.ndarray:
  """`a_t` for t = 0 .. steps-1: the share of the signal's variance left
    after step `t` of the cosine schedule, strictly between 0 and 1."""
  grid = np.arange(steps + 1, dtype="float64") / steps
  curve = np.cos(
      (grid + _COSINE_OFFSET) / (1.0 + _COSINE_OFFSET) * math.pi / 2.0)**2
  betas = np.minimum(1.0 - curve[1:] / curve[:-1], _BETA_MAX)
  return np.asarray(np.cumprod(1.0 - betas), dtype="float64")


def sampling_steps(count: int, steps: int = STEPS) -> list[int]:
  """The noise levels a sampler of `count` steps visits, highest first:
    evenly spaced from the last step down to step 0."""
  count = max(1, min(int(count), steps))
  picked = np.rint(np.linspace(steps - 1, 0, count)).astype("int64")
  return list(dict.fromkeys(picked.tolist()))


def init_params(torch: Any, width: int, hidden: int, layers: int,
                generator: Any) -> dict[str, Any]:
  """The denoiser's tensors, drawn from `generator` (CPU, float32).

    Every weight is uniform in +-1/sqrt(fan_in), PyTorch's own default for a
    linear layer, drawn here so that the generator alone decides it.
    """

  def linear(name: str, fan_in: int, fan_out: int) -> dict[str, Any]:
    bound = 1.0 / math.sqrt(fan_in)
    weight = torch.empty(fan_out, fan_in).uniform_(
        -bound, bound, generator=generator)
    bias = torch.empty(fan_out).uniform_(-bound, bound, generator=generator)
    return {f"{name}.weight": weight, f"{name}.bias": bias}

  params: dict[str, Any] = {}
  params.update(linear("step.0", STEP_FEATURES, hidden))
  params.update(linear("step.1", hidden, hidden))
  params.update(linear("hidden.0", width, hidden))
  for i in range(1, layers):
    params.update(linear(f"hidden.{i}", hidden, hidden))
  params.update(linear("out", hidden, width))
  # The straight path from the input to the output starts at nothing.
  params["skip.weight"] = torch.zeros(width, width)
  return params


def _step_features(torch: Any, step: Any) -> Any:
  """Sinusoidal features of a batch of step indices."""
  half = STEP_FEATURES // 2
  rates = torch.exp(
      -math.log(_MAX_PERIOD) *
      torch.arange(half, dtype=torch.float32, device=step.device) / half)
  angles = step.to(torch.float32)[:, None] * rates[None, :]
  return torch.cat([torch.cos(angles), torch.sin(angles)], dim=1)


def predict_noise(torch: Any, params: dict[str, Any], noised: Any, step: Any,
                  levels: Any) -> Any:
  """The denoiser: the noise it reads in `noised` rows at `step`.

    `levels` is `signal_levels()` as a tensor. The MLP's output `f` is not
    the noise itself: the prediction is `sqrt(1 - a) x_t + sqrt(a) f`, so
    that at high noise, where the noise is nearly `x_t`, the MLP has nothing
    to copy from its input to its output (module docstring).
    """
  level = levels[step][:, None]
  return (torch.sqrt(1.0 - level) * noised +
          torch.sqrt(level) * _mlp(torch, params, noised, step))


def _mlp(torch: Any, params: dict[str, Any], noised: Any, step: Any) -> Any:
  """The hidden layers, plus one linear map straight from the input."""
  linear = torch.nn.functional.linear
  silu = torch.nn.functional.silu
  layers = sum(1 for name in params if name.startswith("hidden.")) // 2
  when = silu(
      linear(
          _step_features(torch, step), params["step.0.weight"],
          params["step.0.bias"]))
  when = linear(when, params["step.1.weight"], params["step.1.bias"])
  h = silu(
      linear(noised, params["hidden.0.weight"], params["hidden.0.bias"]) + when)
  for i in range(1, layers):
    h = silu(
        linear(h, params[f"hidden.{i}.weight"], params[f"hidden.{i}.bias"]))
  return (linear(h, params["out.weight"], params["out.bias"]) +
          linear(noised, params["skip.weight"]))


def denoise(torch: Any, params: dict[str, Any], noise: Any, levels: Any,
            steps: list[int], low: Any, high: Any) -> Any:
  """DDIM, deterministic: rows of standard normal `noise` taken down
    through `steps`.

    `levels` is `signal_levels()` as a tensor, `low` and `high` the range of
    each feature. At every step the row the denoiser implies is clamped to
    that range before it is used.
    """
  x = noise
  with torch.no_grad():
    for i, step in enumerate(steps):
      level = levels[step]
      at = torch.full((x.shape[0],), step, device=x.device, dtype=torch.long)
      eps = predict_noise(torch, params, x, at, levels)
      row = (x - torch.sqrt(1.0 - level) * eps) / torch.sqrt(level)
      row = torch.minimum(torch.maximum(row, low), high)
      if i + 1 == len(steps):
        return row
      eps = (x - torch.sqrt(level) * row) / torch.sqrt(1.0 - level)
      lower = levels[steps[i + 1]]
      x = torch.sqrt(lower) * row + torch.sqrt(1.0 - lower) * eps
  return x


__all__ = [
    "STEPS", "STEP_FEATURES", "TorchMissingError", "denoise", "init_params",
    "predict_noise", "require_torch", "sampling_steps", "signal_levels",
    "torch_problem"
]
