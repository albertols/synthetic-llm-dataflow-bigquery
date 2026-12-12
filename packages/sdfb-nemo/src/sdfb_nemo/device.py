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
"""Where a fit runs and at which precision.

NeMo Safe Synthesizer trains in bfloat16 on CUDA and assumes nothing else.
Three other cases exist for this project:

    CUDA below compute capability 8.0 (a T4)   float16: bfloat16 is not
        accelerated there, and `torch.cuda.is_bf16_supported()` still says
        yes, so the capability is what is asked
    Apple's Metal (a development Mac)          bfloat16, measured; a
        correctness path only (ADR 0047)
    no accelerator                             float32 on the CPU: a smoke
        test of the code, not a fit anyone waits for

The rule on the serving side is the same one
(`sdfb_beam.handlers.vllm_client`: bfloat16 needs capability 8.0).

Design: docs/DESIGN.md §2 Engines; §3 Serving
(ADR 0014, 0047, 0054).
"""

from __future__ import annotations

from dataclasses import dataclass

CUDA = "cuda"
MPS = "mps"
CPU = "cpu"
BF16 = "bf16"
FP16 = "fp16"
FP32 = "fp32"
# The first CUDA compute capability with accelerated bfloat16 (Ampere).
BF16_CAPABILITY = (8, 0)


@dataclass(frozen=True)
class Device:
  """The accelerator a fit runs on."""

  kind: str
  precision: str
  name: str
  capability: tuple[int, int] | None = None

  @property
  def upstream(self) -> bool:
    """True where NeMo Safe Synthesizer's own settings apply unchanged."""
    return self.kind == CUDA and self.precision == BF16


def choose(wanted: str = "auto") -> Device:
  """The device for this process: ``wanted``, or the best one present."""
  import torch  # pylint: disable=import-outside-toplevel

  kind = wanted
  if kind == "auto":
    if torch.cuda.is_available():
      kind = CUDA
    elif torch.backends.mps.is_available():
      kind = MPS
    else:
      kind = CPU
  if kind == CUDA:
    capability = torch.cuda.get_device_capability(0)
    return Device(
        kind=CUDA,
        precision=precision_of(capability),
        name=torch.cuda.get_device_name(0),
        capability=(int(capability[0]), int(capability[1])))
  if kind == MPS:
    return Device(kind=MPS, precision=BF16, name="Apple Metal")
  if kind == CPU:
    return Device(kind=CPU, precision=FP32, name="cpu")
  raise ValueError(f"unknown device {wanted!r}: auto, cuda, mps or cpu")


def precision_of(capability: tuple[int, int]) -> str:
  """bfloat16 where the GPU accelerates it, float16 below."""
  return BF16 if tuple(capability) >= BF16_CAPABILITY else FP16


__all__ = [
    "BF16",
    "BF16_CAPABILITY",
    "CPU",
    "CUDA",
    "FP16",
    "FP32",
    "MPS",
    "Device",
    "choose",
    "precision_of",
]
