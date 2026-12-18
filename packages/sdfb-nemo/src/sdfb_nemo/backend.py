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
"""NeMo Safe Synthesizer's training backend, with what a fit here needs added.

`HuggingFaceBackend` is used as NVIDIA ships it wherever its assumptions
hold (CUDA with accelerated bfloat16). `fit_backend` subclasses it for:

    a seed          upstream shuffles its training examples unseeded, so two
                    fits of one table differ; the assembler is given the
                    job's seed
    a watch         a wall-clock cap, a heartbeat line for the caller's log,
                    and the loss curve for the manifest
    other devices   float16 below CUDA capability 8.0, with the adapter kept
                    in float32 (`keep_trainable_in_float32`); on Metal and
                    the CPU, PyTorch's own AdamW instead of the paged
                    bitsandbytes one, an explicit device map and no CUDA
                    memory map

The methods overridden are not ones upstream calls public. `OVERRIDES` names
them, `check_overrides` refuses to run against a release that lacks one, and
the dependency is pinned exactly (`pyproject.toml`).

Design: docs/DESIGN.md §2 Engines
(ADR 0047, 0054).
"""

from __future__ import annotations

import gc
import json
import math
import sys
import time
from typing import Any

import torch
from nemo_safe_synthesizer.data_processing.assembler import (
    TrainingExampleAssembler,)
from nemo_safe_synthesizer.training.huggingface_backend import (
    HuggingFaceBackend,)
from transformers import TrainerCallback

from sdfb_nemo.device import BF16, CPU, CUDA, FP16, MPS, Device

# What this module overrides on `HuggingFaceBackend`.
OVERRIDES = (
    "prepare_config",
    "_build_base_training_args",
    "_create_example_assembler",
)
_DTYPES = {BF16: torch.bfloat16, FP16: torch.float16}
STOPPED_BY_RECORDS = "records"
STOPPED_BY_SECONDS = "seconds"


def check_overrides() -> None:
  """Fail before a fit when upstream no longer has a method this module
    overrides: a silent no-op override would train with the wrong settings."""
  missing = [
      name for name in OVERRIDES if not hasattr(HuggingFaceBackend, name)
  ]
  if missing:
    names = ", ".join(missing)
    raise RuntimeError(
        f"nemo_safe_synthesizer's HuggingFaceBackend has no {names}: "
        "sdfb_nemo.backend was written against another release")


def say(event: str, **fields: Any) -> None:
  """One JSON line on stdout: the caller forwards these to its own log."""
  print(json.dumps({"event": event, **fields}), flush=True)


def keep_trainable_in_float32(model: Any) -> int:
  """Cast the trainable parameters that are float16 to float32; return how
    many were.

    Under float16 (a GPU without accelerated bfloat16, a T4) the base model
    is loaded as halves, and so are the adapter's weights. The trainer's
    gradient scaler refuses to unscale half-precision gradients, so the
    parameters that are trained stay in float32 and the forward pass runs
    under autocast; the frozen ones stay as loaded. The parameter objects
    are kept, so an optimizer already built on them still holds them.
    """
  cast = 0
  for parameter in model.parameters():
    if parameter.requires_grad and parameter.dtype == torch.float16:
      parameter.data = parameter.data.float()
      cast += 1
  return cast


def is_out_of_memory(error: BaseException) -> bool:
  """Whether ``error`` is the accelerator running out of memory: CUDA's own
    exception, or Metal's RuntimeError that says so."""
  if isinstance(error, torch.OutOfMemoryError):
    return True
  return isinstance(error,
                    RuntimeError) and "out of memory" in str(error).lower()


def release_memory(device: Device) -> None:
  """Give the accelerator's cached memory back before a second attempt."""
  gc.collect()
  if device.kind == CUDA:
    torch.cuda.empty_cache()
  elif device.kind == MPS:
    torch.mps.empty_cache()


class FitWatch(TrainerCallback):
  """The fit's clock: a cap, a heartbeat and the loss curve."""

  def __init__(self, device: Device, seconds_cap: float,
               heartbeat_seconds: float) -> None:
    self.device = device
    self.seconds_cap = seconds_cap
    self.heartbeat_seconds = heartbeat_seconds
    self.started = 0.0
    self.last_beat = 0.0
    self.losses: list[float] = []
    # One point per loss the trainer logs, for the file a fit leaves beside
    # its adapter (`curve_points`); the manifest keeps the first and last.
    self.curve: list[dict[str, Any]] = []
    # The trainer's own arguments and the model's parameter counts, as the
    # fit ran with them.
    self.training: dict[str, Any] = {}
    self.parameters: dict[str, int] = {}
    self.optimizer_steps = 0
    self.max_steps = 0
    self.stopped_by = STOPPED_BY_RECORDS
    self.peak_memory_gb: float | None = None

  def on_train_begin(self, args, state, control, model=None, **kwargs):
    del control, kwargs
    if self.started:
      return  # NeMo's trainer announces the start to each callback twice
    self.started = self.last_beat = time.monotonic()
    self.max_steps = int(state.max_steps)
    self.training = training_arguments(args)
    self.parameters = parameter_counts(model)
    if self.device.kind == CUDA:
      torch.cuda.reset_peak_memory_stats()
    cast = 0
    if self.device.precision == FP16 and model is not None:
      cast = keep_trainable_in_float32(model)
    say("nemo_fit_begin",
        steps=self.max_steps,
        device=self.device.name,
        precision=self.device.precision,
        float32_parameters=cast)

  def on_log(self, args, state, control, logs=None, **kwargs):
    del args, control, kwargs
    if logs and "loss" in logs:
      loss = float(logs["loss"])
      self.losses.append(loss)
      step = int(getattr(state, "global_step", 0) or 0)
      # The trainer logs a step's loss more than once (a fit of 30 steps on
      # Metal, 2026-12-18, logged each twice): the curve keeps one point a
      # step.
      if self.curve and self.curve[-1]["step"] == step:
        return
      self.curve.append({
          "step":
              step,
          "seconds":
              round(time.monotonic() -
                    self.started, 1) if self.started else 0.0,
          "loss":
              loss,
          "learning_rate":
              logs.get("learning_rate"),
          "memory_gb":
              self.peak_memory_gb,
      })

  def on_substep_end(self, args, state, control, **kwargs):
    del args, control, kwargs
    self._release()
    # Inside an optimizer step too: one step is several micro-batches, and
    # the caller ends a fit it has not heard from for a while.
    self._beat(int(state.global_step))

  def on_step_end(self, args, state, control, **kwargs):
    del args, kwargs
    self._release()
    self._measure()
    self.optimizer_steps = int(state.global_step)
    self._beat(self.optimizer_steps)
    if time.monotonic() - self.started >= self.seconds_cap:
      self.stopped_by = STOPPED_BY_SECONDS
      control.should_training_stop = True

  def _beat(self, step: int) -> None:
    now = time.monotonic()
    if now - self.last_beat < self.heartbeat_seconds:
      return
    self.last_beat = now
    say("nemo_fit_progress",
        step=step,
        of=self.max_steps,
        seconds=round(now - self.started, 1),
        loss=self.losses[-1] if self.losses else None,
        memory_gb=self.peak_memory_gb)

  def _release(self) -> None:
    # Metal keeps a buffer of every size it has handed out. With examples of
    # different lengths that cache grew to 37 GiB around 5 GiB of live
    # tensors and ended a fit (2026-12-11); returned after each micro-batch
    # it stays flat.
    if self.device.kind == MPS:
      torch.mps.empty_cache()

  def _measure(self) -> None:
    if self.device.kind == CUDA:
      used = torch.cuda.max_memory_allocated() / 1e9
    elif self.device.kind == MPS:
      used = torch.mps.driver_allocated_memory() / 1e9
    else:
      return
    self.peak_memory_gb = round(max(self.peak_memory_gb or 0.0, used), 2)


# The trainer arguments a reader needs to turn steps into examples and
# tokens, and to see what the learning rate was doing when a cap cut the fit.
_TRAINING_ARGUMENTS = (
    "per_device_train_batch_size",
    "gradient_accumulation_steps",
    "learning_rate",
    "lr_scheduler_type",
    "warmup_ratio",
    "warmup_steps",
    "weight_decay",
    "num_train_epochs",
    "max_steps",
    "logging_steps",
    "optim",
)

# A thinned curve keeps its first point and its last.
_CURVE_ENDS = 2


def _plain(value: Any) -> Any:
  """``value`` as JSON holds it: a number or a string, a non-finite number
    as null (a file with `NaN` in it is not JSON), anything else by name."""
  if value is None or isinstance(value, (bool, int, str)):
    return value
  if isinstance(value, float):
    return value if math.isfinite(value) else None
  return str(getattr(value, "value", value))


def training_arguments(args: Any) -> dict[str, Any]:
  """The trainer's arguments named in `_TRAINING_ARGUMENTS`, as it holds
    them; one it does not have is left out."""
  return {
      name: _plain(getattr(args, name))
      for name in _TRAINING_ARGUMENTS
      if hasattr(args, name)
  }


def parameter_counts(model: Any) -> dict[str, int]:
  """How many parameters ``model`` has and how many of them are trained;
    empty when it cannot be asked."""
  try:
    total = trainable = 0
    for parameter in model.parameters():
      count = int(parameter.numel())
      total += count
      if parameter.requires_grad:
        trainable += count
  except Exception:  # pylint: disable=broad-exception-caught  # a note about the fit, never a reason to lose it
    return {}
  return {"total": total, "trainable": trainable}


def curve_points(curve: list[dict[str, Any]],
                 limit: int) -> list[dict[str, Any]]:
  """At most ``limit`` points of ``curve``, evenly spaced, the first and the
    last always among them, every value as JSON holds it."""
  if limit < _CURVE_ENDS or len(curve) <= limit:
    kept = curve
  else:
    last = len(curve) - 1
    kept = [curve[round(i * last / (limit - 1))] for i in range(limit)]
  return [{
      name: _plain(value) for name, value in point.items()
  } for point in kept]


def fit_backend(device: Device, seed: int) -> type[HuggingFaceBackend]:
  """`HuggingFaceBackend` for a fit on ``device``, seeded with ``seed``."""
  check_overrides()

  class FitBackend(HuggingFaceBackend):
    """Upstream's backend, seeded, on this job's device."""

    def _create_example_assembler(self, hf_dataset):
      return TrainingExampleAssembler.from_data(
          config=self.params,
          metadata=self.model_metadata,
          dataset=hf_dataset,
          tokenizer=self.tokenizer,
          cache_file_path=self.training_output_dir,
          is_timeseries=self.params.time_series.is_timeseries,
          timestamp_column=self.params.time_series.timestamp_column,
          seed=seed,
      )

    def prepare_config(self, add_max_memory: bool = True, **kwargs) -> None:
      if device.kind == CUDA:
        super().prepare_config(add_max_memory=add_max_memory, **kwargs)
      else:
        # The memory map is CUDA's; the device map upstream infers is too.
        super().prepare_config(add_max_memory=False, **kwargs)
        self.framework_load_params["device_map"] = {"": device.kind}
      self.framework_load_params["dtype"] = _DTYPES.get(device.precision,
                                                        torch.float32)

    def _build_base_training_args(self) -> dict:
      args = super()._build_base_training_args()
      args["seed"] = seed
      args["bf16"] = device.precision == BF16
      args["fp16"] = device.precision == FP16
      if device.kind != CUDA:
        # paged_adamw_32bit is bitsandbytes' and needs CUDA.
        args["optim"] = "adamw_torch"
        args["dataloader_pin_memory"] = False
      if device.kind == CPU:
        args["use_cpu"] = True
      return args

  return FitBackend


def python_version() -> str:
  return ".".join(str(part) for part in sys.version_info[:3])


__all__ = [
    "OVERRIDES",
    "STOPPED_BY_RECORDS",
    "STOPPED_BY_SECONDS",
    "FitWatch",
    "check_overrides",
    "curve_points",
    "fit_backend",
    "is_out_of_memory",
    "keep_trainable_in_float32",
    "parameter_counts",
    "python_version",
    "release_memory",
    "say",
    "training_arguments",
]
