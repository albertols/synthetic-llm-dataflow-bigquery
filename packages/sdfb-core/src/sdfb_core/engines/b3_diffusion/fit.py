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
"""Fitting the diffusion model of `b3_diffusion`, and sampling from the fit.

`fit_model` runs once per worker process, in the engine's `setup()`: a fixed
number of optimiser steps over the encoded reference rows, each on
`batch_rows` of them at random noise levels, the loss the squared error of
the predicted noise (ADR 0052). Two things can end it sooner: a sample so
small that the steps would pass over it more than `MAX_PASSES` times, and
the wall clock (`fit_seconds_max`).

**Reproducible.** Everything random comes from one CPU generator seeded by
`fit_seed`: the initial weights, the rows of each step, their noise levels
and their noise. The seed is a hash of the reference digest, the table, the
`diffusion` settings and the encoded layout, so two workers of one launch
fit from the same numbers. They fit the same model where their arithmetic is
the same (one machine type, one device); a fit the wall clock stopped
depends on how fast the machine was, and says so (`stopped="seconds"`).

`FittedModel.sample` draws its noise from a CPU generator too, seeded per
call, and denoises it in chunks on the fit's device.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from sdfb_core.config.model import DiffusionSettings
from sdfb_core.engines.b3_diffusion import model

# A small sample is not passed over more often than this: beyond it the
# model only learns the rows by heart.
MAX_PASSES = 500
# AdamW's peak rate; it rises over the first steps and falls on a cosine.
_LEARNING_RATE = 2e-3
_WARMUP_STEPS = 100
_GRADIENT_NORM_MAX = 1.0
# Rows denoised at once: bounds the sampler's memory whatever is asked for.
SAMPLE_CHUNK_ROWS = 8192
# Free GPU memory below which the fit stays on the CPU: the card is the
# model server's first (ADR 0014), and the row model is small enough to do
# without it.
_MIN_FREE_VRAM_BYTES = 1 << 30
# The loss reported is the mean over this many last steps.
_LOSS_WINDOW = 50


def fit_seed(reference_digest: str, table: str, settings: DiffusionSettings,
             layout: Sequence[Mapping[str, Any]]) -> int:
  """The seed of one table's fit, in [0, 2**63): the same reference
    sample, table, settings and encoded layout give the same seed."""
  payload = json.dumps(
      {
          "digest": reference_digest,
          "table": table,
          "settings": settings.model_dump(mode="json"),
          "layout": list(layout),
      },
      sort_keys=True,
      separators=(",", ":"))
  digest = hashlib.blake2b(payload.encode(), digest_size=8).digest()
  return int.from_bytes(digest, "big") >> 1


def pick_device(torch: Any) -> str:
  """`cuda` when a GPU is there and has room, else `cpu`."""
  cuda = getattr(torch, "cuda", None)
  try:
    if cuda is None or not cuda.is_available():
      return "cpu"
    free = cuda.mem_get_info()[0]
  except Exception:  # pylint: disable=broad-exception-caught
    # A GPU that cannot answer is not one to fit on.
    return "cpu"
  return "cuda" if int(free) >= _MIN_FREE_VRAM_BYTES else "cpu"


def planned_steps(rows: int, settings: DiffusionSettings) -> int:
  """Optimiser steps a fit over `rows` rows takes when no clock stops it."""
  batch = max(1, min(settings.batch_rows, rows))
  return max(1, min(settings.fit_steps, math.ceil(MAX_PASSES * rows / batch)))


def _rate(step: int, steps: int) -> float:
  warmup = min(_WARMUP_STEPS, max(1, steps // 10))
  if step < warmup:
    return _LEARNING_RATE * (step + 1) / warmup
  done = (step - warmup) / max(1, steps - warmup)
  return _LEARNING_RATE * 0.5 * (1.0 + math.cos(math.pi * done))


@dataclass
class FittedModel:
  """A fitted denoiser and what its fit cost. Read-only once built, so
    several threads may sample from it at once."""

  params: dict[str, Any]
  low: np.ndarray
  high: np.ndarray
  # Per feature, the encoded sample's mean and variance: where the sampler
  # starts (`model.noised_start`).
  mean: np.ndarray
  variance: np.ndarray
  device: str
  sample_steps: int
  # What the fit did, for the `b3_fit` milestone.
  rows: int = 0
  steps: int = 0
  seconds: float = 0.0
  loss: float = 0.0
  stopped: str = "steps"

  @property
  def width(self) -> int:
    return int(self.low.shape[0])

  def __getstate__(self) -> dict:
    # Pickled as CPU tensors: the process that loads it may have no GPU.
    state = self.__dict__.copy()
    state["params"] = {k: v.detach().cpu() for k, v in self.params.items()}
    state["device"] = "cpu"
    return state

  def sample(self, n: int, seed: int) -> np.ndarray:
    """`n` encoded rows, float32. The same `seed` gives the same rows."""
    torch = model.require_torch()
    generator = torch.Generator(device="cpu")
    generator.manual_seed(int(seed) % (1 << 63))
    levels = torch.as_tensor(
        model.signal_levels(), dtype=torch.float32, device=self.device)
    low = torch.as_tensor(self.low, device=self.device)
    high = torch.as_tensor(self.high, device=self.device)
    mean = torch.as_tensor(self.mean, device=self.device)
    variance = torch.as_tensor(self.variance, device=self.device)
    steps = model.sampling_steps(self.sample_steps)
    out = np.empty((n, self.width), dtype="float32")
    for first in range(0, n, SAMPLE_CHUNK_ROWS):
      count = min(SAMPLE_CHUNK_ROWS, n - first)
      noise = torch.randn((count, self.width), generator=generator)
      start = model.noised_start(torch, noise.to(self.device), levels[steps[0]],
                                 mean, variance)
      rows = model.denoise(torch, self.params, start, levels, steps, low, high)
      out[first:first + count] = rows.cpu().numpy()
    return out


def fit_model(matrix: np.ndarray,
              settings: DiffusionSettings,
              *,
              seed: int,
              low: np.ndarray,
              high: np.ndarray,
              device: str | None = None) -> FittedModel:
  """Fit the denoiser on `matrix`, one encoded reference row per line.

    `low` and `high` are each feature's range (`TableEncoder.bounds`).
    `device` is picked here unless a caller pins it.
    """
  torch = model.require_torch()
  device = device or pick_device(torch)
  rows, width = matrix.shape
  generator = torch.Generator(device="cpu")
  generator.manual_seed(int(seed) % (1 << 63))
  params = {
      name: tensor.to(device).requires_grad_(True)
      for name, tensor in model.init_params(torch, width, settings.hidden_width,
                                            settings.layers, generator).items()
  }
  data = torch.as_tensor(matrix, dtype=torch.float32, device=device)
  levels = torch.as_tensor(
      model.signal_levels(), dtype=torch.float32, device=device)
  optimiser = torch.optim.AdamW(
      list(params.values()), lr=_LEARNING_RATE, weight_decay=0.0)
  batch = max(1, min(settings.batch_rows, rows))
  steps = planned_steps(rows, settings)
  losses: list[float] = []
  stopped = "steps"
  started = time.monotonic()
  done = 0
  for step in range(steps):
    if time.monotonic() - started > settings.fit_seconds_max:
      stopped = "seconds"
      break
    picked = torch.randint(0, rows, (batch,), generator=generator)
    at = torch.randint(0, model.STEPS, (batch,), generator=generator)
    noise = torch.randn((batch, width), generator=generator).to(device)
    clean = data[picked.to(device)]
    level = levels[at.to(device)][:, None]
    noised = torch.sqrt(level) * clean + torch.sqrt(1.0 - level) * noise
    predicted = model.predict_noise(torch, params, noised, at.to(device))
    loss = torch.mean((predicted - noise)**2)
    for group in optimiser.param_groups:
      group["lr"] = _rate(step, steps)
    optimiser.zero_grad(set_to_none=True)
    loss.backward()
    torch.nn.utils.clip_grad_norm_(list(params.values()), _GRADIENT_NORM_MAX)
    optimiser.step()
    losses.append(float(loss.detach()))
    done = step + 1
  tail = losses[-_LOSS_WINDOW:]
  return FittedModel(
      params={
          name: tensor.detach().requires_grad_(False)
          for name, tensor in params.items()
      },
      low=np.asarray(low, dtype="float32"),
      high=np.asarray(high, dtype="float32"),
      mean=np.asarray(matrix.mean(axis=0), dtype="float32"),
      variance=np.asarray(matrix.var(axis=0), dtype="float32"),
      device=device,
      sample_steps=settings.sample_steps,
      rows=rows,
      steps=done,
      seconds=round(time.monotonic() - started, 3),
      loss=round(sum(tail) / len(tail), 5) if tail else float("nan"),
      stopped=stopped)


__all__ = [
    "MAX_PASSES", "SAMPLE_CHUNK_ROWS", "FittedModel", "fit_model", "fit_seed",
    "pick_device", "planned_steps"
]
