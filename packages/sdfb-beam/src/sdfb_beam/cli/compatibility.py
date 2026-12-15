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
"""The launcher's side of serving compatibility (ADR 0055).

Once the config is resolved, the launch's model, GPU, dtype and context are
put to the compatibility registry (`sdfb_core.compatibility.resolve`). What
it changes is the launch's config from then on, so the generation record
holds what ran:

    serving.gpu          the cheapest profile the model runs on
    serving.vllm_dtype   the dtype the model and that profile can run

`serving.vllm_max_model_len` is reported and left as asked: the model
client caps it at the checkpoint on the worker's own disk
(`VLLMModelClient._capped_server_kwargs`), and an adapter of
`b5_nemo_safe_synthesizer` is keyed by the value the launch asked for.

The Composer DAG makes the same GPU decision from its mirror of the
registry, since the worker machine is its to choose; a launch that reaches
here on a card the model cannot run on is stopped.

Design: docs/DESIGN.md §3 Serving; §8 Configuration
(ADR 0055).
"""
from __future__ import annotations

import dataclasses
import logging
from collections.abc import Iterable

from sdfb_core.compatibility import (IncompatibleError, Request, Resolution,
                                     registry, resolve)
from sdfb_core.compatibility.resolve import KEY_CONTEXT, KEY_DTYPE, KEY_GPU
from sdfb_core.config.model import GeneratorConfig
from sdfb_core.config.resolve import ConfigResolution
from sdfb_core.observability import log_milestone

CLIENT_VLLM = "vllm"
CLIENT_FAKE = "fake"
ENGINE_NEMO = "b5_nemo_safe_synthesizer"
_ACCELERATOR = "worker_accelerator="


def _context(config: GeneratorConfig) -> int | None:
  text = str(config.serving.vllm_max_model_len or "").strip()
  return int(text) if text.isdigit() and int(text) > 0 else None


def _pools(config: GeneratorConfig) -> bool:
  """Whether the launch may ask the model for a free-text pool."""
  if config.generation.engine == ENGINE_NEMO:
    return config.nemo.text_columns == "pool"
  return True


def decide(config: GeneratorConfig) -> Resolution | None:
  """What ``config`` serves with; None for a launch with no model server.

    Raises:
      IncompatibleError: no GPU profile runs the model.
    """
  serving = config.serving
  if serving.client_type == CLIENT_FAKE or not serving.model_uri:
    return None
  decided = resolve(
      Request(
          model_uri=serving.model_uri,
          gpu=serving.gpu,
          dtype=serving.vllm_dtype,
          context=_context(config),
          pools=_pools(config),
      ))
  if serving.client_type == CLIENT_VLLM:
    return decided
  # The local Apple Silicon server: no GPU profile and no dtype apply.
  return dataclasses.replace(
      decided,
      gpu=serving.gpu,
      dtype=serving.vllm_dtype,
      adjustments=tuple(a for a in decided.adjustments if a.key == KEY_CONTEXT),
      notes=tuple(note for note in decided.notes if "float16" not in note),
  )


def apply(
    resolution: ConfigResolution) -> tuple[ConfigResolution, Resolution | None]:
  """``resolution`` with the GPU and dtype the launch runs with, and the
    decision behind them.

    Raises:
      IncompatibleError: no GPU profile runs the model.
    """
  config = resolution.config
  decided = decide(config)
  if decided is None:
    return resolution, None
  serving = config.serving
  update: dict[str, object] = {}
  if decided.adjusted(KEY_GPU) is not None:
    update["gpu"] = decided.gpu
  if decided.adjusted(KEY_DTYPE) is not None:
    update["vllm_dtype"] = decided.dtype
  if not update:
    return resolution, decided
  config = config.model_copy(
      update={"serving": serving.model_copy(update=update)})
  return dataclasses.replace(resolution, config=config), decided


def log(decided: Resolution | None, config: GeneratorConfig) -> None:
  """The decision, as milestones: what the launch serves with, then one
    WARNING per value it asked for and does not run with."""
  if decided is None:
    return
  # The local Apple Silicon server has no GPU profile and no dtype to name.
  hardware = ({
      "gpu": config.serving.gpu,
      "dtype": config.serving.effective_vllm_dtype
  } if config.serving.client_type == CLIENT_VLLM else {})
  log_milestone(
      "serving_resolved",
      model=decided.model or "unregistered",
      family=decided.family or "unknown",
      context=decided.context if decided.context is not None else "unknown",
      native_context=(decided.native_context
                      if decided.native_context is not None else "unknown"),
      adjusted=len(decided.adjustments),
      **hardware,
  )
  for adjustment in decided.adjustments:
    log_milestone(
        "serving_adjusted", level=logging.WARNING, **adjustment.as_dict())
  for note in decided.notes:
    log_milestone("serving_note", level=logging.WARNING, note=note)


def record(decided: Resolution | None) -> list[dict[str, str]]:
  """The adjustments as the generation record keeps them (`derived`)."""
  return [a.as_dict() for a in decided.adjustments] if decided else []


def check_accelerator(config: GeneratorConfig,
                      experiments: Iterable[str] | None) -> None:
  """Compare the card the job was launched with to the GPU the launch
    serves on, when the job's experiments name one.

    The worker machine is chosen by whatever launched the job (the Composer
    DAG, a script), before this code runs. A cheaper card than the model
    needs cannot work, so the launch stops here and says what to pass; any
    other difference is said and left.

    Raises:
      SystemExit: the job's card is a cheaper profile than the model runs on.
    """
  if config.serving.client_type != CLIENT_VLLM:
    return
  named = next((str(e).strip()[len(_ACCELERATOR):]
                for e in experiments or ()
                if str(e).strip().startswith(_ACCELERATOR)), "")
  kind = next((part[len("type:"):]
               for part in named.split(";")
               if part.startswith("type:")), "")
  reg = registry()
  wanted = reg.gpu(config.serving.gpu)
  if not kind or kind == wanted.accelerator:
    return
  launched = next((gpu for gpu in reg.gpus.values() if gpu.accelerator == kind),
                  None)
  if launched is not None and launched.cost_rank < wanted.cost_rank:
    raise SystemExit(
        f"the job was launched with a {launched.name} ({kind}), and "
        f"{config.serving.model_uri} is served on gpu={wanted.name} "
        f"({wanted.accelerator}): launch it with gpu={wanted.name} "
        f"(machine {wanted.machine_type}). The Composer DAG chooses that "
        "machine by itself from the same registry; a DAG older than the "
        "image does not")
  log_milestone(
      "accelerator_mismatch",
      level=logging.WARNING,
      launched=kind,
      gpu=wanted.name,
      expected=wanted.accelerator,
      note="the job's card is not the one serving.gpu names; the dtype and "
      "the fit's precision were chosen for serving.gpu",
  )


__all__ = [
    "IncompatibleError", "apply", "check_accelerator", "decide", "log", "record"
]
