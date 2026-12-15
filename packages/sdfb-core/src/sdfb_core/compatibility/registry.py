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
"""The serving compatibility registry, as data (`registry.yaml`).

What is known about each GPU profile, each model family and each staged
checkpoint is written once, in the YAML beside this module. This module reads
and checks it; `facts` reads a checkpoint's own files; `resolve` decides what a
launch serves with. It imports nothing of sdfb_core but the YAML's reader, so
`config.model` can take the GPU profiles from here.

Design: docs/DESIGN.md §3 Serving; §8 Configuration
(ADR 0055).
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

REGISTRY_VERSION = 1
REGISTRY_YAML = Path(__file__).resolve().parent / "registry.yaml"

# The first CUDA compute capability with accelerated bfloat16 (Ampere).
BF16_CAPABILITY = (8, 0)
FLOAT16 = "float16"
BFLOAT16 = "bfloat16"
# `families[].float16`: served in float16 here, known to fail in it, or
# allowed without a measurement.
FLOAT16_SAFE = "safe"
FLOAT16_UNSAFE = "unsafe"
FLOAT16_ASSUMED = "assumed"

_GB = 10**9
_GIB = 1024**3
_NOT_ALNUM = re.compile(r"[^a-z0-9]")


def normalized(text: str) -> str:
  """``text`` in lower case with only its letters and digits: how a model's
    `path` is looked for in a URI, so `tinyllama/1.1b-chat` is also found in
    a checkout's `models/tinyllama-1.1b-chat/v1`."""
  return _NOT_ALNUM.sub("", text.lower())


def _path(model_uri: str) -> str:
  """``model_uri`` without the scheme and bucket of a gs:// URI."""
  if model_uri.startswith("gs://"):
    return model_uri[len("gs://"):].partition("/")[2]
  return model_uri


class _Entry(BaseModel):
  model_config = ConfigDict(frozen=True, extra="forbid")


class Gpu(_Entry):
  """One `serving.gpu` value."""
  name: str = ""
  machine_type: str = Field(min_length=1)
  accelerator: str = Field(min_length=1)
  # The suffix of Dataflow's `install-nvidia-driver` option; empty = default.
  driver: str = ""
  memory_gib: float = Field(gt=0)
  compute_capability: str = Field(pattern=r"^\d+\.\d+$")
  dtype: Literal["float16", "bfloat16"]
  cost_rank: int = Field(ge=1)

  @property
  def capability(self) -> tuple[int, int]:
    major, minor = self.compute_capability.split(".")
    return int(major), int(minor)

  @property
  def bfloat16(self) -> bool:
    """Whether the card accelerates bfloat16."""
    return self.capability >= BF16_CAPABILITY

  @property
  def memory_bytes(self) -> int:
    return int(self.memory_gib * _GIB)

  @property
  def accelerator_experiment(self) -> str:
    """Dataflow's `worker_accelerator` experiment for one such card."""
    driver = f":{self.driver}" if self.driver else ""
    return (f"worker_accelerator=type:{self.accelerator};count:1;"
            f"install-nvidia-driver{driver}")


class Family(_Entry):
  """A model family: what holds for every checkpoint of it."""
  name: str = Field(min_length=1)
  match: str = Field(pattern=r"^[a-z0-9.]+$")
  nemo: bool
  float16: Literal["safe", "unsafe", "assumed"]
  evidence: str = Field(min_length=1)


class Model(_Entry):
  """One staged checkpoint."""
  name: str = ""
  path: str = Field(pattern=r"^[a-z0-9.]+/[a-z0-9.-]+$")
  family: str
  context: int = Field(ge=1)
  dtype: Literal["float16", "bfloat16", "float32"]
  weights_gb: float = Field(gt=0)
  load_gib: float | None = Field(default=None, gt=0)
  kv_bytes_per_token: int | None = Field(default=None, ge=1)

  @property
  def load_bytes(self) -> int:
    """What the server holds before its KV cache."""
    if self.load_gib is not None:
      return int(self.load_gib * _GIB)
    return int(self.weights_gb * _GB)


class Vllm(_Entry):
  checked: tuple[str, ...] = Field(min_length=1)


class Stack(_Entry):
  vllm: Vllm


class Registry(_Entry):
  """`registry.yaml`, checked."""
  registry_version: int
  stack: Stack
  gpus: dict[str, Gpu]
  families: tuple[Family, ...]
  models: dict[str, Model]

  @model_validator(mode="after")
  def _consistent(self) -> Registry:
    if self.registry_version != REGISTRY_VERSION:
      raise ValueError(f"registry_version must be {REGISTRY_VERSION}, got "
                       f"{self.registry_version}")
    ranks = [gpu.cost_rank for gpu in self.gpus.values()]
    if len(set(ranks)) != len(ranks):
      raise ValueError("gpus: every cost_rank must be its own")
    names = [family.name for family in self.families]
    if len(set(names)) != len(names):
      raise ValueError("families: a name is given twice")
    paths = [normalized(model.path) for model in self.models.values()]
    if len(set(paths)) != len(paths):
      raise ValueError("models: two entries name one path")
    for key, model in self.models.items():
      if model.family not in names:
        raise ValueError(f"models.{key}: no family {model.family!r}")
      declared = self.family(model.family)
      if declared.match not in model.path:
        raise ValueError(f"models.{key}: its path {model.path!r} does not "
                         f"name its family ({declared.match!r})")
      # NeMo Safe Synthesizer takes the first of its families it finds.
      first = next((m for m in self.nemo_families if m in model.path), None)
      if declared.nemo and first != declared.match:
        raise ValueError(
            f"models.{key}: NeMo Safe Synthesizer reads {model.path!r} as "
            f"{first!r}, not {declared.match!r}")
    return self

  def gpu(self, name: str) -> Gpu:
    return self.gpus[name]

  @property
  def by_cost(self) -> tuple[Gpu, ...]:
    """The GPU profiles, cheapest first."""
    return tuple(sorted(self.gpus.values(), key=lambda gpu: gpu.cost_rank))

  def family(self, name: str) -> Family:
    return next(family for family in self.families if family.name == name)

  def family_of(self, model_uri: str) -> Family | None:
    """The family of ``model_uri``: its registry entry's, else the first
        family whose `match` is in its path. The bucket of a gs:// URI is
        left out, so a bucket's name decides nothing here."""
    model = self.model_of(model_uri)
    if model is not None:
      return self.family(model.family)
    path = _path(model_uri).lower()
    return next((family for family in self.families if family.match in path),
                None)

  @property
  def nemo_families(self) -> tuple[str, ...]:
    """NeMo Safe Synthesizer's families, in the order it looks for them."""
    return tuple(family.match for family in self.families if family.nemo)

  def model_of(self, model_uri: str) -> Model | None:
    """The entry whose `path` is in ``model_uri`` (the longest, when
        several are), or None for a model the registry does not hold."""
    uri = normalized(_path(model_uri))
    found = [
        model for model in self.models.values() if normalized(model.path) in uri
    ]
    return max(
        found, key=lambda model: len(normalized(model.path)), default=None)


def load_registry(path: Path = REGISTRY_YAML) -> Registry:
  """``path`` as a checked `Registry`; each entry knows its own name."""
  data = yaml.safe_load(path.read_text(encoding="utf-8"))
  if not isinstance(data, dict):
    raise ValueError(f"{path}: the top level must be a mapping")
  for section in ("gpus", "models"):
    entries = data.get(section)
    if not isinstance(entries, dict):
      raise ValueError(f"{path}: `{section}` must be a mapping")
    data[section] = {
        str(name): {
            **entry, "name": str(name)
        } for name, entry in entries.items()
    }
  return Registry.model_validate(data)


@lru_cache(maxsize=1)
def registry() -> Registry:
  """The registry this package ships, read once."""
  return load_registry()


__all__ = [
    "BF16_CAPABILITY",
    "BFLOAT16",
    "FLOAT16",
    "FLOAT16_ASSUMED",
    "FLOAT16_SAFE",
    "FLOAT16_UNSAFE",
    "REGISTRY_VERSION",
    "REGISTRY_YAML",
    "Family",
    "Gpu",
    "Model",
    "Registry",
    "load_registry",
    "normalized",
    "registry",
]
