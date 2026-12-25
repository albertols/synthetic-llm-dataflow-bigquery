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
"""B.3 tabular diffusion generation engine (ADR 0052).

Importing this package registers ``B3DiffusionEngine`` under the name
``"b3_diffusion"`` in the engine registry, so the Beam DAG can resolve it
from a CLI flag via ``sdfb_core.engines.get_engine("b3_diffusion")``.

The import needs NumPy only. PyTorch is imported when the engine's
``setup()`` runs; `torch_problem` tells a launcher beforehand whether it can
be.

Design: docs/DESIGN.md §2 Engines
(ADR 0052).
"""

from __future__ import annotations

from sdfb_core.engines import register_engine
from sdfb_core.engines.b3_diffusion.engine import B3DiffusionEngine
from sdfb_core.engines.b3_diffusion.model import (
    TorchMissingError,
    require_torch,
    torch_problem,
)

register_engine("b3_diffusion", B3DiffusionEngine)

__all__ = [
    "B3DiffusionEngine", "TorchMissingError", "require_torch", "torch_problem"
]
