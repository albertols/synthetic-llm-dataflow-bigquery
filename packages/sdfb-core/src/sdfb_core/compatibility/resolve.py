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
"""What a launch serves with, given what it asked for (ADR 0055).

The model is the anchor: it is what the launch is about, and for
`b5_nemo_safe_synthesizer` what its adapters were trained on. Everything
around it gives way, cheapest first:

    a dtype the model or the card cannot run   -> the one they can
    a context above the checkpoint's own       -> the checkpoint's own
    a GPU the model cannot run on              -> the cheapest one it can

A value the launch asked for and that works is kept, whatever the default
is. Each change is an `Adjustment` that says what was asked, what runs and
why; a launch with nothing that works (`IncompatibleError`) is refused.

Pure: the registry in, a decision out. The Composer DAG reads the same
decisions from a mirror of them (`mirror`), since it cannot import this.

Design: docs/DESIGN.md §3 Serving; §8 Configuration
(ADR 0055).
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from sdfb_core.compatibility.facts import (MIN_POOL_CONTEXT,
                                           NON_KV_OVERHEAD_BYTES,
                                           capped_context, card_budget,
                                           fit_context)
from sdfb_core.compatibility.registry import (BFLOAT16, FLOAT16,
                                              FLOAT16_ASSUMED, FLOAT16_UNSAFE,
                                              Family, Gpu, Model, Registry,
                                              normalized, registry)

# `serving.vllm_dtype: auto`: the checkpoint's own dtype.
DTYPE_AUTO = "auto"
KEY_GPU = "serving.gpu"
KEY_DTYPE = "serving.vllm_dtype"
KEY_CONTEXT = "serving.vllm_max_model_len"
# Why a model does not run on a GPU profile.
PROBLEM_DTYPE = "dtype"
PROBLEM_MEMORY = "memory"
_GIB = 1024**3


class IncompatibleError(ValueError):
  """Nothing the registry knows runs this launch; the message says why."""


@dataclass(frozen=True)
class Request:
  """What a launch asks to serve with."""
  model_uri: str
  gpu: str
  # serving.vllm_dtype: None = the GPU profile's, `auto` = the checkpoint's.
  dtype: str | None = None
  # serving.vllm_max_model_len: None = no cap.
  context: int | None = None
  # The launch asks the model for free-text pools (b1_rag, b2_library, and
  # b5_nemo_safe_synthesizer under nemo.text_columns: pool).
  pools: bool = False


@dataclass(frozen=True)
class Adjustment:
  """One value a launch asked for and does not run with."""
  key: str
  requested: str
  effective: str
  reason: str

  def as_dict(self) -> dict[str, str]:
    return {
        "key": self.key,
        "requested": self.requested,
        "effective": self.effective,
        "reason": self.reason,
    }


@dataclass(frozen=True)
class Resolution:
  """What the launch serves with."""
  gpu: str
  # serving.vllm_dtype as it should be; None stays "the GPU profile's".
  dtype: str | None
  # The context the server is expected to start with; None = unknown here.
  context: int | None
  native_context: int | None
  # The registry's name for the model, "" for one it does not hold.
  model: str
  family: str
  adjustments: tuple[Adjustment, ...] = ()
  # Nothing changed, but the launch should hear it.
  notes: tuple[str, ...] = ()

  def adjusted(self, key: str) -> Adjustment | None:
    return next((a for a in self.adjustments if a.key == key), None)


def _label(model_uri: str, model: Model | None, family: Family | None) -> str:
  if model is not None:
    return f"{model.name} ({model.path})"
  if family is not None:
    return f"a {family.name}-family model ({model_uri})"
  return model_uri


def gpu_problem(gpu: Gpu, family: Family | None,
                model: Model | None) -> tuple[str, str] | None:
  """Why the model cannot be served on ``gpu``, as `(code, sentence)`, or
    None when nothing known speaks against it."""
  if (family is not None and family.float16 == FLOAT16_UNSAFE and
      not gpu.bfloat16):
    return (PROBLEM_DTYPE, f"the {family.name} family runs in bfloat16 only, "
            f"which a {gpu.name} (compute capability "
            f"{gpu.compute_capability}) does not accelerate")
  if model is None:
    return None
  budget = card_budget(gpu.memory_bytes)
  load = model.load_bytes
  need = min(MIN_POOL_CONTEXT, model.context)
  if model.kv_bytes_per_token is None:
    fits = budget - load - NON_KV_OVERHEAD_BYTES > 0
  else:
    fits = fit_context(
        need,
        budget_bytes=budget,
        weights_bytes=load,
        kv_bytes_per_token=model.kv_bytes_per_token) >= need
  if fits:
    return None
  return (PROBLEM_MEMORY,
          f"its weights ({load / _GIB:.1f} GiB) and a context of {need:,} "
          f"tokens do not fit the {budget / _GIB:.1f} GiB a server takes of "
          f"a {gpu.name} ({gpu.memory_gib:g} GiB)")


def compatible_gpus(reg: Registry, family: Family | None,
                    model: Model | None) -> tuple[str, ...]:
  """The GPU profiles the model can be served on, cheapest first."""
  return tuple(
      gpu.name
      for gpu in reg.by_cost
      if gpu_problem(gpu, family, model) is None)


def _dtype(request: Request, gpu: Gpu, family: Family | None,
           model: Model | None) -> tuple[str | None, Adjustment | None]:
  asked = request.dtype
  if asked == FLOAT16 and family is not None and (family.float16
                                                  == FLOAT16_UNSAFE):
    return BFLOAT16, Adjustment(KEY_DTYPE, FLOAT16, BFLOAT16, family.evidence)
  if asked == BFLOAT16 and not gpu.bfloat16:
    return FLOAT16, Adjustment(
        KEY_DTYPE, BFLOAT16, FLOAT16,
        f"a {gpu.name} (compute capability {gpu.compute_capability}) does "
        "not accelerate bfloat16")
  if (asked == DTYPE_AUTO and not gpu.bfloat16 and model is not None and
      model.dtype == BFLOAT16):
    return FLOAT16, Adjustment(
        KEY_DTYPE, DTYPE_AUTO, FLOAT16,
        f"the checkpoint is bfloat16, which a {gpu.name} (compute "
        f"capability {gpu.compute_capability}) does not accelerate")
  return asked, None


def resolve(request: Request, reg: Registry | None = None) -> Resolution:
  """What ``request`` serves with.

    Raises:
      IncompatibleError: no GPU profile of the registry runs the model.
    """
  reg = reg or registry()
  family = reg.family_of(request.model_uri)
  model = reg.model_of(request.model_uri)
  label = _label(request.model_uri, model, family)
  adjustments: list[Adjustment] = []
  notes: list[str] = []

  gpu = reg.gpu(request.gpu)
  problem = gpu_problem(gpu, family, model)
  if problem is not None:
    options = compatible_gpus(reg, family, model)
    if not options:
      profiles = ", ".join(reg.gpus)
      raise IncompatibleError(
          f"{label} runs on no GPU profile of the compatibility registry "
          f"({profiles}): {problem[1]}")
    adjustments.append(
        Adjustment(KEY_GPU, gpu.name, options[0], f"{label}: {problem[1]}"))
    gpu = reg.gpu(options[0])

  dtype, changed = _dtype(request, gpu, family, model)
  if changed is not None:
    adjustments.append(changed)
  served = dtype if dtype not in (None, DTYPE_AUTO) else (
      gpu.dtype if dtype is None else (model.dtype if model else ""))
  if (served == FLOAT16 and family is not None and
      family.float16 == FLOAT16_ASSUMED):
    notes.append(f"the {family.name} family is served in float16, which "
                 "has not been measured for it here")

  native = model.context if model is not None else None
  context = (
      native if request.context is None else capped_context(
          request.context, native))
  if (request.context is not None and native is not None and
      request.context > native):
    adjustments.append(
        Adjustment(
            KEY_CONTEXT, str(request.context), str(native),
            f"{label} has a context of {native:,} tokens, and a server "
            "refuses a longer one"))
  if request.pools and context is not None and context < MIN_POOL_CONTEXT:
    notes.append(
        f"{label} is served with a context of {context:,} tokens: a "
        "free-text pool request asks for 2,048 tokens beside its prompt and "
        f"needs {MIN_POOL_CONTEXT:,}. A column whose text the model is "
        "asked for in a pool will fail")
  return Resolution(
      gpu=gpu.name,
      dtype=dtype,
      context=context,
      native_context=native,
      model=model.name if model is not None else "",
      family=family.name if family is not None else "",
      adjustments=tuple(adjustments),
      notes=tuple(notes),
  )


# -- the Composer mirror ------------------------------------------------------
MIRROR_BEGIN = "# >>> compatibility mirror (generated; do not edit)"
MIRROR_END = "# <<< compatibility mirror"


def _verdicts(reg: Registry, family: Family | None,
              model: Model | None) -> dict[str, Any]:
  problems = {
      gpu.name: problem[0]
      for gpu in reg.by_cost
      if (problem := gpu_problem(gpu, family, model)) is not None
  }
  return {"gpus": list(compatible_gpus(reg, family, model)), "why": problems}


def mirror(reg: Registry | None = None) -> dict[str, Any]:
  """What the Composer DAG needs of the registry, decided here: each GPU
    profile's machine and accelerator, and for each family and each model
    the profiles it runs on (cheapest first) and why not the others."""
  reg = reg or registry()
  return {
      "gpus": {
          gpu.name: {
              "machine_type": gpu.machine_type,
              "accelerator": gpu.accelerator,
              "driver": gpu.driver,
          } for gpu in reg.gpus.values()
      },
      "families": [{
          "name": family.name,
          "match": family.match,
          "nemo": family.nemo,
          **_verdicts(reg, family, None),
      } for family in reg.families],
      "models": {
          normalized(model.path): {
              "name": model.name,
              "context": model.context,
              **_verdicts(reg, reg.family(model.family), model),
          } for model in reg.models.values()
      },
  }


def render_mirror(reg: Registry | None = None) -> str:
  """The block `composer/sdfb_batches.py` holds between `MIRROR_BEGIN` and
    `MIRROR_END`, both lines included."""
  body = json.dumps(mirror(reg), indent=1)
  fence = chr(34) * 3  # a triple-quoted string, spelled without one
  return (f"{MIRROR_BEGIN}\n"
          f"_COMPATIBILITY_JSON = {fence}\n{body}\n{fence}\n"
          f"{MIRROR_END}")


__all__ = [
    "DTYPE_AUTO",
    "KEY_CONTEXT",
    "KEY_DTYPE",
    "KEY_GPU",
    "MIRROR_BEGIN",
    "MIRROR_END",
    "PROBLEM_DTYPE",
    "PROBLEM_MEMORY",
    "Adjustment",
    "IncompatibleError",
    "Request",
    "Resolution",
    "compatible_gpus",
    "gpu_problem",
    "mirror",
    "render_mirror",
    "resolve",
]
