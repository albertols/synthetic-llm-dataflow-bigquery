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
"""Serving compatibility: one registry of what is known about GPU profiles,
model families and staged checkpoints, and one resolver of what a launch
serves with (ADR 0055).

    registry   `registry.yaml`, read and checked
    facts      what a checkpoint's own files say; the memory arithmetic
    resolve    what a launch serves with, and the Composer DAG's mirror

Design: docs/DESIGN.md §3 Serving; §8 Configuration
(ADR 0055).
"""
from sdfb_core.compatibility.facts import (MIN_POOL_CONTEXT, CheckpointFacts,
                                           capped_context, checkpoint_facts,
                                           fit_context, kv_bytes_per_token,
                                           native_context)
from sdfb_core.compatibility.registry import (Family, Gpu, Model, Registry,
                                              load_registry, registry)
from sdfb_core.compatibility.resolve import (Adjustment, IncompatibleError,
                                             Request, Resolution,
                                             compatible_gpus, gpu_problem,
                                             mirror, render_mirror, resolve)

__all__ = [
    "MIN_POOL_CONTEXT",
    "Adjustment",
    "CheckpointFacts",
    "Family",
    "Gpu",
    "IncompatibleError",
    "Model",
    "Registry",
    "Request",
    "Resolution",
    "capped_context",
    "checkpoint_facts",
    "compatible_gpus",
    "fit_context",
    "gpu_problem",
    "kv_bytes_per_token",
    "load_registry",
    "mirror",
    "native_context",
    "registry",
    "render_mirror",
    "resolve",
]
