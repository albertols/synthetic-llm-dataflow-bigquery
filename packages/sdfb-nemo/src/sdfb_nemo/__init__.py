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
"""The fit of `b5_nemo_safe_synthesizer`, in an environment of its own.

NVIDIA NeMo Safe Synthesizer pins a training stack this repository's
workspace cannot hold (pandas 2, its own torch and transformers), so it lives
here: a standalone project with its own lock, which imports nothing from
`sdfb_core` or `sdfb_beam`. The generator talks to it through two files: a
job it writes (`python -m sdfb_nemo.train --job job.json`) and a manifest
this package leaves beside the adapter it trained.

Design: docs/DESIGN.md §2 Engines
(ADR 0041, 0054).
"""

# The one string the generator and this package must agree on: it is part of
# every adapter's key (`sdfb_core.engines.b5_nemo_safe_synthesizer.artifact`),
# and a test there reads this file to hold the two together. Bump both when
# the fit changes how it trains or what it writes.
RUNTIME = "sdfb-nemo/1"
# The NeMo Safe Synthesizer release `backend.py` is written against.
NEMO_VERSION = "0.2.1"
# The model families that release has, in the order it tries them: it picks
# one by finding its name in the base model's path. The generator stops a
# launch whose base model names none, from its own copy of this tuple; a
# test here holds this one equal to NeMo's.
FAMILIES = ("tinyllama", "qwen", "llama32", "smollm2", "smollm3", "mistral",
            "nemotron", "granite")

__all__ = ["FAMILIES", "NEMO_VERSION", "RUNTIME"]
