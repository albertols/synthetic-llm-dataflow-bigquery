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
"""What must be true of the process before NeMo Safe Synthesizer is imported.

`huggingface_hub` reads its offline switch once, at import; NeMo's telemetry
is on unless told otherwise. So the switches are set here, by `apply()`, and
`train.py` calls it before any other import of this package's dependencies.

    HF_HUB_OFFLINE, TRANSFORMERS_OFFLINE   weights come from a directory,
                                           never from the Hub (hard
                                           constraint 2)
    NEMO_TELEMETRY_ENABLED=false           nothing is sent to NVIDIA
    WANDB_MODE=disabled                    nor to Weights & Biases

A value already in the environment is replaced: a fit is never online
because its caller's shell was.

Design: docs/DESIGN.md §2 Engines
(ADR 0001, 0054).
"""

from __future__ import annotations

import os

SWITCHES = {
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "NEMO_TELEMETRY_ENABLED": "false",
    "WANDB_MODE": "disabled",
    "TOKENIZERS_PARALLELISM": "false",
}
# Kept when the caller set one: an operator's own tuning.
DEFAULTS = {
    # An operator the Metal backend lacks runs on the CPU instead of failing.
    "PYTORCH_ENABLE_MPS_FALLBACK": "1",
}


def apply() -> None:
  """Set the switches in this process's environment."""
  os.environ.update(SWITCHES)
  for name, value in DEFAULTS.items():
    os.environ.setdefault(name, value)


__all__ = ["DEFAULTS", "SWITCHES", "apply"]
